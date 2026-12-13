"""Parity of the API path and the agent path of the extraction (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.4).

`PT1` (schema parity): the agent payload models are the reference models of `src/claire/extract/provider.py` plus the envelope fields of `ENVELOPE_FIELDS`. A field on one side only fails the test until it is on both sides or in the envelope list with a reason. Each content field has the full definition of the reference field (`FieldInfo`). Each agent level has the decorators (validators, serializers, computed fields) of its reference model and no other decorators, and the `model_config` of its reference model apart from `extra` and `strict`. The class body of each agent level (and of each mixin that only the agent level has) defines only fields, `model_config`, and the attributes that Python and pydantic generate, thus an agent-only hook (for example `model_post_init`, `__init__`, or `__get_pydantic_core_schema__`) that changes validation or content fails the test. Each model that the agent payload can reach is a level of `PT1` or an envelope-only model, and it is strict: `extra="forbid"`, `strict=True`, no field with `strict=False`, and no validator that runs before or in place of the type validation. The result model of the API path (`ExtractionResult`) is `ExtractionContent` plus the internal fields of `API_INTERNAL_FIELDS` and nothing more, with the same decorators, config, and class body rules, thus a content field or a hook on the API path only also fails the test.

The `pt1_*` functions return the problems that they find. The tests call them with the real models; a mutation check can call them with other models. The negative self-tests at the end give each `pt1_*` function a mutant model with one defect, thus a function that finds nothing fails.

`PT2` (store parity): both paths store one fixture on two fresh databases with the same seed, and the test compares the normalized rows. The agent answers the judgement requests of its dry run with the answers of the judges of the API path (`J-A`). The main comparison excludes only the `scope` selectors of `ALLOWED_PATH_DIFFERENCES`. The variants `D5` (also with the reference `entity_id`), `D6`, `D7`, `D11`, and `D12` change one input and expect no difference; the variant with no answers expects differences only in the `judgement_scope` of the entry `agent_unanswered`.

`PT3` (judgement input parity, the section after `PT2`): one builder makes each judge input, and the requests of the agent dry run equal the judge inputs of the API run of the same fixture.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sqlite3
import threading
from collections import Counter
from dataclasses import dataclass
from dataclasses import fields as dataclass_fields
from dataclasses import is_dataclass
from pathlib import Path
from types import SimpleNamespace, UnionType
from typing import Annotated, Any, Literal, NamedTuple, Self, TypeAliasType, TypedDict, Union, get_args, get_origin, is_typeddict

import pytest
from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator
from pydantic.fields import FieldInfo
from pydantic.functional_validators import BeforeValidator, PlainValidator, SkipValidation, WrapValidator

from claire.core.config import Settings
from claire.extract.frame import format_entity_frame
from claire.extract.prompts import classify_watch_prompt, judge_relationship_prompt, judge_same_entity_prompt, watch_prompt_body
from claire.extract.resolver import MAX_JUDGE
from claire.extract.provider import BridgeTargetSpec, ExtractedEntity, ExtractedRelation, ExtractionContent, ExtractionResult, MergeCandidate, MockProvider, RelationCandidate, RelationJudgement
from claire.ingest import client_extraction as ce
from claire.ingest import extraction_store as es
from claire.ingest.extraction_store import ALLOWED_PATH_DIFFERENCES
from claire.ingest.pipeline import ingest, stage_raw
from claire.ontology.base import Document, Entity
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.vectors import make_vector_store, resolve_embed_identity

# Level name -> (agent model, reference model). `test_pt1_levels_cover_each_nested_model` proves that this list has each model of the payload tree.
LEVELS: dict[str, tuple[type[BaseModel], type[BaseModel]]] = {
    "payload": (ce.ClientExtractionPayload, ExtractionContent),
    "entity": (ce.ClientExtractedEntity, ExtractedEntity),
    "relation": (ce.ClientExtractedRelation, ExtractedRelation),
    "bridge_target": (ce.ClientBridgeTargetSpec, BridgeTargetSpec),
}

# The agent models that hold only envelope data. They have no reference model. Only an envelope field (or an other envelope-only model) can hold them.
ENVELOPE_ONLY_MODELS: tuple[type[BaseModel], ...] = (ce.ClientSourceSpan, ce.ClientSameEntityAnswer, ce.ClientRelationshipAnswer, ce.ClientWatchAnswer)

# The public attributes of `FieldInfo` in the installed pydantic version. `_field_definition` compares each of them, thus an attribute that a later pydantic version adds is also compared.
FIELD_INFO_ATTRIBUTES: tuple[str, ...] = tuple(name for cls in reversed(FieldInfo.__mro__) for name in getattr(cls, "__slots__", ()) if not name.startswith("_"))

# The `FieldInfo` attributes that `_field_definition` changes into a comparable form before the comparison.
_CONVERTED_FIELD_ATTRIBUTES = frozenset({"annotation", "default", "default_factory", "metadata"})

# The internal fields of the API result model `ExtractionResult`. The server writes them after the provider call. They are not extraction content, and the JSON schema that the LLM providers get does not have them.
API_INTERNAL_FIELDS = frozenset({"raw_response", "model", "prompt_version"})

# Each decorator kind of `__pydantic_decorators__` (the fields of pydantic's `DecoratorInfos`). `test_pt1_decorator_checks_see_each_decorator_kind_and_the_known_validator` fails if a later pydantic version adds or removes a kind, thus a new kind cannot stay out of the comparison.
DECORATOR_KINDS: tuple[str, ...] = ("validators", "field_validators", "root_validators", "field_serializers", "model_serializers", "model_validators", "computed_fields")

# The decorator kinds that validate input. Each has `info.mode`.
_VALIDATOR_KINDS = ("validators", "field_validators", "root_validators", "model_validators")

# The `model_config` keys that make the agent models strict. `pt1_config_problems` checks them; `pt1_config_parity_problems` does not compare them.
_STRICTNESS_CONFIG_KEYS = frozenset({"extra", "strict"})

# The names of the two models of a pair in the problem messages: (the model that the check examines, the model that it compares with).
AGENT_SIDES = ("agent model", "reference model")
API_RESULT_SIDES = ("result model", "content model")

# The class attributes that Python (`__module__` to `__weakref__`), `abc` (`__abstractmethods__`, `_abc_impl`), and the pydantic metaclass (the other names) write into the namespace of a model class or a mixin class. They are not hooks. `pt1_class_body_problems` permits them. The list has only the names that the installed versions write, thus a name that a later Python or pydantic version adds fails the check with its name; add it here only after you make sure that it is not a hook. pydantic computes `__pydantic_post_init__` and `__pydantic_custom_init__` from the hooks; `pt1_class_body_problems` also compares their values.
_GENERATED_CLASS_ATTRIBUTES = frozenset({
    "__module__", "__doc__", "__firstlineno__", "__static_attributes__", "__annotations__", "__annotate_func__", "__annotations_cache__", "__dict__", "__weakref__",
    "__abstractmethods__", "_abc_impl",
    "__class_vars__", "__private_attributes__", "__signature__", "__pydantic_complete__", "__pydantic_computed_fields__", "__pydantic_core_schema__", "__pydantic_custom_init__", "__pydantic_decorators__", "__pydantic_extra_info__", "__pydantic_fields__", "__pydantic_generic_metadata__", "__pydantic_parent_namespace__", "__pydantic_post_init__", "__pydantic_serializer__", "__pydantic_setattr_handlers__", "__pydantic_validator__",
})

# The pydantic flags that show an `__init__` or a `model_post_init` that is not the one of `BaseModel`. pydantic computes them from the whole MRO.
_INIT_HOOK_FLAGS = ("__pydantic_post_init__", "__pydantic_custom_init__")

# The names in the class body of `ExtractionResult` that are not fields and not generated, with the reason why they do not change validation or content.
API_RESULT_PERMITTED_NAMES: dict[str, str] = {
    "extraction_json_schema": "A class method that makes the JSON schema for the LLM providers. Validation does not call it, and (c) of `pt1_api_result_problems` checks the fields of its schema.",
}

# For type checkers, pydantic declares `SkipValidation` as an `Annotated` alias. The metadata class at runtime is the class of the metadata that `SkipValidation[int]` makes.
_SKIP_VALIDATION_METADATA: type = type(get_args(SkipValidation[int])[1])

# `Annotated` metadata that validates before the type validation, in place of it, or not at all.
_LAX_VALIDATOR_METADATA: tuple[type, ...] = (BeforeValidator, WrapValidator, PlainValidator, _SKIP_VALIDATION_METADATA)


def _annotation_parts(annotation: Any) -> list[Any]:
    """Each part of an annotation at each depth: the annotation, the arguments of each generic form (`list`, `dict` keys and values, `X | None`, `Union`), the type of each `Annotated` form, and the value of each type alias. It does not go into `Literal` values and into `Annotated` metadata."""
    parts: list[Any] = []
    seen_aliases: set[int] = set()

    def walk(part: Any) -> None:
        parts.append(part)
        origin = get_origin(part)
        if origin is Literal:
            return
        for alias in (part, origin):
            if isinstance(alias, TypeAliasType) and id(alias) not in seen_aliases:
                seen_aliases.add(id(alias))
                walk(alias.__value__)
        args = get_args(part)
        for arg in args[:1] if origin is Annotated else args:
            walk(arg)

    walk(annotation)
    return parts


def _nested_models(annotation: Any) -> list[type[BaseModel]]:
    """Each model class in an annotation, at each depth and in each annotation form."""
    return [part for part in _annotation_parts(annotation) if isinstance(part, type) and get_origin(part) is None and issubclass(part, BaseModel)]


def _is_other_structured_type(part: Any) -> bool:
    """True for a class that pydantic validates field by field and that is not a `BaseModel`: a dataclass, a `TypedDict`, or a `NamedTuple`. `PT1` does not check these classes, thus the payload tree must not have them."""
    return isinstance(part, type) and get_origin(part) is None and (is_dataclass(part) or is_typeddict(part) or (issubclass(part, tuple) and hasattr(part, "_fields")))


def _field_metadata(info: FieldInfo) -> list[Any]:
    """All metadata of a field: the field metadata (pydantic moves the metadata of the top `Annotated` form there), the metadata of each `Annotated` form at each depth of the annotation, and the metadata of each `FieldInfo` in this metadata."""
    pending = [*info.metadata, *(item for part in _annotation_parts(info.annotation) if get_origin(part) is Annotated for item in get_args(part)[1:])]
    items: list[Any] = []
    while pending:
        item = pending.pop()
        items.append(item)
        if isinstance(item, FieldInfo):
            pending.extend(item.metadata)
    return items


def _model_edges(root: type[BaseModel]) -> list[tuple[type[BaseModel], str, type[BaseModel]]]:
    """Each (model, field name, nested model) edge of the model tree under `root`."""
    edges: list[tuple[type[BaseModel], str, type[BaseModel]]] = []
    seen = {root}
    pending = [root]
    while pending:
        model = pending.pop(0)
        for name, info in model.model_fields.items():
            for nested in _nested_models(info.annotation):
                edges.append((model, name, nested))
                if nested not in seen:
                    seen.add(nested)
                    pending.append(nested)
    return edges


def reachable_models(root: type[BaseModel]) -> list[type[BaseModel]]:
    """`root` and each model that a field of the tree under `root` can hold."""
    return list(dict.fromkeys([root, *(nested for _, _, nested in _model_edges(root))]))


def _shape(annotation: Any, level_of: dict[type[BaseModel], str]) -> Any:
    """A comparable form of an annotation. A model of a level becomes the level name, thus an agent model and its reference model have the same form; each other model stays as it is."""
    if isinstance(annotation, type) and annotation in level_of:
        return ("level", level_of[annotation])
    origin = get_origin(annotation)
    if origin is None:
        return annotation
    args = get_args(annotation)
    if origin is Annotated:
        return ("Annotated", _shape(args[0], level_of), tuple(repr(item) for item in args[1:]))
    if origin is Literal:
        return ("Literal", tuple((type(arg), arg) for arg in args))
    return (origin, tuple(_shape(arg, level_of) for arg in args))


def _field_definition(info: FieldInfo, level_of: dict[type[BaseModel], str]) -> dict[str, Any]:
    """The parts of a field definition that the two paths must share: each public attribute of `FieldInfo`. The annotation is in the form of `_shape`, the default is the value that a validation without the field gives, and the metadata is in `repr` form."""
    definition = {name: getattr(info, name) for name in FIELD_INFO_ATTRIBUTES if name not in _CONVERTED_FIELD_ATTRIBUTES}
    definition["annotation"] = _shape(info.annotation, level_of)
    definition["default"] = info.get_default(call_default_factory=True)
    definition["default_factory"] = info.default_factory is not None
    definition["metadata"] = [repr(item) for item in info.metadata]
    return definition


def _decorator_forms(model: type[BaseModel]) -> dict[str, dict[str, dict[str, Any]]]:
    """Each decorator of the model by kind and by name, in a comparable form: each attribute of its `info` (for example `mode`, `fields`, and `when_used`) and the decorated function. A model that inherits a decorator has the same function as its parent model."""
    forms: dict[str, dict[str, dict[str, Any]]] = {}
    for kind in DECORATOR_KINDS:
        forms[kind] = {}
        for name, decorator in getattr(model.__pydantic_decorators__, kind).items():
            form = {field.name: getattr(decorator.info, field.name) for field in dataclass_fields(decorator.info)}
            # pydantic gives a validator that is a class method as a method that is bound to the model. The function under it is the same on the parent model and on the child model.
            form["decorated_function"] = getattr(decorator.func, "__func__", decorator.func)
            forms[kind][name] = form
    return forms


def _validator_modes(model: type[BaseModel]) -> dict[tuple[str, str], str]:
    """The mode of each validator of the model, by (kind, name)."""
    forms = _decorator_forms(model)
    return {(kind, name): form["mode"] for kind in _VALIDATOR_KINDS for name, form in forms[kind].items()}


def _annotation_without_none(annotation: Any) -> Any:
    """The annotation without `None`: the type of a field that a schema requires with a value that is not null."""
    if get_origin(annotation) not in (Union, UnionType):
        return annotation
    args = tuple(arg for arg in get_args(annotation) if arg is not type(None))
    return args[0] if len(args) == 1 else Union[args]


def pt1_api_required(levels: dict[str, tuple[type[BaseModel], type[BaseModel]]]) -> dict[str, set[str]]:
    """The fields that the JSON schema of the API path (`ExtractionResult.extraction_json_schema`) requires, by level. The payload level is the root of the schema; each other level is the `$defs` entry of its reference model."""
    schema = ExtractionResult.extraction_json_schema()
    required: dict[str, set[str]] = {}
    for level, (_, reference_model) in levels.items():
        part = schema if level == "payload" else schema["$defs"][reference_model.__name__]
        required[level] = set(part.get("required", []))
    return required


def pt1_content_field_problems(levels: dict[str, tuple[type[BaseModel], type[BaseModel]]], api_required: dict[str, set[str]]) -> list[str]:
    """Each agent model inherits its reference model, and each reference field has the same definition on the agent model. The agent schema can require a field that the reference does not require only when the JSON schema of the API path requires it at the same level (`api_required`, level -> field names). Such a field can also remove `None` from the reference type, because the JSON schema of the API path also refuses null for a required field (for example `worldview` of an entity, KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5)."""
    problems: list[str] = []
    agent_level_of = {agent_model: level for level, (agent_model, _) in levels.items()}
    reference_level_of = {reference_model: level for level, (_, reference_model) in levels.items()}
    for level, (agent_model, reference_model) in levels.items():
        if not issubclass(agent_model, reference_model):
            problems.append(f"{level}: the agent model does not inherit the reference model")
        for name, reference_info in reference_model.model_fields.items():
            where = f"{level}.{name}"
            agent_info = agent_model.model_fields.get(name)
            if agent_info is None:
                problems.append(f"{where}: the agent model does not have the reference field")
                continue
            agent_definition = _field_definition(agent_info, agent_level_of)
            reference_definition = _field_definition(reference_info, reference_level_of)
            if agent_info.is_required() and not reference_info.is_required():
                if name not in api_required.get(level, set()):
                    problems.append(f"{where}: the agent schema requires a field that the JSON schema of the API path does not require")
                for key in ("default", "default_factory"):
                    agent_definition.pop(key)
                    reference_definition.pop(key)
                reference_definition["annotation"] = _shape(_annotation_without_none(reference_info.annotation), reference_level_of)
            elif agent_info.is_required() != reference_info.is_required():
                problems.append(f"{where}: the reference requires the field and the agent schema does not")
            for key, agent_value in agent_definition.items():
                if agent_value != reference_definition[key]:
                    problems.append(f"{where}.{key}: the agent value {agent_value!r} is not the reference value {reference_definition[key]!r}")
    return problems


def pt1_tree_problems(levels: dict[str, tuple[type[BaseModel], type[BaseModel]]], envelope_fields: dict[str, dict[str, str]], envelope_only_models: tuple[type[BaseModel], ...]) -> list[str]:
    """Each model of the reference tree is a reference level. Each model of the agent tree is an agent level or an envelope-only model, and only an envelope field (or an other envelope-only model) holds an envelope-only model. Each level is in both trees. No tree has a dataclass, a `TypedDict`, or a `NamedTuple`."""
    problems: list[str] = []
    agent_root, reference_root = levels["payload"]
    agent_level_of = {agent_model: level for level, (agent_model, _) in levels.items()}
    reference_level_of = {reference_model: level for level, (_, reference_model) in levels.items()}
    reference_seen: set[str] = set()
    for model in reachable_models(reference_root):
        if model in reference_level_of:
            reference_seen.add(reference_level_of[model])
        else:
            problems.append(f"reference model {model.__name__} is not a level of PT1")
    agent_seen = {agent_level_of[agent_root]}
    for parent, name, nested in _model_edges(agent_root):
        where = f"{parent.__name__}.{name} -> {nested.__name__}"
        if nested in envelope_only_models:
            parent_level = agent_level_of.get(parent)
            if parent not in envelope_only_models and (parent_level is None or name not in envelope_fields[parent_level]):
                problems.append(f"{where}: an envelope-only model is in a field that is not an envelope field")
        elif nested in agent_level_of:
            agent_seen.add(agent_level_of[nested])
        else:
            problems.append(f"{where}: agent model {nested.__name__} is not a level of PT1 and not an envelope-only model")
    for side, seen in (("reference", reference_seen), ("agent", agent_seen)):
        if seen != set(levels):
            problems.append(f"the {side} tree does not reach the levels {sorted(set(levels) - seen)}")
    for model in dict.fromkeys([*reachable_models(reference_root), *reachable_models(agent_root)]):
        for name, info in model.model_fields.items():
            for part in _annotation_parts(info.annotation):
                if _is_other_structured_type(part):
                    problems.append(f"{model.__name__}.{name}: {part.__name__} is a structured type that is not a model; PT1 does not check it")
    return problems


def pt1_config_problems(models: list[type[BaseModel]]) -> list[str]:
    """Each model has `extra="forbid"` and `strict=True` in its `model_config`."""
    problems: list[str] = []
    for model in models:
        if model.model_config.get("extra") != "forbid":
            problems.append(f"{model.__name__} must have extra='forbid'")
        if model.model_config.get("strict") is not True:
            problems.append(f"{model.__name__} must have strict=True")
    return problems


def pt1_lax_field_problems(models: list[type[BaseModel]]) -> list[str]:
    """No field of the models has metadata with a `strict` value that is not True (for example `Field(strict=False)` or `Annotated[int, Strict(False)]`), at any depth of the annotation."""
    problems: list[str] = []
    for model in models:
        for name, info in model.model_fields.items():
            for item in _field_metadata(info):
                strict = getattr(item, "strict", None)
                if strict is not None and strict is not True:
                    problems.append(f"{model.__name__}.{name}: the metadata {item!r} makes the field lax")
    return problems


def pt1_lax_validator_problems(models: list[type[BaseModel]]) -> list[str]:
    """No model has a field or model validator with mode "before", "wrap", or "plain", and no field has such a validator (or `SkipValidation`) in its `Annotated` metadata. A validator with mode "after" is permitted: it gets a value that the strict type validation accepted."""
    problems: list[str] = []
    for model in models:
        for (kind, name), mode in _validator_modes(model).items():
            if mode != "after":
                problems.append(f"{model.__name__}.{name}: the {kind} entry has mode {mode!r}")
        for name, info in model.model_fields.items():
            for item in _field_metadata(info):
                if isinstance(item, _LAX_VALIDATOR_METADATA):
                    problems.append(f"{model.__name__}.{name}: the metadata {item!r} validates before or in place of the type validation")
    return problems


def pt1_decorator_problems(levels: dict[str, tuple[type[BaseModel], type[BaseModel]]], sides: tuple[str, str]) -> list[str]:
    """The first model of each pair has the decorators of the second model and no other decorators: the same validators, serializers, and computed fields, by kind and by name, with the same mode, the same other `info` attributes, and the same function. `sides` gives the names of the two models in the messages (for example `AGENT_SIDES`)."""
    first, second = sides
    problems: list[str] = []
    for level, (model, base_model) in levels.items():
        forms = _decorator_forms(model)
        base_forms = _decorator_forms(base_model)
        for kind in DECORATOR_KINDS:
            model_kind, base_kind = forms[kind], base_forms[kind]
            for name in sorted(set(model_kind) | set(base_kind)):
                where = f"{level}: {kind} {name}"
                if name not in base_kind:
                    problems.append(f"{where}: only the {first} has it")
                elif name not in model_kind:
                    problems.append(f"{where}: only the {second} has it")
                elif model_kind[name] != base_kind[name]:
                    problems.append(f"{where}: the {first} form {model_kind[name]!r} is not the {second} form {base_kind[name]!r}")
    return problems


def pt1_class_body_problems(levels: dict[str, tuple[type[BaseModel], type[BaseModel]]], sides: tuple[str, str], permitted: dict[str, str]) -> list[str]:
    """The first model of each pair adds nothing to the second model that can change validation or content, apart from fields and `model_config` (the other checks compare them). Each class in the MRO of the first model that the MRO of the second model does not have (the first model and each mixin that only it has) defines only fields, `model_config`, the generated attributes of `_GENERATED_CLASS_ATTRIBUTES`, and the names of `permitted` (name -> reason). The flags of `_INIT_HOOK_FLAGS` have the same value on the two models. `sides` gives the names of the two models in the messages.

    The check uses a list of permitted names and not a comparison of known hooks (`model_post_init`, `__init__`, `__get_pydantic_core_schema__`, `model_validate`): pydantic has more hooks than such a list can name (for example `__pydantic_init_subclass__`, `__get_pydantic_json_schema__`, and `model_validate_json`), and a later version can add hooks. The permitted list refuses each name that it does not know, thus an unknown hook also fails. The MRO walk finds each difference: when the first model gets an attribute from a class that the second model also has, the second model gets the same attribute from that class (C3 keeps the order of the MRO of the second model). On the real models the check has no false positive: their class bodies have only fields, `model_config`, generated attributes, and `ExtractionResult.extraction_json_schema` (`API_RESULT_PERMITTED_NAMES`).
    """
    first, second = sides
    problems: list[str] = []
    for level, (model, base_model) in levels.items():
        allowed = _GENERATED_CLASS_ATTRIBUTES | {"model_config"} | set(model.model_fields) | set(permitted)
        for cls in model.__mro__:
            if cls in base_model.__mro__:
                continue
            for name in sorted(set(vars(cls)) - allowed):
                problems.append(f"{level}: {cls.__name__}, a class of the {first} only, has {name!r} in its class body; only fields, model_config, and generated attributes are permitted")
        for flag in _INIT_HOOK_FLAGS:
            value, base_value = getattr(model, flag), getattr(base_model, flag)
            if value != base_value:
                problems.append(f"{level}: {flag} is {value!r} on the {first} and {base_value!r} on the {second}")
    return problems


def pt1_config_parity_problems(levels: dict[str, tuple[type[BaseModel], type[BaseModel]]]) -> list[str]:
    """Each agent model has the `model_config` of its reference model. Only `extra` and `strict` can be different (`pt1_config_problems` checks them)."""
    problems: list[str] = []
    for level, (agent_model, reference_model) in levels.items():
        agent_config = {key: value for key, value in agent_model.model_config.items() if key not in _STRICTNESS_CONFIG_KEYS}
        reference_config = {key: value for key, value in reference_model.model_config.items() if key not in _STRICTNESS_CONFIG_KEYS}
        for key in sorted(set(agent_config) | set(reference_config)):
            agent_value = agent_config.get(key, "<not set>")
            reference_value = reference_config.get(key, "<not set>")
            if key not in agent_config or key not in reference_config or agent_value != reference_value:
                problems.append(f"{level}: model_config[{key!r}] is {agent_value!r} on the agent model and {reference_value!r} on the reference model")
    return problems


def pt1_api_result_problems(result_model: type[ExtractionResult], content_model: type[BaseModel], internal_fields: frozenset[str]) -> list[str]:
    """The result model of the API path is the content model plus the internal fields and nothing more. (a) It inherits the content model, and the fields that only it has are exactly `internal_fields`. (b) Each field that it shares with the content model has the same definition. (c) The JSON schema that the LLM providers get has exactly the fields of the content model. (d) It reaches the same models as the content model, apart from the root."""
    problems: list[str] = []
    if not issubclass(result_model, content_model):
        problems.append("(a) the result model does not inherit the content model")
    result_fields, content_fields = set(result_model.model_fields), set(content_model.model_fields)
    if content_fields - result_fields:
        problems.append(f"(a) the result model does not have the content fields {sorted(content_fields - result_fields)}")
    if result_fields - content_fields != internal_fields:
        problems.append(f"(a) the fields that only the result model has are {sorted(result_fields - content_fields)}, not the internal fields {sorted(internal_fields)}")
    for name in sorted(result_fields & content_fields):
        result_definition = _field_definition(result_model.model_fields[name], {})
        content_definition = _field_definition(content_model.model_fields[name], {})
        for key, result_value in result_definition.items():
            if result_value != content_definition[key]:
                problems.append(f"(b) {name}.{key}: the result value {result_value!r} is not the content value {content_definition[key]!r}")
    schema_fields = set(result_model.extraction_json_schema()["properties"])
    if schema_fields != content_fields:
        problems.append(f"(c) the LLM schema has the fields {sorted(schema_fields)}, not the content fields {sorted(content_fields)}")
    result_reach = set(reachable_models(result_model)) - {result_model}
    content_reach = set(reachable_models(content_model)) - {content_model}
    if result_reach != content_reach:
        problems.append(f"(d) only the result model reaches {sorted(model.__name__ for model in result_reach - content_reach)}; only the content model reaches {sorted(model.__name__ for model in content_reach - result_reach)}")
    return problems


def test_pt1_envelope_list_has_one_entry_for_each_level_and_each_reason_is_text():
    assert set(ce.ENVELOPE_FIELDS) == set(LEVELS)
    for level, fields in ce.ENVELOPE_FIELDS.items():
        for name, reason in fields.items():
            assert isinstance(reason, str) and reason.strip(), f"envelope field {level}.{name} has no reason"


def test_pt1_agent_fields_minus_envelope_equal_reference_fields():
    for level, (agent_model, reference_model) in LEVELS.items():
        envelope = set(ce.ENVELOPE_FIELDS[level])
        agent_fields = set(agent_model.model_fields)
        reference_fields = set(reference_model.model_fields)
        assert envelope <= agent_fields, f"{level}: the envelope list names fields that the agent model does not have: {sorted(envelope - agent_fields)}"
        assert not (envelope & reference_fields), f"{level}: a reference field is in the envelope list: {sorted(envelope & reference_fields)}"
        assert agent_fields - envelope == reference_fields, f"{level}: agent only {sorted(agent_fields - envelope - reference_fields)}, reference only {sorted(reference_fields - (agent_fields - envelope))}"


def test_pt1_content_fields_have_the_reference_definition():
    # The JSON schema that the LLM providers get requires these content fields at each level. The agent schema can require a content field only when this list has it at the same level.
    api_required = pt1_api_required(LEVELS)
    assert {"worldview"} <= api_required["entity"] and {"worldview"} <= api_required["relation"]
    assert pt1_content_field_problems(LEVELS, api_required) == []


def test_pt1_content_field_problems_reports_a_required_field_that_the_api_schema_does_not_require():
    api_required = pt1_api_required(LEVELS)
    api_required["entity"] = api_required["entity"] - {"worldview"}
    assert _problem_places(pt1_content_field_problems(LEVELS, api_required)) == ["entity.worldview"]


def test_pt1_field_definition_has_each_wire_attribute_of_field_info():
    # If a later pydantic version removes or renames one of these attributes, this test fails. The comparison does not become smaller without a failure.
    wire_attributes = {"annotation", "alias", "validation_alias", "serialization_alias", "title", "examples", "json_schema_extra", "default", "default_factory", "description", "metadata", "discriminator", "frozen", "exclude"}
    assert wire_attributes <= set(FIELD_INFO_ATTRIBUTES)
    assert set(_field_definition(ce.ClientExtractionPayload.model_fields["summary"], {})) == set(FIELD_INFO_ATTRIBUTES)


def test_pt1_levels_cover_each_nested_model():
    assert pt1_tree_problems(LEVELS, ce.ENVELOPE_FIELDS, ENVELOPE_ONLY_MODELS) == []


def test_pt1_each_reachable_agent_model_is_strict_and_forbids_extra_fields():
    models = reachable_models(ce.ClientExtractionPayload)
    assert set(models) == {agent_model for agent_model, _ in LEVELS.values()} | set(ENVELOPE_ONLY_MODELS)
    assert pt1_config_problems(models) == []
    assert pt1_lax_field_problems(models) == []
    assert pt1_lax_validator_problems(models) == []


def test_pt1_each_level_has_the_reference_decorators_and_config():
    assert pt1_decorator_problems(LEVELS, AGENT_SIDES) == []
    assert pt1_config_parity_problems(LEVELS) == []


def test_pt1_each_level_adds_no_hook_to_the_reference_model():
    assert pt1_class_body_problems(LEVELS, AGENT_SIDES, {}) == []


def test_pt1_decorator_checks_see_each_decorator_kind_and_the_known_validator():
    # Positive controls. If a later pydantic version adds a decorator kind or keeps the decorators in a different place, the decorator checks can see nothing and pass. Then these assertions fail.
    assert {field.name for field in dataclass_fields(type(BaseModel.__pydantic_decorators__))} == set(DECORATOR_KINDS)
    assert _validator_modes(ce.ClientBridgeTargetSpec).get(("model_validators", "_validate_target_present")) == "after"
    assert _decorator_forms(ce.ClientBridgeTargetSpec)["model_validators"]["_validate_target_present"]["decorated_function"] is BridgeTargetSpec._validate_target_present


def test_pt1_api_result_is_the_content_model_plus_the_internal_fields():
    # A content field that only the API path has fails this test: it is not an internal field, and the LLM schema has it.
    assert pt1_api_result_problems(ExtractionResult, ExtractionContent, API_INTERNAL_FIELDS) == []
    assert pt1_decorator_problems({"api_result": (ExtractionResult, ExtractionContent)}, API_RESULT_SIDES) == []
    assert dict(ExtractionResult.model_config) == dict(ExtractionContent.model_config)
    assert pt1_class_body_problems({"api_result": (ExtractionResult, ExtractionContent)}, API_RESULT_SIDES, API_RESULT_PERMITTED_NAMES) == []
    # A permitted name that the class body does not have is an old entry. Remove it, thus it cannot permit a later hook with the same name.
    assert set(API_RESULT_PERMITTED_NAMES) <= set(vars(ExtractionResult)), f"remove the old entries {sorted(set(API_RESULT_PERMITTED_NAMES) - set(vars(ExtractionResult)))} from API_RESULT_PERMITTED_NAMES"


def test_pt1_removed_agent_only_fields_get_the_normal_schema_error():
    """PO1 (a): the agent-only content fields are not in the schema. A payload that sends one gets the schema error of an extra field, and relation confidence is not a payload field."""
    removed = {
        "entity": ("evidence", "observation_metadata", "based_on"),
        "relation": ("fact", "valid_at", "invalid_at", "valid_from", "valid_to", "evidence", "confidence"),
    }
    for level, names in removed.items():
        agent_model, _ = LEVELS[level]
        for name in names:
            assert name not in agent_model.model_fields, f"{level}.{name} is back in the agent schema"
    assert not hasattr(ce, "ClientObservationMetadata")
    base = {"summary": "s", "detail": "= T\n\nBody."}
    for relation_extra in ({"fact": "A uses B."}, {"confidence": 0.9}, {"valid_from": "2024-01-01"}, {"evidence": [{"quote": "A"}]}):
        try:
            ce.ClientExtractionPayload.model_validate({**base, "relations": [{"source": "A", "target": "B", "type": "uses", **relation_extra}]})
        except ValueError as exc:
            assert "extra_forbidden" in str(exc) or "Extra inputs are not permitted" in str(exc)
        else:
            raise AssertionError(f"the payload accepted the removed relation field {next(iter(relation_extra))}")
    for entity_extra in ({"based_on": ["wd:Q1"]}, {"observation_metadata": [{"text": "x"}]}, {"evidence": [{"quote": "A"}]}):
        try:
            ce.ClientExtractionPayload.model_validate({**base, "entities": [{"name": "A", "type": "Tool", **entity_extra}]})
        except ValueError as exc:
            assert "extra_forbidden" in str(exc) or "Extra inputs are not permitted" in str(exc)
        else:
            raise AssertionError(f"the payload accepted the removed entity field {next(iter(entity_extra))}")


# Mutant models for the negative self-tests of the `pt1_*` functions. Each mutant has one defect, and one `pt1_*` function must report it. A function that does not report the defect of its mutant (for example, a function that always returns an empty list) fails its self-test.


class _MutantDescriptionRelation(ce.ClientExtractedRelation):
    # Defect: the description of the content field `proposed_type` is not the reference description.
    proposed_type: str | None = Field(default=None, description="A description on the agent path only.")


class _MutantStrayModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    note: str


class _MutantStrayPayload(ce.ClientExtractionPayload):
    # Defect: a field holds a model that is not a level of PT1 and not an envelope-only model.
    stray: _MutantStrayModel | None = None


class _MutantLaxConfig(BaseModel):
    # Defect: no `extra="forbid"` and no `strict=True`.
    note: str


class _MutantLaxField(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    # Defect: the field metadata makes the field lax.
    count: int = Field(strict=False)


class _MutantBeforeValidators(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    # Defect: the `Annotated` metadata validates before the type validation.
    note: Annotated[str, BeforeValidator(str.strip)]
    count: int

    # Defect: the field validator runs before the type validation.
    @field_validator("count", mode="before")
    @classmethod
    def _coerce_count(cls, value: Any) -> Any:
        return value


class _MutantValidatorRelation(ce.ClientExtractedRelation):
    # Defect: a model validator on the agent path only.
    @model_validator(mode="after")
    def _agent_only_check(self) -> Self:
        return self


class _MutantSerializerEntity(ce.ClientExtractedEntity):
    # Defect: a field serializer on the agent path only.
    @field_serializer("name")
    def _agent_only_name(self, value: str) -> str:
        return value


# The opposite of the reference value of `str_strip_whitespace`. A shared config change on the reference model thus does not remove the defect of `_MutantConfigRelation`.
_MUTANT_STRIP_WHITESPACE = not ExtractedRelation.model_config.get("str_strip_whitespace", False)


class _MutantConfigRelation(ce.ClientExtractedRelation):
    # Defect: a `model_config` value on the agent path only.
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=_MUTANT_STRIP_WHITESPACE)


# The two hook mutants inherit the reference model directly and not the real agent model, thus a hook in the real agent model fails only `test_pt1_each_level_adds_no_hook_to_the_reference_model` and not these self-tests.
class _MutantPostInitRelation(ExtractedRelation):
    # Defect: a hook that only this model has and that changes content after the validation. `__pydantic_decorators__` does not hold it, thus `pt1_decorator_problems` does not see it.
    def model_post_init(self, context: Any, /) -> None:
        self.type = self.type.lower()


class _PostInitMixin:
    # Defect: a mixin that gives a hook to `_MutantMixinRelation` only.
    def model_post_init(self, context: Any, /) -> None:
        pass


class _MutantMixinRelation(_PostInitMixin, ExtractedRelation):
    pass


class _MutantApiResult(ExtractionResult):
    # Defect: a content field on the API path only.
    confidence_hint: float = 0.0


class _MutantRedefinedApiResult(ExtractionResult):
    # Defect: the API path changes the description of the content field `key_claims`.
    key_claims: list[str] = Field(default_factory=list, description="A description on the API path only.")


class _MutantReachApiResult(ExtractionResult):
    # Defect: a field of the result model holds a model that the content model does not reach.
    stray: _MutantStrayModel | None = None


class _MutantValidatorApiResult(ExtractionResult):
    # Defect: a model validator on the API path only.
    @model_validator(mode="after")
    def _api_only_check(self) -> Self:
        return self


class _MutantMisplacedEnvelopePayload(ce.ClientExtractionPayload):
    # Defect: an envelope-only model in a field that is not in the envelope list.
    spans: list[ce.ClientSourceSpan] = Field(default_factory=list)


@dataclass
class _MutantDataclass:
    start: int


class _MutantTypedDict(TypedDict):
    start: int


class _MutantNamedTuple(NamedTuple):
    start: int


class _MutantDataclassPayload(ce.ClientExtractionPayload):
    # Defect: a field holds a dataclass.
    data: _MutantDataclass | None = None


class _MutantTypedDictPayload(ce.ClientExtractionPayload):
    # Defect: a field holds a `TypedDict`.
    data: _MutantTypedDict | None = None


class _MutantNamedTuplePayload(ce.ClientExtractionPayload):
    # Defect: a field holds a `NamedTuple`.
    data: _MutantNamedTuple | None = None


def _problem_places(problems: list[str]) -> list[str]:
    """The part of each problem before the first colon: the place of the problem."""
    return [problem.split(":", 1)[0] for problem in problems]


def test_pt1_content_field_problems_reports_a_changed_field_definition():
    problems = pt1_content_field_problems({"relation": (_MutantDescriptionRelation, ExtractedRelation)}, pt1_api_required(LEVELS))
    assert _problem_places(problems) == ["relation.proposed_type.description"]


def test_pt1_tree_problems_reports_a_model_that_is_not_a_level():
    problems = pt1_tree_problems({**LEVELS, "payload": (_MutantStrayPayload, ExtractionContent)}, ce.ENVELOPE_FIELDS, ENVELOPE_ONLY_MODELS)
    assert problems == ["_MutantStrayPayload.stray -> _MutantStrayModel: agent model _MutantStrayModel is not a level of PT1 and not an envelope-only model"]


def test_pt1_config_problems_reports_a_model_that_is_not_strict():
    assert pt1_config_problems([_MutantLaxConfig]) == ["_MutantLaxConfig must have extra='forbid'", "_MutantLaxConfig must have strict=True"]


def test_pt1_lax_field_problems_reports_a_lax_field():
    assert _problem_places(pt1_lax_field_problems([_MutantLaxField])) == ["_MutantLaxField.count"]


def test_pt1_lax_validator_problems_reports_validators_that_run_before_the_type_validation():
    assert _problem_places(pt1_lax_validator_problems([_MutantBeforeValidators])) == ["_MutantBeforeValidators._coerce_count", "_MutantBeforeValidators.note"]


def test_pt1_tree_problems_reports_an_envelope_only_model_in_a_content_field():
    problems = pt1_tree_problems({**LEVELS, "payload": (_MutantMisplacedEnvelopePayload, ExtractionContent)}, ce.ENVELOPE_FIELDS, ENVELOPE_ONLY_MODELS)
    assert problems == ["_MutantMisplacedEnvelopePayload.spans -> ClientSourceSpan: an envelope-only model is in a field that is not an envelope field"]


@pytest.mark.parametrize(("payload", "structured_type"), [(_MutantDataclassPayload, _MutantDataclass), (_MutantTypedDictPayload, _MutantTypedDict), (_MutantNamedTuplePayload, _MutantNamedTuple)])
def test_pt1_tree_problems_reports_a_structured_type_that_is_not_a_model(payload: type[BaseModel], structured_type: type):
    problems = pt1_tree_problems({**LEVELS, "payload": (payload, ExtractionContent)}, ce.ENVELOPE_FIELDS, ENVELOPE_ONLY_MODELS)
    assert problems == [f"{payload.__name__}.data: {structured_type.__name__} is a structured type that is not a model; PT1 does not check it"]


def test_pt1_tree_problems_reports_a_level_that_no_tree_reaches():
    problems = pt1_tree_problems({**LEVELS, "unreached": (_MutantStrayModel, _MutantStrayModel)}, ce.ENVELOPE_FIELDS, ENVELOPE_ONLY_MODELS)
    assert problems == ["the reference tree does not reach the levels ['unreached']", "the agent tree does not reach the levels ['unreached']"]


def test_pt1_decorator_problems_reports_agent_only_decorators():
    assert pt1_decorator_problems({"relation": (_MutantValidatorRelation, ExtractedRelation)}, AGENT_SIDES) == ["relation: model_validators _agent_only_check: only the agent model has it"]
    assert pt1_decorator_problems({"entity": (_MutantSerializerEntity, ExtractedEntity)}, AGENT_SIDES) == ["entity: field_serializers _agent_only_name: only the agent model has it"]


def test_pt1_decorator_problems_names_the_result_model_and_the_content_model():
    assert pt1_decorator_problems({"api_result": (_MutantValidatorApiResult, ExtractionContent)}, API_RESULT_SIDES) == ["api_result: model_validators _api_only_check: only the result model has it"]


def test_pt1_class_body_problems_reports_an_agent_only_post_init_hook():
    # The hook changes content: the validated relation type is not the type of the input.
    assert _MutantPostInitRelation.model_validate({"source": "A", "target": "B", "type": "Uses"}).type == "uses"
    assert pt1_class_body_problems({"relation": (_MutantPostInitRelation, ExtractedRelation)}, AGENT_SIDES, {}) == [
        "relation: _MutantPostInitRelation, a class of the agent model only, has 'model_post_init' in its class body; only fields, model_config, and generated attributes are permitted",
        "relation: __pydantic_post_init__ is 'model_post_init' on the agent model and None on the reference model",
    ]


def test_pt1_class_body_problems_reports_a_hook_from_an_agent_only_mixin():
    assert pt1_class_body_problems({"relation": (_MutantMixinRelation, ExtractedRelation)}, AGENT_SIDES, {}) == [
        "relation: _PostInitMixin, a class of the agent model only, has 'model_post_init' in its class body; only fields, model_config, and generated attributes are permitted",
        "relation: __pydantic_post_init__ is 'model_post_init' on the agent model and None on the reference model",
    ]


def test_pt1_config_parity_problems_reports_an_agent_only_config_value():
    reference_value = ExtractedRelation.model_config.get("str_strip_whitespace", "<not set>")
    expected = [f"relation: model_config['str_strip_whitespace'] is {_MUTANT_STRIP_WHITESPACE!r} on the agent model and {reference_value!r} on the reference model"]
    assert pt1_config_parity_problems({"relation": (_MutantConfigRelation, ExtractedRelation)}) == expected


def test_pt1_api_result_problems_reports_a_content_field_on_the_api_path_only():
    # The expected messages come from the models, thus a valid change on both paths (for example a new field of `ExtractionContent`) does not change the result of this test.
    content_fields = sorted(ExtractionContent.model_fields)
    expected = [
        f"(a) the fields that only the result model has are {sorted([*API_INTERNAL_FIELDS, 'confidence_hint'])}, not the internal fields {sorted(API_INTERNAL_FIELDS)}",
        f"(c) the LLM schema has the fields {sorted([*content_fields, 'confidence_hint'])}, not the content fields {content_fields}",
    ]
    assert pt1_api_result_problems(_MutantApiResult, ExtractionContent, API_INTERNAL_FIELDS) == expected


def test_pt1_api_result_problems_reports_a_changed_content_field_definition():
    # A shared change of `key_claims` can add more differences to the mutant, thus the test requires the description problem and only (b) problems of `key_claims`.
    problems = pt1_api_result_problems(_MutantRedefinedApiResult, ExtractionContent, API_INTERNAL_FIELDS)
    assert "(b) key_claims.description" in _problem_places(problems)
    assert all(problem.startswith("(b) key_claims.") for problem in problems), problems


def test_pt1_api_result_problems_reports_a_model_that_only_the_result_model_reaches():
    # The test gives `stray` as an internal field, thus (a) does not report it. (c) also reports it, because the LLM schema has it.
    problems = pt1_api_result_problems(_MutantReachApiResult, ExtractionContent, API_INTERNAL_FIELDS | {"stray"})
    assert [problem for problem in problems if problem.startswith("(d)")] == ["(d) only the result model reaches ['_MutantStrayModel']; only the content model reaches []"]


# ---------------------------------------------------------------------------
# PT2 (store parity, EXTRACTION_PATH_PARITY_DESIGN.md Section 13 `W1`).
#
# Two fresh databases get the same seed rows with fixed ids. Path 1 (the API path) runs `ingest` with `PT2Provider`, which gives the fixture content. Path 2 (the agent path) runs `stage_raw`, the claim, the dry run, the scripted edits for the dry-run errors, and the commit with the same content. `pt2_snapshot` normalizes the rows of each database, and `pt2_differences` gives the selectors that differ, with the syntax of `AllowedPathDifference.scope`. The comparison excludes only the `scope` selectors of `ALLOWED_PATH_DIFFERENCES`.
# ---------------------------------------------------------------------------

PT2_ORIGIN = "http://127.0.0.1:8765"
PT2_DOC_ID = "doc_pt2_fixture"
PT2_SEED_DOC_ID = "doc_pt2_seed"
PT2_FETCHED_AT = 1_800_000_000.0
PT2_TITLE = "Acme ships Widget with Northwind Analytics"
PT2_RAW_TEXT = " ".join(["Acme Corporation ships the Widget data tool. Bob Smith wrote Widget, and ACME funds the work.", "Northwind Analytics competes with ACME in the market for data tools. Widget Pro is the paid edition of Widget.", "Gizmo X is a new gizmo that forks into Widget. The Ledger method keeps the books of the project.", "The team of Widget publishes a release note each month, and the release note lists the changes, the known problems, and the plans for the next release.", "Users of Widget connect it to their data stores, and the tool shows the data in tables and charts that the users can share with their teams."])
PT2_DETAIL = "= Acme ships Widget\n\n== Summary\n\nAcme ships the *Widget* data tool with _Northwind Analytics_.\n"

# Each case of the `PT2` fixture of the design. The comment of each item names the case.
PT2_ENTITIES: list[ExtractedEntity] = [
    # A Gate 1 link to a seed entity: the alias "ACME" of the seed "Acme Corp".
    ExtractedEntity(name="ACME", type="Org", worldview="real", aliases=[], observations=["Funds the work on Widget"]),
    # An FTS-borderline entity: the judge of the API path is asked about the seed "Acme Corp" (`D5`). In the main comparison the judge says no; in the `D5` variant it says yes.
    ExtractedEntity(name="Acme Corporation", type="Org", worldview="real", aliases=[], observations=["Ships the Widget data tool"]),
    # A Gate 1 link to a seed entity by its name.
    ExtractedEntity(name="Northwind Analytics", type="Org", worldview="real", aliases=[], observations=["Competes with ACME"]),
    # A real entity with a fictional statement (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U5 and U6): the evidence row of that statement is fictional.
    ExtractedEntity(name="Widget", type="Tool", worldview="real", aliases=["WX"], observations=["A data tool"], fictional_observations=["In a story, a dragon guards Widget"]),
    # An alias collision inside the document: "WX" is also an alias of "Widget".
    ExtractedEntity(name="Widget Pro", type="Tool", worldview="real", aliases=["WX"], observations=["The paid edition of Widget"]),
    ExtractedEntity(name="Bob Smith", type="Person", worldview="real", aliases=[], observations=["Wrote Widget"]),
    # An unknown entity type (`D11`). A fictional entity: its statements are fictional evidence.
    ExtractedEntity(name="Gizmo X", type="Gizmo", worldview="fictional", aliases=[], observations=["A new gizmo"]),
    # An entity with `proposed_type` (`D14`, `D16`).
    ExtractedEntity(name="Ledger", type="Concept", worldview="real", aliases=[], observations=["Keeps the books"], proposed_type="accounting_method"),
]
PT2_RELATIONS: list[ExtractedRelation] = [
    # A known relation.
    ExtractedRelation(source="Widget", target="Bob Smith", type="authored_by", worldview="real"),
    # A symmetric relation. A fictional relation between two real entities (U4).
    ExtractedRelation(source="Northwind Analytics", target="ACME", type="competes_with", worldview="fictional"),
    # An unknown relation type without `proposed_type` (`D4`).
    ExtractedRelation(source="Gizmo X", target="Widget", type="forks_into", worldview="fictional"),
    # An unknown relation type with `proposed_type` (`D4`).
    ExtractedRelation(source="ACME", target="Widget", type="funds", worldview="real", proposed_type="funds"),
    # A domain/range violation (`D3`): a Person cannot integrate with an Org.
    ExtractedRelation(source="Bob Smith", target="Northwind Analytics", type="integrates_with", worldview="real"),
    # A lowercase endpoint name (`D15`). The endpoints are not "Widget Pro" and "Widget": the resolver of each path merges "Widget Pro" into "Widget" (the shared alias "WX"), and that relation becomes a self-loop only after the merge. The commit drops it (`D17`); `test_pt2_d12_corrected_payload_gives_the_same_graph` checks this. Under `D15` the lowercase name is a dangling endpoint, a dry-run error that the scripted edit removes.
    ExtractedRelation(source="gizmo x", target="Ledger", type="related_to", worldview="fictional"),
    # A self-loop.
    ExtractedRelation(source="Widget", target="Widget", type="part_of", worldview="real"),
]
PT2_CONTENT = ExtractionContent(summary="Acme ships the Widget data tool. Bob Smith wrote it, and Northwind Analytics competes with ACME.", key_claims=["Acme ships the Widget data tool.", "Bob Smith wrote Widget."], entities=PT2_ENTITIES, relations=PT2_RELATIONS)

# The judge answers of the `D5` variant: (new name, candidate name) -> same entity. In the main comparison the judge says no to each pair.
PT2_D5_SAME_ENTITY: dict[tuple[str, str], bool] = {("acme corporation", "acme corp"): True}

# The selectors that differ when the agent sends no answer, against the API path with "no" answers (`test_pt2_unanswered_requests_never_merge_link_or_watch`): the records `agent_unanswered` and the watch fields that the "no" watch answer of the API path writes (its interval is empty, thus `documents.watch_interval` is NULL on both paths).
PT2_UNANSWERED_DIFFERENCES: list[str] = ["documents.watch_enabled", "documents.watch_reason", "meta.relation_log", "meta.resolution_log"]


class PT2Provider(MockProvider):
    """The API path provider of `PT2`: `MockProvider` (deterministic embeddings) that gives the fixture content and fixed judge answers.

    ``same_entity``: (new name, candidate name) -> answer; a pair that is not in the table is a different entity. ``relationship``: the answer to each cross-link question (`D6` variant).
    """

    def __init__(self, *, content: ExtractionContent = PT2_CONTENT, same_entity: dict[tuple[str, str], bool] | None = None, relationship: bool = False) -> None:
        self.content = content
        self.same_entity = dict(same_entity or {})
        self.relationship = relationship

    def extract(self, doc: Document, ontology_block: str = "", *, reference_lexicon: str = "") -> ExtractionResult:
        result = ExtractionResult(**self.content.model_dump(), model="pt2-fixture", prompt_version="pt2-1")
        result.raw_response = self.content.model_dump_json()
        return result

    def render_detail(self, doc: Document, format: str = "adoc", focus: str | None = None, *, template: str) -> str:
        return PT2_DETAIL

    def judge_same_entity(self, mc: MergeCandidate, *, document_id: str | None = None, worldview: Literal["real", "fictional"] = "real") -> bool:
        return self.same_entity.get((mc.new_name.casefold(), mc.cand_name.casefold()), False)

    def judge_relationship(self, rc: RelationCandidate, *, document_id: str | None = None, worldview: Literal["real", "fictional"] = "real") -> RelationJudgement:
        if self.relationship:
            return RelationJudgement(has_relation=True, relation_type="related_to", direction="forward", reason="PT2 fixture: related", confidence=0.8)
        return RelationJudgement(has_relation=False, reason="PT2 fixture: no relation")

    def classify_watch(self, doc: Document) -> dict:
        return {"watch": False, "interval_days": None, "reason": "PT2 fixture"}


def _pt2_document() -> Document:
    return Document(id=PT2_DOC_ID, url="https://pt2.example/widget", canonical_url="https://pt2.example/widget", title=PT2_TITLE, raw_text=PT2_RAW_TEXT, source_type="text", fetched_at=PT2_FETCHED_AT)


# The seed entities of the `PT2` world (fixed ids).
PT2_SEEDS: tuple[Entity, ...] = (Entity(id="ent_seed_acme", type="Org", name="Acme Corp", aliases=["ACME"], observations=["A seed company"], sources=[PT2_SEED_DOC_ID]), Entity(id="ent_seed_nw", type="Org", name="Northwind Analytics", aliases=[], observations=["A seed analytics company"], sources=[PT2_SEED_DOC_ID]))


def _pt2_world(root: Path, provider: PT2Provider, seeds: tuple[Entity, ...] = PT2_SEEDS) -> SimpleNamespace:
    """Make a fresh database with the `PT2` seed: one member with a personal KB, the seed entities (``seeds``, fixed ids) and their embeddings, and a seed document that is near the fixture document (`D8`). ``provider`` is the provider of the API path and the embedding provider of both paths."""
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(data_dir / "claire.db"), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN=PT2_ORIGIN)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        acc = accounts_store.AccountStore(conn)
        acc.complete_setup(1, username="admin_pt2", display_name="Admin")
        alice = acc.create_member(username="alice_pt2", display_name="Alice")
        conn.commit()
    finally:
        conn.close()
    kb = KnowledgeBaseManager(settings).define_kb("Alice Personal KB", account_id=alice.id, is_personal=True)
    pin =resolve_embed_identity(provider, settings)
    conn = dbm.connect_existing(settings.db_file)
    try:
        seed_doc = Document(id=PT2_SEED_DOC_ID, url="https://pt2.example/widget-mirror", canonical_url="https://pt2.example/widget-mirror", title=PT2_TITLE + " (mirror)", raw_text=PT2_RAW_TEXT + " appendix", source_type="text", fetched_at=PT2_FETCHED_AT)
        dbm.insert_document(conn, seed_doc, kb_id=kb.id, extraction_status="extracted", raw_chars=len(seed_doc.raw_text))
        vstore = make_vector_store(conn, kb_id=kb.id)
        for ent in seeds:
            dbm.upsert_entity(conn, ent, kb_id=kb.id)
            vstore.put(ent.id, provider.embed(format_entity_frame(ent)), pin.model, kb_id=kb.id, embed_provider=pin.provider)
        conn.commit()
    finally:
        conn.close()
    return SimpleNamespace(settings=settings, alice=alice, kb_id=kb.id, provider=provider)


def _pt2_run_api_path(world: SimpleNamespace) -> None:
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        report = ingest(PT2_DOC_ID, conn=conn, provider=world.provider, vstore=make_vector_store(conn, kb_id=world.kb_id), prefetched=_pt2_document(), kb_id=world.kb_id, settings=world.settings, data_dir=world.settings.data_dir, account_id=world.alice.id, source="cli")
    finally:
        conn.close()
    assert report.error is None and report.document_id == PT2_DOC_ID, report


_PT2_ITEM_FIELD = re.compile(r"^(entities|relations)\[(\d+)\]")


def _pt2_agent_payload(content: ExtractionContent) -> dict[str, Any]:
    payload = content.model_dump(exclude_none=True)
    payload["schema_version"] = ce.CLIENT_EXTRACTION_SCHEMA_VERSION
    payload["detail"] = PT2_DETAIL
    return payload


# The maximum number of dry-run rounds with new answers (the protocol of the `PP3` map Section 2.2: an answer can change the later requests).
PT2_MAX_ANSWER_ROUNDS = 3


def pt2_answer(judge: PT2Provider, request: dict[str, Any]) -> dict[str, Any]:
    """The answer of the agent to one judgement request of the dry run: the answer of the `PT2Provider` judge methods to the candidate of the request, in the shape of the `judgements` models (`ClientSameEntityAnswer`, `ClientRelationshipAnswer`, `ClientWatchAnswer`). The watch request has no candidate; `PT2Provider.classify_watch` does not read the document."""
    if request["kind"] == "same_entity":
        return {"same_entity": judge.judge_same_entity(MergeCandidate(**request["candidate"]), worldview=request["worldview"])}
    if request["kind"] == "relationship":
        judgement = judge.judge_relationship(RelationCandidate(**request["candidate"]), worldview=request["worldview"])
        return {"relation_type": judgement.relation_type if judgement.has_relation else None, "direction": judgement.direction, "confidence": judgement.confidence, "reason": judgement.reason}
    assert request["kind"] == "watch", request
    classified = judge.classify_watch(_pt2_document())
    return {"watch_enabled": bool(classified["watch"]), "watch_interval_days": classified["interval_days"], "watch_reason": classified["reason"]}


def _pt2_run_agent_path(world: SimpleNamespace, content: ExtractionContent = PT2_CONTENT, *, entity_ids: dict[int, str] | None = None, judge: PT2Provider | None) -> SimpleNamespace:
    """Run the agent path. ``entity_ids``: entity index -> the envelope field `entity_id` of that entity. Each dry-run error names an entity or a relation; the scripted edit removes that item, and the dry run runs again until it has no error. Then ``judge`` answers each `open` request of the dry run (`pt2_answer`), and the dry run runs again with all answers until no request is `open` (at most `PT2_MAX_ANSWER_ROUNDS` rounds with new answers). With ``judge`` None the agent sends no `judgements`. Then the commit.

    Return the error codes of each dry run (`dry_run_codes`), the result of each dry run (`dries`), the committed payload (`payload`, the corrected payload of `D12` with its `judgements`), the last dry-run result (`last_dry`), and the commit result (`done`).
    """
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        staged = stage_raw(PT2_DOC_ID, conn=conn, prefetched=_pt2_document(), kb_id=world.kb_id, settings=world.settings, data_dir=world.settings.data_dir, account_id=world.alice.id, source="cli")
        assert staged.error is None and staged.staged and staged.document_id == PT2_DOC_ID, staged
        claim = ce.claim_staged_source(conn, kb_id=world.kb_id, account_id=world.alice.id, document_id=PT2_DOC_ID, client_id="pt2-agent", root_settings=world.settings, root_provider=world.provider)
    finally:
        conn.close()

    def submit(payload: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
        return ce.submit_client_extraction(world.settings.db_file, kb_id=world.kb_id, account_id=world.alice.id, document_id=PT2_DOC_ID, claim_token=claim["claim_token"], expected_content_hash=claim["content_hash"], payload=payload, dry_run=dry_run, root_settings=world.settings, root_provider=world.provider)

    payload = _pt2_agent_payload(content)
    for index, entity_id in (entity_ids or {}).items():
        payload["entities"][index]["entity_id"] = entity_id
    rounds: list[list[str]] = []
    dries: list[dict[str, Any]] = []
    answer_rounds = 0
    for _ in range(4 + PT2_MAX_ANSWER_ROUNDS + 1):
        dry = submit(payload, dry_run=True)
        dries.append(dry)
        rounds.append([err["code"] for err in dry["errors"]])
        if dry["ok"]:
            open_requests = [request for request in dry["judgement_requests"] if request["status"] == "open"]
            if judge is None or not open_requests:
                break
            answer_rounds += 1
            assert answer_rounds <= PT2_MAX_ANSWER_ROUNDS, f"requests are open after {PT2_MAX_ANSWER_ROUNDS} rounds with answers: {open_requests}"
            payload = {**payload, "judgements": {**payload.get("judgements", {}), **{request["request_id"]: pt2_answer(judge, request) for request in open_requests}}}
            continue
        drop: dict[str, set[int]] = {"entities": set(), "relations": set()}
        for err in dry["errors"]:
            match = _PT2_ITEM_FIELD.match(str(err.get("field") or ""))
            assert match is not None, f"the scripted edit cannot remove the item of this dry-run error: {err}"
            drop[match.group(1)].add(int(match.group(2)))
        payload = {**payload, "entities": [e for i, e in enumerate(payload["entities"]) if i not in drop["entities"]], "relations": [r for i, r in enumerate(payload["relations"]) if i not in drop["relations"]]}
    else:
        raise AssertionError(f"the dry run has errors or open requests after all rounds: {rounds}")
    done = submit(payload, dry_run=False)
    assert done["ok"] is True and done["committed"] is True, done
    return SimpleNamespace(dry_run_codes=rounds, dries=dries, payload=payload, last_dry=dry, done=done)


# The columns of a time. `pt2_snapshot` keeps only if the value is set.
_PT2_TIME_COLUMN = re.compile(r"(_at|^last_attempt|^lease_expires_at)$")

# The tables that `pt2_snapshot` compares row by row. The snapshot compares only the row count of each other table.
PT2_ROW_TABLES: tuple[str, ...] = ("entities", "relations", "propositions", "proposition_evidence", "proposals", "embeddings", "embedding_spaces", "document_merge_candidates", "document_merge_members", "expand_queue", "cross_layer_bridges", "cross_layer_bridge_suggestions", "alias_correction_cases", "same_subject_shadow", "rendition_jobs")

# The tables that have one row for the fixture document on each path. `pt2_snapshot` compares them column by column.
PT2_COLUMN_TABLES: tuple[str, ...] = ("documents", "extractions", "raw_inbox", "document_renditions")


def _pt2_value(value: Any, entity_keys: list[tuple[str, str]]) -> Any:
    if isinstance(value, bytes):
        return "sha256:" + hashlib.sha256(value).hexdigest()
    if isinstance(value, str):
        for ent_id, key in entity_keys:
            value = value.replace(ent_id, key)
    return value


def _pt2_row(row: sqlite3.Row, entity_keys: list[tuple[str, str]], *, drop: frozenset[str] = frozenset({"id"})) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for col in row.keys():
        if col in drop:
            continue
        if _PT2_TIME_COLUMN.search(col):
            out[col] = "<set>" if row[col] is not None else None
            continue
        out[col] = _pt2_value(row[col], entity_keys)
    return out


def _pt2_dump(row: dict[str, Any]) -> str:
    return json.dumps(row, sort_keys=True, ensure_ascii=False, default=str)


def _pt2_meta_value(value: Any) -> Any:
    """A value of `documents.meta` with each time (a key of `_PT2_TIME_COLUMN` or `timestamp`, at each depth) and each duration (a key that ends with `_ms`, for example `judge_ms`) as `<set>` or None, as `_pt2_row` does for a column."""
    if isinstance(value, dict):
        return {k: (("<set>" if v is not None else None) if (_PT2_TIME_COLUMN.search(k) or k == "timestamp" or k.endswith("_ms")) else _pt2_meta_value(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_pt2_meta_value(v) for v in value]
    return value


def pt2_snapshot(db_file: Path, *, kb_id: int, document_id: str, dry_run_codes: list[list[str]]) -> dict[str, Any]:
    """Read the stored data of one path in a normalized form.

    `rows`: table -> the normalized rows (JSON text) of the tables of `PT2_ROW_TABLES`. An entity id becomes `<entity:normalized name|type>`; the other ids are removed, and a time becomes `<set>` or None. `counts`: the row count of each other table. `columns`: `<table>.<column>` of the fixture document row in `PT2_COLUMN_TABLES` (`documents.meta` is in `meta`). `dry_run`: the error codes of the agent dry run.
    """
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        entity_keys = sorted(((str(r["id"]), f"<entity:{r['norm_name']}|{r['type']}>") for r in conn.execute("SELECT id, norm_name, type FROM entities WHERE kb_id=?", (kb_id,))), key=lambda pair: -len(pair[0]))
        rows: dict[str, list[str]] = {}
        for table in PT2_ROW_TABLES:
            if table == "proposition_evidence":
                props = {r["id"]: _pt2_dump(_pt2_row(r, entity_keys)) for r in conn.execute("SELECT * FROM propositions")}
                found = []
                for r in conn.execute("SELECT * FROM proposition_evidence"):
                    row = _pt2_row(r, entity_keys, drop=frozenset({"id", "proposition_id", "extraction_id"}))
                    row["proposition"] = props.get(r["proposition_id"])
                    row["extraction_id"] = "<set>" if r["extraction_id"] is not None else None
                    found.append(_pt2_dump(row))
                rows[table] = sorted(found)
                continue
            drop = frozenset({"id", "set_key", "merge_id"} if table.startswith("document_merge") else {"id"})
            rows[table] = sorted(_pt2_dump(_pt2_row(r, entity_keys, drop=drop)) for r in conn.execute(f"SELECT * FROM {table}"))
        all_tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in sorted(all_tables) if t not in PT2_ROW_TABLES and t not in PT2_COLUMN_TABLES and not t.startswith(("entities_fts", "documents_fts"))}
        columns: dict[str, Any] = {}
        meta: dict[str, Any] = {}
        for table in PT2_COLUMN_TABLES:
            key_col = "id" if table == "documents" else "document_id"
            found_rows = conn.execute(f"SELECT * FROM {table} WHERE {key_col}=? ORDER BY rowid", (document_id,)).fetchall()
            columns[f"{table}.<rows>"] = len(found_rows)
            for i, r in enumerate(found_rows):
                suffix = "" if i == 0 else f"#{i}"
                for col, value in _pt2_row(r, entity_keys, drop=frozenset({"id"} if table != "documents" else set())).items():
                    if table == "documents" and col == "meta":
                        for mkey, mval in json.loads(value or "{}").items():
                            meta[mkey + suffix] = _pt2_value(_pt2_dump(_pt2_meta_value(mval)), entity_keys)
                        continue
                    columns[f"{table}.{col}{suffix}"] = value
        return {"rows": rows, "counts": counts, "columns": columns, "meta": meta, "dry_run": sorted({code for codes in dry_run_codes for code in codes})}
    finally:
        conn.close()


_PT2_ROW_FILTER = re.compile(r"^rows:(\w+)\[(\w+)=([^\]]*)\]$")


def pt2_excluded_selectors() -> frozenset[str]:
    """The selectors that the main comparison excludes: the `scope` of each entry, never its `judgement_scope`."""
    return frozenset(sel for entry in ALLOWED_PATH_DIFFERENCES for sel in entry.scope)


def pt2_entry(diff_id: str) -> Any:
    """The entry of `ALLOWED_PATH_DIFFERENCES` that has ``diff_id`` among its diff IDs."""
    return next(entry for entry in ALLOWED_PATH_DIFFERENCES if diff_id in entry.diff_ids)


def pt2_differences(api: dict[str, Any], agent: dict[str, Any], *, excluded: frozenset[str]) -> dict[str, Any]:
    """Compare two `pt2_snapshot` results. Return selector -> (API path value, agent path value) for each difference that `excluded` does not exclude. The selector syntax is that of `AllowedPathDifference.scope`."""
    row_filters: dict[str, list[tuple[str, str]]] = {}
    for sel in excluded:
        match = _PT2_ROW_FILTER.match(sel)
        if match:
            row_filters.setdefault(match.group(1), []).append((match.group(2), match.group(3)))

    def column(row: dict[str, Any], col: str) -> Any:
        # A row of `proposition_evidence` also has the columns of its proposition.
        if col not in row and isinstance(row.get("proposition"), str):
            return json.loads(row["proposition"]).get(col)
        return row.get(col)

    def kept(table: str, rows: list[str]) -> Counter[str]:
        out: Counter[str] = Counter()
        for text in rows:
            row = json.loads(text)
            if any(str(column(row, col)) == val for col, val in row_filters.get(table, [])):
                continue
            out[text] += 1
        return out

    diffs: dict[str, Any] = {}
    for table in sorted(set(api["rows"]) | set(agent["rows"])):
        a, b = kept(table, api["rows"].get(table, [])), kept(table, agent["rows"].get(table, []))
        if a != b:
            diffs[f"rows:{table}"] = (sorted((a - b).elements()), sorted((b - a).elements()))
    for table in sorted(set(api["counts"]) | set(agent["counts"])):
        if api["counts"].get(table) != agent["counts"].get(table):
            diffs[f"rows:{table}"] = (api["counts"].get(table), agent["counts"].get(table))
    for kind, prefix in (("columns", ""), ("meta", "meta.")):
        for key in sorted(set(api[kind]) | set(agent[kind])):
            if api[kind].get(key) != agent[kind].get(key):
                diffs[prefix + key] = (api[kind].get(key), agent[kind].get(key))
    for code in sorted(set(api["dry_run"]) ^ set(agent["dry_run"])):
        diffs[f"dry_run.{code}"] = (code in api["dry_run"], code in agent["dry_run"])
    return {sel: pair for sel, pair in diffs.items() if sel not in excluded}


def _pt2_api_snapshot(root: Path, provider: PT2Provider, seeds: tuple[Entity, ...] = PT2_SEEDS) -> dict[str, Any]:
    world = _pt2_world(root, provider, seeds)
    _pt2_run_api_path(world)
    return pt2_snapshot(world.settings.db_file, kb_id=world.kb_id, document_id=PT2_DOC_ID, dry_run_codes=[])


def _pt2_agent_snapshot(root: Path, content: ExtractionContent = PT2_CONTENT, *, entity_ids: dict[int, str] | None = None, judge: PT2Provider | None, seeds: tuple[Entity, ...] = PT2_SEEDS) -> SimpleNamespace:
    """Run the agent path (`_pt2_run_agent_path`) on a fresh database and read its snapshot. ``judge`` answers the judgement requests; None sends no `judgements`."""
    world = _pt2_world(root, PT2Provider(content=content), seeds)
    run = _pt2_run_agent_path(world, content, entity_ids=entity_ids, judge=judge)
    snap = pt2_snapshot(world.settings.db_file, kb_id=world.kb_id, document_id=PT2_DOC_ID, dry_run_codes=run.dry_run_codes)
    return SimpleNamespace(snapshot=snap, dry_run_codes=run.dry_run_codes, dries=run.dries, payload=run.payload, last_dry=run.last_dry, done=run.done)


def _pt2_content_of_payload(payload: dict[str, Any]) -> ExtractionContent:
    """The extraction content of an agent payload without its envelope fields (the corrected payload of `D12` for the API path)."""
    envelope = {level: set(fields) for level, fields in ce.ENVELOPE_FIELDS.items()}
    return ExtractionContent(**{k: v for k, v in payload.items() if k not in envelope["payload"] and k not in ("entities", "relations")}, entities=[ExtractedEntity(**{k: v for k, v in e.items() if k not in envelope["entity"]}) for e in payload["entities"]], relations=[ExtractedRelation(**{k: v for k, v in r.items() if k not in envelope["relation"]}) for r in payload["relations"]])


@pytest.fixture(scope="module")
def pt2_runs(tmp_path_factory: pytest.TempPathFactory) -> SimpleNamespace:
    """Run both paths once for the module, each on a fresh database with the same seed. The judge of the API path says no to each same-entity and cross-link question, and the agent sends the same answers."""
    api = _pt2_api_snapshot(tmp_path_factory.mktemp("pt2_api"), PT2Provider())
    agent = _pt2_agent_snapshot(tmp_path_factory.mktemp("pt2_agent"), judge=PT2Provider())
    return SimpleNamespace(api=api, agent=agent.snapshot, dry_run_codes=agent.dry_run_codes, last_dry=agent.last_dry, done=agent.done)


def test_pt2_both_paths_store_the_fixture_document(pt2_runs: SimpleNamespace) -> None:
    """The harness runs: each path stores the fixture document as extracted with a merge candidate of the seed document (`D8`), and the agent dry run gives the errors of the gates that the scripted edits remove (`D3` and `D12`: the domain violation, the lowercase endpoint name of `D15`, and the self-loop). The first dry run without errors gives the open judgement requests; the next dry run, with the answers, has no open request."""
    for snap in (pt2_runs.api, pt2_runs.agent):
        assert snap["columns"]["documents.extraction_status"] == "extracted"
        assert snap["columns"]["extractions.<rows>"] == 1
        assert snap["rows"]["entities"] and len(snap["rows"]["document_merge_candidates"]) == 1
    assert pt2_runs.dry_run_codes == [["tbox_domain_violation", "dangling_relation_endpoint", "relation_self_loop", "tbox_cycle_detected"], [], []]
    assert pt2_runs.last_dry["judgement_requests"] and {request["status"] for request in pt2_runs.last_dry["judgement_requests"]} == {"answered"}


def _pt2_print(diffs: dict[str, Any]) -> None:
    print("PT2 differing selectors:", sorted(diffs))
    for sel, (api_value, agent_value) in sorted(diffs.items()):
        print(f"--- {sel}\n  API path:   {api_value}\n  agent path: {agent_value}")


def test_pt2_the_two_paths_store_the_same_rows(pt2_runs: SimpleNamespace) -> None:
    diffs = pt2_differences(pt2_runs.api, pt2_runs.agent, excluded=pt2_excluded_selectors())
    _pt2_print(diffs)
    assert sorted(diffs) == []
    # The commit after the corrected dry run drops no relation (`D17`).
    assert pt2_runs.done["relations_dropped"] == []


def pt2_worldviews(snap: dict[str, Any]) -> dict[str, list[tuple[Any, ...]]]:
    """The stored worldview of each unit of one path (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 6): each entity by its name, each proposition and each evidence row by its statement (subject, predicate, object or text), and each relation by its triple."""

    def rows(table: str) -> list[dict[str, Any]]:
        return [json.loads(text) for text in snap["rows"][table]]

    def statement(prop: dict[str, Any]) -> tuple[Any, ...]:
        return (prop["subject_entity_id"], prop["predicate"], prop["object_entity_id"] or prop["literal_text"], prop["origin"])

    return {
        "entities.worldview": sorted((row["name"], row["worldview"]) for row in rows("entities")),
        "propositions.worldview": sorted((*statement(row), row["worldview"]) for row in rows("propositions")),
        "proposition_evidence.worldview": sorted((*statement(json.loads(row["proposition"])), row["worldview"]) for row in rows("proposition_evidence")),
        "relations.worldview": sorted((row["source_id"], row["type"], row["target_id"], row["origin"], row["worldview"]) for row in rows("relations")),
    }


def test_pt2_both_paths_store_the_same_worldview_of_each_unit(pt2_runs: SimpleNamespace) -> None:
    """The judged content of the fixture (a fictional entity, a fictional statement of a real entity, and fictional relations) gives the same worldview columns on the two paths: `entities.worldview`, `proposition_evidence.worldview`, `propositions.worldview`, and `relations.worldview`."""
    api, agent = pt2_worldviews(pt2_runs.api), pt2_worldviews(pt2_runs.agent)
    assert api == agent
    assert ("Gizmo X", "fictional") in api["entities.worldview"] and ("Widget", "real") in api["entities.worldview"]
    widget = "<entity:widget|Tool>"
    assert (widget, "observation", "In a story, a dragon guards Widget", "asserted", "fictional") in api["proposition_evidence.worldview"]
    assert (widget, "observation", "A data tool", "asserted", "real") in api["proposition_evidence.worldview"]
    assert (widget, "observation", "In a story, a dragon guards Widget", "asserted", "fictional") in api["propositions.worldview"]
    assert ("<entity:northwind analytics|Org>", "competes_with", "<entity:acme corp|Org>", "asserted", "fictional") in api["relations.worldview"]
    assert (widget, "authored_by", "<entity:bob smith|Person>", "asserted", "real") in api["relations.worldview"]
    # Each asserted unit is judged, because the fixture judges each unit. A seed entity takes the worldview of the judged entity that merges into it (U8). A rule-inferred unit gets its worldview from the inference (Section 8), which this test does not check.
    assert None not in {worldview for _, worldview in api["entities.worldview"]}
    for column in ("propositions.worldview", "proposition_evidence.worldview", "relations.worldview"):
        asserted = [value for value in api[column] if value[-2] == "asserted"]
        assert asserted and None not in {value[-1] for value in asserted}, column


def _pt2_merged_acme(snap: dict[str, Any]) -> list[str]:
    """The names of the stored entities whose name has "acme": one entity "Acme Corp" when the judge merged "Acme Corporation" into the seed."""
    return sorted(json.loads(row)["name"] for row in snap["rows"]["entities"] if "acme" in json.loads(row)["name"].casefold())


def test_pt2_d5_same_answer_gives_the_same_rows(tmp_path: Path) -> None:
    """`D5`: the judge of the API path says yes for "Acme Corporation" and the seed "Acme Corp", and the agent sends the same answer. The two paths store the same rows, also `meta.resolution_log` and the heatmap (nothing is excluded but the `scope` of the registry)."""
    api = _pt2_api_snapshot(tmp_path / "api", PT2Provider(same_entity=PT2_D5_SAME_ENTITY))
    agent = _pt2_agent_snapshot(tmp_path / "agent", judge=PT2Provider(same_entity=PT2_D5_SAME_ENTITY))
    diffs = pt2_differences(api, agent.snapshot, excluded=pt2_excluded_selectors())
    _pt2_print(diffs)
    assert diffs == {}
    assert _pt2_merged_acme(agent.snapshot) == ["Acme Corp"]
    assert [request["status"] for request in agent.last_dry["judgement_requests"] if request["kind"] == "same_entity"] == ["answered"]


def test_pt2_d5_entity_id_reference_is_the_same_answer(tmp_path: Path) -> None:
    """`D5` with the envelope reference: the agent names the seed "Acme Corp" by `entity_id` on "Acme Corporation" and sends no explicit answer for that candidate. The reference is the SAME answer (interpretation 15): the resolver merges through its gates and records the merge in `meta.resolution_log`. "Acme Corp" is an FTS candidate of the API path, thus the two paths store the same rows, also `meta.resolution_log`, the heatmap, and the vector of "Acme Corp" (the blind merge by `entity_id` and its precomputed merged frame are gone). The `judgement_scope` of the entry `entity_id_reference` is only for a reference that the search of the API path does not find."""
    api = _pt2_api_snapshot(tmp_path / "api", PT2Provider(same_entity=PT2_D5_SAME_ENTITY))
    agent = _pt2_agent_snapshot(tmp_path / "agent", entity_ids={1: "ent_seed_acme"}, judge=PT2Provider())
    diffs = pt2_differences(api, agent.snapshot, excluded=pt2_excluded_selectors())
    _pt2_print(diffs)
    assert diffs == {}
    assert _pt2_merged_acme(agent.snapshot) == ["Acme Corp"]
    reference_requests = [request for request in agent.last_dry["judgement_requests"] if request["kind"] == "same_entity"]
    assert [(request["entity_index"], request["candidate_entity_id"], request["status"]) for request in reference_requests] == [(1, "ent_seed_acme", "answered_by_entity_id")]
    assert not [w for w in agent.last_dry["warnings"] if w["code"] == "entity_reference_not_used"]


def _pt2_d6_resolver(real_resolve: Any) -> Any:
    """A resolver that gives "Bob Smith" the seed "Northwind Analytics" as a relational candidate (the `D6` variant)."""

    def resolve_with_candidate(*args: Any, **kwargs: Any) -> Any:
        res = real_resolve(*args, **kwargs)
        if res.entity.name == "Bob Smith":
            res.relational_candidates = [*res.relational_candidates, ("ent_seed_nw", 0.71)]
        return res

    return resolve_with_candidate


def test_pt2_d6_cross_link_answer_gives_the_same_rows(tmp_path: Path) -> None:
    """`D6`: the resolver gives "Bob Smith" the seed "Northwind Analytics" as a relational candidate on each path, the judge of the API path says yes, and the agent sends the same answer. The two paths store the same `cross_linked` relations and the same `meta.relation_log`."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(es, "resolve_or_create", _pt2_d6_resolver(es.resolve_or_create))
        api = _pt2_api_snapshot(tmp_path / "api", PT2Provider(relationship=True))
        agent = _pt2_agent_snapshot(tmp_path / "agent", judge=PT2Provider(relationship=True))
    diffs = pt2_differences(api, agent.snapshot, excluded=pt2_excluded_selectors())
    _pt2_print(diffs)
    assert diffs == {}
    assert sorted(json.loads(row)["origin"] for row in agent.snapshot["rows"]["relations"] if json.loads(row)["origin"] == "cross_linked") == ["cross_linked", "cross_linked"]


class PT2WatchProvider(PT2Provider):
    """The `D7` variant: the watch judge says that the document changes each day."""

    def classify_watch(self, doc: Document) -> dict:
        return {"watch": True, "interval_days": 1, "reason": "PT2 fixture: a daily table"}


def test_pt2_d7_watch_answer_gives_the_same_watch_fields(tmp_path: Path) -> None:
    """`D7`: the watch judge of the API path says watch with an interval of 1 day, and the agent sends the same answer. The two paths write the same watch fields with the one writer (`write_watch`)."""
    api = _pt2_api_snapshot(tmp_path / "api", PT2WatchProvider())
    agent = _pt2_agent_snapshot(tmp_path / "agent", judge=PT2WatchProvider())
    diffs = pt2_differences(api, agent.snapshot, excluded=pt2_excluded_selectors())
    _pt2_print(diffs)
    assert diffs == {}
    assert (agent.snapshot["columns"]["documents.watch_enabled"], agent.snapshot["columns"]["documents.watch_interval"], agent.snapshot["columns"]["documents.watch_reason"]) == (1, 86400.0, "llm: PT2 fixture: a daily table")


def test_pt2_unanswered_requests_never_merge_link_or_watch(tmp_path: Path) -> None:
    """Section 9.3 item 3: the agent sends no `judgements`. The judges of the API path say yes to the same-entity, the cross-link, and the watch questions. The agent path applies the safe default to each request: its entities, relations, propositions, and evidence are those of the API path with "no" answers, and only the `judgement_scope` of the entry `agent_unanswered` differs from that run (the records `agent_unanswered` and the watch fields)."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(es, "resolve_or_create", _pt2_d6_resolver(es.resolve_or_create))
        api_no = _pt2_api_snapshot(tmp_path / "api_no", PT2Provider())
        api_yes = _pt2_api_snapshot(tmp_path / "api_yes", PT2WatchProvider(same_entity=PT2_D5_SAME_ENTITY, relationship=True))
        agent = _pt2_agent_snapshot(tmp_path / "agent", judge=None)
    entry = pt2_entry("agent_unanswered")
    diffs = pt2_differences(api_no, agent.snapshot, excluded=pt2_excluded_selectors())
    _pt2_print(diffs)
    assert sorted(diffs) == PT2_UNANSWERED_DIFFERENCES
    assert set(diffs) <= set(entry.judgement_scope)
    # No merge, no cross-link: the graph rows differ from those of the API path with "yes" answers.
    assert _pt2_merged_acme(agent.snapshot) == ["Acme Corp", "Acme Corporation"] and _pt2_merged_acme(api_yes) == ["Acme Corp"]
    assert not [row for row in agent.snapshot["rows"]["relations"] if json.loads(row)["origin"] == "cross_linked"]
    assert (agent.snapshot["columns"]["documents.watch_enabled"], agent.snapshot["columns"]["documents.watch_interval"], agent.snapshot["columns"]["documents.watch_reason"]) == (None, None, None)
    resolution_log = json.loads(agent.snapshot["meta"]["resolution_log"])
    assert "agent_unanswered" in {candidate.get("outcome") for decision in resolution_log for candidate in decision.get("candidates") or []}
    assert {entry_["judge"]["status"] for entry_ in json.loads(agent.snapshot["meta"]["relation_log"])} == {"agent_unanswered"}
    summary = agent.done["judgements"]
    assert summary["answered"] == [] and summary["unused"] == [] and summary["watch"] == "agent_unanswered"
    assert sorted(summary["unanswered"]) == sorted(request["request_id"] for request in agent.last_dry["judgement_requests"])


def test_pt2_d11_abstract_type_is_a_dry_run_error_and_an_unknown_type_is_provisional(pt2_runs: SimpleNamespace, tmp_path: Path) -> None:
    """`D11`: the agent dry run refuses an abstract TBox class, and the corrected payload gives the same graph. An unknown type ("Gizmo") is provisional on each path."""
    content = PT2_CONTENT.model_copy(update={"entities": [*PT2_CONTENT.entities, ExtractedEntity(name="Some Agency", type="Agent", worldview="real", aliases=[], observations=["An agency"])]})
    agent = _pt2_agent_snapshot(tmp_path, content, judge=PT2Provider())
    assert "tbox_abstract_class" in agent.dry_run_codes[0]
    assert agent.dry_run_codes[-1] == []
    assert pt2_differences(pt2_runs.api, agent.snapshot, excluded=pt2_excluded_selectors()) == {}
    for snap in (pt2_runs.api, pt2_runs.agent):
        gizmo = [json.loads(row) for row in snap["rows"]["entities"] if json.loads(row)["name"] == "Gizmo X"]
        assert [(row["type"], row["provisional"]) for row in gizmo] == [("Gizmo", 1)]


def test_pt2_d12_corrected_payload_gives_the_same_graph(tmp_path: Path) -> None:
    """`D12`: the agent dry run refuses an alias that breaks a hard invariant ("Zed", a Person, with the alias "ACME" of the seed Org); the scripted edit removes the entity. The API path with the corrected payload stores the same graph. The relation "Widget Pro" -> "Widget" becomes a self-loop only after the resolver merges the two entities: the agent commit drops it and reports it (`D17`), as the API path drops it."""
    content = PT2_CONTENT.model_copy(update={"entities": [*PT2_CONTENT.entities, ExtractedEntity(name="Zed", type="Person", worldview="real", aliases=["ACME"], observations=["A person"])], "relations": [*PT2_CONTENT.relations, ExtractedRelation(source="Widget Pro", target="Widget", type="integrates_with", worldview="real")]})
    agent = _pt2_agent_snapshot(tmp_path / "agent", content, judge=PT2Provider())
    assert "hard_invariant_violation" in agent.dry_run_codes[0]
    assert agent.dry_run_codes[-1] == []
    assert [(item["field"], item["code"]) for item in agent.done["relations_dropped"]] == [(f"relations[{len(agent.payload['relations']) - 1}]", "relation_self_loop")]
    api = _pt2_api_snapshot(tmp_path / "api", PT2Provider(content=_pt2_content_of_payload(agent.payload)))
    diffs = pt2_differences(api, agent.snapshot, excluded=pt2_excluded_selectors())
    _pt2_print(diffs)
    assert diffs == {}


# ---------------------------------------------------------------------------
# PT3 (judgement input parity, EXTRACTION_PATH_PARITY_DESIGN.md Section 9.4, `PP3` map Section 8.3).
#
# The judge inputs of the API path and the `judgement_requests` of the agent dry run come from one builder (`build_merge_request`, `build_relation_request`, `build_watch_request`). The API run of the `PT2` fixture records each judge call of its provider; the agent dry run of the same fixture on a fresh database gives its requests. With the same answers, the two sets of (kind, candidate, prompt) are equal, and the commit asks exactly the requests of the last dry run.
# ---------------------------------------------------------------------------

# The modules of the store and of its two callers. Only the builders of `extraction_store.py` construct a judge input.
_PT3_SOURCES: tuple[Path, ...] = tuple(Path(__file__).resolve().parents[1] / "src" / "claire" / rel for rel in ("ingest/extraction_store.py", "ingest/pipeline.py", "ingest/client_extraction.py", "extract/resolver.py"))


def _pt3_constructors(path: Path, names: frozenset[str]) -> list[tuple[str, str, str]]:
    """(class name, file name, enclosing function) for each call of a class of ``names`` in the file."""
    found: list[tuple[str, str, str]] = []

    def visit(node: ast.AST, function: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else function
            if isinstance(child, ast.Call):
                func = child.func
                called = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else None)
                if called in names:
                    found.append((str(called), path.name, function))
            visit(child, name)

    visit(ast.parse(path.read_text(encoding="utf-8")), "<module>")
    return found


def test_pt3_one_builder_makes_each_judge_input() -> None:
    """Only `build_merge_request` constructs a `MergeCandidate` and only `build_relation_request` constructs a `RelationCandidate` in the store and its two callers: the port of the API path (`ProviderJudgements`) and the port of the agent path (`AgentJudgements`) get the judge input from the one builder (no inline construction)."""
    found = sorted(found for path in _PT3_SOURCES for found in _pt3_constructors(path, frozenset({"MergeCandidate", "RelationCandidate"})))
    assert found == [("MergeCandidate", "extraction_store.py", "build_merge_request"), ("RelationCandidate", "extraction_store.py", "build_relation_request")]


class PT3RecordingProvider(PT2Provider):
    """The `PT2Provider` of the API path that records the input of each judge call as (kind, candidate dump, prompt). The prompt is the server prompt of the call (`judge_same_entity_prompt`, `judge_relationship_prompt`, `classify_watch_prompt` of `watch_prompt_body`) with the worldview and the document that the provider got."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.calls: list[tuple[str, str | None, str]] = []
        self._lock = threading.Lock()

    def _record(self, kind: str, candidate: BaseModel | None, prompt: str) -> None:
        with self._lock:
            self.calls.append((kind, None if candidate is None else _pt3_dump(candidate.model_dump()), prompt))

    def judge_same_entity(self, mc: MergeCandidate, *, document_id: str | None = None, worldview: Literal["real", "fictional"] = "real") -> bool:
        self._record("same_entity", mc, judge_same_entity_prompt(mc, worldview=worldview))
        return super().judge_same_entity(mc, document_id=document_id, worldview=worldview)

    def judge_relationship(self, rc: RelationCandidate, *, document_id: str | None = None, worldview: Literal["real", "fictional"] = "real") -> RelationJudgement:
        self._record("relationship", rc, judge_relationship_prompt(rc, worldview=worldview))
        return super().judge_relationship(rc, document_id=document_id, worldview=worldview)

    def classify_watch(self, doc: Document) -> dict:
        self._record("watch", None, classify_watch_prompt(watch_prompt_body(doc)))
        return super().classify_watch(doc)


def _pt3_dump(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _pt3_requests(dry: dict[str, Any]) -> list[tuple[str, str | None, str]]:
    """(kind, candidate dump, prompt) of each judgement request of an agent dry-run result."""
    return sorted((request["kind"], _pt3_dump(request["candidate"]) if "candidate" in request else None, request["prompt"]) for request in dry["judgement_requests"])


def _pt3_many_candidates_resolver(real_resolve: Any) -> Any:
    """A resolver that gives each entity each other stored entity of the knowledge base as a relational candidate (in the order of the normalized name, thus the same order on each path), to reach the caps of the cross-link step."""

    def resolve_with_candidates(*args: Any, **kwargs: Any) -> Any:
        res = real_resolve(*args, **kwargs)
        conn = args[0]
        others = [str(row[0]) for row in conn.execute("SELECT id FROM entities WHERE kb_id=? AND id<>? ORDER BY norm_name, type", (kwargs["kb_id"], res.entity.id))]
        res.relational_candidates = [*res.relational_candidates, *((other, 0.70) for other in others)]
        return res

    return resolve_with_candidates


# The `PT3` variants: name -> (the judge arguments of `PT2Provider`, a resolver wrapper or None). The judge of the API path and the agent give the same answers.
PT3_VARIANTS: dict[str, tuple[dict[str, Any], Any]] = {
    "main": ({}, None),
    "d5_yes": ({"same_entity": PT2_D5_SAME_ENTITY}, None),
    "d6": ({"relationship": True}, _pt2_d6_resolver),
    "caps": ({}, _pt3_many_candidates_resolver),
}


@pytest.mark.parametrize("variant", sorted(PT3_VARIANTS))
def test_pt3_dry_run_requests_equal_the_api_judge_inputs(variant: str, tmp_path: Path) -> None:
    """`PT3`: the (kind, candidate, prompt) of the requests of the last agent dry run equal the judge inputs of the API run with the same answers (also the watch prompt: both paths make it from the stored document). The caps of the API path hold: at most `MAX_JUDGE` same-entity requests for each entity, at most `max_relation_judges_per_entity` cross-link requests for each entity and `max_relation_judges_per_doc` for each document. With the same answers the commit asks exactly the requests of the last dry run: no request is unanswered and no answer is unused."""
    judge_kwargs, resolver_wrapper = PT3_VARIANTS[variant]
    recorder = PT3RecordingProvider(**judge_kwargs)
    with pytest.MonkeyPatch.context() as mp:
        if resolver_wrapper is not None:
            mp.setattr(es, "resolve_or_create", resolver_wrapper(es.resolve_or_create))
        _pt2_api_snapshot(tmp_path / "api", recorder)
        agent = _pt2_agent_snapshot(tmp_path / "agent", judge=PT2Provider(**judge_kwargs))
    requests = agent.last_dry["judgement_requests"]
    assert _pt3_requests(agent.last_dry) == sorted(recorder.calls)
    assert {request["kind"] for request in requests} >= {"same_entity", "watch"}

    settings = Settings(_env_file=None)
    same_entity_per_entity = Counter(request["entity_index"] for request in requests if request["kind"] == "same_entity")
    relationship_per_entity = Counter(request["entity_key"] for request in requests if request["kind"] == "relationship")
    assert max(same_entity_per_entity.values()) <= MAX_JUDGE
    assert not relationship_per_entity or max(relationship_per_entity.values()) <= settings.max_relation_judges_per_entity
    assert sum(relationship_per_entity.values()) <= settings.max_relation_judges_per_doc
    if variant == "caps":
        assert sum(relationship_per_entity.values()) == settings.max_relation_judges_per_doc

    summary = agent.done["judgements"]
    assert summary["unanswered"] == []
    assert sorted(summary["answered"]) == sorted(request["request_id"] for request in requests)
    # An answer of an earlier round that the last dry run does not ask is unused at the commit too, and only such an answer: in `d5_yes` the SAME answer removes the cross-link request of the pair that the first round (no answer = DIFFERENT) asked.
    dry_unused = sorted(warning["field"].removeprefix("judgements.") for warning in agent.last_dry["warnings"] if warning["code"] == "agent_unused")
    assert sorted(summary["unused"]) == dry_unused
    assert len(dry_unused) == (1 if variant == "d5_yes" else 0)


# The `PT3` changed-candidate case: one stored candidate that two entities of the content ask about. The SAME answer to entity 0 merges "Acme Corp" into the seed, thus the question of entity 1 about the seed has new content.
PT3_SHARED_SEED: tuple[Entity, ...] = (Entity(id="ent_seed_acme_corporation", type="Org", name="Acme Corporation", aliases=[], observations=["Makes industrial robots"], sources=[PT2_SEED_DOC_ID]),)
PT3_SHARED_CONTENT = ExtractionContent(summary="Acme Corp builds robots for factories, and Acme Robotics Group sells them.", key_claims=["Acme Corp builds robots for factories."], entities=[ExtractedEntity(name="Acme Corp", type="Org", worldview="real", aliases=[], observations=["Builds robots for factories"]), ExtractedEntity(name="Acme Robotics Group", type="Org", worldview="real", aliases=[], observations=["Sells factory robots"])], relations=[])
PT3_SHARED_SAME_ENTITY: dict[tuple[str, str], bool] = {("acme corp", "acme corporation"): True}


def test_pt3_a_same_answer_that_changes_a_shared_candidate_gives_the_later_question_a_new_id(tmp_path: Path) -> None:
    """The id of a same-entity request has the hash of its exact prompt. Round 1: entity 0 ("Acme Corp") and entity 1 ("Acme Robotics Group") ask about the stored "Acme Corporation"; the harness answers by content (SAME for entity 0, DIFFERENT for entity 1). Round 2: the SAME answer merged "Acme Corp" into the stored entity, thus the question of entity 1 about it has a new prompt and a new id with the status `open`; the round-1 answer of entity 1 is `agent_unused` and never applies to the new question. Round 3 answers the new question. The two paths store the same rows, and the requests of the last dry run equal the judge inputs of the API run."""
    recorder = PT3RecordingProvider(content=PT3_SHARED_CONTENT, same_entity=PT3_SHARED_SAME_ENTITY)
    api = _pt2_api_snapshot(tmp_path / "api", recorder, PT3_SHARED_SEED)
    agent = _pt2_agent_snapshot(tmp_path / "agent", PT3_SHARED_CONTENT, judge=PT2Provider(content=PT3_SHARED_CONTENT, same_entity=PT3_SHARED_SAME_ENTITY), seeds=PT3_SHARED_SEED)
    diffs = pt2_differences(api, agent.snapshot, excluded=pt2_excluded_selectors())
    _pt2_print(diffs)
    assert diffs == {}
    assert _pt3_requests(agent.last_dry) == sorted(recorder.calls)

    def seed_question(dry: dict[str, Any], entity_index: int) -> dict[str, Any]:
        [request] = [r for r in dry["judgement_requests"] if r["kind"] == "same_entity" and r["entity_index"] == entity_index and r["candidate_entity_id"] == "ent_seed_acme_corporation"]
        return request

    assert agent.dry_run_codes == [[], [], []]
    first, second, last = agent.dries
    old, new = seed_question(first, 1), seed_question(second, 1)
    assert (seed_question(first, 0)["status"], old["status"]) == ("open", "open")
    # The SAME answer of round 1 changed the content of the candidate: same keys, new prompt, new id, an open question.
    assert "Acme Corp" not in old["candidate"]["cand_aliases"] and "Acme Corp" in new["candidate"]["cand_aliases"]
    assert new["prompt"] != old["prompt"] and new["request_id"] != old["request_id"] and new["request_id"][:26] == old["request_id"][:26]
    assert (seed_question(second, 0)["status"], new["status"]) == ("answered", "open")
    assert old["request_id"] in {w["field"].removeprefix("judgements.") for w in second["warnings"] if w["code"] == "agent_unused"}
    assert seed_question(last, 1) == {**new, "status": "answered"}
    # The commit merged only entity 0, and the round-1 answers that the last run did not ask are unused.
    assert _pt2_merged_acme(agent.snapshot) == ["Acme Corporation", "Acme Robotics Group"]
    assert old["request_id"] in agent.done["judgements"]["unused"] and new["request_id"] in agent.done["judgements"]["answered"]


def test_pt2_comparator_finds_one_changed_row_and_honours_the_exclusions(pt2_runs: SimpleNamespace) -> None:
    api = pt2_runs.api
    assert pt2_differences(api, api, excluded=frozenset()) == {}
    changed = json.loads(json.dumps(api))
    first = json.loads(changed["rows"]["entities"][0])
    first["provisional"] = 1 - int(first["provisional"])
    changed["rows"]["entities"][0] = _pt2_dump(first)
    assert sorted(pt2_differences(api, changed, excluded=frozenset())) == ["rows:entities"]
    assert pt2_differences(api, changed, excluded=frozenset({"rows:entities"})) == {}
    # A row filter excludes only the rows that it selects.
    assert sorted(pt2_differences(api, changed, excluded=frozenset({f"rows:entities[provisional={1 - first['provisional']}]"}))) == ["rows:entities"]
    assert pt2_differences(api, changed, excluded=frozenset({f"rows:entities[provisional={first['provisional']}]", f"rows:entities[provisional={1 - first['provisional']}]"})) == {}
    changed_meta = json.loads(json.dumps(api))
    changed_meta["meta"]["pt2_probe"] = "x"
    changed_meta["columns"]["documents.title"] = "changed"
    changed_meta["counts"]["jobs"] = api["counts"]["jobs"] + 1
    changed_meta["dry_run"] = ["relation_self_loop"]
    assert sorted(pt2_differences(api, changed_meta, excluded=frozenset())) == ["documents.title", "dry_run.relation_self_loop", "meta.pt2_probe", "rows:jobs"]


_PT2_SELECTOR = re.compile(r"^(?:\w+\.\w+|meta\.\w+|rows:\w+(?:\[\w+=[^\]]+\])?|dry_run\.\w+)$")


def test_pt2_allowed_differences_registry_is_well_formed() -> None:
    # `PP3` removed the judgement entries `D5` to `D7`: the agent path answers the same questions (`J-A`).
    assert not [entry for entry in ALLOWED_PATH_DIFFERENCES if entry.removed_by == "PP3"]
    assert not {"D5", "D6", "D7"} & {diff_id for entry in ALLOWED_PATH_DIFFERENCES for diff_id in entry.diff_ids}
    for entry in ALLOWED_PATH_DIFFERENCES:
        assert entry.diff_ids and entry.what.strip() and entry.reason.strip(), entry
        assert all(_PT2_SELECTOR.match(sel) for sel in (*entry.scope, *entry.judgement_scope)), entry
        # Only the permanent entry of the omitted answers and the `entity_id` reference has a judgement scope, and it excludes nothing from the main comparison.
        assert not entry.judgement_scope or (entry.diff_ids == ("agent_unanswered", "entity_id_reference") and entry.scope == () and entry.removed_by is None), entry
    selectors = [sel for entry in ALLOWED_PATH_DIFFERENCES for sel in (*entry.scope, *entry.judgement_scope)]
    assert len(selectors) == len(set(selectors)), "a selector is in two entries"
    # The main comparison compares all rows of the entities, the propositions, their evidence, the relations, and the embeddings: no `scope` excludes such a row set as a whole.
    assert not {"rows:entities", "rows:propositions", "rows:proposition_evidence", "rows:relations", "rows:embeddings"} & pt2_excluded_selectors()


# The implementation document that has the table "Allowed path differences" (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.5, unit `PP7`).
_EXTRACTION_DOC = Path(__file__).resolve().parents[1] / "docs" / "implementation" / "EXTRACTION.md"
_ALLOWED_DIFFERENCES_HEADING = "### 9.1 Allowed path differences"
_BACKTICK_TOKEN = re.compile(r"`([^`]+)`")


def _without_code_marks(text: str) -> str:
    return text.replace("`", "")


def allowed_differences_table_rows(text: str) -> list[tuple[list[str], str, list[str], list[str], str, str | None]]:
    """Return (diff IDs, what, scope, judgement scope, reason, removed by) for each body row of the table "Allowed path differences" in the text. The texts "what" and "reason" are returned without code marks (backticks)."""
    section = text.split(_ALLOWED_DIFFERENCES_HEADING, 1)[1].split("\n#", 1)[0]
    table_lines = [line for line in section.splitlines() if line.startswith("|")]
    rows = []
    for line in table_lines[2:]:
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        assert len(cells) == 5, line
        scope_cell, _, judgement_cell = cells[2].partition("; judgement scope:")
        scope = _BACKTICK_TOKEN.findall(scope_cell)
        assert scope or scope_cell.strip() == "none", line
        removed_by_match = _BACKTICK_TOKEN.fullmatch(cells[4])
        assert cells[4] == "permanent" or removed_by_match, line
        removed_by = removed_by_match.group(1) if removed_by_match else None
        rows.append((_BACKTICK_TOKEN.findall(cells[0]), _without_code_marks(cells[1]), scope, _BACKTICK_TOKEN.findall(judgement_cell), _without_code_marks(cells[3]), removed_by))
    return rows


def test_pt2_allowed_differences_table_equals_the_registry() -> None:
    """The table in EXTRACTION.md Section 9.1 has the entries of `ALLOWED_PATH_DIFFERENCES` in the same order, with the same diff IDs, text of what differs, scope, judgement scope, reason, and removed-by unit (texts compared without code marks)."""
    documented = allowed_differences_table_rows(_EXTRACTION_DOC.read_text(encoding="utf-8"))
    registry = [(list(entry.diff_ids), _without_code_marks(entry.what), list(entry.scope), list(entry.judgement_scope), _without_code_marks(entry.reason), entry.removed_by) for entry in ALLOWED_PATH_DIFFERENCES]
    assert documented == registry
