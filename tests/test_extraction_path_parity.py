"""Parity of the API path and the agent path of the extraction (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.4).

`PT1` (schema parity): the agent payload models are the reference models of `src/claire/extract/provider.py` plus the envelope fields of `ENVELOPE_FIELDS`. A field on one side only fails the test until it is on both sides or in the envelope list with a reason. Each content field has the full definition of the reference field (`FieldInfo`). Each agent level has the decorators (validators, serializers, computed fields) of its reference model and no other decorators, and the `model_config` of its reference model apart from `extra` and `strict`. The class body of each agent level (and of each mixin that only the agent level has) defines only fields, `model_config`, and the attributes that Python and pydantic generate, thus an agent-only hook (for example `model_post_init`, `__init__`, or `__get_pydantic_core_schema__`) that changes validation or content fails the test. Each model that the agent payload can reach is a level of `PT1` or an envelope-only model, and it is strict: `extra="forbid"`, `strict=True`, no field with `strict=False`, and no validator that runs before or in place of the type validation. The result model of the API path (`ExtractionResult`) is `ExtractionContent` plus the internal fields of `API_INTERNAL_FIELDS` and nothing more, with the same decorators, config, and class body rules, thus a content field or a hook on the API path only also fails the test.

The `pt1_*` functions return the problems that they find. The tests call them with the real models; a mutation check can call them with other models. The negative self-tests at the end give each `pt1_*` function a mutant model with one defect, thus a function that finds nothing fails.

`PT2` (store parity, the section at the end): both paths store one fixture on two fresh databases with the same seed, and the test compares the normalized rows. The main comparison excludes only the `scope` selectors of `ALLOWED_PATH_DIFFERENCES`. The variants `D5`, `D6`, `D11`, and `D12` change one input and check which selectors differ; the variants `D5` and `D6` (the judge of the API path says yes) also exclude the `judgement_scope` of their entry, and of no other entry.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from dataclasses import fields as dataclass_fields
from dataclasses import is_dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any, Literal, NamedTuple, Self, TypeAliasType, TypedDict, get_args, get_origin, is_typeddict

import pytest
from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator
from pydantic.fields import FieldInfo
from pydantic.functional_validators import BeforeValidator, PlainValidator, SkipValidation, WrapValidator

from claire.core.config import Settings
from claire.extract.frame import format_entity_frame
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
ENVELOPE_ONLY_MODELS: tuple[type[BaseModel], ...] = (ce.ClientSourceSpan,)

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


def pt1_content_field_problems(levels: dict[str, tuple[type[BaseModel], type[BaseModel]]], api_required: set[str]) -> list[str]:
    """Each agent model inherits its reference model, and each reference field has the same definition on the agent model. The agent schema can require a payload field that the reference does not require only when the JSON schema of the API path (`api_required`) requires it."""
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
                if not (level == "payload" and name in api_required):
                    problems.append(f"{where}: the agent schema requires a field that the JSON schema of the API path does not require")
                for key in ("default", "default_factory"):
                    agent_definition.pop(key)
                    reference_definition.pop(key)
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
    # The JSON schema that the LLM providers get requires these content fields. The agent schema can require a content field only when this list has it.
    api_required = set(ExtractionResult.extraction_json_schema()["required"])
    assert pt1_content_field_problems(LEVELS, api_required) == []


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
    problems = pt1_content_field_problems({"relation": (_MutantDescriptionRelation, ExtractedRelation)}, set())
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
    ExtractedEntity(name="ACME", type="Org", aliases=[], observations=["Funds the work on Widget"]),
    # An FTS-borderline entity: the judge of the API path is asked about the seed "Acme Corp" (`D5`). In the main comparison the judge says no; in the `D5` variant it says yes.
    ExtractedEntity(name="Acme Corporation", type="Org", aliases=[], observations=["Ships the Widget data tool"]),
    # A Gate 1 link to a seed entity by its name.
    ExtractedEntity(name="Northwind Analytics", type="Org", aliases=[], observations=["Competes with ACME"]),
    ExtractedEntity(name="Widget", type="Tool", aliases=["WX"], observations=["A data tool"]),
    # An alias collision inside the document: "WX" is also an alias of "Widget".
    ExtractedEntity(name="Widget Pro", type="Tool", aliases=["WX"], observations=["The paid edition of Widget"]),
    ExtractedEntity(name="Bob Smith", type="Person", aliases=[], observations=["Wrote Widget"]),
    # An unknown entity type (`D11`).
    ExtractedEntity(name="Gizmo X", type="Gizmo", aliases=[], observations=["A new gizmo"]),
    # An entity with `proposed_type` (`D14`, `D16`).
    ExtractedEntity(name="Ledger", type="Concept", aliases=[], observations=["Keeps the books"], proposed_type="accounting_method"),
]
PT2_RELATIONS: list[ExtractedRelation] = [
    # A known relation.
    ExtractedRelation(source="Widget", target="Bob Smith", type="authored_by"),
    # A symmetric relation.
    ExtractedRelation(source="Northwind Analytics", target="ACME", type="competes_with"),
    # An unknown relation type without `proposed_type` (`D4`).
    ExtractedRelation(source="Gizmo X", target="Widget", type="forks_into"),
    # An unknown relation type with `proposed_type` (`D4`).
    ExtractedRelation(source="ACME", target="Widget", type="funds", proposed_type="funds"),
    # A domain/range violation (`D3`): a Person cannot integrate with an Org.
    ExtractedRelation(source="Bob Smith", target="Northwind Analytics", type="integrates_with"),
    # A lowercase endpoint name (`D15`). The endpoints are not "Widget Pro" and "Widget": the resolver of each path merges "Widget Pro" into "Widget" (the shared alias "WX"), and that relation becomes a self-loop only after the merge. The commit drops it (`D17`); `test_pt2_d12_corrected_payload_gives_the_same_graph` checks this. Under `D15` the lowercase name is a dangling endpoint, a dry-run error that the scripted edit removes.
    ExtractedRelation(source="gizmo x", target="Ledger", type="related_to"),
    # A self-loop.
    ExtractedRelation(source="Widget", target="Widget", type="part_of"),
]
PT2_CONTENT = ExtractionContent(summary="Acme ships the Widget data tool. Bob Smith wrote it, and Northwind Analytics competes with ACME.", key_claims=["Acme ships the Widget data tool.", "Bob Smith wrote Widget."], entities=PT2_ENTITIES, relations=PT2_RELATIONS)

# The judge answers of the `D5` variant: (new name, candidate name) -> same entity. In the main comparison the judge says no to each pair.
PT2_D5_SAME_ENTITY: dict[tuple[str, str], bool] = {("acme corporation", "acme corp"): True}


class PT2Provider(MockProvider):
    """The API path provider of `PT2`: `MockProvider` (deterministic embeddings) that gives the fixture content and fixed judge answers.

    ``same_entity``: (new name, candidate name) -> answer; a pair that is not in the table is a different entity. ``relationship``: the answer to each cross-link question (`D6` variant).
    """

    def __init__(self, *, content: ExtractionContent = PT2_CONTENT, same_entity: dict[tuple[str, str], bool] | None = None, relationship: bool = False) -> None:
        self.content = content
        self.same_entity = dict(same_entity or {})
        self.relationship = relationship

    def extract(self, doc: Document, ontology_block: str = "", *, worldview: Literal["real", "fictional"] = "real", reference_lexicon: str = "") -> ExtractionResult:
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


def _pt2_world(root: Path, provider: PT2Provider) -> SimpleNamespace:
    """Make a fresh database with the `PT2` seed: one member with a personal KB, two seed entities with fixed ids and their embeddings, and a seed document that is near the fixture document (`D8`). ``provider`` is the provider of the API path and the embedding provider of both paths."""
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
        for ent in (Entity(id="ent_seed_acme", type="Org", name="Acme Corp", aliases=["ACME"], observations=["A seed company"], sources=[PT2_SEED_DOC_ID]), Entity(id="ent_seed_nw", type="Org", name="Northwind Analytics", aliases=[], observations=["A seed analytics company"], sources=[PT2_SEED_DOC_ID])):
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


def _pt2_run_agent_path(world: SimpleNamespace, content: ExtractionContent = PT2_CONTENT, *, entity_ids: dict[int, str] | None = None) -> tuple[list[list[str]], dict[str, Any], dict[str, Any]]:
    """Run the agent path. ``entity_ids``: entity index -> the envelope field `entity_id` of that entity. Each dry-run error names an entity or a relation; the scripted edit removes that item, and the dry run runs again until it has no error. Return the error codes of each dry run, the committed payload (the corrected payload of `D12`), and the commit result."""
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
    for _ in range(4):
        dry = submit(payload, dry_run=True)
        rounds.append([err["code"] for err in dry["errors"]])
        if dry["ok"]:
            break
        drop: dict[str, set[int]] = {"entities": set(), "relations": set()}
        for err in dry["errors"]:
            match = _PT2_ITEM_FIELD.match(str(err.get("field") or ""))
            assert match is not None, f"the scripted edit cannot remove the item of this dry-run error: {err}"
            drop[match.group(1)].add(int(match.group(2)))
        payload = {**payload, "entities": [e for i, e in enumerate(payload["entities"]) if i not in drop["entities"]], "relations": [r for i, r in enumerate(payload["relations"]) if i not in drop["relations"]]}
    else:
        raise AssertionError(f"the dry run has errors after 4 edits: {rounds}")
    done = submit(payload, dry_run=False)
    assert done["ok"] is True and done["committed"] is True, done
    return rounds, payload, done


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
    """A value of `documents.meta` with each time (a key of `_PT2_TIME_COLUMN` or `timestamp`, at each depth) as `<set>` or None, as `_pt2_row` does for a column."""
    if isinstance(value, dict):
        return {k: (("<set>" if v is not None else None) if (_PT2_TIME_COLUMN.search(k) or k == "timestamp") else _pt2_meta_value(v)) for k, v in value.items()}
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
    return next(entry for entry in ALLOWED_PATH_DIFFERENCES if entry.diff_ids == (diff_id,))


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


def _pt2_api_snapshot(root: Path, provider: PT2Provider) -> dict[str, Any]:
    world = _pt2_world(root, provider)
    _pt2_run_api_path(world)
    return pt2_snapshot(world.settings.db_file, kb_id=world.kb_id, document_id=PT2_DOC_ID, dry_run_codes=[])


def _pt2_agent_snapshot(root: Path, content: ExtractionContent = PT2_CONTENT, *, entity_ids: dict[int, str] | None = None) -> SimpleNamespace:
    world = _pt2_world(root, PT2Provider(content=content))
    dry_run_codes, payload, done = _pt2_run_agent_path(world, content, entity_ids=entity_ids)
    snap = pt2_snapshot(world.settings.db_file, kb_id=world.kb_id, document_id=PT2_DOC_ID, dry_run_codes=dry_run_codes)
    return SimpleNamespace(snapshot=snap, dry_run_codes=dry_run_codes, payload=payload, done=done)


def _pt2_content_of_payload(payload: dict[str, Any]) -> ExtractionContent:
    """The extraction content of an agent payload without its envelope fields (the corrected payload of `D12` for the API path)."""
    envelope = {level: set(fields) for level, fields in ce.ENVELOPE_FIELDS.items()}
    return ExtractionContent(**{k: v for k, v in payload.items() if k not in envelope["payload"] and k not in ("entities", "relations")}, entities=[ExtractedEntity(**{k: v for k, v in e.items() if k not in envelope["entity"]}) for e in payload["entities"]], relations=[ExtractedRelation(**{k: v for k, v in r.items() if k not in envelope["relation"]}) for r in payload["relations"]])


@pytest.fixture(scope="module")
def pt2_runs(tmp_path_factory: pytest.TempPathFactory) -> SimpleNamespace:
    """Run both paths once for the module, each on a fresh database with the same seed. The judge of the API path says no to each same-entity question."""
    api = _pt2_api_snapshot(tmp_path_factory.mktemp("pt2_api"), PT2Provider())
    agent = _pt2_agent_snapshot(tmp_path_factory.mktemp("pt2_agent"))
    return SimpleNamespace(api=api, agent=agent.snapshot, dry_run_codes=agent.dry_run_codes, done=agent.done)


def test_pt2_both_paths_store_the_fixture_document(pt2_runs: SimpleNamespace) -> None:
    """The harness runs: each path stores the fixture document as extracted with a merge candidate of the seed document (`D8`), and the agent dry run gives the errors of the gates that the scripted edits remove (`D3` and `D12`: the domain violation, the lowercase endpoint name of `D15`, and the self-loop)."""
    for snap in (pt2_runs.api, pt2_runs.agent):
        assert snap["columns"]["documents.extraction_status"] == "extracted"
        assert snap["columns"]["extractions.<rows>"] == 1
        assert snap["rows"]["entities"] and len(snap["rows"]["document_merge_candidates"]) == 1
    assert pt2_runs.dry_run_codes == [["tbox_domain_violation", "dangling_relation_endpoint", "relation_self_loop", "tbox_cycle_detected"], []]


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


def test_pt2_d5_judge_yes_differs_only_in_the_judged_entity(pt2_runs: SimpleNamespace, tmp_path: Path) -> None:
    """`D5`: the judge of the API path says yes for "Acme Corporation" and the seed "Acme Corp". Each difference is in the `scope` or the `judgement_scope` of `D5`, and each difference of rows is about the judged entity. When the agent sends the same answer as the envelope reference `entity_id`, `meta.resolution_log` differs (the merge by `entity_id` is not a decision), the heatmap differs (it reads `resolution_log`), and the vector of "Acme Corp" differs (the agent path embeds the merged frame before its transaction, thus that frame does not have the observation that "ACME", an earlier item of the same payload, merges into "Acme Corp"). When the agent sends no reference, the agent path has no judge and keeps "Acme Corporation" as a new entity."""
    api = _pt2_api_snapshot(tmp_path / "api", PT2Provider(same_entity=PT2_D5_SAME_ENTITY))
    d5 = pt2_entry("D5")
    referenced = _pt2_agent_snapshot(tmp_path / "agent", entity_ids={1: "ent_seed_acme"})
    diffs = pt2_differences(api, referenced.snapshot, excluded=pt2_excluded_selectors() - frozenset(d5.scope))
    _pt2_print(diffs)
    assert sorted(diffs) == ["meta.heatmap_matrix", "meta.resolution_log", "rows:embeddings"]
    assert set(diffs) <= {*d5.scope, *d5.judgement_scope}
    assert pt2_differences(api, referenced.snapshot, excluded=pt2_excluded_selectors() | frozenset(d5.judgement_scope)) == {}
    assert [json.loads(row)["owner_id"] for side in diffs["rows:embeddings"] for row in side] == ["<entity:acme corp|Org>", "<entity:acme corp|Org>"]
    api_heatmap, agent_heatmap = (json.loads(side) for side in diffs["meta.heatmap_matrix"])
    assert {k: v for k, v in api_heatmap.items() if k != "matrix"} == {k: v for k, v in agent_heatmap.items() if k != "matrix"}

    no_judge = pt2_differences(api, pt2_runs.agent, excluded=pt2_excluded_selectors())
    assert sorted(no_judge) == ["meta.heatmap_matrix", "rows:embeddings", "rows:entities", "rows:proposition_evidence", "rows:propositions"]
    assert set(no_judge) <= set(d5.judgement_scope)
    for sel, (api_rows, agent_rows) in no_judge.items():
        if sel.startswith("rows:"):
            assert all("acme corp" in row.casefold() for row in [*api_rows, *agent_rows]), sel
    api_cols, agent_cols = (json.loads(side)["cols"] for side in no_judge["meta.heatmap_matrix"])
    assert api_cols == [col for col in agent_cols if col != "Acme Corporation"]


def test_pt2_d6_cross_link_differs_only_in_the_cross_linked_rows(tmp_path: Path) -> None:
    """`D6`: the resolver gives "Bob Smith" the seed "Northwind Analytics" as a relational candidate on each path, and the judge of the API path says yes. Only the `scope` and the `judgement_scope` of `D6` differ."""
    real_resolve = es.resolve_or_create

    def resolve_with_candidate(*args: Any, **kwargs: Any) -> Any:
        res = real_resolve(*args, **kwargs)
        if res.entity.name == "Bob Smith":
            res.relational_candidates = [*res.relational_candidates, ("ent_seed_nw", 0.71)]
        return res

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(es, "resolve_or_create", resolve_with_candidate)
        api = _pt2_api_snapshot(tmp_path / "api", PT2Provider(relationship=True))
        agent = _pt2_agent_snapshot(tmp_path / "agent")
    d6 = pt2_entry("D6")
    diffs = pt2_differences(api, agent.snapshot, excluded=pt2_excluded_selectors() - frozenset(d6.scope))
    _pt2_print(diffs)
    assert sorted(diffs) == ["meta.relation_log", "rows:proposition_evidence", "rows:propositions", "rows:relations"]
    assert [json.loads(row)["origin"] for row in diffs["rows:relations"][0]] == ["cross_linked", "cross_linked"] and diffs["rows:relations"][1] == []
    assert pt2_differences(api, agent.snapshot, excluded=pt2_excluded_selectors() | frozenset(d6.judgement_scope)) == {}


def test_pt2_d11_abstract_type_is_a_dry_run_error_and_an_unknown_type_is_provisional(pt2_runs: SimpleNamespace, tmp_path: Path) -> None:
    """`D11`: the agent dry run refuses an abstract TBox class, and the corrected payload gives the same graph. An unknown type ("Gizmo") is provisional on each path."""
    content = PT2_CONTENT.model_copy(update={"entities": [*PT2_CONTENT.entities, ExtractedEntity(name="Some Agency", type="Agent", aliases=[], observations=["An agency"])]})
    agent = _pt2_agent_snapshot(tmp_path, content)
    assert "tbox_abstract_class" in agent.dry_run_codes[0]
    assert agent.dry_run_codes[-1] == []
    assert pt2_differences(pt2_runs.api, agent.snapshot, excluded=pt2_excluded_selectors()) == {}
    for snap in (pt2_runs.api, pt2_runs.agent):
        gizmo = [json.loads(row) for row in snap["rows"]["entities"] if json.loads(row)["name"] == "Gizmo X"]
        assert [(row["type"], row["provisional"]) for row in gizmo] == [("Gizmo", 1)]


def test_pt2_d12_corrected_payload_gives_the_same_graph(tmp_path: Path) -> None:
    """`D12`: the agent dry run refuses an alias that breaks a hard invariant ("Zed", a Person, with the alias "ACME" of the seed Org); the scripted edit removes the entity. The API path with the corrected payload stores the same graph. The relation "Widget Pro" -> "Widget" becomes a self-loop only after the resolver merges the two entities: the agent commit drops it and reports it (`D17`), as the API path drops it."""
    content = PT2_CONTENT.model_copy(update={"entities": [*PT2_CONTENT.entities, ExtractedEntity(name="Zed", type="Person", aliases=["ACME"], observations=["A person"])], "relations": [*PT2_CONTENT.relations, ExtractedRelation(source="Widget Pro", target="Widget", type="integrates_with")]})
    agent = _pt2_agent_snapshot(tmp_path / "agent", content)
    assert "hard_invariant_violation" in agent.dry_run_codes[0]
    assert agent.dry_run_codes[-1] == []
    assert [(item["field"], item["code"]) for item in agent.done["relations_dropped"]] == [(f"relations[{len(agent.payload['relations']) - 1}]", "relation_self_loop")]
    api = _pt2_api_snapshot(tmp_path / "api", PT2Provider(content=_pt2_content_of_payload(agent.payload)))
    diffs = pt2_differences(api, agent.snapshot, excluded=pt2_excluded_selectors())
    _pt2_print(diffs)
    assert diffs == {}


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
    assert sorted(diff_id for entry in ALLOWED_PATH_DIFFERENCES if entry.removed_by == "PP3" for diff_id in entry.diff_ids) == ["D5", "D6", "D7"]
    for entry in ALLOWED_PATH_DIFFERENCES:
        assert entry.diff_ids and entry.what.strip() and entry.reason.strip(), entry
        assert all(_PT2_SELECTOR.match(sel) for sel in (*entry.scope, *entry.judgement_scope)), entry
        # Only the judgement entries (`D5` to `D7`, removed by `PP3`) have a judgement scope.
        assert not entry.judgement_scope or entry.removed_by == "PP3", entry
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
