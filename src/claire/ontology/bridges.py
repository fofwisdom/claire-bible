"""Pure definitions for cross-layer worldview bridge kinds and matrix validation (zero DB or LLM dependencies)."""

from __future__ import annotations

from enum import Enum

from . import tbox

MAX_BRIDGE_TARGETS_PER_ENTITY = 4
MAX_THEME_MERGE_DEPTH = 8

WORLDVIEWS: tuple[str, ...] = ("real", "fictional")
BRIDGE_ORIGINS: tuple[str, ...] = ("ingest_grounded", "manual", "suggestion_accepted")
VIRTUAL_BRIDGE_ORIGINS: tuple[str, ...] = ("theme_inherited", "global_real_auto")
ALL_BRIDGE_ORIGINS: tuple[str, ...] = BRIDGE_ORIGINS + VIRTUAL_BRIDGE_ORIGINS
BRIDGE_STATUSES: tuple[str, ...] = ("active", "stale", "rejected")
SUBSCRIPTION_MODES: tuple[str, ...] = ("active", "paused", "stale")
SUGGESTION_STATUSES: tuple[str, ...] = ("pending", "accepted", "dismissed")


class BridgeKind(str, Enum):
    """Closed vocabulary of cross-layer bridge relationships."""

    ABOUT_WORK = "about_work"
    DISCUSSES_FICTIONAL = "discusses_fictional"
    BASED_ON_REAL = "based_on_real"
    SAME_SUBJECT_CROSS_LAYER = "same_subject_cross_layer"
    CANON_VARIANT_OF = "canon_variant_of"


BRIDGE_KINDS: tuple[str, ...] = tuple(kind.value for kind in BridgeKind)
MENTION_BRIDGE_KINDS: frozenset[BridgeKind] = frozenset({BridgeKind.ABOUT_WORK, BridgeKind.DISCUSSES_FICTIONAL})

WORLDVIEW_BRIDGE_MATRIX: dict[BridgeKind, frozenset[tuple[str, str]]] = {
    BridgeKind.ABOUT_WORK: frozenset({("real", "fictional"), ("real", "real")}),
    BridgeKind.DISCUSSES_FICTIONAL: frozenset({("real", "fictional")}),
    BridgeKind.BASED_ON_REAL: frozenset({("fictional", "real")}),
    BridgeKind.SAME_SUBJECT_CROSS_LAYER: frozenset({("real", "real")}),
    BridgeKind.CANON_VARIANT_OF: frozenset({("fictional", "fictional")}),
}


class BridgeWorldviewError(ValueError):
    """Raised when a cross-layer bridge violates the worldview bridge matrix."""

    def __init__(self, code: str = "bridge_kind_worldview_mismatch", *, status_code: int = 422, source_worldview: str = "", target_worldview: str = "", bridge_kind: str = "", message: str | None = None) -> None:
        self.code = code
        self.status_code = int(status_code)
        self.source_worldview = source_worldview
        self.target_worldview = target_worldview
        self.bridge_kind = bridge_kind
        super().__init__(message or code)

    def to_details(self) -> dict[str, str]:
        """Return structured error details for API responses."""
        return {"source_worldview": self.source_worldview, "target_worldview": self.target_worldview, "bridge_kind": self.bridge_kind}


def parse_bridge_kind(bridge_kind: str | BridgeKind) -> BridgeKind:
    """Validate and convert a raw string or enum value to BridgeKind."""
    if isinstance(bridge_kind, BridgeKind):
        return bridge_kind
    if not isinstance(bridge_kind, str):
        raise BridgeWorldviewError("bridge_kind_worldview_mismatch", status_code=422, bridge_kind=str(bridge_kind), message=f"invalid bridge kind: {bridge_kind!r}")
    try:
        return BridgeKind(bridge_kind)
    except ValueError:
        raise BridgeWorldviewError("bridge_kind_worldview_mismatch", status_code=422, bridge_kind=bridge_kind, message=f"unknown bridge kind: {bridge_kind!r}") from None


def is_mention_bridge(bridge_kind: str | BridgeKind) -> bool:
    """Return True when the bridge kind is a non-contaminating Mention pointer."""
    try:
        return parse_bridge_kind(bridge_kind) in MENTION_BRIDGE_KINDS
    except BridgeWorldviewError:
        return False


def is_work_like_type(entity_type: str) -> bool:
    """Return True when an entity class represents a work or creative artifact."""
    canon = tbox.canonical_class_name(entity_type) or entity_type.strip()
    return tbox.is_subclass_of(canon, "Work") or canon in ("Work", "Publication", "SoftwareArtifact", "Article", "Paper", "Tool", "Framework", "Model", "Repo")


def is_bridge_class_compatible(source_type: str, target_type: str, bridge_kind: str | BridgeKind) -> bool:
    """Check TBox compatibility and CB7 homonym guard for a cross-layer bridge."""
    kind = parse_bridge_kind(bridge_kind)
    if tbox.is_disjoint_class(source_type, target_type):
        return False
    if tbox.are_classes_compatible(source_type, target_type):
        return True
    if kind in MENTION_BRIDGE_KINDS:
        src_cf = source_type.strip().casefold()
        tgt_cf = target_type.strip().casefold()
        if src_cf in ("person", "character") and tgt_cf in ("person", "character"):
            return True
        if kind == BridgeKind.ABOUT_WORK and is_work_like_type(source_type) and is_work_like_type(target_type):
            return True
    return False


def check_bridge_worldview(source_worldview: str, target_worldview: str, bridge_kind: str | BridgeKind) -> None:
    """Reject any source worldview, target worldview, and bridge kind tuple outside WORLDVIEW_BRIDGE_MATRIX."""
    raw_kind = bridge_kind.value if isinstance(bridge_kind, BridgeKind) else str(bridge_kind)
    if not isinstance(source_worldview, str) or source_worldview not in WORLDVIEWS or not isinstance(target_worldview, str) or target_worldview not in WORLDVIEWS:
        raise BridgeWorldviewError("bridge_kind_worldview_mismatch", status_code=422, source_worldview=str(source_worldview), target_worldview=str(target_worldview), bridge_kind=raw_kind, message=f"invalid bridge worldview pair {source_worldview!r} -> {target_worldview!r} for {raw_kind!r}")
    try:
        kind = parse_bridge_kind(bridge_kind)
    except BridgeWorldviewError as exc:
        raise BridgeWorldviewError("bridge_kind_worldview_mismatch", status_code=422, source_worldview=source_worldview, target_worldview=target_worldview, bridge_kind=raw_kind, message=str(exc)) from None
    allowed = WORLDVIEW_BRIDGE_MATRIX[kind]
    if (source_worldview, target_worldview) not in allowed:
        raise BridgeWorldviewError("bridge_kind_worldview_mismatch", status_code=422, source_worldview=source_worldview, target_worldview=target_worldview, bridge_kind=kind.value, message=f"bridge kind {kind.value!r} does not allow {source_worldview} -> {target_worldview}")
