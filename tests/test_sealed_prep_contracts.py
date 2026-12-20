"""Contract tests for the sealed preparation scaffolds (items 1, 2, 3, 4, 5, 8, and 9).

The scaffolds must stay inert: each callable fails closed with ``SealedPreparationError``, each anchor exists on disk, and no live runtime entrypoint imports a scaffold.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from claire.core.sealed_prep import (
    BASELINE_COMMIT,
    BASELINE_SCHEMAS,
    VALID_PREPARED_ITEMS,
    SealedFeatureSpec,
    SealedPreparationError,
    require_unsealed,
)
from claire.ops.sealed_registry import (
    EXPECTED_PREPARED_ITEMS,
    SEALED_PREPARATION_BY_ID,
    SEALED_PREPARATION_SPECS,
    list_sealed_preparations,
)
from claire.store.auth_db import AUTH_DB_SCHEMA_VERSION
from claire.store.client_db import CLIENT_SCHEMA_VERSION
from claire.store.db import SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[1]

PREP_MODULES: tuple[str, ...] = (
    "claire.store.permalinks_prep",
    "claire.api.mcp_prep",
    "claire.core.account_ingest_limit_prep",
    "claire.federation.client_prep",
    "claire.federation.fedify_phase3_prep",
    "claire.store.embedding_evolution_prep",
    "claire.extract.renditions_and_routing_prep",
    "claire.ops.roadmap_infra_prep",
)

# Every sealed callable that the scaffolds must expose. The introspection test compares this set with the callables that it finds.
EXPECTED_SEALED_CALLABLES: frozenset[str] = frozenset(
    {
        "claire.store.permalinks_prep.LegacyLinkMigrationPlanner.inventory_legacy_builders",
        "claire.store.permalinks_prep.LegacyLinkMigrationPlanner.build_canonical_href",
        "claire.store.permalinks_prep.DeliveredObjectUrlUpdater.plan_url_update_backfill",
        "claire.store.permalinks_prep.DeliveredObjectUrlUpdater.enqueue_url_update",
        "claire.store.permalinks_prep.DeliveredObjectUrlUpdater.record_mastodon_verification",
        "claire.api.mcp_prep.UploadLinkIssuer.issue_upload_link",
        "claire.api.mcp_prep.UploadLinkIssuer.consume_upload_link",
        "claire.api.mcp_prep.CoworkAdapterContract.resolve_adapter_capabilities",
        "claire.api.mcp_prep.OAuthLastUsedTracker.record_token_use",
        "claire.api.mcp_prep.McpCredentialRateLimiter.evaluate_request",
        "claire.core.account_ingest_limit_prep.AccountIngestLimitService.get_account_policy",
        "claire.core.account_ingest_limit_prep.AccountIngestLimitService.set_account_policy",
        "claire.core.account_ingest_limit_prep.AccountIngestLimitService.check_ingest_allowance",
        "claire.core.account_ingest_limit_prep.AccountIngestLimitService.record_ingest_consumption",
        "claire.federation.client_prep.AccountOutboundRateLimiter.check_outbound_action",
        "claire.federation.client_prep.ExternalAccountBridge.connect_account",
        "claire.federation.client_prep.ExternalAccountBridge.fetch_external_timeline",
        "claire.federation.client_prep.ExternalAccountBridge.dispatch_external_action",
        "claire.federation.client_prep.FeedAutoIngestEvaluator.evaluate_feed_item",
        "claire.federation.client_prep.FeedAutoIngestEvaluator.enqueue_matched_item",
        "claire.federation.fedify_phase3_prep.FedifyPhase3ContractService.handle_c2s_outbox",
        "claire.federation.fedify_phase3_prep.FedifyPhase3ContractService.authorize_actor_fetch",
        "claire.federation.fedify_phase3_prep.FedifyPhase3ContractService.list_liked_collection",
        "claire.federation.fedify_phase3_prep.FedifyPhase3ContractService.route_custom_activity",
        "claire.federation.fedify_phase3_prep.FedifyPhase3ContractService.schedule_sidecar_task",
        "claire.federation.fedify_phase3_prep.FedifyPhase3ContractService.record_emoji_reaction",
        "claire.federation.fedify_phase3_prep.FedifyPhase3ContractService.list_featured_collection",
        "claire.store.embedding_evolution_prep.EmbeddingEvolutionReviewService.collect_inventory_r0",
        "claire.store.embedding_evolution_prep.EmbeddingEvolutionReviewService.replay_resolution_decisions_r2",
        "claire.store.embedding_evolution_prep.EmbeddingEvolutionReviewService.propose_thresholds_r3",
        "claire.store.embedding_evolution_prep.EmbeddingEvolutionReviewService.estimate_backfill_cost_r4",
        "claire.store.embedding_evolution_prep.EmbeddingEvolutionReviewService.execute_chunked_backfill_r5_r6",
        "claire.store.embedding_evolution_prep.MultimodalVectorPrepService.embed_multimodal_artifact",
        "claire.store.embedding_evolution_prep.MultimodalVectorPrepService.query_multimodal_neighbors",
        "claire.extract.renditions_and_routing_prep.AcademicTemplateCustomizer.compile_custom_academic_prompt",
        "claire.extract.renditions_and_routing_prep.PublisherReputationIntegrator.compute_publisher_signal",
        "claire.extract.renditions_and_routing_prep.DynamicProviderRouter.calibrate_providers",
        "claire.extract.renditions_and_routing_prep.DynamicProviderRouter.select_provider_for_slot",
        "claire.ops.roadmap_infra_prep.ChaosRecoveryHarness.inject_and_verify",
        "claire.ops.roadmap_infra_prep.CrossKbDocumentMigrator.plan_migration",
        "claire.ops.roadmap_infra_prep.CrossKbDocumentMigrator.execute_migration",
        "claire.ops.roadmap_infra_prep.DocumentsIndexMigrationPrep.validate_index_plan",
        "claire.ops.roadmap_infra_prep.GraphSpatialGridPrep.build_spatial_grid",
        "claire.ops.roadmap_infra_prep.GraphSpatialGridPrep.query_viewport_cells",
    }
)

LIVE_ENTRYPOINTS: tuple[str, ...] = (
    "src/claire/api/server.py",
    "src/claire/api/mcp_tools.py",
    "src/claire/store/db.py",
    "src/claire/store/client_db.py",
    "src/claire/store/auth_db.py",
)

# Files that belong to the sealed preparation set. They can import each other.
SEALED_FILES: frozenset[str] = frozenset(
    {
        "src/claire/core/sealed_prep.py",
        "src/claire/ops/sealed_registry.py",
        "src/claire/store/permalinks_prep.py",
        "src/claire/api/mcp_prep.py",
        "src/claire/core/account_ingest_limit_prep.py",
        "src/claire/federation/client_prep.py",
        "src/claire/federation/fedify_phase3_prep.py",
        "src/claire/store/embedding_evolution_prep.py",
        "src/claire/extract/renditions_and_routing_prep.py",
        "src/claire/ops/roadmap_infra_prep.py",
    }
)

SEALED_MODULE_PATTERN = re.compile(r"(^|\.)(\w+_prep|sealed_registry)$")


def _spec_by_module(module: ModuleType) -> SealedFeatureSpec:
    spec = getattr(module, "SEALED_SPEC")
    assert isinstance(spec, SealedFeatureSpec)
    return spec


def _discover_sealed_callables() -> list[tuple[str, ModuleType, Any]]:
    """Find each public function that a class of a prep module defines, and each public function that the module itself defines."""
    found: list[tuple[str, ModuleType, Any]] = []
    for module_name in PREP_MODULES:
        module = importlib.import_module(module_name)
        for name, member in vars(module).items():
            if name.startswith("_") or getattr(member, "__module__", None) != module_name:
                continue
            if inspect.isfunction(member):
                found.append((f"{module_name}.{name}", module, member))
            elif inspect.isclass(member):
                for attr, value in vars(member).items():
                    if not attr.startswith("_") and inspect.isfunction(value):
                        found.append((f"{module_name}.{name}.{attr}", module, getattr(member, attr)))
    return found


def _call_with_dummy_arguments(target: Any, owner_instance: Any | None) -> None:
    """Call a callable with ``None`` for each required parameter. A sealed callable must fail before it reads any argument."""
    signature = inspect.signature(target)
    args: list[Any] = []
    kwargs: dict[str, Any] = {}
    for parameter in signature.parameters.values():
        if parameter.name == "self" or parameter.default is not inspect.Parameter.empty:
            continue
        if parameter.kind is inspect.Parameter.VAR_POSITIONAL or parameter.kind is inspect.Parameter.VAR_KEYWORD:
            continue
        if parameter.kind is inspect.Parameter.KEYWORD_ONLY:
            kwargs[parameter.name] = None
        else:
            args.append(None)
    if owner_instance is not None:
        getattr(owner_instance, target.__name__)(*args, **kwargs)
    else:
        target(*args, **kwargs)


def test_registry_covers_exactly_the_prepared_items() -> None:
    assert EXPECTED_PREPARED_ITEMS == frozenset({1, 2, 3, 4, 5, 8, 9})
    assert EXPECTED_PREPARED_ITEMS == VALID_PREPARED_ITEMS
    assert {spec.item_number for spec in SEALED_PREPARATION_SPECS} == EXPECTED_PREPARED_ITEMS
    assert 6 not in {spec.item_number for spec in SEALED_PREPARATION_SPECS}
    assert 7 not in {spec.item_number for spec in SEALED_PREPARATION_SPECS}
    assert len(SEALED_PREPARATION_SPECS) == len(PREP_MODULES)


def test_registry_has_unique_sealed_specs_on_the_baseline() -> None:
    feature_ids = [spec.feature_id for spec in SEALED_PREPARATION_SPECS]
    assert len(feature_ids) == len(set(feature_ids))
    assert set(SEALED_PREPARATION_BY_ID) == set(feature_ids)
    for spec in SEALED_PREPARATION_SPECS:
        assert spec.sealed is True
        assert spec.baseline_commit == "e4aa3d10" == BASELINE_COMMIT
        assert spec.redesign_required_reasons
        assert all(reason.strip() for reason in spec.redesign_required_reasons)
        assert spec.non_goals_while_sealed


def test_registry_specs_match_the_spec_of_each_module() -> None:
    module_specs = [_spec_by_module(importlib.import_module(name)) for name in PREP_MODULES]
    assert tuple(module_specs) == tuple(SEALED_PREPARATION_SPECS)


def test_list_sealed_preparations_filters_by_item_number() -> None:
    assert list_sealed_preparations() == SEALED_PREPARATION_SPECS
    assert {spec.feature_id for spec in list_sealed_preparations(9)} == {"PREP-9A-RENDITIONS-REPUTATION-ROUTING", "PREP-9B-CHAOS-MIGRATION-INDEX-SPATIAL"}
    assert [spec.feature_id for spec in list_sealed_preparations(3)] == ["PREP-3-DATA-STORE-DS3-ACCOUNT-LIMIT"]
    assert list_sealed_preparations(6) == ()
    assert list_sealed_preparations(7) == ()


@pytest.mark.parametrize("spec", SEALED_PREPARATION_SPECS, ids=lambda spec: spec.feature_id)
def test_design_docs_and_code_anchors_exist_on_disk(spec: SealedFeatureSpec) -> None:
    assert spec.design_docs
    assert spec.current_code_anchors
    for doc in spec.design_docs:
        assert (ROOT / doc).is_file(), f"{spec.feature_id}: missing design document {doc}"
    for anchor in spec.current_code_anchors:
        path_text, _, symbol = anchor.partition("::")
        path = ROOT / path_text
        assert path.is_file(), f"{spec.feature_id}: missing code anchor {path_text}"
        if symbol:
            assert re.search(rf"\b{re.escape(symbol)}\b", path.read_text(encoding="utf-8")), f"{spec.feature_id}: symbol {symbol} is not in {path_text}"


def test_every_sealed_callable_is_listed_and_fails_closed() -> None:
    discovered = _discover_sealed_callables()
    assert {name for name, _, _ in discovered} == EXPECTED_SEALED_CALLABLES
    for name, module, function in discovered:
        spec = _spec_by_module(module)
        owner_name = name.rsplit(".", 1)[0]
        owner = getattr(module, owner_name.rsplit(".", 1)[1], None)
        instance = owner() if inspect.isclass(owner) else None
        with pytest.raises(SealedPreparationError) as exc_info:
            _call_with_dummy_arguments(function, instance)
        error = exc_info.value
        assert isinstance(error, NotImplementedError)
        assert error.feature_id == spec.feature_id, name
        assert error.redesign_reasons == spec.redesign_required_reasons, name
        assert error.operation.endswith(name.rsplit(".", 1)[1]), name
        message = str(error)
        assert spec.feature_id in message
        assert error.operation in message
        assert "SEALED PREPARATION ONLY: redesign against the current codebase is required before unsealing" in message
        assert spec.redesign_required_reasons[0] in message


def test_require_unsealed_always_raises() -> None:
    spec = SEALED_PREPARATION_SPECS[0]
    with pytest.raises(SealedPreparationError) as exc_info:
        require_unsealed(spec, "contract.operation")
    assert exc_info.value.operation == "contract.operation"
    assert exc_info.value.feature_id == spec.feature_id


def test_sealed_feature_spec_validates_its_fields() -> None:
    valid: dict[str, Any] = {
        "feature_id": "PREP-TEST",
        "item_number": 1,
        "title": "title",
        "design_docs": ("docs/design/x.md",),
        "current_code_anchors": ("src/claire/x.py",),
        "redesign_required_reasons": ("reason",),
    }
    assert SealedFeatureSpec(**valid).sealed is True
    invalid_cases: tuple[tuple[str, Any], ...] = (
        ("item_number", 6),
        ("item_number", 7),
        ("sealed", False),
        ("feature_id", ""),
        ("title", ""),
        ("design_docs", ()),
        ("current_code_anchors", ()),
        ("redesign_required_reasons", ()),
    )
    for key, bad in invalid_cases:
        kwargs: dict[str, Any] = {**valid, key: bad}
        with pytest.raises(ValueError):
            SealedFeatureSpec(**kwargs)


def test_baseline_schema_versions_stay_unchanged() -> None:
    assert BASELINE_SCHEMAS == {"claire_db": 96, "client_db": 26, "auth_db": 12}
    assert SCHEMA_VERSION == 96 == BASELINE_SCHEMAS["claire_db"]
    assert CLIENT_SCHEMA_VERSION == 26 == BASELINE_SCHEMAS["client_db"]
    assert AUTH_DB_SCHEMA_VERSION == 12 == BASELINE_SCHEMAS["auth_db"]


def _imported_module_names(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names.append(module)
            names.extend(f"{module}.{alias.name}" if module else alias.name for alias in node.names)
    return names


@pytest.mark.parametrize("entrypoint", LIVE_ENTRYPOINTS)
def test_live_entrypoints_do_not_import_sealed_modules(entrypoint: str) -> None:
    path = ROOT / entrypoint
    assert path.is_file()
    offenders = [name for name in _imported_module_names(path) if SEALED_MODULE_PATTERN.search(name) or name.endswith("sealed_prep")]
    assert offenders == []
    text = path.read_text(encoding="utf-8")
    for marker in ("sealed_registry", "sealed_prep", "_prep import", "_prep\""):
        assert marker not in text, f"{entrypoint} mentions {marker}"


def test_no_live_source_file_imports_a_sealed_module() -> None:
    offenders: list[str] = []
    for source_root in ("src/claire", "src/bible"):
        for path in sorted((ROOT / source_root).rglob("*.py")):
            relative = path.relative_to(ROOT).as_posix()
            if relative in SEALED_FILES:
                continue
            if any(SEALED_MODULE_PATTERN.search(name) for name in _imported_module_names(path)):
                offenders.append(relative)
    assert offenders == []
