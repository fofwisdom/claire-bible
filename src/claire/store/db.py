"""SQLite 정본 스토어 — 스키마 + 마이그레이션 + 기본 CRUD.

정본은 이 단일 파일. 벡터는 store/vectors.py(sqlite-vec auto / brute fallback), 키워드는 FTS5.
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import json
import logging
import os
import random
import re
import secrets
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypeVar

from ..core.ids import ID_SALT_BYTES, generate_id_salt, legacy_timestamp_id
from ..ontology.base import Document, Entity, Relation
from ..ontology.inference import summary_worldview
from .temporal import TemporalValidationError, normalize_utc_instant, try_normalize_utc_instant, validate_temporal_interval

T = TypeVar("T")

DB_BUSY_TIMEOUT_MS = 30000
DB_BUSY_TIMEOUT_SEC = 30.0

SCHEMA_VERSION = 102
SCHEMA_LINEAGE = "claire-bible/common"
PAIR_REVIEW_BACKFILL_KEY = "pair_review_backfill_v38"
RETIRED_SCHEMA_VERSIONS = frozenset({12})
_RETIRED_SUPPORT_SCHEMA_VERSION = 12
_RETIRED_SUPPORT_RECOVERY_TARGET = 11
DOCUMENT_EXTRACTION_STATUSES: frozenset[str] = frozenset({"pending", "extracted", "failed"})
DEFAULT_STAGED_CLAIM_TTL_SECONDS: float = 600.0
PROPOSITION_ORIGINS: frozenset[str] = frozenset({"asserted", "rule_inferred", "cross_linked"})
logger = logging.getLogger(__name__)


def deterministic_proposition_id(*, kb_id: int, subject_entity_id: str, predicate: str, object_entity_id: str | None = None, literal_text: str | None = None, valid_from: str | None = None, valid_to: str | None = None, origin: str = "asserted") -> str:
    """Compute a deterministic SHA-256 proposition ID ('prop_' + 24 hex chars) over the canonical natural key."""
    key_text = "\x1f".join((str(int(kb_id)), subject_entity_id, predicate, object_entity_id or "", literal_text or "", valid_from or "", valid_to or "", origin))
    return "prop_" + hashlib.sha256(key_text.encode("utf-8")).hexdigest()[:24]

# v15 이관이 만드는 관리자 계정(설계 §8.2–§8.4). `store.accounts.ADMIN_ACCOUNT_ID`가 이 값을 다시 내보낸다.
ADMIN_ACCOUNT_ID = 1
# 관리자 행 public_id의 상위 48비트(밀리초). 이관을 다시 실행해도 같은 번호가 나오도록 고정한다(A3).
# 값은 설계 결정일 2026-11-02T00:00:00Z이며, 번호가 2^56보다 크다(§7.2·§7.3).
ADMIN_LEGACY_PUBLIC_ID_UNIX_MS = 1_793_577_600_000

_LOCAL_SUPPORT_V12_COLUMNS = {
    "ingest_attempts": (
        "id", "inbox_id", "attempt_number", "status", "document_id", "error",
        "recorded_at",
    ),
    "fetch_attempts": (
        "id", "trace_id", "inbox_id", "document_id", "stage_order", "stage",
        "started_at", "duration_ms", "status", "http_status", "input_url",
        "effective_url", "content_type", "response_bytes", "usable", "guard_error",
        "error_type", "error_message", "metadata", "snapshot_path",
        "snapshot_sha256", "snapshot_original_bytes", "snapshot_stored_bytes",
        "snapshot_truncated",
    ),
}

# v63: a foreign key from alias_exclusions to entities cannot cascade: upsert_entity writes with INSERT OR REPLACE, and the REPLACE delete fires a cascade. A delete trigger does not fire for a REPLACE (recursive_triggers is off), thus this trigger removes the exclusions only when an entity is deleted, and makes the open cases of the entity stale. The conditions start with kb_id, so that the indexes are used.
ALIAS_CORRECTION_ENTITY_DELETED_TRIGGER = """CREATE TRIGGER IF NOT EXISTS alias_correction_entity_deleted AFTER DELETE ON entities BEGIN
    DELETE FROM alias_exclusions WHERE kb_id = OLD.kb_id AND entity_id = OLD.id;
    UPDATE alias_correction_cases SET status = 'stale', updated_at = (julianday('now') - 2440587.5) * 86400.0 WHERE kb_id = OLD.kb_id AND entity_id = OLD.id AND (status IN ('open', 'asked', 'proposed') OR substr(status, 1, 13) = 'engine_error:');
END;"""

PROPOSITION_EVIDENCE_DOCUMENT_DELETE_TRIGGER = """CREATE TRIGGER IF NOT EXISTS proposition_evidence_before_delete_document BEFORE DELETE ON documents BEGIN
    DELETE FROM proposition_evidence
    WHERE document_id = OLD.id
      AND EXISTS (
          SELECT 1 FROM proposition_evidence AS pe
          WHERE pe.id != proposition_evidence.id
            AND pe.proposition_id = proposition_evidence.proposition_id
            AND COALESCE(pe.document_id, '') = ''
            AND COALESCE(pe.extraction_id, -1) = COALESCE(proposition_evidence.extraction_id, -1)
            AND COALESCE(pe.span_start, -1) = COALESCE(proposition_evidence.span_start, -1)
            AND COALESCE(pe.span_end, -1) = COALESCE(proposition_evidence.span_end, -1)
            AND COALESCE(pe.quote, '') = COALESCE(proposition_evidence.quote, '')
      );
END;"""

PROPOSITION_EVIDENCE_EXTRACTION_DELETE_TRIGGER = """CREATE TRIGGER IF NOT EXISTS proposition_evidence_before_delete_extraction BEFORE DELETE ON extractions BEGIN
    DELETE FROM proposition_evidence
    WHERE extraction_id = OLD.id
      AND EXISTS (
          SELECT 1 FROM proposition_evidence AS pe
          WHERE pe.id != proposition_evidence.id
            AND pe.proposition_id = proposition_evidence.proposition_id
            AND COALESCE(pe.document_id, '') = COALESCE(proposition_evidence.document_id, '')
            AND COALESCE(pe.extraction_id, -1) = -1
            AND COALESCE(pe.span_start, -1) = COALESCE(proposition_evidence.span_start, -1)
            AND COALESCE(pe.span_end, -1) = COALESCE(proposition_evidence.span_end, -1)
            AND COALESCE(pe.quote, '') = COALESCE(proposition_evidence.quote, '')
      );
END;"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS knowledge_bases (
    id INTEGER PRIMARY KEY,
    seq INTEGER UNIQUE,
    label TEXT NOT NULL,
    description TEXT DEFAULT '',
    icon TEXT DEFAULT '📁',
    db_path TEXT DEFAULT '',
    is_personal INTEGER DEFAULT 0,
    is_public INTEGER DEFAULT 1,
    default_focus TEXT DEFAULT '',
    fqdn TEXT DEFAULT '',
    ga_measurement_id TEXT DEFAULT '',
    sorcerer TEXT DEFAULT '',
    presentation_enabled INTEGER DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    url TEXT,
    canonical_url TEXT,
    title TEXT,
    author TEXT,
    published_at TEXT,
    fetched_at REAL,
    raw_text TEXT,
    source_type TEXT,
    content_hash TEXT,
    lang TEXT,
    summary_lang TEXT,
    detail_lang TEXT,
    partial INTEGER DEFAULT 0,
    meta TEXT,
    minhash TEXT,
    detail TEXT,
    detail_format TEXT DEFAULT 'adoc',
    detail_html TEXT,
    seen INTEGER DEFAULT 1,
    watch_enabled INTEGER,
    watch_interval REAL,
    last_watched_at REAL,
    watch_reason TEXT,
    pinned INTEGER DEFAULT 0,
    hidden INTEGER DEFAULT 0,
    extraction_status TEXT NOT NULL DEFAULT 'extracted' CHECK (extraction_status IN ('pending', 'extracted', 'failed')),
    claim_token TEXT,
    lease_expires_at REAL,
    claimed_by_client_id TEXT,
    raw_chars INTEGER
);
CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(content_hash);
CREATE INDEX IF NOT EXISTS idx_documents_canon ON documents(canonical_url);

CREATE TABLE IF NOT EXISTS entities (
    id TEXT PRIMARY KEY,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    norm_name TEXT NOT NULL,
    aliases TEXT,
    props TEXT,
    observations TEXT,
    sources TEXT,
    provisional INTEGER DEFAULT 0,
    created_at REAL,
    updated_at REAL,
    -- v85: the worldview of the unit ('real' | 'fictional'); NULL = not judged (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 6).
    worldview TEXT CHECK (worldview IN ('real', 'fictional')),
    -- v88: provenance of the worldview assignment ('extracted' | 'llm_judged' | 'human_curated').
    worldview_source TEXT CHECK (worldview_source IN ('extracted', 'llm_judged', 'human_curated'))
);
CREATE INDEX IF NOT EXISTS idx_entities_norm ON entities(norm_name);
CREATE INDEX IF NOT EXISTS idx_entities_type ON entities(type);

CREATE TABLE IF NOT EXISTS relations (
    id TEXT PRIMARY KEY,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    type TEXT NOT NULL,
    source_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    props TEXT,
    sources TEXT,
    confidence REAL DEFAULT 1.0,
    provisional INTEGER DEFAULT 0,
    created_at REAL,
    origin TEXT NOT NULL DEFAULT 'asserted' CHECK (origin IN ('asserted', 'rule_inferred', 'cross_linked')),
    rule_id TEXT,
    valid_from TEXT,
    valid_to TEXT,
    recorded_at REAL,
    superseded_at REAL,
    -- v85: the summary of the worldview of the active propositions of the triple ('real' first, then 'fictional'); NULL = not judged.
    worldview TEXT CHECK (worldview IN ('real', 'fictional')),
    UNIQUE(kb_id, type, source_id, target_id)
);
CREATE INDEX IF NOT EXISTS idx_relations_src ON relations(source_id);
CREATE INDEX IF NOT EXISTS idx_relations_tgt ON relations(target_id);

CREATE TABLE IF NOT EXISTS embedding_spaces (
    space_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    dim INTEGER NOT NULL,
    prompt_format_version TEXT NOT NULL,
    normalized INTEGER NOT NULL DEFAULT 1,
    eos_date TEXT,
    status TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS embeddings (
    owner_id TEXT NOT NULL,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    space_id TEXT NOT NULL DEFAULT '',
    dim INTEGER,
    vector BLOB,
    model TEXT,
    updated_at REAL,
    PRIMARY KEY (owner_id, kb_id, space_id)
);

CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    kind TEXT,                   -- 'entity_type' | 'relation_type'
    proposed TEXT,
    context TEXT,
    document_id TEXT,
    created_at REAL
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    payload TEXT,
    source_type TEXT,
    status TEXT DEFAULT 'pending',   -- pending | running | done | error
    error TEXT,
    created_at REAL,
    updated_at REAL
);

-- [재적재 Layer 1] inbound 원본 보관. 받은 그대로 append-only, 영구.
-- 이것만으로 전체 파이프라인을 처음부터 재생할 수 있다(작고 저렴).
CREATE TABLE IF NOT EXISTS raw_inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    received_at REAL,
    source TEXT,                  -- 'telegram' | 'cli' | 'test'
    user_id INTEGER,
    chat_id INTEGER,
    kind TEXT,                    -- 'text' | 'url' | 'file' | 'document'
    payload TEXT,                 -- 원문 텍스트/URL (그대로)
    file_name TEXT,              -- document 인 경우 원본 파일명
    file_ref TEXT,               -- 보관된 원본 파일 경로(data/raw/files/...)
    document_id TEXT,            -- 처리 결과 document 연결(있으면)
    status TEXT DEFAULT 'received',  -- received | done | duplicate | error | failed
    error TEXT,
    -- [자동복구] error 행을 recover-loop 가 지수백오프로 재적재. attempts 가 상한에
    -- 도달하면 status='failed'(영구실패)로 굳혀 무한재시도를 막는다.
    attempts INTEGER DEFAULT 0,
    last_attempt REAL,
    next_retry_at REAL,
    -- v45: the extraction mode that the request selected ('provider' | 'client'). A retry takes the same mode; NULL (a row from before v45) takes the default mode of the account.
    extraction_mode TEXT CHECK (extraction_mode IS NULL OR extraction_mode IN ('provider', 'client'))
);
CREATE INDEX IF NOT EXISTS idx_raw_inbox_status ON raw_inbox(status);

-- [재적재 LLM tier] 모델이 반환한 raw 출력 보관. 후처리만 바뀌면 재호출 없이 재생.
CREATE TABLE IF NOT EXISTS extractions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    document_id TEXT,
    provider TEXT,
    model TEXT,
    prompt_version TEXT,
    raw_response TEXT,           -- 모델이 반환한 원본 JSON 문자열
    created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_extractions_doc ON extractions(document_id);

-- [복원 메커니즘] 갱신 대기열. 알고리즘/스크래퍼가 바뀌면 대상 문서를 여기 등록하고,
-- refresh-loop(주기 실행)이 원본 payload 로 재fetch→재추출→문서 in-place 갱신.
CREATE TABLE IF NOT EXISTS refresh_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    document_id TEXT,             -- 갱신 대상 문서(없으면 신규 적재)
    payload TEXT NOT NULL,        -- 재적재용 원본(url/text) — raw_inbox/documents 에서
    reason TEXT,                  -- 'thin' | 'algo-change' | 'manual'
    status TEXT DEFAULT 'pending',-- pending | done | nochange | error
    attempts INTEGER DEFAULT 0,
    last_attempt REAL,
    error TEXT,
    created_at REAL,
    updated_at REAL,
    UNIQUE(kb_id, document_id)
);
CREATE INDEX IF NOT EXISTS idx_refresh_status ON refresh_queue(status);

-- [웹 UI 인증] 텔레그램 버튼 승인 기반 세션. API 가 nonce 발급(버튼 전송) → 봇이
-- 콜백에서 승인+세션토큰 기록 → 웹이 poll 로 토큰 수령. 2프로세스(API·봇) 공유 상태라
-- in-memory 가 아니라 이 테이블에 둔다.
CREATE TABLE IF NOT EXISTS auth_sessions (
    nonce TEXT PRIMARY KEY,
    session_token TEXT,
    approved INTEGER DEFAULT 0,
    created_at REAL,
    expires_at REAL,
    scope TEXT DEFAULT 'owner'
);

-- [OAuth 2.1 인가 서버] MCP 클라이언트(Gemini 등)와의 연동을 위한 독립 OAuth 상태 테이블.
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id TEXT PRIMARY KEY,
    client_secret TEXT,
    client_name TEXT,
    redirect_uris TEXT NOT NULL,
    created_at REAL NOT NULL,
    -- v84: the API family of the client (OAUTH_CLIENT_APIS). 'mcp': a client of /oauth/register. 'mastodon': an application of POST /api/v1/apps.
    api TEXT NOT NULL DEFAULT 'mcp',
    -- v84: the website and the scopes that an application of the Mastodon-compatible client API registered. NULL for an 'mcp' client.
    website TEXT,
    scopes TEXT
);

CREATE TABLE IF NOT EXISTS oauth_codes (
    code TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    client_name TEXT,
    redirect_uri TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    code_challenge_method TEXT DEFAULT 'S256',
    scope TEXT DEFAULT 'readonly',
    granted_scope TEXT DEFAULT 'readonly',
    resource TEXT,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_tokens (
    token TEXT PRIMARY KEY,
    refresh_token TEXT UNIQUE,
    client_id TEXT NOT NULL,
    client_name TEXT,
    scope TEXT DEFAULT 'readonly',
    granted_scope TEXT DEFAULT 'readonly',
    resource TEXT,
    token_family_id TEXT,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    refresh_expires_at REAL,
    rotated_at REAL,
    revoked_at REAL,
    last_used_at REAL
);
CREATE INDEX IF NOT EXISTS idx_oauth_tokens_refresh ON oauth_tokens(refresh_token);

CREATE TABLE IF NOT EXISTS oauth_auth_requests (
    nonce TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    code_challenge_method TEXT DEFAULT 'S256',
    scope TEXT DEFAULT 'readonly',
    state TEXT,
    approved INTEGER DEFAULT 0,
    code TEXT,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_pending_requests (
    tx_id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    client_name TEXT,
    redirect_uri TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    code_challenge_method TEXT NOT NULL DEFAULT 'S256',
    scope TEXT NOT NULL DEFAULT 'readonly',
    resource TEXT,
    state TEXT,
    account_id INTEGER,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    consumed_at REAL
);

CREATE TABLE IF NOT EXISTS oauth_device_codes (
    device_code TEXT PRIMARY KEY,
    user_code TEXT UNIQUE NOT NULL,
    client_id TEXT NOT NULL,
    client_name TEXT,
    scope TEXT NOT NULL DEFAULT 'readonly',
    resource TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    account_id INTEGER,
    interval INTEGER NOT NULL DEFAULT 5,
    last_poll_at REAL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oauth_device_codes_user ON oauth_device_codes(user_code);

-- [자동 확장] 적재한 문서에서 따라갈 링크를 LLM 이 선별→판정→적재하는 백그라운드
-- 대기열. refresh_queue 와 같은 패턴(전용 expand-loop 컨테이너가 주기 처리).
CREATE TABLE IF NOT EXISTS expand_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    document_id TEXT,              -- 확장 출발(부모) 문서
    status TEXT DEFAULT 'pending', -- pending | done | error
    attempts INTEGER DEFAULT 0,
    last_attempt REAL,
    error TEXT,
    result TEXT,                   -- 처리 요약 JSON(선별/적재/스킵 수)
    created_at REAL,
    updated_at REAL,
    UNIQUE(kb_id, document_id)
);
CREATE INDEX IF NOT EXISTS idx_expand_status ON expand_queue(status);

-- v35: the shadow records of the same-subject source merge (docs/implementation/EXPANSION.md). In the mode "shadow", automatic expansion stores each child as its own document and records here what the merge would do. The rows are data for the decision about the merge; no code merges from them.
CREATE TABLE IF NOT EXISTS same_subject_shadow (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    parent_document_id TEXT NOT NULL,
    child_url TEXT NOT NULL,
    child_document_id TEXT,        -- the child document that the ingest made (NULL: duplicate or ingest error)
    same_subject INTEGER NOT NULL, -- the judgement of the expansion gate: 1 = the merge would take the child
    relevance REAL,
    quality REAL,
    interpretation TEXT,
    reason TEXT,
    created_at REAL NOT NULL,
    -- v36: the human verdict of a record. A table of v35 gets these columns in the step v36.
    verdict TEXT,                  -- the human verdict: 'same' | 'different' | NULL (not judged)
    verdict_note TEXT,
    verdict_at REAL,
    verdict_by INTEGER             -- the account that gave the verdict in the WebUI
);
CREATE INDEX IF NOT EXISTS idx_same_subject_shadow_kb ON same_subject_shadow(kb_id, created_at);

CREATE TABLE IF NOT EXISTS pair_review_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    decided_at REAL NOT NULL,
    candidate_id TEXT NOT NULL,
    reasons TEXT NOT NULL,
    new_entity TEXT NOT NULL,
    candidate TEXT NOT NULL,
    snapshot_source TEXT NOT NULL,
    outcome TEXT,
    merged INTEGER NOT NULL DEFAULT 0,
    jev_noul REAL,
    jev_model TEXT,
    jev_latency_ms REAL,
    prelabel_engine TEXT,
    prelabel_model TEXT,
    prelabel_noul REAL,
    prelabel_confidence REAL,
    prelabel_status TEXT,
    prelabel_at REAL,
    decisions_noul_context REAL,   -- the Gemini Decisions shadow probability with source text windows (v72)
    rule_version TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (document_id, seq, decided_at, candidate_id)
);
CREATE INDEX IF NOT EXISTS idx_pair_review_items_kb ON pair_review_items(kb_id, created_at);
CREATE TABLE IF NOT EXISTS pair_review_verdicts (
    item_id INTEGER NOT NULL REFERENCES pair_review_items(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('same', 'different', 'unsure')),
    note TEXT,
    blind INTEGER NOT NULL,
    rule_version TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (item_id, account_id)
);
CREATE INDEX IF NOT EXISTS idx_pair_review_verdicts_account ON pair_review_verdicts(account_id);

-- v63: alias correction (ALIAS_CORRECTION_DESIGN.md Section 12.1, Section 15). An open case is a case with the status 'open', 'asked', 'proposed', or 'engine_error:<type>'.
CREATE TABLE IF NOT EXISTS alias_correction_cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    entity_id TEXT NOT NULL,
    alias TEXT NOT NULL,
    norm_alias TEXT NOT NULL,
    alias_present INTEGER NOT NULL CHECK (alias_present IN (0, 1)),
    case_class TEXT NOT NULL CHECK (case_class IN ('name_collision', 'shared_alias', 'version_alias')),
    other_ids TEXT NOT NULL,
    snapshot TEXT,
    evidence TEXT,
    detector_version TEXT NOT NULL,
    rule_version TEXT,
    status TEXT NOT NULL CHECK (status IN ('open', 'asked', 'proposed', 'applied', 'rejected', 'kept', 'stale', 'verify_failed', 'rolled_back') OR substr(status, 1, 13) = 'engine_error:'),
    proposal TEXT CHECK (proposal IS NULL OR proposal IN ('keep', 'keep_ambiguous', 'remove', 'move', 'duplicate', 'unsure', 'admit')),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_alias_correction_cases_open ON alias_correction_cases(kb_id, entity_id, norm_alias) WHERE status IN ('open', 'asked', 'proposed') OR substr(status, 1, 13) = 'engine_error:';
CREATE INDEX IF NOT EXISTS idx_alias_correction_cases_entity ON alias_correction_cases(kb_id, entity_id, norm_alias);
CREATE INDEX IF NOT EXISTS idx_alias_correction_cases_status ON alias_correction_cases(kb_id, status);
CREATE TABLE IF NOT EXISTS alias_correction_sweeps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at REAL NOT NULL,
    finished_at REAL,
    "trigger" TEXT NOT NULL CHECK ("trigger" IN ('schedule', 'admin', 'cli')),
    kb_scope TEXT NOT NULL,
    cases_asked INTEGER NOT NULL DEFAULT 0,
    requests INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    auto_applied INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS alias_correction_queries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL REFERENCES alias_correction_cases(id) ON DELETE CASCADE,
    sweep_id INTEGER REFERENCES alias_correction_sweeps(id) ON DELETE SET NULL,
    engine TEXT NOT NULL,
    model TEXT,
    status TEXT NOT NULL,
    answers TEXT,
    input_tokens INTEGER,
    latency_ms REAL,
    asked_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alias_correction_queries_case ON alias_correction_queries(case_id, asked_at);
CREATE TABLE IF NOT EXISTS alias_correction_verdicts (
    case_id INTEGER NOT NULL REFERENCES alias_correction_cases(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('apply', 'reject', 'unsure', 'confirm')),
    action TEXT CHECK (action IS NULL OR action IN ('remove_alias', 'move_alias', 'exclude_alias', 'admit_alias')),
    target_entity_id TEXT,
    note TEXT CHECK (note IS NULL OR length(note) <= 500),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (case_id, account_id)
);
CREATE INDEX IF NOT EXISTS idx_alias_correction_verdicts_account ON alias_correction_verdicts(account_id);
CREATE TABLE IF NOT EXISTS alias_correction_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL REFERENCES alias_correction_cases(id) ON DELETE CASCADE,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK (action IN ('remove_alias', 'move_alias', 'exclude_alias', 'admit_alias')),
    entity_id TEXT NOT NULL,
    target_entity_id TEXT,
    alias TEXT NOT NULL,
    "before" TEXT NOT NULL,
    "after" TEXT NOT NULL,
    actor TEXT NOT NULL,
    applied_at REAL NOT NULL,
    rolled_back_at REAL,
    rolled_back_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_alias_correction_actions_case ON alias_correction_actions(case_id);
CREATE INDEX IF NOT EXISTS idx_alias_correction_actions_kb ON alias_correction_actions(kb_id, applied_at);
CREATE TABLE IF NOT EXISTS alias_exclusions (
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    entity_id TEXT NOT NULL,
    norm_alias TEXT NOT NULL,
    alias TEXT NOT NULL,
    action_id INTEGER REFERENCES alias_correction_actions(id) ON DELETE SET NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (kb_id, entity_id, norm_alias)
);
CREATE INDEX IF NOT EXISTS idx_alias_exclusions_entity ON alias_exclusions(entity_id);
-- The entity delete trigger of the alias correction is made by the v63 step (_migrate_v63_alias_correction), so that a database with an older form of the trigger gets the current one.

-- [주기 재확인] watch 대상 문서가 재크롤 시 '내용이 바뀌었을 때' 변경 '전' 원문을 시계열로
-- 보존(데이터 보존 협약 — 벤치/순위처럼 변하는 콘텐츠의 추세를 살림). 그래프(엔티티)는
-- 최신 in-place 갱신만 하고, 과거 상태는 여기 원문으로만 남는다(추세는 나중에 스냅샷 종합).
CREATE TABLE IF NOT EXISTS document_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL,     -- 어느 문서의 과거 상태인지
    captured_at REAL,              -- 이 스냅샷(=변경 직전 상태)을 보존한 시각
    content_hash TEXT,             -- 그 시점 본문 해시
    title TEXT,
    raw_text TEXT,                 -- 변경 전 원문(시계열 보존)
    meta TEXT
);
CREATE INDEX IF NOT EXISTS idx_snapshots_doc ON document_snapshots(document_id, captured_at);

-- [Asciidoctor reveal.js 프레젠테이션 AOT 메타데이터 및 캐시 추적]
CREATE TABLE IF NOT EXISTS document_presentations (
    document_id TEXT,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    content_hash TEXT NOT NULL,
    adoc_hash TEXT,
    cache_key TEXT NOT NULL,
    theme TEXT DEFAULT 'night',
    transition TEXT DEFAULT 'slide',
    slide_count INTEGER DEFAULT 0,
    file_path TEXT NOT NULL,
    file_size INTEGER DEFAULT 0,
    status TEXT DEFAULT 'ready',
    error_message TEXT,
    presentation_adoc TEXT,
    authoring_provider TEXT,
    authoring_model TEXT,
    prompt_version TEXT DEFAULT 'pres-v2',
    compose_duration_ms INTEGER DEFAULT 0,
    compile_duration_ms INTEGER DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY(document_id, kb_id),
    FOREIGN KEY(document_id) REFERENCES documents(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_doc_pres_status ON document_presentations(status);
CREATE INDEX IF NOT EXISTS idx_doc_pres_key ON document_presentations(cache_key);

-- FTS5 키워드 인덱스 (엔티티 이름 + 관찰). content 테이블과 분리된 standalone FTS.
CREATE VIRTUAL TABLE IF NOT EXISTS entities_fts USING fts5(
    entity_id UNINDEXED,
    name,
    body
);

-- [소각 툼스톤] 폐기/소각된 오염 문서의 지문(URL/해시)을 초경량 보존하여 재수집 및 재생산 영구 차단.
CREATE TABLE IF NOT EXISTS purged_tombstones (
    id TEXT,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    url TEXT,
    canonical_url TEXT,
    content_hash TEXT,
    reason TEXT NOT NULL,
    purged_at REAL NOT NULL,
    PRIMARY KEY(id, kb_id)
);
CREATE INDEX IF NOT EXISTS idx_tombstones_canon ON purged_tombstones(canonical_url);
CREATE INDEX IF NOT EXISTS idx_tombstones_hash ON purged_tombstones(content_hash);

-- [신디케이션 발행 기록] 테마 간 문서 발행(/syndication/dispatch). v20에서 syndication_accounts·targets·items를 제거했다.
CREATE TABLE IF NOT EXISTS syndication_dispatches (
    id TEXT PRIMARY KEY,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    target_kb_id INTEGER DEFAULT 0,
    document_id TEXT REFERENCES documents(id) ON DELETE CASCADE,
    target_url TEXT,
    mode TEXT NOT NULL DEFAULT 'post',
    status TEXT NOT NULL DEFAULT 'pending',
    remote_ref TEXT,
    payload TEXT,
    error TEXT,
    dispatched_by_user_id INTEGER,
    dispatched_by_account_id INTEGER REFERENCES accounts(id),
    applied_focus TEXT,
    dispatched_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_synd_dispatches_kb ON syndication_dispatches(kb_id, status);

CREATE TABLE IF NOT EXISTS rendition_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    parent_inbox_id INTEGER REFERENCES raw_inbox(id) ON DELETE SET NULL,
    document_id TEXT REFERENCES documents(id) ON DELETE CASCADE,
    template TEXT NOT NULL CHECK (template IN ('concise', 'academic')),
    effort TEXT,
    source TEXT NOT NULL DEFAULT 'web',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('waiting_parent', 'queued', 'running', 'done', 'error', 'failed', 'cancelled')),
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL,
    updated_at REAL NOT NULL,
    completed_at REAL
);
CREATE INDEX IF NOT EXISTS idx_rendition_jobs_kb_status ON rendition_jobs(kb_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_rendition_jobs_parent ON rendition_jobs(parent_inbox_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_rendition_jobs_active_doc_tpl
    ON rendition_jobs(kb_id, document_id, template)
    WHERE document_id IS NOT NULL AND status IN ('queued', 'running');

CREATE TABLE IF NOT EXISTS propositions (
    id TEXT PRIMARY KEY,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    subject_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    predicate TEXT NOT NULL,
    object_entity_id TEXT REFERENCES entities(id) ON DELETE CASCADE,
    literal_text TEXT,
    origin TEXT NOT NULL CHECK (origin IN ('asserted', 'rule_inferred', 'cross_linked')),
    rule_id TEXT,
    provisional INTEGER NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
    valid_from TEXT,
    valid_to TEXT,
    recorded_at REAL NOT NULL,
    superseded_at REAL,
    contradiction_group_id TEXT,
    -- v85: the summary of the worldview of the evidence rows ('real' first, then 'fictional'); NULL = not judged. A 'rule_inferred' proposition gets its value from the inference rule.
    worldview TEXT CHECK (worldview IN ('real', 'fictional')),
    -- v88: provenance of the worldview assignment and cross-document dispute flag.
    worldview_source TEXT CHECK (worldview_source IN ('extracted', 'llm_judged', 'human_curated')),
    worldview_disputed INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_propositions_natural_key
    ON propositions(
        kb_id,
        subject_entity_id,
        predicate,
        COALESCE(object_entity_id, ''),
        COALESCE(literal_text, ''),
        COALESCE(valid_from, ''),
        COALESCE(valid_to, ''),
        origin
    );
CREATE INDEX IF NOT EXISTS idx_propositions_kb_subj
    ON propositions(kb_id, subject_entity_id, superseded_at);
CREATE INDEX IF NOT EXISTS idx_propositions_kb_obj
    ON propositions(kb_id, object_entity_id, superseded_at);
CREATE INDEX IF NOT EXISTS idx_propositions_kb_pred
    ON propositions(kb_id, predicate, origin);
CREATE INDEX IF NOT EXISTS idx_propositions_contradiction
    ON propositions(kb_id, contradiction_group_id)
    WHERE contradiction_group_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS contradiction_groups (
    group_id TEXT PRIMARY KEY,
    kb_id INTEGER NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('conflict', 'schema_mismatch')),
    kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    reason TEXT NOT NULL,
    witness_json TEXT NOT NULL,
    resolution_hint TEXT NOT NULL,
    proposition_count INTEGER NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_contradiction_groups_kb
    ON contradiction_groups(kb_id, category, kind);

CREATE TABLE IF NOT EXISTS contradiction_group_members (
    group_id TEXT NOT NULL,
    proposition_id TEXT NOT NULL,
    kb_id INTEGER NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    step_order INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (group_id, proposition_id)
);
CREATE INDEX IF NOT EXISTS idx_contradiction_group_members_kb
    ON contradiction_group_members(kb_id, group_id);
CREATE INDEX IF NOT EXISTS idx_contradiction_group_members_prop
    ON contradiction_group_members(kb_id, proposition_id);

CREATE TABLE IF NOT EXISTS proposition_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proposition_id TEXT NOT NULL REFERENCES propositions(id) ON DELETE CASCADE,
    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    document_id TEXT REFERENCES documents(id) ON DELETE SET NULL,
    extraction_id INTEGER REFERENCES extractions(id) ON DELETE SET NULL,
    quote TEXT,
    span_start INTEGER,
    span_end INTEGER,
    recorded_at REAL NOT NULL,
    -- v85: the worldview that the document of this row gave to the proposition ('real' | 'fictional'); NULL = not judged.
    worldview TEXT CHECK (worldview IN ('real', 'fictional')),
    -- v88: provenance of the evidence worldview ('extracted' | 'llm_judged' | 'human_curated').
    worldview_source TEXT CHECK (worldview_source IN ('extracted', 'llm_judged', 'human_curated'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_proposition_evidence_dedup
    ON proposition_evidence(
        proposition_id,
        COALESCE(document_id, ''),
        COALESCE(extraction_id, -1),
        COALESCE(span_start, -1),
        COALESCE(span_end, -1),
        COALESCE(quote, '')
    );
CREATE INDEX IF NOT EXISTS idx_proposition_evidence_prop
    ON proposition_evidence(proposition_id);
CREATE INDEX IF NOT EXISTS idx_proposition_evidence_doc
    ON proposition_evidence(kb_id, document_id);

CREATE TABLE IF NOT EXISTS kb_auto_rule_seeds (
    account_id INTEGER NOT NULL REFERENCES kb_auto_rules(account_id) ON DELETE CASCADE,
    entity_type TEXT NOT NULL,
    entity_name TEXT NOT NULL,
    norm_name TEXT NOT NULL,
    aliases TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (account_id, entity_type, norm_name)
);

CREATE TABLE IF NOT EXISTS kb_auto_rule_excluded_kbs (
    account_id INTEGER NOT NULL REFERENCES kb_auto_rules(account_id) ON DELETE CASCADE,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    PRIMARY KEY (account_id, kb_id)
);

CREATE TABLE IF NOT EXISTS kb_auto_contribution_denials (
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    denied_by_account_id INTEGER,
    created_at REAL NOT NULL,
    PRIMARY KEY (kb_id, account_id)
);
CREATE INDEX IF NOT EXISTS idx_kb_auto_contribution_denials_account
    ON kb_auto_contribution_denials(account_id);

CREATE TABLE IF NOT EXISTS kb_cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id INTEGER UNIQUE NOT NULL,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'resolved', 'archived')),
    created_by_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    resolved_at REAL,
    turn_budget_limit INTEGER CHECK (turn_budget_limit IS NULL OR turn_budget_limit >= 0),
    turns_used INTEGER NOT NULL DEFAULT 0 CHECK (turns_used >= 0),
    breaker_state TEXT NOT NULL DEFAULT 'closed' CHECK (breaker_state IN ('closed', 'open')),
    breaker_reason TEXT NOT NULL DEFAULT '',
    breaker_updated_at REAL,
    breaker_updated_by_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_kb_cases_kb ON kb_cases(kb_id, public_id DESC);

CREATE TABLE IF NOT EXISTS case_synthesis_rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id INTEGER UNIQUE NOT NULL,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    case_id INTEGER NOT NULL REFERENCES kb_cases(id) ON DELETE CASCADE,
    round_number INTEGER NOT NULL CHECK (round_number >= 1),
    topic TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'converged', 'superseded')),
    initiated_by_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    initiated_by_agent_id INTEGER REFERENCES agent_identities(id) ON DELETE SET NULL,
    handoff_to_agent_id INTEGER REFERENCES agent_identities(id) ON DELETE SET NULL,
    handoff_note TEXT NOT NULL DEFAULT '',
    summary_entry_id INTEGER REFERENCES scribe_timeline_entries(id) ON DELETE SET NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    converged_at REAL,
    UNIQUE (case_id, round_number)
);
CREATE INDEX IF NOT EXISTS idx_case_synthesis_rounds_case ON case_synthesis_rounds(kb_id, case_id, round_number DESC);

CREATE TABLE IF NOT EXISTS case_synthesis_claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id INTEGER UNIQUE NOT NULL,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    case_id INTEGER NOT NULL REFERENCES kb_cases(id) ON DELETE CASCADE,
    round_id INTEGER NOT NULL REFERENCES case_synthesis_rounds(id) ON DELETE CASCADE,
    author_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    author_agent_id INTEGER REFERENCES agent_identities(id) ON DELETE SET NULL,
    timeline_entry_id INTEGER REFERENCES scribe_timeline_entries(id) ON DELETE SET NULL,
    claim_kind TEXT NOT NULL CHECK (claim_kind IN ('consensus', 'tension', 'hypothesis', 'evidence_link', 'synthesis_summary')),
    stance TEXT NOT NULL DEFAULT 'propose' CHECK (stance IN ('propose', 'support', 'challenge', 'resolve', 'abstain')),
    statement TEXT NOT NULL,
    confidence REAL CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
    target_claim_id INTEGER REFERENCES case_synthesis_claims(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'resolved', 'superseded', 'retracted')),
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_case_synthesis_claims_case ON case_synthesis_claims(kb_id, case_id, round_id, id);

CREATE TABLE IF NOT EXISTS case_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id INTEGER UNIQUE NOT NULL,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    case_id INTEGER REFERENCES kb_cases(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    visibility TEXT NOT NULL CHECK (visibility IN ('public', 'unlisted', 'followers', 'kb')),
    actor_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    actor_agent_id INTEGER REFERENCES agent_identities(id) ON DELETE SET NULL,
    payload_json TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_case_events_kb_id ON case_events(kb_id, id ASC);
CREATE INDEX IF NOT EXISTS idx_case_events_case_id ON case_events(kb_id, case_id, id ASC);

CREATE TABLE IF NOT EXISTS case_event_cursors (
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    case_scope_id INTEGER NOT NULL DEFAULT 0,
    consumer_key TEXT NOT NULL,
    last_acked_event_id INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (kb_id, case_scope_id, consumer_key)
);

CREATE TABLE IF NOT EXISTS case_webhooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id INTEGER UNIQUE NOT NULL,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    created_by_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    url TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    events_json TEXT NOT NULL DEFAULT '["*"]',
    secret_ciphertext BLOB NOT NULL,
    secret_nonce BLOB NOT NULL,
    secret_key_version INTEGER NOT NULL DEFAULT 1,
    secret_fingerprint TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_delivery_at REAL,
    last_status_code INTEGER,
    last_error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_case_webhooks_kb ON case_webhooks(kb_id, active, id);

CREATE TABLE IF NOT EXISTS case_webhook_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id TEXT UNIQUE NOT NULL,
    webhook_id INTEGER NOT NULL REFERENCES case_webhooks(id) ON DELETE CASCADE,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    event_id INTEGER NOT NULL REFERENCES case_events(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'retrying', 'delivered', 'failed', 'ssrf_blocked', 'cancelled')),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    next_attempt_at REAL NOT NULL,
    http_status INTEGER,
    error_code TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    delivered_at REAL,
    UNIQUE (webhook_id, event_id)
);
CREATE INDEX IF NOT EXISTS idx_case_webhook_deliveries_due ON case_webhook_deliveries(status, next_attempt_at, id);
CREATE INDEX IF NOT EXISTS idx_case_webhook_deliveries_wh ON case_webhook_deliveries(webhook_id, id DESC);
""" + "\n" + PROPOSITION_EVIDENCE_DOCUMENT_DELETE_TRIGGER + "\n" + PROPOSITION_EVIDENCE_EXTRACTION_DELETE_TRIGGER + "\n"


def checkpoint_database(src: str | Path, dest: str | Path) -> Path:
    """내부 안전장치용 SQLite checkpoint를 단일 파일로 복제(VACUUM INTO).

    이는 웹 병합 같은 앱 내부 파괴 작업의 근거리 checkpoint일 뿐, data/raw와 복원 절차를 포함하는 운영 backup이 아니다. 운영 backup은 cb-manuscript가 소유한다. `VACUUM INTO`는 WAL을 반영한 트랜잭션 일관 DB snapshot을 만든다.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(src)
    try:
        conn.execute("VACUUM INTO ?", (str(dest),))
    finally:
        conn.close()
    return dest


def reset_graph(conn: sqlite3.Connection, kb_id: int | None = None) -> None:
    """추출 산출물(엔티티/관계/임베딩/추출/제안/FTS)을 비운다 — documents·raw_inbox· artifact 는 보존. 저장된 raw_text 로부터 그래프를 깨끗이 재구축(reextract)할 때 사용.

    문서/원본을 남기므로 재추출의 입력은 그대로다. 파괴적이라 호출 전 백업 권장 (CLI reextract 가 강제). FTS 는 트리거가 아니라 수동 관리라 함께 비운다.
    """
    if kb_id is not None:
        for prop_tbl in ("contradiction_group_members", "contradiction_groups", "proposition_evidence", "propositions"):
            if _table_exists(conn, prop_tbl):
                conn.execute(f"DELETE FROM {prop_tbl} WHERE kb_id=?", (kb_id,))
        for bridge_tbl in ("cross_layer_bridge_suggestions", "cross_layer_bridges"):
            if _table_exists(conn, bridge_tbl):
                conn.execute(f"DELETE FROM {bridge_tbl} WHERE source_kb_id=?", (kb_id,))
        conn.execute(
            "DELETE FROM entities_fts WHERE entity_id IN (SELECT id FROM entities WHERE kb_id=?)",
            (kb_id,),
        )
        for tbl in ("entities", "relations", "embeddings", "extractions", "proposals"):
            conn.execute(f"DELETE FROM {tbl} WHERE kb_id=?", (kb_id,))
    else:
        for prop_tbl in ("contradiction_group_members", "contradiction_groups", "proposition_evidence", "propositions"):
            if _table_exists(conn, prop_tbl):
                conn.execute(f"DELETE FROM {prop_tbl}")
        for bridge_tbl in ("cross_layer_bridge_suggestions", "cross_layer_bridges"):
            if _table_exists(conn, bridge_tbl):
                conn.execute(f"DELETE FROM {bridge_tbl}")
        for tbl in ("entities", "entities_fts", "relations", "embeddings",
                    "extractions", "proposals"):
            conn.execute(f"DELETE FROM {tbl}")
    conn.commit()


def inspect_graph_reset_scope(conn: sqlite3.Connection, kb_id: int) -> dict[str, int]:
    """Return read-only row counts that describe the graph reset scope for one knowledge base."""
    kid = int(kb_id)

    def _count(table: str, where_sql: str, params: tuple[Any, ...]) -> int:
        if not _table_exists(conn, table):
            return 0
        row = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where_sql}", params).fetchone()
        return int(row[0]) if row is not None else 0

    return {
        "entities": _count("entities", "kb_id=?", (kid,)),
        "relations": _count("relations", "kb_id=?", (kid,)),
        "embeddings": _count("embeddings", "kb_id=?", (kid,)),
        "propositions": _count("propositions", "kb_id=?", (kid,)),
        "proposition_evidence": _count("proposition_evidence", "kb_id=?", (kid,)),
        "proposals": _count("proposals", "kb_id=?", (kid,)),
        "outbound_bridges_total": _count("cross_layer_bridges", "source_kb_id=?", (kid,)),
        "outbound_bridges_preserved": _count("cross_layer_bridges", "source_kb_id=? AND origin IN ('manual', 'suggestion_accepted') AND status != 'rejected'", (kid,)),
        "outbound_bridges_ingest": _count("cross_layer_bridges", "source_kb_id=? AND origin='ingest_grounded'", (kid,)),
        "outbound_bridge_suggestions": _count("cross_layer_bridge_suggestions", "source_kb_id=?", (kid,)),
        "inbound_bridges": _count("cross_layer_bridges", "resolved_target_kb_id=? AND status IN ('active', 'stale')", (kid,)),
        "inbound_bridge_suggestions": _count("cross_layer_bridge_suggestions", "target_kb_id=? AND status='pending'", (kid,)),
        "extractions_preserved": _count("extractions", "kb_id=?", (kid,)),
        "renditions_preserved": _count("document_renditions", "kb_id=?", (kid,)),
    }


def reset_graph_only(conn: sqlite3.Connection, kb_id: int) -> dict[str, int]:
    """Delete graph-derived rows for one knowledge base while keeping extractions, documents, renditions, and permalinks."""
    kid = int(kb_id)

    def _delete(table: str, where_sql: str, params: tuple[Any, ...]) -> int:
        if not _table_exists(conn, table):
            return 0
        cur = conn.execute(f"DELETE FROM {table} WHERE {where_sql}", params)
        return cur.rowcount if cur.rowcount > 0 else 0

    _delete("contradiction_group_members", "kb_id=?", (kid,))
    _delete("contradiction_groups", "kb_id=?", (kid,))
    counts: dict[str, int] = {
        "proposition_evidence": _delete("proposition_evidence", "kb_id=?", (kid,)),
        "propositions": _delete("propositions", "kb_id=?", (kid,)),
        "cross_layer_bridge_suggestions": _delete("cross_layer_bridge_suggestions", "source_kb_id=?", (kid,)),
        "cross_layer_bridges": _delete("cross_layer_bridges", "source_kb_id=?", (kid,)),
    }
    if _table_exists(conn, "entities_fts"):
        conn.execute("DELETE FROM entities_fts WHERE entity_id IN (SELECT id FROM entities WHERE kb_id=?)", (kid,))
    for tbl in ("entities", "relations", "embeddings", "proposals"):
        counts[tbl] = _delete(tbl, "kb_id=?", (kid,))

    resolution_logs_cleared = 0
    if _table_exists(conn, "documents"):
        for row in conn.execute("SELECT id, meta FROM documents WHERE kb_id=? AND meta IS NOT NULL AND meta != ''", (kid,)).fetchall():
            doc_id, raw_meta = row[0], row[1]
            try:
                meta_obj = json.loads(raw_meta)
            except (TypeError, ValueError):
                continue
            if isinstance(meta_obj, dict) and "resolution_log" in meta_obj:
                del meta_obj["resolution_log"]
                conn.execute("UPDATE documents SET meta=? WHERE id=? AND kb_id=?", (json.dumps(meta_obj, ensure_ascii=False), doc_id, kid))
                resolution_logs_cleared += 1
    counts["resolution_logs_cleared"] = resolution_logs_cleared
    conn.commit()
    return counts


_TELEMETRY_DATA_DIR: Path | None = None


def set_telemetry_data_dir(data_dir: Path | str | None) -> None:
    """Configure the data directory used for SQLite lock contention telemetry."""
    global _TELEMETRY_DATA_DIR
    _TELEMETRY_DATA_DIR = Path(data_dir).resolve() if data_dir is not None else None


def is_sqlite_locked_error(exc: BaseException) -> bool:
    """Return True when exc is a SQLite locked or busy OperationalError."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def record_sqlite_lock_error(
    exc: BaseException,
    *,
    operation: str,
    data_dir: Path | str | None = None,
    db_name: str = "claire.db",
    wait_ms: int = 0,
    attempts: int = 1,
) -> None:
    """Record a SQLite lock error event into telemetry.db when lock contention occurs."""
    if not is_sqlite_locked_error(exc):
        return
    target_dir = Path(data_dir) if data_dir is not None else _TELEMETRY_DATA_DIR
    if target_dir is None:
        return
    try:
        from .telemetry import record_db_lock_event

        record_db_lock_event(
            target_dir,
            db_name=db_name,
            operation=operation,
            outcome="lock_failed",
            attempts=attempts,
            wait_ms=wait_ms,
            error_message=str(exc),
        )
    except Exception:  # noqa: BLE001
        pass


def run_with_busy_retry(
    fn: Callable[[], T],
    *,
    max_attempts: int = 5,
    base_delay: float = 0.08,
    max_delay: float = 1.0,
    operation: str = "",
    data_dir: Path | str | None = None,
    db_name: str = "claire.db",
) -> T:
    """Run fn and retry with jittered exponential backoff on SQLite locked errors."""
    attempts = max(1, int(max_attempts))
    started = time.perf_counter()
    target_dir = Path(data_dir) if data_dir is not None else _TELEMETRY_DATA_DIR
    op_name = operation or getattr(fn, "__name__", "") or "sqlite_write"
    for attempt in range(attempts):
        try:
            result = fn()
            elapsed_ms = int((time.perf_counter() - started) * 1000.0)
            if target_dir is not None and (attempt > 0 or elapsed_ms >= 500):
                try:
                    from .telemetry import record_db_lock_event

                    record_db_lock_event(
                        target_dir,
                        db_name=db_name,
                        operation=op_name,
                        outcome="retried_ok" if attempt > 0 else "slow_wait",
                        attempts=attempt + 1,
                        wait_ms=elapsed_ms,
                    )
                except Exception:  # noqa: BLE001
                    pass
            return result
        except sqlite3.OperationalError as exc:
            if not is_sqlite_locked_error(exc) or attempt + 1 >= attempts:
                if is_sqlite_locked_error(exc) and target_dir is not None:
                    elapsed_ms = int((time.perf_counter() - started) * 1000.0)
                    record_sqlite_lock_error(
                        exc,
                        operation=op_name,
                        data_dir=target_dir,
                        db_name=db_name,
                        wait_ms=elapsed_ms,
                        attempts=attempt + 1,
                    )
                raise
            delay = min(max_delay, base_delay * (2**attempt))
            time.sleep(delay * (0.5 + random.random() * 0.5))
    raise RuntimeError("unreachable")


def connect(db_path: str | Path) -> sqlite3.Connection:
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=DB_BUSY_TIMEOUT_SEC)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    # 봇 프로세스와 inject API 프로세스가 같은 DB 에 쓰므로 잠금 대기 허용.
    conn.execute(f"PRAGMA busy_timeout={DB_BUSY_TIMEOUT_MS};")
    return conn


# The change watches of this process: for each DB file, one read-only connection that stays open and answers ``PRAGMA data_version``. The oldest watch closes when there are more than this number.
_CHANGE_WATCH_LIMIT = 8
# A watch must not wait for a lock of the file: all callers share one lock, and some of them are on the event loop. After this time the token is None and the caller reads the DB.
_CHANGE_WATCH_TIMEOUT_SEC = 0.25
# Path -> ((device, inode), number of the watch, connection). The number is in the token: ``data_version`` starts again for each new connection, thus the values of two watches of one file are not comparable.
_change_watches: dict[str, tuple[tuple[int, int], int, sqlite3.Connection]] = {}
_change_watch_count = itertools.count(1)
_change_watch_lock = threading.Lock()


def _close_change_watch(key: str) -> None:
    watch = _change_watches.pop(key, None)
    if watch is not None:
        try:
            watch[2].close()
        except sqlite3.Error:
            pass


def db_change_token(db_file: str | Path) -> tuple[int, int, int, int] | None:
    """Return a value that changes when a connection (of this process or of another process) commits a change to the DB file, or when another file takes the place of the DB file. None: the function cannot tell (no file, or the read failed), and the caller must read the DB.

    A cache of DB rows keeps the token that it got before its read of the DB, and reads the DB again when a later token is different or None. The token is the device and the inode of the file, the number of the change watch, and ``PRAGMA data_version`` of that watch: a read-only connection that stays open for the life of the process. When a watch closes (an error, or more than ``_CHANGE_WATCH_LIMIT`` files), the next watch of the file has a new number, thus a token of the old watch is never equal to a token of the new one. ``data_version`` changes only for a commit of another connection that changed the DB, thus a read or an empty transaction does not make a cache read again. The file times are not used: a connection that opens and closes a DB in WAL mode makes a new ``-wal`` file, and a write in the same clock tick can keep the times.

    The cost is one ``stat`` and one PRAGMA (some microseconds), thus a caller can ask for the token at each request.
    """
    path = Path(db_file)
    key = str(path)
    with _change_watch_lock:
        try:
            st = os.stat(path)
        except OSError:
            _close_change_watch(key)
            return None
        ident = (st.st_dev, st.st_ino)
        watch = _change_watches.get(key)
        if watch is not None and watch[0] != ident:
            _close_change_watch(key)
            watch = None
        try:
            if watch is None:
                conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=_CHANGE_WATCH_TIMEOUT_SEC, check_same_thread=False)
                while len(_change_watches) >= _CHANGE_WATCH_LIMIT:
                    _close_change_watch(next(iter(_change_watches)))
                watch = (ident, next(_change_watch_count), conn)
                _change_watches[key] = watch
            row = watch[2].execute("PRAGMA data_version").fetchone()
        except sqlite3.Error:
            _close_change_watch(key)
            return None
        return (ident[0], ident[1], watch[1], int(row[0]))


_GRAPH_KB_COLUMNS = (
    "id",
    "number",
    "label",
    "state",
    "is_personal",
    "is_public",
    "account_id",
    "knowledge_type",
    "effective_knowledge_type",
    "visibility_epoch",
    "worldview_updated_at",
    "updated_at",
)
_GRAPH_ENTITY_COLUMNS = (
    "id",
    "kb_id",
    "type",
    "name",
    "norm_name",
    "aliases",
    "props",
    "observations",
    "sources",
    "provisional",
    "created_at",
    "updated_at",
    "worldview",
    "worldview_source",
)
_GRAPH_RELATION_COLUMNS = (
    "id",
    "kb_id",
    "type",
    "source_id",
    "target_id",
    "props",
    "sources",
    "confidence",
    "provisional",
    "created_at",
    "origin",
    "rule_id",
    "valid_from",
    "valid_to",
    "recorded_at",
    "superseded_at",
    "worldview",
)
_GRAPH_PROPOSITION_COLUMNS = (
    "id",
    "kb_id",
    "subject_entity_id",
    "predicate",
    "object_entity_id",
    "literal_text",
    "origin",
    "rule_id",
    "provisional",
    "confidence",
    "valid_from",
    "valid_to",
    "recorded_at",
    "superseded_at",
    "contradiction_group_id",
    "worldview",
    "worldview_source",
    "worldview_disputed",
)
_GRAPH_PROP_EVIDENCE_COLUMNS = ("id", "proposition_id", "kb_id", "document_id", "worldview", "worldview_source")
_GRAPH_DOCUMENT_COLUMNS = ("id", "kb_id", "hidden", "extraction_status", "status", "deleted")
_GRAPH_DOC_MERGE_COLUMNS = ("id", "kb_id", "kind", "representative_document_id", "compiled_document_id", "split_at")
_GRAPH_DOC_MERGE_STATE_COLUMNS = ("document_id", "kb_id", "merge_id", "role")
_GRAPH_BRIDGE_COLUMNS = (
    "id",
    "source_kb_id",
    "source_entity_id",
    "source_document_id",
    "target_theme_id",
    "target_kb_id",
    "resolved_target_kb_id",
    "resolved_target_entity_id",
    "target_norm_name",
    "target_entity_type",
    "bridge_kind",
    "origin",
    "status",
    "confidence",
    "rationale",
    "created_at",
    "updated_at",
)
_GRAPH_SUBSCRIPTION_COLUMNS = (
    "id",
    "kb_id",
    "target_theme_id",
    "target_kb_id",
    "preferred_kb_id",
    "mode",
    "auto_ground_ingest",
    "created_at",
    "updated_at",
)
_GRAPH_THEME_COLUMNS = ("id", "number", "label", "knowledge_type", "state", "merged_into_theme_id", "canonical_kb_id")
_GRAPH_THEME_KB_COLUMNS = ("theme_id", "kb_id", "excluded")
_GRAPH_THEME_BRIDGE_COLUMNS = (
    "id",
    "source_theme_id",
    "source_norm_name",
    "source_entity_type",
    "target_theme_id",
    "target_kb_id",
    "resolved_target_kb_id",
    "resolved_target_entity_id",
    "target_norm_name",
    "target_entity_type",
    "bridge_kind",
    "origin",
    "status",
    "confidence",
    "rationale",
    "created_at",
    "updated_at",
)
_GRAPH_TOMBSTONE_COLUMNS = ("id", "kb_id")


def _hash_graph_table(
    conn: sqlite3.Connection,
    hasher: Any,
    existing_tables: set[str],
    table: str,
    candidate_cols: tuple[str, ...],
    *,
    filter_col: str | None = None,
    filter_val: Any = None,
    order_cols: tuple[str, ...] = (),
) -> None:
    hasher.update(table.encode("ascii"))
    hasher.update(b"\x00")
    if table not in existing_tables:
        hasher.update(b"<missing>\n")
        return
    present_cols = {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}
    selected = [col for col in candidate_cols if col in present_cols]
    if not selected:
        hasher.update(b"<nocols>\n")
        return
    where_sql = ""
    params: tuple[Any, ...] = ()
    if filter_col is not None and filter_col in present_cols:
        where_sql = f' WHERE "{filter_col}" = ?'
        params = (filter_val,)
    col_sql = ", ".join(f'"{c}"' for c in selected)
    order_present = [f'"{c}" ASC' for c in order_cols if c in present_cols]
    order_sql = f" ORDER BY {', '.join(order_present)}" if order_present else ""
    sql = f'SELECT {col_sql} FROM "{table}"{where_sql}{order_sql}'
    count = 0
    for row in conn.execute(sql, params):
        count += 1
        row_tuple = row if type(row) is tuple else tuple(row)
        hasher.update(repr(row_tuple).encode("utf-8"))
        hasher.update(b"\n")
    hasher.update(f"<count={count}>\n".encode("ascii"))


def graph_content_token_from_conn(
    conn: sqlite3.Connection,
    kb_id: int,
    include_layers: bool = False,
) -> str | None:
    """Return a deterministic fingerprint of all DB state affecting the rendered graph of ``kb_id``.

    Covers entities, relations, propositions, proposition evidence, document visibility/status (not ``seen`` or ``pinned``), document merges, and knowledge base settings/worldview. When ``include_layers`` is True, also covers cross-layer bridges, layer subscriptions, themes, and cross-KB target entities, relations, and document visibility. Returns None if the read fails.
    """
    target_kb_id = int(kb_id)
    layers_flag = bool(include_layers)
    try:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        hasher = hashlib.blake2b(digest_size=16)
        hasher.update(f"kb={target_kb_id};layers={1 if layers_flag else 0}\n".encode("ascii"))
        _hash_graph_table(
            conn,
            hasher,
            tables,
            "knowledge_bases",
            _GRAPH_KB_COLUMNS,
            filter_col=None if layers_flag else "id",
            filter_val=None if layers_flag else target_kb_id,
            order_cols=("id",),
        )
        _hash_graph_table(
            conn,
            hasher,
            tables,
            "entities",
            _GRAPH_ENTITY_COLUMNS,
            filter_col=None if layers_flag else "kb_id",
            filter_val=None if layers_flag else target_kb_id,
            order_cols=("kb_id", "id") if layers_flag else ("id",),
        )
        _hash_graph_table(
            conn,
            hasher,
            tables,
            "relations",
            _GRAPH_RELATION_COLUMNS,
            filter_col=None if layers_flag else "kb_id",
            filter_val=None if layers_flag else target_kb_id,
            order_cols=("kb_id", "id") if layers_flag else ("id",),
        )
        _hash_graph_table(
            conn,
            hasher,
            tables,
            "propositions",
            _GRAPH_PROPOSITION_COLUMNS,
            filter_col="kb_id",
            filter_val=target_kb_id,
            order_cols=("id",),
        )
        _hash_graph_table(
            conn,
            hasher,
            tables,
            "proposition_evidence",
            _GRAPH_PROP_EVIDENCE_COLUMNS,
            filter_col="kb_id",
            filter_val=target_kb_id,
            order_cols=("id", "proposition_id", "document_id"),
        )
        _hash_graph_table(
            conn,
            hasher,
            tables,
            "documents",
            _GRAPH_DOCUMENT_COLUMNS,
            filter_col=None if layers_flag else "kb_id",
            filter_val=None if layers_flag else target_kb_id,
            order_cols=("kb_id", "id") if layers_flag else ("id",),
        )
        _hash_graph_table(
            conn,
            hasher,
            tables,
            "document_merges",
            _GRAPH_DOC_MERGE_COLUMNS,
            filter_col="kb_id",
            filter_val=target_kb_id,
            order_cols=("id",),
        )
        _hash_graph_table(
            conn,
            hasher,
            tables,
            "document_merge_state",
            _GRAPH_DOC_MERGE_STATE_COLUMNS,
            filter_col="kb_id",
            filter_val=target_kb_id,
            order_cols=("document_id",),
        )
        if layers_flag:
            _hash_graph_table(conn, hasher, tables, "cross_layer_bridges", _GRAPH_BRIDGE_COLUMNS, order_cols=("id",))
            _hash_graph_table(
                conn,
                hasher,
                tables,
                "kb_layer_subscriptions",
                _GRAPH_SUBSCRIPTION_COLUMNS,
                filter_col="kb_id",
                filter_val=target_kb_id,
                order_cols=("id",),
            )
            _hash_graph_table(conn, hasher, tables, "themes", _GRAPH_THEME_COLUMNS, order_cols=("id",))
            _hash_graph_table(conn, hasher, tables, "theme_knowledge_bases", _GRAPH_THEME_KB_COLUMNS, order_cols=("theme_id", "kb_id"))
            _hash_graph_table(conn, hasher, tables, "theme_layer_bridges", _GRAPH_THEME_BRIDGE_COLUMNS, order_cols=("id",))
            _hash_graph_table(conn, hasher, tables, "purged_tombstones", _GRAPH_TOMBSTONE_COLUMNS, order_cols=("id",))
        return hasher.hexdigest()
    except sqlite3.Error:
        return None


def graph_content_token(
    db_file: str | Path,
    kb_id: int,
    include_layers: bool = False,
) -> str | None:
    """Open ``db_file`` read-only and return ``graph_content_token_from_conn(conn, kb_id, include_layers=include_layers)``, or None if absent or unreadable."""
    path = Path(db_file)
    try:
        os.stat(path)
    except OSError:
        return None
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro",
            uri=True,
            timeout=DB_BUSY_TIMEOUT_SEC,
        )
        conn.execute("PRAGMA query_only=ON;")
        conn.execute(f"PRAGMA busy_timeout={DB_BUSY_TIMEOUT_MS};")
        return graph_content_token_from_conn(conn, kb_id, include_layers=include_layers)
    except (OSError, sqlite3.Error):
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def theme_graph_content_token_from_conn(
    conn: sqlite3.Connection,
    theme_id: int,
    member_kb_ids: Iterable[int] | None = None,
    *,
    include_layers: bool = False,
) -> str | None:
    """Return a deterministic blake2b fingerprint of all DB state affecting the rendered graph of ``theme_id``.

    Covers the ``themes`` row, ``theme_knowledge_bases`` memberships, and each member KB's ``graph_content_token_from_conn(..., include_layers=False)``. When ``include_layers`` is True, also covers cross-layer portal tables. Returns None if the read fails.
    """
    target_theme_id = int(theme_id)
    layers_flag = bool(include_layers)
    try:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        hasher = hashlib.blake2b(digest_size=16)
        hasher.update(f"theme={target_theme_id};layers={1 if layers_flag else 0}\n".encode("ascii"))
        _hash_graph_table(
            conn,
            hasher,
            tables,
            "themes",
            _GRAPH_THEME_COLUMNS,
            filter_col="id",
            filter_val=target_theme_id,
            order_cols=("id",),
        )
        _hash_graph_table(
            conn,
            hasher,
            tables,
            "theme_knowledge_bases",
            _GRAPH_THEME_KB_COLUMNS,
            filter_col="theme_id",
            filter_val=target_theme_id,
            order_cols=("theme_id", "kb_id"),
        )
        if member_kb_ids is None:
            if "theme_knowledge_bases" in tables:
                rows = conn.execute(
                    "SELECT kb_id FROM theme_knowledge_bases WHERE theme_id = ? ORDER BY kb_id ASC",
                    (target_theme_id,),
                ).fetchall()
                resolved_members = sorted({int(r[0]) for r in rows if r[0] is not None})
            else:
                resolved_members = []
        else:
            resolved_members = sorted({int(kid) for kid in member_kb_ids})
        for member_kb_id in resolved_members:
            member_tok = graph_content_token_from_conn(conn, member_kb_id, include_layers=False)
            if member_tok is None:
                return None
            hasher.update(f"member={member_kb_id}:{member_tok}\n".encode("ascii"))
        if layers_flag:
            _hash_graph_table(conn, hasher, tables, "theme_layer_bridges", _GRAPH_THEME_BRIDGE_COLUMNS, order_cols=("id",))
            _hash_graph_table(conn, hasher, tables, "cross_layer_bridges", _GRAPH_BRIDGE_COLUMNS, order_cols=("id",))
            _hash_graph_table(conn, hasher, tables, "kb_layer_subscriptions", _GRAPH_SUBSCRIPTION_COLUMNS, order_cols=("id",))
            _hash_graph_table(conn, hasher, tables, "themes", _GRAPH_THEME_COLUMNS, order_cols=("id",))
            _hash_graph_table(conn, hasher, tables, "theme_knowledge_bases", _GRAPH_THEME_KB_COLUMNS, order_cols=("theme_id", "kb_id"))
            _hash_graph_table(conn, hasher, tables, "knowledge_bases", _GRAPH_KB_COLUMNS, order_cols=("id",))
            _hash_graph_table(conn, hasher, tables, "entities", _GRAPH_ENTITY_COLUMNS, order_cols=("kb_id", "id"))
            _hash_graph_table(conn, hasher, tables, "relations", _GRAPH_RELATION_COLUMNS, order_cols=("kb_id", "id"))
            _hash_graph_table(conn, hasher, tables, "documents", _GRAPH_DOCUMENT_COLUMNS, order_cols=("kb_id", "id"))
            _hash_graph_table(conn, hasher, tables, "purged_tombstones", _GRAPH_TOMBSTONE_COLUMNS, order_cols=("id",))
        return hasher.hexdigest()
    except sqlite3.Error:
        return None


def theme_graph_content_token(
    db_file: str | Path,
    theme_id: int,
    member_kb_ids: Iterable[int] | None = None,
    *,
    include_layers: bool = False,
) -> str | None:
    """Open ``db_file`` read-only and return ``theme_graph_content_token_from_conn(...)``, or None if absent or unreadable."""
    path = Path(db_file)
    try:
        os.stat(path)
    except OSError:
        return None
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro",
            uri=True,
            timeout=DB_BUSY_TIMEOUT_SEC,
        )
        conn.execute("PRAGMA query_only=ON;")
        conn.execute(f"PRAGMA busy_timeout={DB_BUSY_TIMEOUT_MS};")
        return theme_graph_content_token_from_conn(conn, theme_id, member_kb_ids, include_layers=include_layers)
    except (OSError, sqlite3.Error):
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def connect_existing(
    db_path: str | Path, *, readonly: bool = False
) -> sqlite3.Connection:
    """이미 초기화된 DB를 열되 journal mode나 파일 시스템을 변경하지 않는다.

    API 요청 경로에서 사용한다. ``mode=rw``/``mode=ro``로 누락된 DB를 암묵적으로 만들지 않으며, WAL 설정과 schema migration은 프로세스 시작 시 한 번만 수행한다.
    """

    mode = "ro" if readonly else "rw"
    uri = Path(db_path).resolve().as_uri() + f"?mode={mode}"
    conn = sqlite3.connect(uri, uri=True, timeout=DB_BUSY_TIMEOUT_SEC)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute(f"PRAGMA busy_timeout={DB_BUSY_TIMEOUT_MS};")
    if readonly:
        conn.execute("PRAGMA query_only=ON;")
    return conn


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    """기존 테이블에 컬럼이 없으면 ADD COLUMN(idempotent 마이그레이션).

    `CREATE TABLE IF NOT EXISTS` 는 이미 존재하는 테이블에 새 컬럼을 더하지 못하므로,
    기존 운영 DB(데이터 보존)에 스키마 변경을 안전하게 적용하는 단일 경로.
    """
    if column in _column_names(conn, table):
        return
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    except sqlite3.OperationalError as e:
        # 다중 프로세스(bot/api/refresh/recover)가 동시에 init_db→마이그레이션 시
        # 한쪽만 ALTER 에 성공하고 나머지는 'duplicate column'(TOCTOU). 이미 추가된
        # 것이므로 무시한다 = 멱등. 그 외 오류는 진짜 문제이니 전파.
        if "duplicate column" not in str(e).lower():
            raise


def _migrate(conn: sqlite3.Connection) -> None:
    """버전 무관하게 멱등으로 적용 가능한 컬럼 추가(낮은 버전 DB 업그레이드)."""
    # v4: raw_inbox 자동복구 메타데이터. (컬럼 의존 인덱스는 컬럼 추가 뒤에 생성)
    _ensure_column(conn, "raw_inbox", "attempts", "INTEGER DEFAULT 0")
    _ensure_column(conn, "raw_inbox", "last_attempt", "REAL")
    _ensure_column(conn, "raw_inbox", "next_retry_at", "REAL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_raw_inbox_retry "
                 "ON raw_inbox(status, next_retry_at)")
    # v5: 문서 가독 렌더(detail) — 짧은 summary 와 별개의 '여러 단락' 상세 재구성.
    # 구조화 추출과 독립된 별도 LLM 호출로 채운다(그래프 rebuild 없이 백필 가능).
    _ensure_column(conn, "documents", "detail", "TEXT")
    # v6: 근사 중복 탐지용 MinHash 서명(JSON). content_hash/canonical_url 을 비껴가는
    # "같은 글 다른 입구"(arxiv 버전 접미사 등)를 잡는 3차 dedup 게이트. 백필=dedup-scan.
    _ensure_column(conn, "documents", "minhash", "TEXT")
    # v7: 주기 재확인 + 미열람 표시.
    #  - seen: 문서를 한 번이라도 열어봤는지(0=미열람/unread, 1=봄). 기존 문서는 DEFAULT 1
    #    (='이제부터' 적용 — 과거 적재분은 이미 본 것으로 간주). 신규 적재는 insert 시 0 명시.
    #  - watch_*: 변하는 콘텐츠(벤치/순위 등) 주기 재크롤 대상 여부·주기·이력. enabled NULL=미판단
    #    (LLM 자동판단 전), 0=off, 1=on. interval=재크롤 주기(초). reason='llm:...'|'manual'.
    _ensure_column(conn, "documents", "seen", "INTEGER DEFAULT 1")
    _ensure_column(conn, "documents", "watch_enabled", "INTEGER")
    _ensure_column(conn, "documents", "watch_interval", "REAL")
    _ensure_column(conn, "documents", "last_watched_at", "REAL")
    _ensure_column(conn, "documents", "watch_reason", "TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_watch "
                 "ON documents(watch_enabled, last_watched_at)")
    # v8: 문서 즐겨찾기(좌측 목록 상단 고정) + 숨기기(목록에서만 제외 — 그래프 엔티티/관계는
    # 그대로 유지, 사용자 결정). 둘 다 기본 0(안 켜짐).
    _ensure_column(conn, "documents", "pinned", "INTEGER DEFAULT 0")
    _ensure_column(conn, "documents", "hidden", "INTEGER DEFAULT 0")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_hidden ON documents(hidden)")
    # v9: 세션 scope(owner|readonly) — /webro 로 발급하는 읽기전용 웹 링크(텔레그램에서
    # 클릭해 바로 열리는 링크가 필요하다는 요구; 기존 CLAIRE_READONLY_TOKEN 은 헤더 전용이라
    # URL 링크로 못 씀). 기존 행은 DEFAULT 'owner' 로 자동 채워져 기존 /web 세션 동작 그대로.
    _ensure_column(conn, "auth_sessions", "scope", "TEXT DEFAULT 'owner'")
    # v10: 문서 detail 가독 렌더링 포맷. RD25부터 새 DB의 기본값은 'adoc'이다(본문 형식은 AsciiDoc 하나).
    _ensure_column(conn, "documents", "detail_format", "TEXT DEFAULT 'adoc'")
    # v11: 문서 AOT 사전 컴파일된 HTML (Antora 스타일 사전 렌더링).
    _ensure_column(conn, "documents", "detail_html", "TEXT")
    # v11: 소각 툼스톤 테이블 (오염 문서 재유입 영구 차단).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS purged_tombstones (
            id TEXT PRIMARY KEY,
            url TEXT,
            canonical_url TEXT,
            content_hash TEXT,
            reason TEXT NOT NULL,
            purged_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tombstones_canon ON purged_tombstones(canonical_url)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tombstones_hash ON purged_tombstones(content_hash)")
    # v13: Asciidoctor reveal.js 프레젠테이션 AOT 메타데이터 및 캐시 추적 테이블
    # v14: 프레젠테이션 LLM 저작(Composition) 소스코드 및 메타데이터 지원
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS document_presentations (
            document_id TEXT PRIMARY KEY,
            content_hash TEXT NOT NULL,
            adoc_hash TEXT,
            cache_key TEXT NOT NULL,
            theme TEXT DEFAULT 'night',
            transition TEXT DEFAULT 'slide',
            slide_count INTEGER DEFAULT 0,
            file_path TEXT NOT NULL,
            file_size INTEGER DEFAULT 0,
            status TEXT DEFAULT 'ready',
            error_message TEXT,
            presentation_adoc TEXT,
            authoring_provider TEXT,
            authoring_model TEXT,
            prompt_version TEXT DEFAULT 'pres-v2',
            compose_duration_ms INTEGER DEFAULT 0,
            compile_duration_ms INTEGER DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            FOREIGN KEY(document_id) REFERENCES documents(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_doc_pres_status ON document_presentations(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_doc_pres_key ON document_presentations(cache_key)")
    # v14/v15 컬럼 멱등 마이그레이션
    _ensure_column(conn, "document_presentations", "presentation_adoc", "TEXT")
    _ensure_column(conn, "document_presentations", "adoc_hash", "TEXT")
    _ensure_column(conn, "document_presentations", "authoring_provider", "TEXT")
    _ensure_column(conn, "document_presentations", "authoring_model", "TEXT")
    _ensure_column(conn, "document_presentations", "prompt_version", "TEXT DEFAULT 'pres-v2'")
    _ensure_column(conn, "document_presentations", "compose_duration_ms", "INTEGER DEFAULT 0")

    # v15 / pres-v2: Purge all legacy pre-commit / fallback presentation records and disk files
    _pres_purge_key = "presentation_legacy_purged_v2"
    if _stored_meta_value(conn, _pres_purge_key) != "1":
        table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_presentations'"
        ).fetchone()
        if table_exists is not None:
            try:
                rows = conn.execute(
                    "SELECT file_path FROM document_presentations"
                ).fetchall()
                for r in rows:
                    fp_str = r["file_path"] if r else None
                    if fp_str:
                        fp = Path(fp_str)
                        try:
                            if fp.is_file():
                                fp.unlink(missing_ok=True)
                            adoc_fp = fp.with_suffix(".adoc")
                            if adoc_fp.is_file():
                                adoc_fp.unlink(missing_ok=True)
                        except OSError:
                            pass
                conn.execute("DELETE FROM document_presentations")
            except Exception:
                pass
        try:
            db_row = conn.execute("PRAGMA database_list").fetchone()
            db_file_str = db_row["file"] if db_row else None
            if db_file_str:
                pres_dir = Path(db_file_str).parent / "presentations"
                if pres_dir.is_dir():
                    for f in pres_dir.glob("*.html"):
                        f.unlink(missing_ok=True)
                    for f in pres_dir.glob("*.adoc"):
                        f.unlink(missing_ok=True)
        except Exception:
            pass
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (_pres_purge_key, "1"),
        )
    # v14: knowledge_bases (users and theme_members are retired by v28)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_bases (
            id INTEGER PRIMARY KEY,
            seq INTEGER UNIQUE,
            label TEXT NOT NULL,
            description TEXT DEFAULT '',
            icon TEXT DEFAULT '📁',
            db_path TEXT DEFAULT '',
            is_personal INTEGER DEFAULT 0,
            is_public INTEGER DEFAULT 1,
            default_focus TEXT DEFAULT '',
            fqdn TEXT DEFAULT '',
            ga_measurement_id TEXT DEFAULT '',
            sorcerer TEXT DEFAULT '',
            presentation_enabled INTEGER DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    # v14: ``syndication_dispatches`` comes from ``SCHEMA``. Version 20 removed the other ``syndication_*`` tables.

    # v14: Add kb_id column to all knowledge, queue, and cache tables
    _theme_partitioned_tables = (
        "documents",
        "entities",
        "relations",
        "embeddings",
        "raw_inbox",
        "extractions",
        "proposals",
        "jobs",
        "refresh_queue",
        "expand_queue",
        "document_snapshots",
        "document_presentations",
        "purged_tombstones",
        "syndication_dispatches",
    )
    for tbl in _theme_partitioned_tables:
        _ensure_column(conn, tbl, "kb_id", "INTEGER NOT NULL DEFAULT 0")

    _ensure_column(conn, "syndication_dispatches", "target_kb_id", "INTEGER DEFAULT 0")
    _ensure_column(conn, "syndication_dispatches", "dispatched_by_user_id", "INTEGER")
    _ensure_column(conn, "syndication_dispatches", "dispatched_by_account_id", "INTEGER")
    _ensure_column(conn, "syndication_dispatches", "applied_focus", "TEXT")

    # v14: Insert default theme #0 into knowledge_bases if empty
    conn.execute(
        "INSERT OR IGNORE INTO knowledge_bases (id, seq, label, description, is_personal, is_public, created_at, updated_at) "
        "VALUES (0, 0, '', '', 1, 1, unixepoch(), unixepoch())"
    )

    # v14: Composite indexes with kb_id
    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_kb_hash ON documents(kb_id, content_hash)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_kb_canon ON documents(kb_id, canonical_url)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_kb_watch ON documents(kb_id, watch_enabled, last_watched_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_kb_hidden ON documents(kb_id, hidden)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_entities_kb_norm ON entities(kb_id, norm_name)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_entities_kb_type ON entities(kb_id, type)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_relations_kb_src ON relations(kb_id, source_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_relations_kb_tgt ON relations(kb_id, target_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_embeddings_kb ON embeddings(kb_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_raw_inbox_kb_status ON raw_inbox(kb_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_raw_inbox_kb_retry ON raw_inbox(kb_id, status, next_retry_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_extractions_kb_doc ON extractions(kb_id, document_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_proposals_kb_doc ON proposals(kb_id, document_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_kb_status ON jobs(kb_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_refresh_kb_status ON refresh_queue(kb_id, status)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_refresh_queue_kb_doc ON refresh_queue(kb_id, document_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_expand_kb_status ON expand_queue(kb_id, status)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_expand_queue_kb_doc ON expand_queue(kb_id, document_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_snapshots_kb_doc ON document_snapshots(kb_id, document_id, captured_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_doc_pres_kb_status ON document_presentations(kb_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_doc_pres_kb_key ON document_presentations(kb_id, cache_key)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_doc_pres_kb_doc ON document_presentations(document_id, kb_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tombstones_kb_canon ON purged_tombstones(kb_id, canonical_url)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tombstones_kb_hash ON purged_tombstones(kb_id, content_hash)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_tombstones_kb_id ON purged_tombstones(id, kb_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_synd_dispatches_kb ON syndication_dispatches(kb_id, status)")

    # documents.meta -> focus 자동 마이그레이션 및 레거시 키 영구 소각
    _legacy_key = "dir" + "ective"
    conn.execute(
        f"""
        UPDATE documents
        SET meta = json_set(
            json_remove(meta, '$.{_legacy_key}'),
            '$.focus',
            json_extract(meta, '$.{_legacy_key}')
        )
        WHERE meta IS NOT NULL
          AND json_valid(meta) = 1
          AND json_extract(meta, '$.{_legacy_key}') IS NOT NULL
          AND json_extract(meta, '$.focus') IS NULL
        """
    )
    conn.execute(
        f"""
        UPDATE documents
        SET meta = json_remove(meta, '$.{_legacy_key}')
        WHERE meta IS NOT NULL
          AND json_valid(meta) = 1
          AND json_extract(meta, '$.{_legacy_key}') IS NOT NULL
        """
    )
    for row in conn.execute(
        "SELECT id, meta FROM documents WHERE meta LIKE ?",
        (f'%"{_legacy_key}"%',),
    ).fetchall():
        try:
            m = json.loads(row["meta"] or "{}")
            if _legacy_key in m:
                if "focus" not in m or not m["focus"]:
                    m["focus"] = m[_legacy_key]
                del m[_legacy_key]
                conn.execute(
                    "UPDATE documents SET meta=? WHERE id=?",
                    (json.dumps(m, ensure_ascii=False), row["id"]),
                )
        except Exception:
            pass

    _migrate_v25_server_settings(conn)
    _migrate_v15_accounts(conn)
    _migrate_v16_themes(conn)
    _migrate_v17_federation(conn)
    _migrate_v18_federation_publishing(conn)
    _migrate_v20_syndication_cleanup(conn)
    _migrate_v21_account_feeds(conn)
    _migrate_v22_move_feed_tables(conn)
    _migrate_v23_object_content_digest(conn)
    _migrate_v26_account_entity_language(conn)
    _migrate_v28_shared_kb_schema(conn)
    _migrate_v31_contribution_remote_columns(conn)
    _migrate_v28_credential_scopes(conn)
    _migrate_v28_convert_knowledge_bases(conn)
    _migrate_v29_knowledge_federation(conn)
    _migrate_v30_remote_knowledge_bases(conn)
    _migrate_v31_knowledge_base_actors(conn)
    _migrate_v34_automatic_offers(conn)
    _migrate_v32_offers_and_grants(conn)
    _migrate_v35_expansion_source_names(conn)
    _migrate_v36_shadow_verdict_columns(conn)
    _migrate_v37_personal_source_public(conn)
    _migrate_v38_pair_review_backfill(conn)
    _migrate_v39_embedding_spaces(conn)
    _migrate_v40_oauth_v21(conn)
    _migrate_v40_client_staging(conn)
    _migrate_v41_username_case_and_rename(conn)
    _migrate_v42_account_summary(conn)
    _migrate_v43_permalinks(conn)
    _migrate_v44_username_required(conn)
    _migrate_v45_retire_account_extraction_mode(conn)
    _migrate_v46_preferred_languages(conn)
    _migrate_v47_lab_runs(conn)
    _migrate_v48_anonymous_readonly(conn)
    _migrate_v49_document_quotes_always_permitted(conn)
    _migrate_v50_document_renditions(conn)
    _migrate_v51_document_source_keys(conn)
    _migrate_v52_rendition_objects(conn)
    _migrate_v53_body_readers(conn)
    _migrate_v54_remote_renditions(conn)
    _migrate_v55_plus_ones(conn)
    _migrate_v56_account_plus_ones(conn)
    _migrate_v57_plus_one_tracking(conn)
    _migrate_v58_session_max_expires(conn)
    _migrate_v59_rendition_jobs(conn)
    _migrate_v60_authorized_mcp_clients(conn)
    _migrate_v61_account_time_zone(conn)
    _migrate_v62_log_retention_days(conn)
    _migrate_v63_alias_correction(conn)
    _migrate_v64_oauth_resource_and_hash(conn)
    _migrate_v65_worldview_isolation(conn)
    _migrate_v66_tbox_propositions(conn)
    _migrate_v67_object_withdrawn_at(conn)
    _migrate_v68_relations_unique_index(conn)
    _migrate_v69_personal_kb_label(conn)
    _migrate_v70_document_merge(conn)
    _migrate_v71_cross_layer_bridges(conn)
    _migrate_v72_decisions_shadow(conn)
    _migrate_v73_direct_kb_reference_layers(conn)
    _migrate_v74_global_real_and_theme_bridges(conn)
    _migrate_v75_retire_legacy_hosts(conn)
    _migrate_v76_federated_servers(conn)
    _migrate_v77_federation_reports(conn)
    _migrate_v78_profile_media(conn)
    _migrate_v79_portable_identity(conn)
    _migrate_v80_hashlink_media(conn)
    _migrate_v81_outbox_move(conn)
    _migrate_v82_agent_relation_confidence(conn)
    _migrate_v83_client_judgement_requests(conn)
    _migrate_v84_oauth_client_api(conn)
    _migrate_v85_unit_worldview(conn)
    _migrate_v86_reputation_without_fiction(conn)
    _migrate_v87_signature_per_knowledge_type(conn)
    _migrate_v88_worldview_curation_and_dispute(conn)
    _migrate_v89_session_token_digests(conn)
    _migrate_v90_bilateral_seed_auto_contribution(conn)
    _migrate_v91_hide_collections(conn)
    _migrate_v92_fep22cd_remote_renditions(conn)
    _migrate_v93_public_crawling_settings(conn)
    _migrate_v94_moved_locked(conn)
    _migrate_v95_strip_heatmap_matrix(conn)
    _migrate_v96_contradiction_groups(conn)
    _migrate_v97_account_ui_theme(conn)
    _migrate_v98_account_ui_style(conn)
    _migrate_v99_prose_language_columns(conn)
    if SCHEMA_VERSION >= 100 and _table_exists(conn, "accounts"):
        _migrate_v100_cases_and_scribe_federation(conn)
    if SCHEMA_VERSION >= 101:
        _migrate_v101_agent_plugin_terminology(conn)
    if SCHEMA_VERSION >= 102 and _table_exists(conn, "kb_cases"):
        _migrate_v102_realtime_collab_synthesis_and_guardrails(conn)
    _migrate_v33_knowledge_federation_limits(conn)
    _migrate_judged_counts(conn)
    _purge_markdown_bodies(conn)
    _recompile_stale_detail_html(conn)
    backfill_embedding_models(conn)


# v15에서 account_id를 받는 자격증명 테이블. NULL은 v15 이전 행이며 관리자(1)의 것이다(§8.3).
_V15_CREDENTIAL_TABLES = ("auth_sessions", "oauth_codes", "oauth_tokens", "oauth_auth_requests")


def _check_single_default_theme_per_account(conn: sqlite3.Connection) -> None:
    """``idx_knowledge_bases_account_personal``를 만들 수 없는 상태면 이관 전에 실패한다(C1).

    계정마다 ``is_personal=1`` 테마가 하나여야 한다. 둘 이상이면 어느 쪽이 기본인지 추측하지 않는다.
    """
    account_expr = "COALESCE(account_id, ?)" if "account_id" in _column_names(conn, "knowledge_bases") else "?"
    rows = conn.execute(
        f"SELECT {account_expr} AS acc, GROUP_CONCAT(id) AS ids, COUNT(*) AS n "
        "FROM knowledge_bases WHERE is_personal = 1 GROUP BY acc HAVING COUNT(*) > 1",
        (ADMIN_ACCOUNT_ID,),
    ).fetchall()
    if rows:
        detail = "; ".join(f"account_id={r['acc']} knowledge_bases.id=[{r['ids']}]" for r in rows)
        raise RuntimeError(
            "schema v15 migration stopped: more than one default theme (knowledge_bases.is_personal=1) "
            f"for one account: {detail}. Keep is_personal=1 on exactly one theme per account, "
            "then run the migration again."
        )


def _ensure_id_salt(conn: sqlite3.Connection, now: float) -> bytes:
    """``server_settings.id_salt``가 없을 때만 만든다(hex). 있으면 그대로 읽는다."""
    conn.execute(
        "INSERT OR IGNORE INTO server_settings (key, value, updated_at, updated_by) VALUES ('id_salt', ?, ?, NULL)",
        (generate_id_salt().hex(), now),
    )
    row = conn.execute("SELECT value FROM server_settings WHERE key='id_salt'").fetchone()
    try:
        salt = bytes.fromhex(str(row["value"]))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("server_settings.id_salt is not valid hex") from exc
    if len(salt) != ID_SALT_BYTES:
        raise RuntimeError(f"server_settings.id_salt must be {ID_SALT_BYTES} bytes, got {len(salt)}")
    return salt


def _migrate_v15_accounts(conn: sqlite3.Connection) -> None:
    """v15 (설계 §13.1): 계정, 퇴역 이름, 서버 설정, 테마·자격증명의 계정 귀속. 멱등(A3).

    v14의 ``users`` 테이블은 그대로 두고 쓰지 않는다.
    """
    _check_single_default_theme_per_account(conn)

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id INTEGER UNIQUE NOT NULL,
            username TEXT UNIQUE,
            role TEXT NOT NULL CHECK (role IN ('admin', 'member')),
            status TEXT NOT NULL,
            display_name TEXT NOT NULL DEFAULT '',
            profile_public INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            activated_at REAL,
            delete_after REAL,
            updated_at REAL NOT NULL,
            ui_style TEXT
        )
        """
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_single_admin ON accounts(role) WHERE role = 'admin'"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS username_tombstones (
            username TEXT PRIMARY KEY,
            account_id INTEGER NOT NULL,
            was_public INTEGER NOT NULL DEFAULT 0,
            retired_at REAL NOT NULL,
            released_at REAL,
            released_by INTEGER
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS server_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at REAL NOT NULL,
            updated_by INTEGER
        )
        """
    )

    _ensure_column(conn, "knowledge_bases", "account_id", "INTEGER REFERENCES accounts(id)")
    _ensure_column(conn, "auth_sessions", "account_id", "INTEGER")
    _ensure_column(conn, "auth_sessions", "authenticated_at", "REAL")
    for tbl in ("oauth_codes", "oauth_tokens", "oauth_auth_requests"):
        _ensure_column(conn, tbl, "account_id", "INTEGER")

    now = time.time()
    salt = _ensure_id_salt(conn, now)

    # 관리자 행(id 1)이 없을 때만 만든다. 여러 프로세스가 동시에 이관해도 INSERT OR IGNORE 뒤 검증으로 하나만 남는다.
    conn.execute(
        "INSERT OR IGNORE INTO accounts "
        "(id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) "
        "VALUES (?, ?, NULL, 'admin', 'setup_required', '', 0, ?, ?)",
        (
            ADMIN_ACCOUNT_ID,
            legacy_timestamp_id(
                "accounts", salt=salt, unix_ms=ADMIN_LEGACY_PUBLIC_ID_UNIX_MS, row_id=ADMIN_ACCOUNT_ID
            ),
            now,
            now,
        ),
    )
    admin = conn.execute("SELECT role FROM accounts WHERE id=?", (ADMIN_ACCOUNT_ID,)).fetchone()
    if admin is None or admin["role"] != "admin":
        raise RuntimeError(
            f"schema v15 migration stopped: accounts.id={ADMIN_ACCOUNT_ID} must be the admin account "
            f"(found {dict(admin) if admin is not None else 'no row'})"
        )

    # A row from before version 15 has no owner: the admin owns it. A shared knowledge base (version 28) has no owner by design and has a knowledge type: this step leaves it. Without this condition each start would give it to the admin, and the conversion of version 28 would then replace its founder and its knowledge type.
    if "knowledge_type" in _table_columns(conn, "knowledge_bases"):
        conn.execute("UPDATE knowledge_bases SET account_id=? WHERE account_id IS NULL AND knowledge_type IS NULL", (ADMIN_ACCOUNT_ID,))
    else:
        conn.execute("UPDATE knowledge_bases SET account_id=? WHERE account_id IS NULL", (ADMIN_ACCOUNT_ID,))
    for tbl in _V15_CREDENTIAL_TABLES:
        conn.execute(f"UPDATE {tbl} SET account_id=? WHERE account_id IS NULL", (ADMIN_ACCOUNT_ID,))

    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_knowledge_bases_account_personal ON knowledge_bases(account_id) WHERE is_personal = 1"
    )


def read_id_salt(conn: sqlite3.Connection) -> bytes:
    """``server_settings.id_salt``를 읽는다. 없거나 형식이 틀리면 만들지 않고 실패한다(v15 몫, C1)."""
    row = conn.execute("SELECT value FROM server_settings WHERE key='id_salt'").fetchone()
    if row is None:
        raise RuntimeError("server_settings.id_salt is missing (schema v15 migration not applied)")
    try:
        salt = bytes.fromhex(str(row["value"]))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("server_settings.id_salt is not valid hex") from exc
    if len(salt) != ID_SALT_BYTES:
        raise RuntimeError(f"server_settings.id_salt must be {ID_SALT_BYTES} bytes, got {len(salt)}")
    return salt


def legacy_theme_number_unix_ms(created_at: float | None) -> int:
    """이관 번호의 밀리초. ``created_at``이 0·NULL이어도 번호가 ``2^56`` 이상이 되도록 하한을 둔다(§7.2, Rev. 2.3)."""
    raw_ms = int(float(created_at or 0.0) * 1000)
    return max(raw_ms, ADMIN_LEGACY_PUBLIC_ID_UNIX_MS)


# 이관 번호가 이미 쓰인 경우(같은 밀리초·같은 하위 16비트) 밀리초를 하나씩 올려 보는 최대 횟수.
# id 순서로 처리하므로 같은 DB에서는 다시 실행해도 같은 번호가 나온다(A3).
_LEGACY_THEME_NUMBER_PROBES = 1024


def backfill_theme_numbers(conn: sqlite3.Connection) -> int:
    """``number``가 NULL인 테마에 결정론적 번호를 채운다(§13.2).

    번호는 ``legacy_timestamp_id("themes", unix_ms=max(created_at_ms, ADMIN_LEGACY_PUBLIC_ID_UNIX_MS), row_id=id)``다.
    v16 이관과, 이관 뒤 레거시 경로(``themes.json``·다중 DB 가져오기)로 들어온 행이 함께 쓴다. 채운 행 수를 반환한다. 커밋은 호출자 몫이다.
    """
    rows = conn.execute(
        "SELECT id, created_at FROM knowledge_bases WHERE number IS NULL ORDER BY id"
    ).fetchall()
    if not rows:
        return 0
    salt = read_id_salt(conn)
    for row in rows:
        kb_id = int(row["id"])
        base_ms = legacy_theme_number_unix_ms(row["created_at"])
        number: int | None = None
        for probe in range(_LEGACY_THEME_NUMBER_PROBES):
            candidate = legacy_timestamp_id("themes", salt=salt, unix_ms=base_ms + probe, row_id=kb_id)
            taken = conn.execute("SELECT 1 FROM knowledge_bases WHERE number=?", (candidate,)).fetchone()
            if taken is None:
                number = candidate
                break
        if number is None:
            raise RuntimeError(
                f"schema v16 migration stopped: no free number for knowledge_bases.id={kb_id} "
                f"after {_LEGACY_THEME_NUMBER_PROBES} probes"
            )
        conn.execute("UPDATE knowledge_bases SET number=? WHERE id=? AND number IS NULL", (number, kb_id))
    return len(rows)


def _migrate_v16_themes(conn: sqlite3.Connection) -> None:
    """v16 (설계 §13.2): 테마 번호, 공개 epoch, 테마 고정 임베딩, 공개 디렉터리 카운터. 멱등(A3).

    ``knowledge_bases.fqdn`` 열은 지우지 않는다(A3). 새 쓰기는 ``store.knowledge_base``이 막는다(O5). v16의 ``legacy_hosts`` 테이블은 v75가 지운다.
    """
    _ensure_column(conn, "knowledge_bases", "number", "INTEGER")
    _ensure_column(conn, "knowledge_bases", "visibility_epoch", "INTEGER NOT NULL DEFAULT 1")
    _ensure_column(conn, "knowledge_bases", "embed_provider", "TEXT")
    _ensure_column(conn, "knowledge_bases", "embed_model", "TEXT")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS public_directory_counters (
            account_id INTEGER PRIMARY KEY,
            public_themes INTEGER NOT NULL,
            public_documents INTEGER NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    # UNIQUE 인덱스를 먼저 만들어, 채우는 도중의 중복을 제약이 바로 잡게 한다.
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_knowledge_bases_number ON knowledge_bases(number)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_knowledge_bases_account_number ON knowledge_bases(account_id, number DESC)"
    )
    backfill_theme_numbers(conn)


def _migrate_v17_federation(conn: sqlite3.Connection) -> None:
    """v17 (Fedify sidecar design Section 10.1, unit FP2-1): followers and tombstones. Idempotent, adds tables only (A3).

    The tables ``federation_objects`` and ``federation_outbox`` of the same design section are in version 18. The table of the domain blocks of this version, ``federation_domain_blocks``, is not made here any more: the v76 step makes ``federation_domain_moderation`` in its place and moves the rows of a table that exists.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_followers (
            public_id INTEGER UNIQUE NOT NULL,
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            actor_iri TEXT NOT NULL,
            inbox_iri TEXT NOT NULL,
            shared_inbox_iri TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (account_id, actor_iri)
        )
        """
    )
    # A ``Delete`` or an ``Update`` of a remote actor finds its rows by the actor only.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_followers_actor ON federation_followers(actor_iri)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_tombstones (
            public_id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('actor', 'object')),
            gone_at REAL NOT NULL
        )
        """
    )


def _migrate_v37_personal_source_public(conn: sqlite3.Connection) -> None:
    """v37 schema (SCHEMA_VERSIONING.md "v37"): ``accounts.personal_source_public``. 1: a reader other than the account sees the source (the link "open source") of each document of the personal knowledge base. 1 is the default and the value of each account after the step (owner decision 2026-11-18). 0: only the account sees it; a document with a visible contribution in a shared knowledge base still shows it (the contribution made the source public). Idempotent, adds one column (A3); it runs at each start."""
    if _table_exists(conn, "accounts"):
        _ensure_column(conn, "accounts", "personal_source_public", "INTEGER NOT NULL DEFAULT 1 CHECK (personal_source_public IN (0, 1))")


def _migrate_v26_account_entity_language(conn: sqlite3.Connection) -> None:
    """v26: the entity language of an account (ontology.label_language). NULL means the stored main labels. Idempotent, adds one nullable column (A3). ``AccountStore.update_entity_language`` validates the value."""
    _ensure_column(conn, "accounts", "entity_language", "TEXT")




def _migrate_v18_federation_publishing(conn: sqlite3.Connection) -> None:
    """v18 (Fedify sidecar design Section 10.1, unit FP3-1): published objects and the transactional outbox. Idempotent, adds tables only (A3).

    ``federation_outbox.account_id`` has no default and no foreign key: a ``delete_actor`` task must stay after the purge of its account.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_objects (
            public_id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            document_id TEXT NOT NULL,
            published_by_account_id INTEGER NOT NULL REFERENCES accounts(id),
            published_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE (kb_id, document_id)
        )
        """
    )
    # The outbox collection of an actor reads its objects in the order of the number.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_objects_account ON federation_objects(account_id, public_id)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('create', 'update', 'delete', 'update_actor', 'delete_actor')),
            object_public_id INTEGER,
            status TEXT NOT NULL CHECK (status IN ('pending', 'handed_off', 'rejected')),
            lease_until REAL,
            error_code TEXT,
            created_at REAL NOT NULL,
            handed_off_at REAL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_outbox_ready ON federation_outbox(status, id)")


# v20 (FEDERATION_REMOTE_READING_DESIGN.md Section 4.3, P5): the theme-scoped ``syndication_*`` tables without product use. Drop order: a child table before its parent.
_V20_DROPPED_SYNDICATION_TABLES = ("syndication_items", "syndication_targets", "syndication_accounts")
_V20_DROPPED_SYNDICATION_INDEXES = ("idx_synd_items_theme_collected", "idx_synd_items_theme_canon", "idx_synd_items_theme_doc")
# The columns of ``syndication_dispatches`` from version 20. The rebuild copies these columns. It removes ``item_id`` and ``account_id``.
_SYNDICATION_DISPATCH_COLUMNS = (
    "id", "kb_id", "target_kb_id", "document_id", "target_url", "mode", "status", "remote_ref", "payload", "error",
    "dispatched_by_user_id", "dispatched_by_account_id", "applied_focus", "dispatched_at", "created_at", "updated_at",
)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


V20_RETIRED_SYNDICATION_TABLES = tuple(f"{t}_retired_v20" for t in _V20_DROPPED_SYNDICATION_TABLES)


def _retire_v20_filled_tables(conn: sqlite3.Connection) -> list[str]:
    """Rename each table that v20 drops and that has rows to ``<name>_retired_v20``. Returns the renamed tables.

    An operator of the server does not manage the database directly. Thus the migration never stops the start and never deletes rows: a filled table is kept under a new name, and theme deletion and account purge delete its rows by ``kb_id`` (FEDERATION_REMOTE_READING_DESIGN.md Section 4.3).
    """
    retired = []
    for table in _V20_DROPPED_SYNDICATION_TABLES:
        if not _table_exists(conn, table):
            continue
        count = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        if count and not _table_exists(conn, f"{table}_retired_v20"):
            conn.execute(f"ALTER TABLE {table} RENAME TO {table}_retired_v20")
            retired.append(f"{table} ({count} rows)")
    return retired


def _migrate_v20_syndication_cleanup(conn: sqlite3.Connection) -> None:
    """v20 (FEDERATION_REMOTE_READING_DESIGN.md Section 4.3, P5): drop ``syndication_items``, ``syndication_targets``, and ``syndication_accounts``, and rebuild ``syndication_dispatches`` without ``item_id`` and ``account_id``. Idempotent.

    The rebuild copies all dispatch rows with the same IDs and values (A3), also rows of a theme that was deleted without purge. Thus the foreign key check is off during the rebuild (SQLite procedure for a table change). A dropped table that has rows is not dropped: ``_retire_v20_filled_tables`` keeps it under a new name.
    """
    rebuild = bool({"item_id", "account_id"} & _column_names(conn, "syndication_dispatches"))
    foreign_keys_on = bool(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    if rebuild and foreign_keys_on:
        # The PRAGMA has no effect in a transaction. The earlier steps are idempotent, thus their commit here is safe.
        if conn.in_transaction:
            conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("SAVEPOINT v20_syndication_cleanup")
        try:
            if rebuild:
                conn.execute("DROP TABLE IF EXISTS syndication_dispatches_v20")
                conn.execute(
                    """
                    CREATE TABLE syndication_dispatches_v20 (
                        id TEXT PRIMARY KEY,
                        kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
                        target_kb_id INTEGER DEFAULT 0,
                        document_id TEXT REFERENCES documents(id) ON DELETE CASCADE,
                        target_url TEXT,
                        mode TEXT NOT NULL DEFAULT 'post',
                        status TEXT NOT NULL DEFAULT 'pending',
                        remote_ref TEXT,
                        payload TEXT,
                        error TEXT,
                        dispatched_by_user_id INTEGER,
                        dispatched_by_account_id INTEGER REFERENCES accounts(id),
                        applied_focus TEXT,
                        dispatched_at REAL,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                columns = ", ".join(_SYNDICATION_DISPATCH_COLUMNS)
                conn.execute(f"INSERT INTO syndication_dispatches_v20 ({columns}) SELECT {columns} FROM syndication_dispatches")
                conn.execute("DROP TABLE syndication_dispatches")
                conn.execute("ALTER TABLE syndication_dispatches_v20 RENAME TO syndication_dispatches")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_synd_dispatches_kb ON syndication_dispatches(kb_id, status)")
            retired = _retire_v20_filled_tables(conn)
            for index in _V20_DROPPED_SYNDICATION_INDEXES:
                conn.execute(f"DROP INDEX IF EXISTS {index}")
            for table in _V20_DROPPED_SYNDICATION_TABLES:
                conn.execute(f"DROP TABLE IF EXISTS {table}")
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT v20_syndication_cleanup")
            conn.execute("RELEASE SAVEPOINT v20_syndication_cleanup")
            raise
        conn.execute("RELEASE SAVEPOINT v20_syndication_cleanup")
        if retired:
            logger.warning("schema v20: kept filled syndication tables under a retired name: %s", ", ".join(retired))
    finally:
        if rebuild and foreign_keys_on:
            conn.execute("PRAGMA foreign_keys = ON")


MARKDOWN_BODIES_PURGED_KEY = "markdown_bodies_purged"


def _purge_markdown_bodies(conn: sqlite3.Connection) -> None:
    """RD25 (docs/design/MARKDOWN_RETIREMENT_DESIGN.md): delete the Markdown bodies once, at the first start of this version. No conversion: the owner decided that all bodies are AsciiDoc.

    A Markdown body (``detail_format`` is ``md`` or ``markdown``) loses ``detail`` and ``detail_html`` and gets ``detail_format`` = ``adoc``. The document, its raw text, its extraction, and its graph stay. The existing path for missing bodies (``claire backfill-detail``) writes an AsciiDoc body again. The key ``markdown_bodies_purged`` in ``meta`` makes the step run one time only.
    """
    done = conn.execute("SELECT value FROM meta WHERE key=?", (MARKDOWN_BODIES_PURGED_KEY,)).fetchone()
    if done is not None:
        return
    if "detail_format" in _column_names(conn, "documents"):
        cur = conn.execute(
            "UPDATE documents SET detail=NULL, detail_html=NULL, detail_format='adoc' "
            "WHERE lower(trim(coalesce(detail_format, ''))) IN ('md', 'markdown') AND detail IS NOT NULL AND trim(detail) != ''"
        )
        if cur.rowcount:
            logging.getLogger(__name__).warning("RD25: deleted %d Markdown bodies; backfill-detail writes them again in AsciiDoc", cur.rowcount)
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (MARKDOWN_BODIES_PURGED_KEY, str(int(time.time()))))


RENDERER_REVISION_KEY = "aot_renderer_revision"


def _recompile_stale_detail_html(conn: sqlite3.Connection) -> None:
    """Render ``detail_html`` of all stored bodies again when the renderer revision differs from ``meta``."""
    from ..core.ports import get_document_renderer

    renderer = get_document_renderer()
    renderer_revision = renderer.renderer_revision

    row = conn.execute("SELECT value FROM meta WHERE key=?", (RENDERER_REVISION_KEY,)).fetchone()
    if row is not None and str(row[0]) == str(renderer_revision):
        return
    rows = conn.execute("SELECT rowid, detail FROM documents WHERE detail IS NOT NULL AND trim(detail) != ''").fetchall()
    for r in rows:
        conn.execute("UPDATE documents SET detail_html=? WHERE rowid=?", (renderer.render_to_html(r[1]), r[0]))
    if _table_exists(conn, "document_renditions"):
        # The bodies of the renditions that are not the 대표 정리본 (v50).
        for r in conn.execute("SELECT rowid, detail FROM document_renditions WHERE detail IS NOT NULL AND trim(detail) != ''").fetchall():
            conn.execute("UPDATE document_renditions SET detail_html=? WHERE rowid=?", (renderer.render_to_html(r[1]), r[0]))
    if rows:
        logging.getLogger(__name__).info("AOT renderer revision %s: rendered %d bodies again", renderer_revision, len(rows))
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (RENDERER_REVISION_KEY, str(renderer_revision)))


def _migrate_v21_account_feeds(conn: sqlite3.Connection) -> None:
    """v21 (unit FP4-F1) made the feed tables in ``claire.db``. Version 22 moves them to ``client.db`` (DATA_STORE_LAYOUT_DESIGN.md Section 3.2, RD27), so this step makes nothing now. A database of version 21 still has the tables; ``_migrate_v22_move_feed_tables`` moves them."""


_FEED_TABLES_MOVED = ("feed_subscriptions", "feed_items")
_FEED_INDEXES_MOVED = ("idx_feed_subscriptions_next_poll", "idx_feed_items_account")


def _main_file(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list").fetchall():
        if row[1] == "main" and row[2]:
            return Path(row[2])
    return None


# v28 (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 11.2, unit CT-1): shared knowledge bases, collaboration, and themes as collections.
_V28_KB_COLUMNS = (
    ("created_by_account_id", "INTEGER"),
    ("join_policy", "TEXT NOT NULL DEFAULT 'approval'"),
    ("state", "TEXT NOT NULL DEFAULT 'active'"),
    ("archived_at", "REAL"),
    ("knowledge_type", "TEXT CHECK (knowledge_type IN ('real', 'fictional'))"),
    ("seed_entities", "TEXT NOT NULL DEFAULT '[]'"),
    ("forked_from_kb_id", "INTEGER"),
    ("forked_at", "REAL"),
)
_V28_RETIRED_TABLES = ("theme_members", "users")  # theme_members refers to users: drop it first
_V28_TABLES = """
CREATE TABLE IF NOT EXISTS kb_memberships (
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    public_id INTEGER UNIQUE NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('member', 'collaborator', 'moderator')),
    state TEXT NOT NULL CHECK (state IN ('pending', 'active', 'banned')),
    requested_at REAL NOT NULL,
    decided_at REAL,
    decided_by_account_id INTEGER,
    PRIMARY KEY (kb_id, account_id)
);
CREATE INDEX IF NOT EXISTS idx_kb_memberships_account ON kb_memberships(account_id, state);

CREATE TABLE IF NOT EXISTS kb_contributions (
    public_id INTEGER PRIMARY KEY,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    document_id TEXT,
    origin TEXT NOT NULL CHECK (origin IN ('direct', 'bulk', 'auto', 'curation', 'fork', 'migration')),
    contributor_account_id INTEGER,
    curator_account_id INTEGER,
    source_kb_id INTEGER,
    source_document_id TEXT,
    root_kb_id INTEGER,
    root_document_id TEXT,
    submission_item_id INTEGER,
    state TEXT NOT NULL CHECK (state IN ('pending', 'merging', 'visible', 'hidden', 'failed', 'rejected', 'removed')),
    decision_reason TEXT NOT NULL DEFAULT '',
    approved_at REAL,
    approved_by_account_id INTEGER,
    updates_frozen INTEGER NOT NULL DEFAULT 0,
    revised_at REAL,
    decided_at REAL,
    contributed_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (kb_id, document_id)
);
CREATE INDEX IF NOT EXISTS idx_kb_contributions_kb ON kb_contributions(kb_id, state, public_id);
CREATE INDEX IF NOT EXISTS idx_kb_contributions_contributor ON kb_contributions(contributor_account_id, decided_at);
CREATE INDEX IF NOT EXISTS idx_kb_contributions_root ON kb_contributions(root_document_id, kb_id);
CREATE INDEX IF NOT EXISTS idx_kb_contributions_item ON kb_contributions(submission_item_id);

CREATE TABLE IF NOT EXISTS kb_contribution_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    contribution_public_id INTEGER NOT NULL REFERENCES kb_contributions(public_id) ON DELETE CASCADE,
    previous_document_id TEXT,
    document_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('merging', 'done', 'failed')),
    created_at REAL NOT NULL,
    completed_at REAL
);

CREATE TABLE IF NOT EXISTS kb_submissions (
    public_id INTEGER PRIMARY KEY,
    account_id INTEGER,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS kb_submission_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_public_id INTEGER NOT NULL REFERENCES kb_submissions(public_id) ON DELETE CASCADE,
    source_document_id TEXT NOT NULL,
    theme_id INTEGER,
    routed_by TEXT NOT NULL CHECK (routed_by IN ('server', 'account')),
    match_score REAL,
    target_kb_ids TEXT NOT NULL DEFAULT '[]',
    skipped TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_kb_submission_items_submission ON kb_submission_items(submission_public_id);

CREATE TABLE IF NOT EXISTS kb_auto_rules (
    account_id INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    state TEXT NOT NULL CHECK (state IN ('active', 'paused')),
    to_memberships INTEGER NOT NULL DEFAULT 0,
    to_mutual INTEGER NOT NULL DEFAULT 0,
    include_uploads INTEGER NOT NULL DEFAULT 0,
    activated_at REAL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS kb_auto_rule_themes (
    account_id INTEGER NOT NULL REFERENCES kb_auto_rules(account_id) ON DELETE CASCADE,
    theme_id INTEGER NOT NULL,
    PRIMARY KEY (account_id, theme_id)
);

CREATE TABLE IF NOT EXISTS kb_contribution_blocks (
    document_id TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS kb_mutual_collaborations (
    account_low INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    account_high INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    requested_by_account_id INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending', 'active')),
    created_at REAL NOT NULL,
    decided_at REAL,
    PRIMARY KEY (account_low, account_high),
    CHECK (account_low < account_high)
);

CREATE TABLE IF NOT EXISTS kb_moderation_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    actor_account_id INTEGER,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_kb_moderation_log_kb ON kb_moderation_log(kb_id, id);

CREATE TABLE IF NOT EXISTS account_reputation (
    account_id INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    level TEXT NOT NULL CHECK (level IN ('good', 'limited', 'low')),
    approval_rate REAL,
    decisions INTEGER NOT NULL,
    computed_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS themes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number INTEGER UNIQUE NOT NULL,
    label TEXT NOT NULL,
    label_locked INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    knowledge_type TEXT NOT NULL CHECK (knowledge_type IN ('real', 'fictional')),
    state TEXT NOT NULL CHECK (state IN ('active', 'empty', 'merged')),
    merged_into_theme_id INTEGER REFERENCES themes(id),
    top_entities TEXT NOT NULL DEFAULT '[]',
    signature TEXT NOT NULL DEFAULT '[]',
    last_activity_at REAL,
    computed_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS theme_knowledge_bases (
    theme_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    source TEXT NOT NULL CHECK (source IN ('computed', 'admin', 'created', 'fork')),
    score REAL,
    pinned INTEGER NOT NULL DEFAULT 0,
    excluded INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (theme_id, kb_id)
);
CREATE INDEX IF NOT EXISTS idx_theme_knowledge_bases_kb ON theme_knowledge_bases(kb_id);

CREATE TABLE IF NOT EXISTS kb_signatures (
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    knowledge_type TEXT NOT NULL CHECK (knowledge_type IN ('real', 'fictional')),
    embed_model TEXT NOT NULL DEFAULT '',
    entities TEXT NOT NULL,
    centroid BLOB,
    visible_documents INTEGER NOT NULL,
    computed_at REAL NOT NULL,
    PRIMARY KEY (kb_id, knowledge_type)
);

CREATE TABLE IF NOT EXISTS kb_document_matches (
    document_id TEXT PRIMARY KEY,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    theme_id INTEGER,
    knowledge_type TEXT,
    score REAL,
    computed_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_kb_document_matches_kb ON kb_document_matches(kb_id, knowledge_type);
"""


def _migrate_v28_shared_kb_schema(conn: sqlite3.Connection) -> None:
    """v28 schema (Section 11.2, 11.4): new columns of ``knowledge_bases``, the collaboration and theme tables, and the retired tables. Idempotent (A3); it runs at each start.

    A retired table without rows is dropped. A retired table with rows becomes ``<name>_retired_v28`` and the log gets a warning: no row is lost and the start continues (operator rule). The conversion of the knowledge bases is a separate step.
    """
    if _table_exists(conn, "knowledge_bases"):
        for column, decl in _V28_KB_COLUMNS:
            _ensure_column(conn, "knowledge_bases", column, decl)
    for statement in _V28_TABLES.split(";"):
        if statement.strip():
            conn.execute(statement)
    for table in _V28_RETIRED_TABLES:
        if not _table_exists(conn, table):
            continue
        rows = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        if not rows:
            conn.execute(f'DROP TABLE "{table}"')
            continue
        retired = f"{table}_retired_v28"
        if _table_exists(conn, retired):
            logger.warning("schema v28: table %s has %d row(s) and %s exists; the table stays", table, rows, retired)
            continue
        conn.execute(f'ALTER TABLE "{table}" RENAME TO "{retired}"')
        logger.warning("schema v28: table %s had %d row(s); it is kept as %s", table, rows, retired)


# v29: the table of the known servers before version 76, and the columns that it has. Only the steps v29 and v76 use them.
_V29_KNOWN_SERVERS_TABLE = "kf_known_servers"
_V29_KNOWN_SERVER_COLUMNS = ("domain", "source", "added_by", "created_at", "last_contact_at", "server_actor_iri", "software_name", "software_version", "shared_kb_count", "last_read_at", "read_lease_until", "error_count", "last_error", "last_error_at")


def _migrate_v29_knowledge_federation(conn: sqlite3.Connection) -> None:
    """v29 schema (KNOWLEDGE_FEDERATION_DESIGN.md Sections 6.2 and 13, unit KF1): the known servers and the inbox journal of the federation of shared knowledge. Idempotent (A3); it runs at each start.

    The store module ``federation.knowledge.journal`` owns the table ``kf_inbox_journal``. The step makes it when it is not there; it changes no row. The table of the known servers of this version, ``kf_known_servers``, is not made here any more: the v76 step makes ``federation_known_servers`` (``federation.known_servers``) and gives a table of the old name the new name.

    A table with the name but without a column that the code reads (for example from a development build) is not deleted: it becomes ``<name>_retired_v29`` (or ``_retired_v29_<n>`` when that name is used), its indexes are dropped so that the new table can have them, the log gets a warning, and the start continues (operator rule). This rule applies to a ``kf_known_servers`` that exists too, before the v76 step reads it.
    """
    from ..federation.knowledge import journal

    _retire_table_of_other_form(conn, _V29_KNOWN_SERVERS_TABLE, _V29_KNOWN_SERVER_COLUMNS, version=29)
    _retire_table_of_other_form(conn, journal.TABLE, journal.COLUMNS, version=29)
    journal.ensure_schema(conn)


def _retire_table_of_other_form(conn: sqlite3.Connection, table: str, columns: tuple[str, ...], *, version: int) -> None:
    """Give a table that does not have each column of ``columns`` the name ``<table>_retired_v<version>`` (or ``_retired_v<version>_<n>`` when that name is used). Its rows stay, its indexes are dropped so that the new table can have them, and the log gets a warning. A table that is not there, or that has the columns, does not change."""
    if not _table_exists(conn, table) or set(columns) <= _column_names(conn, table):
        return
    retired = f"{table}_retired_v{version}"
    suffix = 2
    while _table_exists(conn, retired):
        retired = f"{table}_retired_v{version}_{suffix}"
        suffix += 1
    for (index,) in conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (table,)).fetchall():
        conn.execute(f'DROP INDEX "{index}"')
    conn.execute(f'ALTER TABLE "{table}" RENAME TO "{retired}"')
    logger.warning("schema v%d: table %s did not have the expected columns; it is kept as %s", version, table, retired)


def _migrate_v30_remote_knowledge_bases(conn: sqlite3.Connection) -> None:
    """v30 schema (KNOWLEDGE_FEDERATION_DESIGN.md Sections 8.1 and 8.2, unit KF2): the store of remote knowledge bases, the state of the reads of the ``/kb`` collections, and the memberships of remote knowledge bases in local themes. Idempotent (A3); it runs at each start.

    The store modules own their tables: ``knowledge_federation.remote_kbs`` (``kf_remote_knowledge_bases``, ``kf_remote_kb_reads``) and ``store.themes`` (``theme_remote_knowledge_bases``). The step makes tables that are not there; it changes no row. A table of another form is kept with a new name, as in the step v29, and the start continues (operator rule).
    """
    from ..federation.knowledge import remote_kbs
    from . import themes as themes_store

    for table, columns in {**remote_kbs.TABLES, themes_store.REMOTE_MEMBER_TABLE: themes_store.REMOTE_MEMBER_COLUMNS}.items():
        _retire_table_of_other_form(conn, table, columns, version=30)
    remote_kbs.ensure_schema(conn)
    themes_store.ensure_remote_member_schema(conn)


def _migrate_judged_counts(conn: sqlite3.Connection) -> None:
    """The table ``kb_judged_counts`` of ``store.themes``: the count of visible documents of each knowledge base at the last judgement run (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 8.2 rule 10). Idempotent; it runs at each start. The step makes the table when it is not there and changes no row; the next judgement run fills it. It needs no new schema version."""
    from . import themes as themes_store

    themes_store.ensure_judged_count_schema(conn)


def _migrate_v31_contribution_remote_columns(conn: sqlite3.Connection) -> None:
    """v31 schema, part 1 (KNOWLEDGE_FEDERATION_DESIGN.md Sections 10.1 and 10.3, unit KF3): the columns of ``kb_contributions`` for a copy of a document of another server (the remote source, root, and credit; the removal at the origin). Idempotent (A3); it runs at each start, after the step that makes the table and before each step that reads a contribution. It adds columns that are not there and changes no row (``store.kb_collab`` owns the table)."""
    from . import kb_collab

    kb_collab.ensure_remote_columns(conn)


def _migrate_v31_knowledge_base_actors(conn: sqlite3.Connection) -> None:
    """v31 schema, part 2 (KNOWLEDGE_FEDERATION_DESIGN.md Sections 9.2, 9.3, and 11, unit KF3): the followers and the state of the knowledge base actors, the outbox of the knowledge federation with the follows of this server, and the reads of documents of another server. Idempotent (A3); it runs at each start.

    The store modules own their tables: ``knowledge_federation.actors``, ``knowledge_federation.outbox``, and ``knowledge_federation.remote_documents``. The step makes tables that are not there; it changes no row. A table of another form is kept with a new name, as in the step v29, and the start continues (operator rule).
    """
    from ..federation.knowledge import actors, outbox, remote_documents

    for module in (actors, outbox, remote_documents):
        for table, columns in module.TABLES.items():
            _retire_table_of_other_form(conn, table, columns, version=31)
        module.ensure_schema(conn)


def _migrate_v32_offers_and_grants(conn: sqlite3.Connection) -> None:
    """v32 schema (KNOWLEDGE_FEDERATION_DESIGN.md Sections 12.1 and 12.2, unit KF4): the offers of contributions across servers (the ones that go out and the ones that come in) and the grants of the role ``collaborator`` (the ones that this server gave and the ones that its accounts got). Idempotent (A3); it runs at each start.

    The store modules own their tables: ``knowledge_federation.offers`` and ``knowledge_federation.grants``. The step makes tables that are not there; it changes no row. A table of another form is kept with a new name, as in the step v29, and the start continues (operator rule).
    """
    from ..federation.knowledge import grants, offers

    for module in (offers, grants):
        for table, columns in module.TABLES.items():
            _retire_table_of_other_form(conn, table, columns, version=32)
        module.ensure_schema(conn)


def _migrate_v34_automatic_offers(conn: sqlite3.Connection) -> None:
    """v34 schema (KNOWLEDGE_FEDERATION_DESIGN.md Section 12.3, unit KF5): ``kf_outbound_offers`` gets the column ``automatic`` (an offer that the automatic rule of the account sent). Idempotent (A3); it runs at each start, before the step v32, so that the step v32 finds the columns that the code reads and keeps the table. A row of version 32 or 33 gets 0. When the table is not there, the step v32 makes it with the column. It changes no other row; ``knowledge_federation.offers`` owns the table."""
    from ..federation.knowledge import offers

    if _table_exists(conn, "kf_outbound_offers"):
        offers.ensure_automatic_column(conn)


def _migrate_v35_expansion_source_names(conn: sqlite3.Connection) -> None:
    """v35 schema (GLOSSARY.md, link expansion terms): the source names of link expansion in ``raw_inbox.source``. ``onehop:<parent id>`` becomes ``expand:<parent id>``, and ``telegram-expand`` becomes ``expand-proposal``. Idempotent (A3); it runs at each start. The table ``same_subject_shadow`` comes from the schema script."""
    if not _table_exists(conn, "raw_inbox") or "source" not in _column_names(conn, "raw_inbox"):
        return
    renamed = conn.execute(
        "UPDATE raw_inbox SET source = 'expand:' || substr(source, 8) WHERE source LIKE 'onehop:%'"
    ).rowcount
    renamed += conn.execute(
        "UPDATE raw_inbox SET source = 'expand-proposal' WHERE source = 'telegram-expand'"
    ).rowcount
    if renamed:
        conn.commit()
        logger.info("schema v35: %d raw_inbox rows got the new source names of link expansion", renamed)


def _migrate_v38_pair_review_backfill(conn: sqlite3.Connection) -> None:
    if not _table_exists(conn, "pair_review_items") or not _table_exists(conn, "documents"):
        return
    if conn.execute("SELECT 1 FROM meta WHERE key=?", (PAIR_REVIEW_BACKFILL_KEY,)).fetchone():
        return
    from . import pair_review

    added = pair_review.backfill_from_records(conn)
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (PAIR_REVIEW_BACKFILL_KEY, str(added)))


def _migrate_v39_embedding_spaces(conn: sqlite3.Connection) -> None:
    """v39 schema: embedding_spaces registry, per-KB active/target spaces, and multi-space embeddings PK."""
    from .vectors import canonical_space_id, ensure_embedding_space

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS embedding_spaces (
            space_id TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            dim INTEGER NOT NULL,
            prompt_format_version TEXT NOT NULL,
            normalized INTEGER NOT NULL DEFAULT 1,
            eos_date TEXT,
            status TEXT NOT NULL DEFAULT 'active'
        )
        """
    )
    ensure_embedding_space(conn, provider="gemini", model="gemini-embedding-001", dim=3072, status="active", eos_date="2028-05-14")
    ensure_embedding_space(conn, provider="gemini", model="gemini-embedding-2", dim=3072, status="active")

    if _table_exists(conn, "knowledge_bases"):
        _ensure_column(conn, "knowledge_bases", "active_space_id", "TEXT")
        _ensure_column(conn, "knowledge_bases", "target_space_id", "TEXT")

    if _table_exists(conn, "embeddings"):
        tinfo = conn.execute("PRAGMA table_info(embeddings)").fetchall()
        cols = {str(r["name"]): int(r["pk"] or 0) for r in tinfo}
        if "space_id" not in cols or cols.get("space_id", 0) == 0:
            kb_prov_map: dict[int, str] = {}
            if _table_exists(conn, "knowledge_bases") and "embed_provider" in _column_names(conn, "knowledge_bases"):
                for krow in conn.execute("SELECT id, embed_provider FROM knowledge_bases").fetchall():
                    kb_prov_map[int(krow[0])] = str(krow[1] or "").strip()
            conn.execute(
                """
                CREATE TABLE embeddings_v39 (
                    owner_id TEXT NOT NULL,
                    kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
                    space_id TEXT NOT NULL DEFAULT '',
                    dim INTEGER,
                    vector BLOB,
                    model TEXT,
                    updated_at REAL,
                    PRIMARY KEY (owner_id, kb_id, space_id)
                )
                """
            )
            old_rows = conn.execute("SELECT owner_id, kb_id, dim, vector, model, updated_at FROM embeddings").fetchall()
            for r in old_rows:
                kb_id_val = int(r[1] or 0)
                dim_val = int(r[2]) if r[2] is not None else None
                model_val = str(r[4] or "").strip()
                sid = canonical_space_id(kb_prov_map.get(kb_id_val, ""), model_val, dim=dim_val)
                conn.execute(
                    "INSERT OR REPLACE INTO embeddings_v39(owner_id, kb_id, space_id, dim, vector, model, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (r[0], kb_id_val, sid, r[2], r[3], r[4], r[5]),
                )
                if sid:
                    ensure_embedding_space(conn, provider=kb_prov_map.get(kb_id_val, ""), model=model_val, dim=dim_val, space_id=sid, status="active")
            conn.execute("DROP TABLE embeddings")
            conn.execute("ALTER TABLE embeddings_v39 RENAME TO embeddings")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_embeddings_kb ON embeddings(kb_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_embeddings_kb_space ON embeddings(kb_id, space_id)")

    if _table_exists(conn, "knowledge_bases") and "embed_model" in _column_names(conn, "knowledge_bases"):
        kb_rows = conn.execute(
            "SELECT id, embed_provider, embed_model, active_space_id FROM knowledge_bases WHERE embed_model IS NOT NULL AND embed_model != ''"
        ).fetchall()
        for krow in kb_rows:
            kb_id_val = int(krow[0])
            e_prov = str(krow[1] or "").strip()
            e_model = str(krow[2] or "").strip()
            curr_active = str(krow[3] or "").strip()
            if curr_active:
                continue
            dim_row = conn.execute(
                "SELECT dim, COUNT(*) AS n FROM embeddings WHERE kb_id=? AND model=? AND dim IS NOT NULL GROUP BY dim ORDER BY n DESC LIMIT 1",
                (kb_id_val, e_model),
            ).fetchone()
            dim_val = int(dim_row[0]) if dim_row is not None else None
            sid = ensure_embedding_space(conn, provider=e_prov, model=e_model, dim=dim_val, status="active")
            if sid:
                conn.execute("UPDATE knowledge_bases SET active_space_id=? WHERE id=?", (sid, kb_id_val))


def _migrate_v40_oauth_v21(conn: sqlite3.Connection) -> None:
    """v40 schema: OAuth 2.1 scope persistence, refresh rotation family, pending login tx, and RFC 8628 device codes."""
    if _table_exists(conn, "oauth_codes"):
        _ensure_column(conn, "oauth_codes", "granted_scope", "TEXT DEFAULT 'readonly'")
        conn.execute(
            "UPDATE oauth_codes SET granted_scope=COALESCE(NULLIF(granted_scope, ''), NULLIF(scope, ''), 'readonly') "
            "WHERE granted_scope IS NULL OR granted_scope=''"
        )
    if _table_exists(conn, "oauth_tokens"):
        _ensure_column(conn, "oauth_tokens", "granted_scope", "TEXT DEFAULT 'readonly'")
        _ensure_column(conn, "oauth_tokens", "token_family_id", "TEXT")
        _ensure_column(conn, "oauth_tokens", "refresh_expires_at", "REAL")
        _ensure_column(conn, "oauth_tokens", "rotated_at", "REAL")
        _ensure_column(conn, "oauth_tokens", "revoked_at", "REAL")
        _ensure_column(conn, "oauth_tokens", "last_used_at", "REAL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_oauth_tokens_family ON oauth_tokens(token_family_id)")
        conn.execute(
            "UPDATE oauth_tokens SET granted_scope=COALESCE(NULLIF(granted_scope, ''), NULLIF(scope, ''), 'readonly') "
            "WHERE granted_scope IS NULL OR granted_scope=''"
        )
        conn.execute(
            "UPDATE oauth_tokens SET token_family_id=lower(hex(randomblob(16))) "
            "WHERE token_family_id IS NULL OR token_family_id=''"
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS oauth_pending_requests (
            tx_id TEXT PRIMARY KEY,
            client_id TEXT NOT NULL,
            client_name TEXT,
            redirect_uri TEXT NOT NULL,
            code_challenge TEXT NOT NULL,
            code_challenge_method TEXT NOT NULL DEFAULT 'S256',
            scope TEXT NOT NULL DEFAULT 'readonly',
            state TEXT,
            account_id INTEGER,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            consumed_at REAL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS oauth_device_codes (
            device_code TEXT PRIMARY KEY,
            user_code TEXT UNIQUE NOT NULL,
            client_id TEXT NOT NULL,
            client_name TEXT,
            scope TEXT NOT NULL DEFAULT 'readonly',
            status TEXT NOT NULL DEFAULT 'pending',
            account_id INTEGER,
            interval INTEGER NOT NULL DEFAULT 5,
            last_poll_at REAL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_oauth_device_codes_user ON oauth_device_codes(user_code)")


def _migrate_v40_client_staging(conn: sqlite3.Connection) -> None:
    """Apply the v40 client-staging columns on documents without losing existing rows. The v40 column ``accounts.extraction_mode`` is retired in v45."""
    if _table_exists(conn, "documents"):
        _ensure_column(conn, "documents", "content_hash", "TEXT")
        _ensure_column(conn, "documents", "extraction_status", "TEXT NOT NULL DEFAULT 'extracted' CHECK (extraction_status IN ('pending', 'extracted', 'failed'))")
        _ensure_column(conn, "documents", "claim_token", "TEXT")
        _ensure_column(conn, "documents", "lease_expires_at", "REAL")
        _ensure_column(conn, "documents", "claimed_by_client_id", "TEXT")
        _ensure_column(conn, "documents", "raw_chars", "INTEGER")
        conn.execute("UPDATE documents SET extraction_status='extracted' WHERE extraction_status IS NULL OR extraction_status NOT IN ('pending', 'extracted', 'failed')")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_kb_extraction_status ON documents(kb_id, extraction_status)")


def _migrate_v41_username_case_and_rename(conn: sqlite3.Connection) -> None:
    """Apply the v41 schema changes for case-insensitive usernames and 7-day rename holds."""
    conn.execute("DROP TRIGGER IF EXISTS accounts_username_immutable")
    if _table_exists(conn, "accounts"):
        conn.execute("CREATE TRIGGER IF NOT EXISTS accounts_username_not_null BEFORE UPDATE OF username ON accounts WHEN OLD.username IS NOT NULL AND NEW.username IS NULL BEGIN SELECT RAISE(ABORT, 'username cannot be cleared'); END")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_username_ci ON accounts(lower(username)) WHERE username IS NOT NULL")
    if _table_exists(conn, "username_tombstones"):
        _ensure_column(conn, "username_tombstones", "reusable_after", "REAL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_username_tombstones_lower ON username_tombstones(lower(username))")


def _migrate_v42_account_summary(conn: sqlite3.Connection) -> None:
    """v42 schema: ``accounts.summary`` plain-text bio for ActivityPub Person.summary and User Home."""
    if _table_exists(conn, "accounts"):
        _ensure_column(conn, "accounts", "summary", "TEXT NOT NULL DEFAULT ''")


def _migrate_v43_permalinks(conn: sqlite3.Connection) -> None:
    """v43 schema (SCHEMA_VERSIONING.md "v43"): the permalink registry ``permalinks`` (PERMALINK_UNIFICATION_DESIGN.md Section 7). Each document and entity gets one address token. A valid share token of ``doc_shares`` becomes the address token of its document (link access 1) or an alias of it; then the step removes the table ``doc_shares``, because no code reads it after this step. Idempotent; it runs at each start."""
    from . import permalinks

    permalinks.migrate(conn)
    conn.execute("DROP TABLE IF EXISTS doc_shares")


def _migrate_v44_username_required(conn: sqlite3.Connection) -> None:
    """v44 schema (SCHEMA_VERSIONING.md "v44"): an account without a USERNAME can exist only in the status ``setup_required`` (the administrator row before the setup). Two triggers refuse each other insert and update. A row that is in the table does not change, and the step does not read the rows. Idempotent; it runs at each start."""
    if not _table_exists(conn, "accounts"):
        return
    conn.execute("CREATE TRIGGER IF NOT EXISTS accounts_username_required_insert BEFORE INSERT ON accounts WHEN NEW.username IS NULL AND NEW.status != 'setup_required' BEGIN SELECT RAISE(ABORT, 'username required'); END")
    conn.execute("CREATE TRIGGER IF NOT EXISTS accounts_username_required_update BEFORE UPDATE ON accounts WHEN NEW.username IS NULL AND NEW.status != 'setup_required' BEGIN SELECT RAISE(ABORT, 'username required'); END")


def _migrate_v45_retire_account_extraction_mode(conn: sqlite3.Connection) -> None:
    """v45 schema (SCHEMA_VERSIONING.md "v45"): each ingest request selects its extraction mode. The account setting ``accounts.extraction_mode`` of v40 has no function and the step drops the column; ``raw_inbox.extraction_mode`` keeps the mode of each request for its retries (old rows stay NULL). Idempotent; it runs at each start."""
    if _table_exists(conn, "accounts") and "extraction_mode" in _table_columns(conn, "accounts"):
        conn.execute("ALTER TABLE accounts DROP COLUMN extraction_mode")
    if _table_exists(conn, "raw_inbox"):
        _ensure_column(conn, "raw_inbox", "extraction_mode", "TEXT CHECK (extraction_mode IS NULL OR extraction_mode IN ('provider', 'client'))")


def _migrate_v46_preferred_languages(conn: sqlite3.Connection) -> None:
    """v46 schema (SCHEMA_VERSIONING.md "v46", ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md Section 8): preferred languages in place of the interface locale (v19) and of ``CLAIRE_PREFERRED_LANGUAGES``. Idempotent; it runs at each start.

    1. ``server_settings.default_languages`` (the server default language) of a database from before v46: the value of ``CLAIRE_PREFERRED_LANGUAGES`` at this start (else its old default ``ko``), then ``en`` (P3). A new database gets the variable only when it is set; else the server default language is not selected (P1) and the administrator selects it on ``/admin/server``. This is the only read of the variable; the marker ``languages_v46`` makes the step run one time.
    2. ``accounts.preferred_languages`` (NULL: the account follows the server default language).
    3. An account with ``accounts.locale`` gets an own list (that locale, then the server default language) when that list is different from the server default language. Then the step drops ``accounts.locale``.
    """
    from ..accounts import languages as langs

    if not (_table_exists(conn, "server_settings") and _table_exists(conn, "accounts")):
        return
    # The copy runs one time: after it, a removed server default language stays removed (not selected).
    if conn.execute("SELECT 1 FROM server_settings WHERE key='languages_v46'").fetchone() is None:
        raw = os.environ.get("CLAIRE_PREFERRED_LANGUAGES")
        upgraded = stored_schema_version(conn) is not None
        if raw is not None or upgraded:
            items = [part for part in (raw if raw is not None else "ko").split(",") if part.strip()]
            try:
                seed = langs.normalize_languages(items)
            except langs.InvalidLanguages:
                logger.warning("schema v46: CLAIRE_PREFERRED_LANGUAGES has a value that is not a language list (%r); the server default language is ko, en", raw)
                seed = ("ko", "en")
            conn.execute(
                "INSERT OR IGNORE INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, NULL)",
                (langs.SERVER_LANGUAGES_KEY, langs.to_stored(seed), time.time()),
            )
        conn.execute("INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES ('languages_v46', 'done', ?, NULL)", (time.time(),))
    _ensure_column(conn, "accounts", "preferred_languages", "TEXT")
    if "locale" in _table_columns(conn, "accounts"):
        server = langs.server_languages(conn)
        for account_id, locale in conn.execute("SELECT id, locale FROM accounts WHERE locale IS NOT NULL").fetchall():
            own = langs.normalize_languages([str(locale), *server])
            if own != server:
                conn.execute("UPDATE accounts SET preferred_languages=? WHERE id=? AND preferred_languages IS NULL", (langs.to_stored(own), int(account_id)))
        conn.execute("ALTER TABLE accounts DROP COLUMN locale")
    conn.commit()


def _migrate_v47_lab_runs(conn: sqlite3.Connection) -> None:
    """v47 schema (SCHEMA_VERSIONING.md "v47", LABORATORY_DESIGN.md LB2): the runs of the laboratory measurements. A run never changes the knowledge graph; the table keeps its parameters and its result. Idempotent; it runs at each start."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lab_runs (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('running', 'done', 'failed')),
            created_at REAL NOT NULL,
            finished_at REAL,
            created_by INTEGER,
            params TEXT NOT NULL,
            result TEXT,
            error TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_lab_runs_created ON lab_runs(created_at)")


_ANONYMOUS_READONLY_V48_KEY = "anonymous_readonly_v48"


def _is_memory_db(conn: sqlite3.Connection) -> bool:
    row = conn.execute("PRAGMA database_list").fetchone()
    return row is None or not str(row[2] or "").strip()


def _extract_dotenv_assignment(original: str, target_key: str) -> str | None:
    stripped = original.strip()
    if not stripped or stripped.startswith("#"):
        return None
    if stripped.startswith("export "):
        stripped = stripped[7:].lstrip()
    if "=" not in stripped:
        return None
    key, raw = stripped.split("=", 1)
    if key.strip() != target_key:
        return None
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
        val = val[1:-1]
    return val


def _comment_out_dotenv_key(path: Path, target_key: str) -> tuple[str | None, bool]:
    """Read target_key from path and comment out active assignment lines; return (last_value, had_active_line)."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return None, False

    found_val: str | None = None
    had_active = False
    new_lines: list[str] = []
    for line in lines:
        val = _extract_dotenv_assignment(line, target_key)
        if val is not None:
            found_val = val
            had_active = True
            new_lines.append(f"# {line}" if not line.startswith("#") else line)
        else:
            new_lines.append(line)

    if had_active:
        try:
            if not os.access(path, os.W_OK):
                raise PermissionError(f"{path} is not writable")
            path.write_text("".join(new_lines), encoding="utf-8")
        except OSError:
            logger.warning("schema v48: CLAIRE_ANONYMOUS_READONLY is retired; please remove it from %s", path)
    return found_val, had_active


def _migrate_v48_anonymous_readonly(
    conn: sqlite3.Connection,
    *,
    env_files: Sequence[Path] | None = None,
) -> None:
    """v48 schema (LEGACY_ENV_AND_MANUAL_TOKEN_RETIREMENT_DESIGN.md Section 3): retire CLAIRE_ANONYMOUS_READONLY into personal KB is_public. Idempotent; runs once per DB."""
    if not (_table_exists(conn, "server_settings") and _table_exists(conn, "knowledge_bases")):
        return
    if conn.execute("SELECT 1 FROM server_settings WHERE key=?", (_ANONYMOUS_READONLY_V48_KEY,)).fetchone() is not None:
        return

    if env_files is not None:
        target_files = list(env_files)
    elif _is_memory_db(conn):
        target_files = []
    else:
        from ..core.config import ROOT

        target_files = [ROOT / ".env", ROOT / ".env.dev"]

    dotenv_val: str | None = None
    for env_path in target_files:
        if env_path.is_file():
            file_val, _ = _comment_out_dotenv_key(env_path, "CLAIRE_ANONYMOUS_READONLY")
            if file_val is not None:
                dotenv_val = file_val

    proc_val = os.environ.get("CLAIRE_ANONYMOUS_READONLY")
    if proc_val is not None:
        logger.warning("schema v48: CLAIRE_ANONYMOUS_READONLY is retired and ignored after migration; remove it from process environment")

    effective = proc_val if proc_val is not None else dotenv_val
    if effective is not None and effective.strip() == "0":
        conn.execute(
            "UPDATE knowledge_bases SET is_public = 0, visibility_epoch = visibility_epoch + 1 WHERE is_personal = 1 AND is_public != 0"
        )
        shared_count = int(conn.execute("SELECT COUNT(*) FROM knowledge_bases WHERE is_personal = 0").fetchone()[0])
        if shared_count > 0:
            logger.warning("schema v48: %d shared knowledge base(s) remain public (is_public=1) while personal knowledge bases were migrated to private", shared_count)

    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, 'done', ?, NULL)",
        (_ANONYMOUS_READONLY_V48_KEY, time.time()),
    )
    conn.commit()


def _migrate_v36_shadow_verdict_columns(conn: sqlite3.Connection) -> None:
    """v36 schema (SCHEMA_VERSIONING.md "v36"): the columns of the human verdict in ``same_subject_shadow`` (``verdict``, ``verdict_note``, ``verdict_at``, ``verdict_by``). A table of v35 gets them with NULL values; no row changes. Idempotent (A3); it runs at each start."""
    if not _table_exists(conn, "same_subject_shadow"):
        return
    for column in ("verdict TEXT", "verdict_note TEXT", "verdict_at REAL", "verdict_by INTEGER"):
        name, decl = column.split(" ", 1)
        _ensure_column(conn, "same_subject_shadow", name, decl)


def _migrate_v33_knowledge_federation_limits(conn: sqlite3.Connection) -> None:
    """v33 schema (KNOWLEDGE_FEDERATION_DESIGN.md Section 14, KS2: limits for each object, each domain, and each day). Idempotent (A3); it runs at each start, after the steps v29 to v32.

    - ``kf_inbox_journal`` gets the columns ``quota_domain`` and ``payload_bytes`` and their index (``journal.ensure_quota_columns``). An old row has NULL and does not count in the quota.
    - ``kf_outbox`` of version 31 to 32 has the activity JSON in each row (one copy for each recipient): the step copies each activity one time to ``kf_outbox_activities`` and drops the column ``payload`` (``outbox.move_payloads``). No activity is lost.
    - ``kb_contributions.remote_updated_at`` (the time of the version of the origin that a copy has) is one of ``kb_collab.REMOTE_COLUMNS``: the step v31 adds it.
    The store modules own their tables. The start continues for each state of the data (operator rule).
    """
    from ..federation.knowledge import journal, outbox
    from . import kb_collab

    kb_collab.ensure_remote_columns(conn)
    journal.ensure_quota_columns(conn)
    if _table_exists(conn, "kf_outbox") and _table_exists(conn, "kf_outbox_activities"):
        moved = outbox.move_payloads(conn)
        if moved:
            logger.info("schema v33: %d outbound activities moved to kf_outbox_activities", moved)


def _migrate_v28_credential_scopes(conn: sqlite3.Connection) -> None:
    """v28 credential scopes (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 6.6 and 11.3). Idempotent (A3); it runs at each start.

    The scope ``collaborator`` is not valid any more: its sessions (from the Telegram command ``/webco``, CT27) are deleted. The column ``is_collaborator_accessible`` has no function and is dropped. API tokens are in ``data/auth/api_tokens.json``; ``store.token_store`` converts them.
    """
    if _table_exists(conn, "auth_sessions") and "scope" in _table_columns(conn, "auth_sessions"):
        deleted = conn.execute("DELETE FROM auth_sessions WHERE scope='collaborator'").rowcount
        if deleted:
            logger.info("schema v28: %d session(s) with the scope collaborator ended", deleted)
    if _table_exists(conn, "knowledge_bases") and "is_collaborator_accessible" in _table_columns(conn, "knowledge_bases"):
        conn.execute("ALTER TABLE knowledge_bases DROP COLUMN is_collaborator_accessible")


def _migrate_v28_convert_knowledge_bases(conn: sqlite3.Connection) -> None:
    """v28 conversion (Section 12.2 step 2, CT6): each knowledge base that is not personal and has an owner becomes a shared knowledge base. Idempotent (A3); it runs at each start for the rows that still have the old shape.

    One savepoint for each knowledge base. In it: the owner becomes ``created_by_account_id`` and the row gets no owner, is public, and has the type ``real``; the old owner gets the membership ``moderator`` when its account is ``active`` or ``suspended``, or is the admin before its first setup (``setup_required``); else the admin moderates; each document gets one contribution with the origin ``migration`` and the credit to the old owner; watch stops and the refresh and expand queues lose the rows of the knowledge base (CT10).
    A knowledge base whose savepoint fails stays as it was: its row breaks the kinds of Section 11.2, the store treats it as unavailable, and the next start tries again (step 3). The start continues (operator rule).
    """
    if not _table_exists(conn, "knowledge_bases") or not _table_exists(conn, "accounts"):
        return
    rows = conn.execute(
        "SELECT id, account_id FROM knowledge_bases WHERE COALESCE(is_personal, 0) = 0 AND account_id IS NOT NULL ORDER BY id"
    ).fetchall()
    if not rows:
        return
    from . import kb_collab

    now = time.time()
    clock = [time.time_ns() // 1_000_000]

    def _next_ms() -> int:
        clock[0] += 1
        return clock[0]

    kb_cols = _column_names(conn, "knowledge_bases")
    has_worldview_cols = "effective_knowledge_type" in kb_cols and "worldview_updated_at" in kb_cols

    for row in rows:
        kb_id, owner = int(row[0]), int(row[1])
        conn.execute("SAVEPOINT v28_convert_kb")
        try:
            if has_worldview_cols:
                conn.execute(
                    "UPDATE knowledge_bases SET created_by_account_id=?, account_id=NULL, is_public=1, join_policy='approval', state='active', knowledge_type='real', effective_knowledge_type=COALESCE(effective_knowledge_type, 'real'), worldview_updated_at=COALESCE(worldview_updated_at, ?) WHERE id=?",
                    (owner, now, kb_id),
                )
            else:
                conn.execute(
                    "UPDATE knowledge_bases SET created_by_account_id=?, account_id=NULL, is_public=1, join_policy='approval', state='active', knowledge_type='real' WHERE id=?",
                    (owner, kb_id),
                )
            account = conn.execute("SELECT status FROM accounts WHERE id=?", (owner,)).fetchone()
            if account is not None and str(account[0]) in ("setup_required", "active", "suspended") and kb_collab.get_membership(conn, kb_id, owner) is None:
                kb_collab.add_membership(conn, kb_id=kb_id, account_id=owner, role="moderator", state="active", now=now, now_ms=_next_ms())
            for doc in conn.execute("SELECT id, COALESCE(hidden, 0) FROM documents WHERE kb_id=? ORDER BY id", (kb_id,)).fetchall():
                if kb_collab.get_contribution_for_document(conn, kb_id, str(doc[0])) is not None:
                    continue
                kb_collab.add_contribution(
                    conn,
                    kb_id=kb_id,
                    document_id=str(doc[0]),
                    origin="migration",
                    state="hidden" if int(doc[1]) == 1 else "visible",
                    contributor_account_id=owner,
                    approved_at=now,
                    now=now,
                    now_ms=_next_ms(),
                )
            conn.execute("UPDATE documents SET watch_enabled=0 WHERE kb_id=?", (kb_id,))
            for queue in ("refresh_queue", "expand_queue", "same_subject_shadow"):
                if _table_exists(conn, queue):
                    conn.execute(f"DELETE FROM {queue} WHERE kb_id=?", (kb_id,))
            conn.execute("RELEASE SAVEPOINT v28_convert_kb")
        except Exception:  # noqa: BLE001
            conn.execute("ROLLBACK TO SAVEPOINT v28_convert_kb")
            conn.execute("RELEASE SAVEPOINT v28_convert_kb")
            logger.warning("schema v28: knowledge base %d was not converted to a shared knowledge base; it is unavailable until the next start", kb_id, exc_info=True)


# v27 (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 5.1, 12.1): names only, no change of behavior.
_V27_COLUMN_RENAMES = (("theme_id", "kb_id"), ("target_theme_id", "target_kb_id"))
_V27_SKIP_TABLES = frozenset({"kb_layer_subscriptions", "cross_layer_bridges", "cross_layer_bridge_suggestions", "theme_layer_subscriptions", "theme_layer_bridges"})
_V27_SKIP_INDEXES = frozenset({"idx_kb_layer_subscriptions_theme", "idx_cross_layer_bridges_theme"})
_V27_STATE_FILES = ("active_ingest.json",)
_V27_STATE_DIRS = ("active_jobs",)


def _migrate_v27_kb_names(conn: sqlite3.Connection) -> None:
    """v27: ``themes`` becomes ``knowledge_bases``, ``is_default`` becomes ``is_personal``, and each ``theme_id`` column becomes ``kb_id``. Idempotent (A3).

    The step runs before ``SCHEMA`` and only for a database before version 27, because a version 28 database has a new table ``themes`` (collections). All renames are in one transaction. ``ALTER TABLE ... RENAME`` keeps the rows and changes the foreign keys of the other tables. The indexes with the old names are dropped; ``SCHEMA`` and the later steps make them again with the new names. Then the job state files of ``data/`` get the new key once.
    """
    own_tx = not conn.in_transaction
    if own_tx:
        conn.execute("BEGIN")
    try:
        if _table_exists(conn, "themes") and not _table_exists(conn, "knowledge_bases"):
            conn.execute("ALTER TABLE themes RENAME TO knowledge_bases")
        if _table_exists(conn, "knowledge_bases"):
            cols = _v27_columns(conn, "knowledge_bases")
            if "is_default" in cols and "is_personal" not in cols:
                conn.execute("ALTER TABLE knowledge_bases RENAME COLUMN is_default TO is_personal")
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
        for table in tables:
            if table in _V27_SKIP_TABLES:
                continue
            cols = _v27_columns(conn, table)
            for old, new in _V27_COLUMN_RENAMES:
                if old in cols and new not in cols:
                    conn.execute(f'ALTER TABLE "{table}" RENAME COLUMN {old} TO {new}')
        old_indexes = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%' AND (name LIKE 'idx\\_themes\\_%' ESCAPE '\\' OR name LIKE '%\\_theme%' ESCAPE '\\')"
            ).fetchall()
        ]
        for name in old_indexes:
            if name in _V27_SKIP_INDEXES:
                continue
            conn.execute(f'DROP INDEX IF EXISTS "{name}"')
        if own_tx:
            conn.commit()
    except Exception:
        if own_tx:
            conn.rollback()
        raise
    _rewrite_v27_state_files(conn)


def _v27_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """Column names without the row factory: the step also runs on a plain connection to a backup snapshot."""
    return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}


def _rewrite_v27_state_files(conn: sqlite3.Connection) -> None:
    """Rewrite the key ``theme_id`` as ``kb_id`` in the job state files next to ``claire.db``, once. A file that cannot be read stays as it is (operator rule)."""
    main = _main_file(conn)
    if main is None:
        return
    paths = [main.parent / name for name in _V27_STATE_FILES]
    for dirname in _V27_STATE_DIRS:
        d = main.parent / dirname
        if d.is_dir():
            paths.extend(sorted(d.glob("*.json")))
    for path in paths:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("schema v27: state file %s cannot be read; it stays as it is", path)
            continue
        changed = _v27_rename_keys(data)
        if changed:
            tmp = path.with_suffix(path.suffix + ".v27tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)


def _v27_rename_keys(value: Any) -> bool:
    changed = False
    if isinstance(value, dict):
        for old, new in _V27_COLUMN_RENAMES:
            if old in value and new not in value:
                value[new] = value.pop(old)
                changed = True
        for v in value.values():
            changed = _v27_rename_keys(v) or changed
    elif isinstance(value, list):
        for v in value:
            changed = _v27_rename_keys(v) or changed
    return changed


def _migrate_v23_object_content_digest(conn: sqlite3.Connection) -> None:
    """v23 (FEDERATION_REMOTE_READING_DESIGN.md Section 5.5 rule 5): ``federation_objects.content_digest`` is the digest of the summary and the share link that the followers got last. NULL for an object from before this version: the first comparison stores the digest and sends nothing (rule 7). Idempotent (A3)."""
    if _table_exists(conn, "federation_objects") and "content_digest" not in {row[1] for row in conn.execute("PRAGMA table_info(federation_objects)")}:
        conn.execute("ALTER TABLE federation_objects ADD COLUMN content_digest TEXT")


def _migrate_v67_object_withdrawn_at(conn: sqlite3.Connection) -> None:
    """v67 (SCHEMA_VERSIONING.md "v67", PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7): ``federation_objects.withdrawn_at`` is the time of the withdraw of a published object (the 발행 취소 of the owner), or NULL for an object that is published now. The step adds the nullable column when it is absent and changes no row: each object from before this version is published. Idempotent; it runs at each start."""
    if _table_exists(conn, "federation_objects"):
        _ensure_column(conn, "federation_objects", "withdrawn_at", "REAL")


def _has_unique_index_on(conn: sqlite3.Connection, table: str, columns: tuple[str, ...]) -> bool:
    """Return True when ``table`` has a non-partial UNIQUE index whose exact column set matches ``columns``."""
    escaped_table = table.replace('"', '""')
    expected = set(columns)
    for row in conn.execute(f'PRAGMA index_list("{escaped_table}")').fetchall():
        if int(row[2]) != 1 or int(row[4]) != 0:
            continue
        escaped_idx = str(row[1]).replace('"', '""')
        col_names = [col[2] for col in conn.execute(f'PRAGMA index_info("{escaped_idx}")').fetchall()]
        if len(col_names) == len(columns) and all(isinstance(c, str) for c in col_names) and set(col_names) == expected:
            return True
    return False


def _migrate_v68_relations_unique_index(conn: sqlite3.Connection) -> None:
    """v68 (SCHEMA_VERSIONING.md "v68"): add a unique index on ``relations(kb_id, type, source_id, target_id)`` when an upgraded pre-v14 table lacks one, so ``ON CONFLICT(kb_id, type, source_id, target_id)`` in ``upsert_relation`` matches a unique constraint."""
    if not _table_exists(conn, "relations"):
        return
    if not {"kb_id", "type", "source_id", "target_id"}.issubset(_column_names(conn, "relations")):
        return
    if not _has_unique_index_on(conn, "relations", ("kb_id", "type", "source_id", "target_id")):
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_relations_kb_triple ON relations(kb_id, type, source_id, target_id)")


def _migrate_v69_personal_kb_label(conn: sqlite3.Connection) -> None:
    """v69 (SCHEMA_VERSIONING.md "v69"): a personal knowledge base has no name of its own. Its name is interface text in the active locale (``knowledge_base.personal_kb_label``), and it does not change. The step clears ``knowledge_bases.label`` of each personal knowledge base: the Korean name of the first versions, "General" of a new member account, and each name that an owner gave before this version. The description of a personal knowledge base is interface text too (``knowledge_base.personal_kb_description``), and the step clears it the same way. Idempotent; it runs at each start."""
    if not _table_exists(conn, "knowledge_bases"):
        return
    if not {"label", "is_personal"}.issubset(_column_names(conn, "knowledge_bases")):
        return
    if "description" in _column_names(conn, "knowledge_bases"):
        conn.execute("UPDATE knowledge_bases SET description='' WHERE is_personal=1 AND description<>''")
    conn.execute("UPDATE knowledge_bases SET label='' WHERE is_personal=1 AND label<>''")


def _migrate_v70_document_merge(conn: sqlite3.Connection) -> None:
    """v70 (DOCUMENT_MERGE_AND_SPLIT_DESIGN.md Section 18): create the document merge tables and indexes idempotently."""
    from . import document_merge

    document_merge.ensure_schema(conn)


def _migrate_v72_decisions_shadow(conn: sqlite3.Connection) -> None:
    """v72 (DECISIONS_SHADOW_DESIGN.md DS5, Section 3.3): the switch of the Gemini Decisions shadow (off) when the key is absent, and the column of the context probability on the entity pair review items."""
    if _table_exists(conn, "pair_review_items"):
        _ensure_column(conn, "pair_review_items", "decisions_noul_context", "REAL")
    if not _table_exists(conn, "server_settings"):
        return
    from ..extract.decisions_shadow import INITIAL_SETTINGS

    now = time.time()
    for key, value in INITIAL_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, NULL)", (key, value, now))


def _migrate_v74_global_real_and_theme_bridges(conn: sqlite3.Connection) -> None:
    """v74: reset legacy production bridge rows once when upgrading from < v74, add norm/kb entity index, and create theme-shared bridge/subscription tables."""
    existing_ver = stored_schema_version(conn)
    if existing_ver is not None and existing_ver < 74:
        for tbl in ("cross_layer_bridge_suggestions", "cross_layer_bridges", "kb_layer_subscriptions"):
            if _table_exists(conn, tbl):
                conn.execute(f"DELETE FROM {tbl}")
        if _table_exists(conn, "themes") and "canonical_kb_id" in _column_names(conn, "themes"):
            conn.execute("UPDATE themes SET canonical_kb_id = NULL WHERE canonical_kb_id IS NOT NULL")

    if _table_exists(conn, "entities"):
        conn.execute("CREATE INDEX IF NOT EXISTS idx_entities_norm_kb ON entities(norm_name, kb_id)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS theme_layer_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_theme_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE,
            target_theme_id INTEGER REFERENCES themes(id) ON DELETE CASCADE,
            target_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            preferred_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL,
            mode TEXT NOT NULL DEFAULT 'active' CHECK (mode IN ('active', 'paused', 'stale')),
            auto_ground_ingest INTEGER NOT NULL DEFAULT 1 CHECK (auto_ground_ingest IN (0, 1)),
            created_by_account_id INTEGER,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            CHECK ((target_theme_id IS NOT NULL AND target_kb_id IS NULL) OR (target_theme_id IS NULL AND target_kb_id IS NOT NULL))
        )
        """
    )
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_theme_layer_subs_unique_theme ON theme_layer_subscriptions(source_theme_id, target_theme_id) WHERE target_theme_id IS NOT NULL")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_theme_layer_subs_unique_kb ON theme_layer_subscriptions(source_theme_id, target_kb_id) WHERE target_kb_id IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_theme_layer_subs_src ON theme_layer_subscriptions(source_theme_id, mode)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS theme_layer_bridges (
            id TEXT PRIMARY KEY,
            source_theme_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE,
            source_norm_name TEXT NOT NULL,
            source_entity_type TEXT NOT NULL DEFAULT '',
            target_theme_id INTEGER REFERENCES themes(id) ON DELETE CASCADE,
            target_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            resolved_target_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL,
            resolved_target_entity_id TEXT,
            target_norm_name TEXT NOT NULL,
            target_entity_type TEXT NOT NULL,
            bridge_kind TEXT NOT NULL CHECK (bridge_kind IN ('about_work', 'discusses_fictional', 'based_on_real', 'same_subject_cross_layer', 'canon_variant_of')),
            origin TEXT NOT NULL CHECK (origin IN ('ingest_grounded', 'manual', 'suggestion_accepted')),
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'stale', 'rejected')),
            confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
            rationale TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            CHECK (target_theme_id IS NOT NULL OR target_kb_id IS NOT NULL)
        )
        """
    )
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_theme_layer_bridges_unique ON theme_layer_bridges(source_theme_id, source_norm_name, COALESCE(target_theme_id, 0), COALESCE(target_kb_id, 0), COALESCE(resolved_target_entity_id, target_norm_name), bridge_kind)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_theme_layer_bridges_src ON theme_layer_bridges(source_theme_id, status)")


def _migrate_v75_retire_legacy_hosts(conn: sqlite3.Connection) -> None:
    """v75 (SCHEMA_VERSIONING.md "v75"): the old theme FQDNs are not served any more, so the 308 redirect of the legacy hosts and its sunset clock are removed. The step drops the v16 table ``legacy_hosts`` and the server setting ``legacy_host_policy``, because no code reads them after this step. The source of the old host names, ``knowledge_bases.fqdn``, stays (A3). Idempotent; it runs at each start."""
    conn.execute("DROP TABLE IF EXISTS legacy_hosts")
    if _table_exists(conn, "server_settings"):
        conn.execute("DELETE FROM server_settings WHERE key='legacy_host_policy'")


# v76: the table of the domain blocks before version 76, and the columns that it has. Only the step v76 uses them.
_V76_OLD_BLOCKS_TABLE = "federation_domain_blocks"
_V76_OLD_BLOCK_COLUMNS = ("domain", "created_at", "created_by", "note")


def _retire_table_v76(conn: sqlite3.Connection, table: str, reason: str) -> None:
    """Give ``table`` the name ``<table>_retired_v76`` (or ``_retired_v76_<n>`` when that name is used) and write a warning. Its rows stay."""
    retired = f"{table}_retired_v76"
    suffix = 2
    while _table_exists(conn, retired):
        retired = f"{table}_retired_v76_{suffix}"
        suffix += 1
    conn.execute(f'ALTER TABLE "{table}" RENAME TO "{retired}"')
    logger.warning("schema v76: table %s %s; it is kept as %s", table, reason, retired)


def _migrate_v76_federated_servers(conn: sqlite3.Connection) -> None:
    """v76 (SCHEMA_VERSIONING.md "v76", FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 6.3, 6.5, 8.2, and 14.2, unit FS1): the known servers of all ActivityPub servers, the moderation rules of domains, and the records of server purges. Idempotent; it runs at each start, keeps each row, and needs no operator action.

    - ``kf_known_servers`` (v29) gets the name ``federation_known_servers`` with all its rows, and the table gets the columns of design Section 6.5 and ``read_requested_at`` (``federation.known_servers`` owns the table). Each row of the old table gets ``verified_at = created_at`` before the change of the name: the old code made a row only from a verified contact or an admin entry. A database with none of the two tables gets an empty ``federation_known_servers``.
    - ``federation_domain_blocks`` (v17) becomes ``federation_domain_moderation``: each block becomes a rule with the severity ``suspend``, ``updated_at = created_at``, and ``updated_by = created_by``, and keeps its effect. Then the step drops the old table, because no code reads it after this step.
    - New table ``federation_server_purges``: the purges of the last day, for the sidecar.
    - A table that is not as expected is not deleted (operator rule): it gets the name ``<name>_retired_v76``, the log gets a warning, and the start continues. This applies to a ``federation_known_servers`` without the columns of v29, to a ``kf_known_servers`` next to a ``federation_known_servers`` that has a row of the same domain, and to a ``federation_domain_blocks`` with other columns than those of v17.
    - More than one process can run this step at the same time. A table that another process moved between the check and the change is not an error.
    - The known servers from the data that this server has (design Section 6.3 item 3) are not made here: the step does not know the host of this server. ``federation.known_servers.backfill_existing_data`` makes them at the start of the ``api`` process.
    """
    from ..federation import known_servers

    old, new = _V29_KNOWN_SERVERS_TABLE, known_servers.TABLE
    _retire_table_of_other_form(conn, new, _V29_KNOWN_SERVER_COLUMNS, version=76)
    try:
        if _table_exists(conn, old):
            _ensure_column(conn, old, "verified_at", "REAL")
            conn.execute(f"UPDATE {old} SET verified_at=created_at WHERE verified_at IS NULL")
            if not _table_exists(conn, new):
                conn.execute(f"ALTER TABLE {old} RENAME TO {new}")
    except sqlite3.OperationalError:
        if _table_exists(conn, old):
            raise
    known_servers.ensure_schema(conn)
    try:
        if _table_exists(conn, old):
            # Not expected: the two tables are there. A row whose domain the new table does not have moves; the old table goes only when it has no other row.
            columns = ", ".join((*_V29_KNOWN_SERVER_COLUMNS, "verified_at"))
            conn.execute(f"INSERT OR IGNORE INTO {new} ({columns}) SELECT {columns} FROM {old}")
            differ = int(conn.execute(f"SELECT COUNT(*) FROM {old} AS o JOIN {new} AS n ON n.domain = o.domain WHERE n.source IS NOT o.source OR n.created_at IS NOT o.created_at").fetchone()[0])
            if differ:
                _retire_table_v76(conn, old, f"has {differ} row(s) of a domain that {new} has with other values")
            else:
                conn.execute(f"DROP TABLE {old}")
    except sqlite3.OperationalError:
        if _table_exists(conn, old):
            raise

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_domain_moderation (
            domain TEXT PRIMARY KEY,
            severity TEXT NOT NULL CHECK (severity IN ('none', 'limit', 'suspend')),
            reject_media INTEGER NOT NULL DEFAULT 0,
            reject_reports INTEGER NOT NULL DEFAULT 0,
            obfuscate INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
            public_comment TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            created_by INTEGER NOT NULL REFERENCES accounts(id),
            updated_at REAL NOT NULL,
            updated_by INTEGER NOT NULL
        )
        """
    )
    blocks = _V76_OLD_BLOCKS_TABLE
    try:
        if _table_exists(conn, blocks):
            columns = _column_names(conn, blocks)
            if not set(_V76_OLD_BLOCK_COLUMNS) <= columns:
                _retire_table_v76(conn, blocks, "did not have the expected columns, and its rows are not rules")
            else:
                conn.execute(f"INSERT OR IGNORE INTO federation_domain_moderation (domain, severity, note, created_at, created_by, updated_at, updated_by) SELECT domain, 'suspend', note, created_at, created_by, created_at, created_by FROM {blocks}")
                if columns == set(_V76_OLD_BLOCK_COLUMNS):
                    conn.execute(f"DROP TABLE {blocks}")
                else:
                    _retire_table_v76(conn, blocks, "had more columns than expected; its rows are rules now")
    except sqlite3.OperationalError:
        if _table_exists(conn, blocks):
            raise

    conn.execute("CREATE TABLE IF NOT EXISTS federation_server_purges (domain TEXT PRIMARY KEY, purged_at REAL NOT NULL)")


def _migrate_v77_federation_reports(conn: sqlite3.Connection) -> None:
    """v77 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU2b): store inbound Flag moderation reports in claire.db. Idempotent."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reporter_actor_iri TEXT NOT NULL,
            reporter_host TEXT NOT NULL,
            target_actor_iri TEXT NOT NULL,
            object_iris_json TEXT NOT NULL,
            content TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL CHECK (status IN ('open', 'resolved', 'dismissed')),
            created_at REAL NOT NULL,
            resolved_at REAL,
            resolved_by INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
            resolution_note TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_reports_status_id ON federation_reports(status, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_reports_reporter_host ON federation_reports(reporter_host, id)")


def _migrate_v78_profile_media(conn: sqlite3.Connection) -> None:
    """v78 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU2c-1): add actor avatar/header/fields/indexable columns and federation_profile_media table. Idempotent."""
    if not _table_exists(conn, "accounts"):
        return
    cols = _column_names(conn, "accounts")
    if "avatar_media_key" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN avatar_media_key TEXT")
    if "header_media_key" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN header_media_key TEXT")
    if "profile_fields_json" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN profile_fields_json TEXT NOT NULL DEFAULT '[]'")
    if "indexable" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN indexable INTEGER NOT NULL DEFAULT 1")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_profile_media (
            media_id TEXT PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            slot TEXT NOT NULL CHECK (slot IN ('avatar', 'header')),
            store_key TEXT NOT NULL,
            media_type TEXT NOT NULL,
            byte_size INTEGER NOT NULL,
            width INTEGER NOT NULL,
            height INTEGER NOT NULL,
            blurhash TEXT NOT NULL,
            created_at REAL NOT NULL,
            UNIQUE (account_id, slot)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_profile_media_account ON federation_profile_media(account_id)")


def _migrate_v79_portable_identity(conn: sqlite3.Connection) -> None:
    """v79 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU3a): add portable DID/path/gateway/alias/moved_to columns. Idempotent."""
    if _table_exists(conn, "accounts"):
        cols = _column_names(conn, "accounts")
        if "portable_did" not in cols:
            conn.execute("ALTER TABLE accounts ADD COLUMN portable_did TEXT")
        if "portable_actor_path" not in cols:
            conn.execute("ALTER TABLE accounts ADD COLUMN portable_actor_path TEXT")
        if "portable_gateways_json" not in cols:
            conn.execute("ALTER TABLE accounts ADD COLUMN portable_gateways_json TEXT NOT NULL DEFAULT '[]'")
        if "aliases_json" not in cols:
            conn.execute("ALTER TABLE accounts ADD COLUMN aliases_json TEXT NOT NULL DEFAULT '[]'")
        if "moved_to_iri" not in cols:
            conn.execute("ALTER TABLE accounts ADD COLUMN moved_to_iri TEXT")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_portable_did ON accounts(portable_did) WHERE portable_did IS NOT NULL")
    if _table_exists(conn, "federation_objects"):
        obj_cols = _column_names(conn, "federation_objects")
        if "portable_path" not in obj_cols:
            conn.execute("ALTER TABLE federation_objects ADD COLUMN portable_path TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_objects_portable_path ON federation_objects(account_id, portable_path) WHERE portable_path IS NOT NULL")


def _migrate_v80_hashlink_media(conn: sqlite3.Connection) -> None:
    """v80 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU3b): add digest_multibase to federation_profile_media. Idempotent."""
    if not _table_exists(conn, "federation_profile_media"):
        return
    cols = _column_names(conn, "federation_profile_media")
    if "digest_multibase" not in cols:
        conn.execute("ALTER TABLE federation_profile_media ADD COLUMN digest_multibase TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_profile_media_digest ON federation_profile_media(digest_multibase) WHERE digest_multibase IS NOT NULL")


def _migrate_v81_outbox_move(conn: sqlite3.Connection) -> None:
    """v81 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU3c): allow move kind in federation_outbox. Idempotent."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='federation_outbox'").fetchone()
    if row is None or "'move'" in str(row[0]):
        return
    conn.execute("DROP TABLE IF EXISTS federation_outbox_v81_new")
    conn.execute(
        """
        CREATE TABLE federation_outbox_v81_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('create', 'update', 'delete', 'update_actor', 'delete_actor', 'move')),
            object_public_id INTEGER,
            status TEXT NOT NULL CHECK (status IN ('pending', 'handed_off', 'rejected')),
            lease_until REAL,
            error_code TEXT,
            created_at REAL NOT NULL,
            handed_off_at REAL
        )
        """
    )
    cols = "id, account_id, kind, object_public_id, status, lease_until, error_code, created_at, handed_off_at"
    conn.execute(f"INSERT INTO federation_outbox_v81_new ({cols}) SELECT {cols} FROM federation_outbox")
    conn.execute("DROP TABLE federation_outbox")
    conn.execute("ALTER TABLE federation_outbox_v81_new RENAME TO federation_outbox")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_outbox_ready ON federation_outbox(status, id)")


# v82: the agent path wrote this value (renamed from ``agent_client`` to ``agent_plugin`` in v101) into ``documents.meta.extraction_origin`` and wrote the confidence 0.9 into its relations (EXTRACTION_PATH_PARITY_DESIGN.md D1). The reference value of an asserted relation is 1.0.
_V82_AGENT_EXTRACTION_ORIGIN = "agent_plugin"
_V82_AGENT_EXTRACTION_ORIGINS = frozenset({"agent_plugin", "agent_client"})
_V82_AGENT_CONFIDENCE = 0.9
_V82_REFERENCE_CONFIDENCE = 1.0


def _v82_agent_only_sources(conn: sqlite3.Connection, raw_sources: object, agent_documents: dict[str, bool]) -> bool:
    """Return True only when ``raw_sources`` is the JSON text of a list with one or more entries, and each entry is the ID of a document whose ``meta.extraction_origin`` is ``agent_plugin`` (or legacy ``agent_client``). All other data gives False: text that is not JSON, a value that is not a list, an empty list, an entry that is not text, an ID without a document row, and a document ``meta`` that is not a JSON object. ``agent_documents`` keeps the answer for each document ID of this run."""
    if not isinstance(raw_sources, str):
        return False
    try:
        sources = json.loads(raw_sources)
    except (ValueError, RecursionError):
        return False
    if not isinstance(sources, list) or not sources:
        return False
    for source in sources:
        if not isinstance(source, str):
            return False
        is_agent = agent_documents.get(source)
        if is_agent is None:
            is_agent = False
            doc_row = conn.execute("SELECT meta FROM documents WHERE id = ?", (source,)).fetchone()
            if doc_row is not None and isinstance(doc_row[0], str):
                try:
                    meta = json.loads(doc_row[0])
                except (ValueError, RecursionError):
                    meta = None
                is_agent = isinstance(meta, dict) and meta.get("extraction_origin") in _V82_AGENT_EXTRACTION_ORIGINS
            agent_documents[source] = is_agent
        if not is_agent:
            return False
    return True


def _migrate_v82_agent_relation_confidence(conn: sqlite3.Connection) -> None:
    """v82 (SCHEMA_VERSIONING.md "v82", EXTRACTION_PATH_PARITY_DESIGN.md Section 9.6 ``PX6``, owner decision ``PO2``): set the confidence 1.0 on the relations that only the agent path stored with 0.9. Idempotent; it runs at each ``init_db`` call (server start, ingest service, and CLI commands open the database through ``init_db``), changes no other row, and needs no operator action.

    A relation changes only when all these conditions are true: ``origin = 'asserted'``, ``confidence = 0.9``, ``sources`` has one or more entries, and each entry is a document with ``meta.extraction_origin = 'agent_client'`` (``_v82_agent_only_sources``). A relation with another confidence, with a source that is not such a document, with no source, or with ``sources`` that is not a JSON list stays as it is.

    For each relation that changes, the step also sets 1.0 on these rows, and only where their confidence is 0.9. The proposition updates do not look at ``superseded_at``.

    (1) The asserted propositions of the same knowledge base, subject, predicate, and object (the rows that ``upsert_relation`` mirrors). An asserted proposition of the same edge with another confidence (for example 0.6) stays as it is.

    (2) The symmetric edge in the opposite direction, only when the TBox materializes the relation type as symmetric (``symmetric`` and ``materialize_symmetry``) and the source is not the target (``materialize_symmetry_for_edge`` makes no symmetric edge for a self-loop). The step looks for the ``relations`` row in the opposite direction with ``origin = 'rule_inferred'``, ``rule_id = 'RULE_SYMMETRY'``, and confidence 0.9:

    - (a) When such a row matches, the row and the ``propositions`` rows in the opposite direction with ``origin = 'rule_inferred'``, ``rule_id = 'RULE_SYMMETRY'``, and confidence 0.9 change only when the ``sources`` of the row pass the same source check. When the check fails, the row and these propositions stay as they are.
    - (b) When no such row matches (the row in the opposite direction is not there, is asserted or ``cross_linked``, has another ``rule_id``, or has another confidence), the ``propositions`` rows in the opposite direction with ``origin = 'rule_inferred'``, ``rule_id = 'RULE_SYMMETRY'``, and confidence 0.9 change without a source check, because only the symmetry rule of the agent relation writes them.

    The step does not stop ``init_db``: on an error it puts back the rows that it changed (savepoint), writes a warning, and the next ``init_db`` call does the step again.
    """
    if not _table_exists(conn, "relations") or not _table_exists(conn, "documents"):
        return
    if not {"kb_id", "origin", "rule_id", "sources", "confidence"}.issubset(_column_names(conn, "relations")):
        return
    has_propositions = _table_exists(conn, "propositions")
    from ..ontology.tbox import get_tbox

    registry = get_tbox()
    old_conf = _V82_AGENT_CONFIDENCE
    new_conf = _V82_REFERENCE_CONFIDENCE
    agent_documents: dict[str, bool] = {}
    relations_changed = 0
    conn.execute("SAVEPOINT v82_agent_relation_confidence")
    try:
        candidates = conn.execute("SELECT id, kb_id, type, source_id, target_id, sources FROM relations WHERE origin = 'asserted' AND confidence = ?", (old_conf,)).fetchall()
        for rel_id, kb_id, rel_type, source_id, target_id, raw_sources in candidates:
            if not _v82_agent_only_sources(conn, raw_sources, agent_documents):
                continue
            relations_changed += conn.execute("UPDATE relations SET confidence = ? WHERE id = ? AND kb_id = ? AND origin = 'asserted' AND confidence = ?", (new_conf, rel_id, kb_id, old_conf)).rowcount
            if has_propositions:
                conn.execute("UPDATE propositions SET confidence = ? WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND origin = 'asserted' AND confidence = ?", (new_conf, kb_id, source_id, rel_type, target_id, old_conf))
            # The symmetric edge: the same rule as ``materialize_symmetry_for_edge`` gives its type and its direction.
            rdef = registry.get_relation(rel_type) if isinstance(rel_type, str) else None
            if rdef is None or not (rdef.symmetric and rdef.materialize_symmetry) or source_id == target_id:
                continue
            rev_type = rdef.inverse_of or rdef.name
            sym_row = conn.execute("SELECT id, sources FROM relations WHERE kb_id = ? AND type = ? AND source_id = ? AND target_id = ? AND origin = 'rule_inferred' AND rule_id = 'RULE_SYMMETRY' AND confidence = ?", (kb_id, rev_type, target_id, source_id, old_conf)).fetchone()
            if sym_row is not None:
                if not _v82_agent_only_sources(conn, sym_row[1], agent_documents):
                    continue
                conn.execute("UPDATE relations SET confidence = ? WHERE id = ? AND kb_id = ? AND origin = 'rule_inferred' AND rule_id = 'RULE_SYMMETRY' AND confidence = ?", (new_conf, sym_row[0], kb_id, old_conf))
            if has_propositions:
                conn.execute("UPDATE propositions SET confidence = ? WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND origin = 'rule_inferred' AND rule_id = 'RULE_SYMMETRY' AND confidence = ?", (new_conf, kb_id, target_id, rev_type, source_id, old_conf))
    except Exception:  # noqa: BLE001
        conn.execute("ROLLBACK TO SAVEPOINT v82_agent_relation_confidence")
        conn.execute("RELEASE SAVEPOINT v82_agent_relation_confidence")
        logger.warning("schema v82: the confidence step for agent-path relations did not complete; no row changed, and the next init_db call does the step again", exc_info=True)
        return
    conn.execute("RELEASE SAVEPOINT v82_agent_relation_confidence")
    if relations_changed:
        logger.info("schema v82: set confidence %.1f on %d asserted relations that only the agent path stored with %.1f", new_conf, relations_changed, old_conf)


# v83: the judgement request ids that the server issued to the agent client for one claim of a staged document (EXTRACTION_PATH_PARITY_DESIGN.md Section 11.1, owner decision ``PO9`` option C).
CLIENT_JUDGEMENT_REQUESTS_TABLE = "client_judgement_requests"
CLIENT_JUDGEMENT_REQUEST_KINDS = ("same_entity", "relationship", "watch")
_V83_COLUMNS = ("document_id", "claim_token", "request_id", "kind", "issued_at", "kb_id")
# The columns of the first form of the v83 table (before ``kb_id``; never on a production server). The step copies its rows into the table of v83.
_V83_FIRST_FORM_COLUMNS = ("document_id", "claim_token", "request_id", "kind", "issued_at")
_V83_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS client_judgement_requests (
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    claim_token TEXT NOT NULL,
    request_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    issued_at REAL NOT NULL,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    PRIMARY KEY (document_id, claim_token, request_id)
)
"""


def _migrate_v83_client_judgement_requests(conn: sqlite3.Connection) -> None:
    """v83 (SCHEMA_VERSIONING.md "v83", EXTRACTION_PATH_PARITY_DESIGN.md Section 11.1 ``PO9`` option C, unit ``PP3``): make the table ``client_judgement_requests``. Idempotent; it runs at each ``init_db`` call and needs no operator action.

    The primary key ``(document_id, claim_token, request_id)`` is also the index for the lookup of the ids of one claim. A row goes away with its document (``ON DELETE CASCADE``) and when the claim ends (``delete_client_judgement_requests``). ``kb_id`` is the knowledge base of the document: the account restore (``account_backup._restore_theme``) deletes and restores each table with a ``kb_id`` column, thus it also deletes the rows of the documents that it deletes, and its foreign key check finds no row without its document.

    A table of the first form of v83 (exactly the columns of v83 without ``kb_id``) gets a new form: the step copies each row whose document exists, with the ``kb_id`` of the document, into the new table and deletes the old table (a row without its document is a row that the cascade deletes; the log gets their number). A table of this name with other columns is not deleted: it gets the name ``client_judgement_requests_retired_v83`` (or ``..._retired_v83_<n>``), the log gets a warning, and the step makes a new table. The step does not stop ``init_db``: on an error it puts back its changes (savepoint), writes a warning, and the next ``init_db`` call does the step again.
    """
    if not _table_exists(conn, "documents") or not _table_exists(conn, "knowledge_bases"):
        return
    table = CLIENT_JUDGEMENT_REQUESTS_TABLE
    conn.execute("SAVEPOINT v83_client_judgement_requests")
    try:
        columns = set(_column_names(conn, table)) if _table_exists(conn, table) else set()
        if columns == set(_V83_FIRST_FORM_COLUMNS):
            first_form = f"{table}_v83_first_form"
            suffix = 1
            while _table_exists(conn, first_form):
                suffix += 1
                first_form = f"{table}_v83_first_form_{suffix}"
            conn.execute(f"ALTER TABLE {table} RENAME TO {first_form}")
            conn.execute(_V83_CREATE_SQL)
            copied = conn.execute(f"INSERT OR IGNORE INTO {table} (document_id, claim_token, request_id, kind, issued_at, kb_id) SELECT r.document_id, r.claim_token, r.request_id, r.kind, r.issued_at, d.kb_id FROM {first_form} r JOIN documents d ON d.id = r.document_id").rowcount
            total = int(conn.execute(f"SELECT COUNT(*) FROM {first_form}").fetchone()[0])
            conn.execute(f"DROP TABLE {first_form}")
            if total != copied:
                logger.info("schema v83: %d rows of %s had no document and were not copied", total - copied, table)
        elif columns and not set(_V83_COLUMNS).issubset(columns):
            retired = f"{table}_retired_v83"
            suffix = 1
            while _table_exists(conn, retired):
                suffix += 1
                retired = f"{table}_retired_v83_{suffix}"
            conn.execute(f"ALTER TABLE {table} RENAME TO {retired}")
            logger.warning("schema v83: the table %s did not have the expected columns; it now has the name %s, and a new table is made", table, retired)
        conn.execute(_V83_CREATE_SQL)
    except Exception:  # noqa: BLE001
        conn.execute("ROLLBACK TO SAVEPOINT v83_client_judgement_requests")
        conn.execute("RELEASE SAVEPOINT v83_client_judgement_requests")
        logger.warning("schema v83: the table client_judgement_requests was not made; the next init_db call does the step again", exc_info=True)
        return
    conn.execute("RELEASE SAVEPOINT v83_client_judgement_requests")


def record_client_judgement_requests(conn: sqlite3.Connection, document_id: str, claim_token: str, requests: Iterable[tuple[str, str]], *, now: float | None = None) -> int:
    """Record the judgement request ids that the server issued for one claim (``PO9`` option C). ``requests`` holds ``(request_id, kind)`` pairs; ``kind`` is one of ``CLIENT_JUDGEMENT_REQUEST_KINDS``.

    An id that the claim has already is not changed (``INSERT OR IGNORE``; the first ``issued_at`` and ``kind`` stay). The function writes only while ``claim_token`` is the current claim of the document (``documents.claim_token``); for another claim it writes no row. Each insert is one statement that reads the document row (``INSERT ... SELECT ... FROM documents WHERE id=? AND claim_token=?``), thus the check of the claim and the write cannot see two states of the document, and the row gets the ``kb_id`` of the document. Return the number of new rows. The function does not commit: the caller owns the transaction.
    """
    if not document_id or not claim_token:
        raise ValueError("document_id and claim_token are required")
    rows: list[tuple[str, str]] = []
    for request_id, kind in requests:
        if not isinstance(request_id, str) or not request_id:
            raise ValueError(f"invalid judgement request id: {request_id!r}")
        if kind not in CLIENT_JUDGEMENT_REQUEST_KINDS:
            raise ValueError(f"invalid judgement request kind: {kind!r}")
        rows.append((request_id, kind))
    if not rows:
        return 0
    stamp = time.time() if now is None else float(now)
    added = 0
    for request_id, kind in rows:
        added += conn.execute("INSERT OR IGNORE INTO client_judgement_requests (document_id, claim_token, request_id, kind, issued_at, kb_id) SELECT id, claim_token, ?, ?, ?, kb_id FROM documents WHERE id=? AND claim_token=?", (request_id, kind, stamp, document_id, claim_token)).rowcount
    return added


def issued_client_judgement_requests(conn: sqlite3.Connection, document_id: str, claim_token: str) -> dict[str, str]:
    """Return ``{request_id: kind}`` of each judgement request id that the server issued for one claim of the document. An id that is not in the result was never issued for this claim (``unknown_judgement_request``)."""
    if not document_id or not claim_token:
        return {}
    return {str(row[0]): str(row[1]) for row in conn.execute("SELECT request_id, kind FROM client_judgement_requests WHERE document_id=? AND claim_token=?", (document_id, claim_token)).fetchall()}


def delete_client_judgement_requests(conn: sqlite3.Connection, document_id: str) -> int:
    """Delete the issued judgement request ids of each claim of the document. Call it when a claim ends (commit, a new claim, a restage, a status change that clears the claim). A document has at most one claim at a time, thus the rows of the document are the rows of the claim that ends. Return the number of deleted rows. The function does not commit: the caller owns the transaction."""
    if not document_id:
        return 0
    return conn.execute("DELETE FROM client_judgement_requests WHERE document_id=?", (document_id,)).rowcount


def _migrate_v73_direct_kb_reference_layers(conn: sqlite3.Connection) -> None:
    """v73: allow direct knowledge-base reference layer subscriptions, bridges, and suggestions alongside theme-anchored rows without data loss. Idempotent."""

    def _col_notnull(table: str, col: str) -> int | None:
        for row in conn.execute(f"PRAGMA table_info({table})").fetchall():
            if str(row[1]) == col:
                return int(row[3])
        return None

    def _index_sql(index_name: str) -> str:
        row = conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (index_name,)).fetchone()
        return str(row[0] or "") if row is not None else ""

    has_subs = _table_exists(conn, "kb_layer_subscriptions")
    has_bridges = _table_exists(conn, "cross_layer_bridges")
    has_sugs = _table_exists(conn, "cross_layer_bridge_suggestions")
    if not (has_subs or has_bridges or has_sugs):
        return

    subs_cols = _column_names(conn, "kb_layer_subscriptions") if has_subs else set()
    bridges_cols = _column_names(conn, "cross_layer_bridges") if has_bridges else set()
    rebuild_subs = has_subs and ("target_kb_id" not in subs_cols or _col_notnull("kb_layer_subscriptions", "target_theme_id") == 1)
    rebuild_bridges = has_bridges and ("target_kb_id" not in bridges_cols or _col_notnull("cross_layer_bridges", "target_theme_id") == 1)
    rebuild_sugs = has_sugs and (_col_notnull("cross_layer_bridge_suggestions", "target_theme_id") == 1)

    need_rebuild = rebuild_subs or rebuild_bridges or rebuild_sugs
    foreign_keys_on = bool(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    if need_rebuild and foreign_keys_on:
        if conn.in_transaction:
            conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")

    try:
        conn.execute("SAVEPOINT v73_direct_kb_reference_layers")
        try:
            if rebuild_subs:
                conn.execute("DROP TABLE IF EXISTS kb_layer_subscriptions_v73")
                conn.execute(
                    """
                    CREATE TABLE kb_layer_subscriptions_v73 (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
                        target_theme_id INTEGER REFERENCES themes(id) ON DELETE CASCADE,
                        target_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE CASCADE,
                        preferred_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL,
                        mode TEXT NOT NULL DEFAULT 'active' CHECK (mode IN ('active', 'paused', 'stale')),
                        auto_ground_ingest INTEGER NOT NULL DEFAULT 1 CHECK (auto_ground_ingest IN (0, 1)),
                        created_by_account_id INTEGER,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        UNIQUE(kb_id, target_theme_id),
                        CHECK ((target_theme_id IS NOT NULL AND target_kb_id IS NULL) OR (target_theme_id IS NULL AND target_kb_id IS NOT NULL))
                    )
                    """
                )
                target_kb_expr = "target_kb_id" if "target_kb_id" in subs_cols else "NULL"
                conn.execute(
                    f"""
                    INSERT INTO kb_layer_subscriptions_v73 (id, kb_id, target_theme_id, target_kb_id, preferred_kb_id, mode, auto_ground_ingest, created_by_account_id, created_at, updated_at)
                    SELECT id, kb_id, target_theme_id, {target_kb_expr}, preferred_kb_id, mode, auto_ground_ingest, created_by_account_id, created_at, updated_at
                    FROM kb_layer_subscriptions
                    """
                )
                conn.execute("DROP TABLE kb_layer_subscriptions")
                conn.execute("ALTER TABLE kb_layer_subscriptions_v73 RENAME TO kb_layer_subscriptions")

            if has_subs:
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_kb_layer_subscriptions_unique_theme ON kb_layer_subscriptions(kb_id, target_theme_id) WHERE target_theme_id IS NOT NULL")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_kb_layer_subscriptions_unique_kb ON kb_layer_subscriptions(kb_id, target_kb_id) WHERE target_kb_id IS NOT NULL")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_kb_layer_subscriptions_kb ON kb_layer_subscriptions(kb_id, mode)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_kb_layer_subscriptions_theme ON kb_layer_subscriptions(target_theme_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_kb_layer_subscriptions_target_kb ON kb_layer_subscriptions(target_kb_id)")

            if rebuild_bridges:
                conn.execute("DROP TABLE IF EXISTS cross_layer_bridges_v73")
                conn.execute(
                    """
                    CREATE TABLE cross_layer_bridges_v73 (
                        id TEXT PRIMARY KEY,
                        source_kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
                        source_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
                        source_document_id TEXT REFERENCES documents(id) ON DELETE SET NULL,
                        target_theme_id INTEGER REFERENCES themes(id) ON DELETE CASCADE,
                        target_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE CASCADE,
                        resolved_target_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL,
                        resolved_target_entity_id TEXT,
                        target_norm_name TEXT NOT NULL,
                        target_entity_type TEXT NOT NULL,
                        bridge_kind TEXT NOT NULL CHECK (bridge_kind IN ('about_work', 'discusses_fictional', 'based_on_real', 'same_subject_cross_layer', 'canon_variant_of')),
                        origin TEXT NOT NULL CHECK (origin IN ('ingest_grounded', 'manual', 'suggestion_accepted')),
                        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'stale', 'rejected')),
                        confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
                        rationale TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        CHECK (target_theme_id IS NOT NULL OR target_kb_id IS NOT NULL)
                    )
                    """
                )
                bridge_target_kb_expr = "target_kb_id" if "target_kb_id" in bridges_cols else "NULL"
                conn.execute(
                    f"""
                    INSERT INTO cross_layer_bridges_v73 (id, source_kb_id, source_entity_id, source_document_id, target_theme_id, target_kb_id, resolved_target_kb_id, resolved_target_entity_id, target_norm_name, target_entity_type, bridge_kind, origin, status, confidence, rationale, created_at, updated_at)
                    SELECT id, source_kb_id, source_entity_id, source_document_id, target_theme_id, {bridge_target_kb_expr}, resolved_target_kb_id, resolved_target_entity_id, target_norm_name, target_entity_type, bridge_kind, origin, status, confidence, rationale, created_at, updated_at
                    FROM cross_layer_bridges
                    """
                )
                conn.execute("DROP TABLE cross_layer_bridges")
                conn.execute("ALTER TABLE cross_layer_bridges_v73 RENAME TO cross_layer_bridges")

            if has_bridges:
                bridge_idx_sql = _index_sql("idx_cross_layer_bridges_unique")
                if rebuild_bridges or "COALESCE(target_kb_id, 0)" not in bridge_idx_sql:
                    conn.execute("DROP INDEX IF EXISTS idx_cross_layer_bridges_unique")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cross_layer_bridges_unique ON cross_layer_bridges(source_kb_id, source_entity_id, COALESCE(target_theme_id, 0), COALESCE(target_kb_id, 0), COALESCE(resolved_target_entity_id, target_norm_name), bridge_kind)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_cross_layer_bridges_source ON cross_layer_bridges(source_kb_id, source_entity_id, status)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_cross_layer_bridges_theme ON cross_layer_bridges(target_theme_id, resolved_target_kb_id, status)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_cross_layer_bridges_target_kb ON cross_layer_bridges(target_kb_id, resolved_target_kb_id, status)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_cross_layer_bridges_doc ON cross_layer_bridges(source_kb_id, source_document_id)")

            if rebuild_sugs:
                conn.execute("DROP TABLE IF EXISTS cross_layer_bridge_suggestions_v73")
                conn.execute(
                    """
                    CREATE TABLE cross_layer_bridge_suggestions_v73 (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        source_kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
                        source_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
                        source_document_id TEXT REFERENCES documents(id) ON DELETE CASCADE,
                        target_theme_id INTEGER REFERENCES themes(id) ON DELETE CASCADE,
                        target_kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
                        target_entity_id TEXT NOT NULL,
                        target_norm_name TEXT NOT NULL,
                        target_entity_type TEXT NOT NULL,
                        proposed_bridge_kind TEXT NOT NULL CHECK (proposed_bridge_kind IN ('about_work', 'discusses_fictional', 'based_on_real', 'same_subject_cross_layer', 'canon_variant_of')),
                        score REAL NOT NULL CHECK (score >= 0.0 AND score <= 1.0),
                        status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'dismissed')),
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO cross_layer_bridge_suggestions_v73 (id, source_kb_id, source_entity_id, source_document_id, target_theme_id, target_kb_id, target_entity_id, target_norm_name, target_entity_type, proposed_bridge_kind, score, status, created_at, updated_at)
                    SELECT id, source_kb_id, source_entity_id, source_document_id, target_theme_id, target_kb_id, target_entity_id, target_norm_name, target_entity_type, proposed_bridge_kind, score, status, created_at, updated_at
                    FROM cross_layer_bridge_suggestions
                    """
                )
                conn.execute("DROP TABLE cross_layer_bridge_suggestions")
                conn.execute("ALTER TABLE cross_layer_bridge_suggestions_v73 RENAME TO cross_layer_bridge_suggestions")

            if has_sugs:
                sug_idx_sql = _index_sql("idx_cross_layer_suggestions_unique")
                if rebuild_sugs or "COALESCE(target_theme_id, 0)" not in sug_idx_sql:
                    conn.execute("DROP INDEX IF EXISTS idx_cross_layer_suggestions_unique")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cross_layer_suggestions_unique ON cross_layer_bridge_suggestions(source_kb_id, source_entity_id, COALESCE(target_theme_id, 0), target_kb_id, target_entity_id, proposed_bridge_kind)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_cross_layer_suggestions_kb_status ON cross_layer_bridge_suggestions(source_kb_id, status, score DESC)")
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT v73_direct_kb_reference_layers")
            conn.execute("RELEASE SAVEPOINT v73_direct_kb_reference_layers")
            raise
        conn.execute("RELEASE SAVEPOINT v73_direct_kb_reference_layers")
    finally:
        if need_rebuild and foreign_keys_on:
            conn.execute("PRAGMA foreign_keys = ON")


def _migrate_v71_cross_layer_bridges(conn: sqlite3.Connection) -> None:
    """v71 (DESIGN-CROSS-LAYER-BRIDGE-20261206 Section 5): add themes.canonical_kb_id, layer subscription, bridge, and suggestion tables, and default quota setting idempotently."""
    if _table_exists(conn, "themes"):
        _ensure_column(conn, "themes", "canonical_kb_id", "INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kb_layer_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            target_theme_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE,
            preferred_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL,
            mode TEXT NOT NULL DEFAULT 'active' CHECK (mode IN ('active', 'paused', 'stale')),
            auto_ground_ingest INTEGER NOT NULL DEFAULT 1 CHECK (auto_ground_ingest IN (0, 1)),
            created_by_account_id INTEGER,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE(kb_id, target_theme_id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kb_layer_subscriptions_kb ON kb_layer_subscriptions(kb_id, mode)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kb_layer_subscriptions_theme ON kb_layer_subscriptions(target_theme_id)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cross_layer_bridges (
            id TEXT PRIMARY KEY,
            source_kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            source_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            source_document_id TEXT REFERENCES documents(id) ON DELETE SET NULL,
            target_theme_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE,
            resolved_target_kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL,
            resolved_target_entity_id TEXT,
            target_norm_name TEXT NOT NULL,
            target_entity_type TEXT NOT NULL,
            bridge_kind TEXT NOT NULL CHECK (bridge_kind IN ('about_work', 'discusses_fictional', 'based_on_real', 'same_subject_cross_layer', 'canon_variant_of')),
            origin TEXT NOT NULL CHECK (origin IN ('ingest_grounded', 'manual', 'suggestion_accepted')),
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'stale', 'rejected')),
            confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
            rationale TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cross_layer_bridges_unique ON cross_layer_bridges(source_kb_id, source_entity_id, target_theme_id, COALESCE(resolved_target_entity_id, target_norm_name), bridge_kind)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cross_layer_bridges_source ON cross_layer_bridges(source_kb_id, source_entity_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cross_layer_bridges_theme ON cross_layer_bridges(target_theme_id, resolved_target_kb_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cross_layer_bridges_doc ON cross_layer_bridges(source_kb_id, source_document_id)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cross_layer_bridge_suggestions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            source_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            source_document_id TEXT REFERENCES documents(id) ON DELETE CASCADE,
            target_theme_id INTEGER NOT NULL REFERENCES themes(id) ON DELETE CASCADE,
            target_kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            target_entity_id TEXT NOT NULL,
            target_norm_name TEXT NOT NULL,
            target_entity_type TEXT NOT NULL,
            proposed_bridge_kind TEXT NOT NULL CHECK (proposed_bridge_kind IN ('about_work', 'discusses_fictional', 'based_on_real', 'same_subject_cross_layer', 'canon_variant_of')),
            score REAL NOT NULL CHECK (score >= 0.0 AND score <= 1.0),
            status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'dismissed')),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cross_layer_suggestions_unique ON cross_layer_bridge_suggestions(source_kb_id, source_entity_id, target_theme_id, target_entity_id, proposed_bridge_kind)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cross_layer_suggestions_kb_status ON cross_layer_bridge_suggestions(source_kb_id, status, score DESC)")

    if _table_exists(conn, "server_settings"):
        conn.execute(
            "INSERT OR IGNORE INTO server_settings (key, value, updated_at, updated_by) VALUES ('max_layer_subscriptions_per_kb', '12', ?, NULL)",
            (time.time(),),
        )


def _migrate_v61_account_time_zone(conn: sqlite3.Connection) -> None:
    """v61 (SCHEMA_VERSIONING.md "v61", TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.7): the time zone of an account. ``accounts.time_zone`` is the IANA name that the person selected (NULL: automatic). ``accounts.time_zone_seen`` is the IANA name that a browser of the account reported last (NULL: no report). No row gets a value. Idempotent; it runs at each start."""
    if _table_exists(conn, "accounts"):
        _ensure_column(conn, "accounts", "time_zone", "TEXT")
        _ensure_column(conn, "accounts", "time_zone_seen", "TEXT")


def _migrate_v62_log_retention_days(conn: sqlite3.Connection) -> None:
    """v62 (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8 "Retention (TD13)"): the server setting ``server_settings.log_retention_days`` gets the value 92 when the key is absent, thus the value is visible in the database. A stored value stays. Idempotent; it runs at each start."""
    if not _table_exists(conn, "server_settings"):
        return
    from ..ops.log_retention import LOG_RETENTION_DAYS_INITIAL, LOG_RETENTION_DAYS_KEY

    conn.execute(
        "INSERT OR IGNORE INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, NULL)",
        (LOG_RETENTION_DAYS_KEY, str(LOG_RETENTION_DAYS_INITIAL), time.time()),
    )


def _replace_alias_correction_trigger(conn: sqlite3.Connection) -> None:
    """Drop and make the trigger ``alias_correction_entity_deleted`` again when its stored text is not the current text (a development database of v63 can have an older form). Make it when it is absent."""
    if not _table_exists(conn, "entities"):
        return
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='alias_correction_entity_deleted'").fetchone()
    # SQLite stores the text without "IF NOT EXISTS" and without the last semicolon.
    wanted = " ".join(ALIAS_CORRECTION_ENTITY_DELETED_TRIGGER.replace("CREATE TRIGGER IF NOT EXISTS", "CREATE TRIGGER", 1).split()).rstrip(";")
    if row is not None and " ".join(str(row[0] or "").split()).rstrip(";") == wanted:
        return
    conn.execute("DROP TRIGGER IF EXISTS alias_correction_entity_deleted")
    conn.execute(ALIAS_CORRECTION_ENTITY_DELETED_TRIGGER)


def _migrate_v63_alias_correction(conn: sqlite3.Connection) -> None:
    """v63 (SCHEMA_VERSIONING.md "v63", ALIAS_CORRECTION_DESIGN.md Sections 11.3, 12.1, 15): the schema script makes the alias correction tables. This step makes the entity delete trigger (it drops and makes it again when its stored text is different) and writes the initial server settings of the alias correction when a key is absent (``INSERT OR IGNORE``): sweep switch off, interval 24 hours, roles ``propose``, required streak 10. The thresholds and the run caps get no value. A stored value stays. Idempotent; it runs at each start."""
    _replace_alias_correction_trigger(conn)
    if not _table_exists(conn, "server_settings"):
        return
    from .alias_correction import INITIAL_SETTINGS

    now = time.time()
    for key, value in INITIAL_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, NULL)", (key, value, now))


def _migrate_v84_oauth_client_api(conn: sqlite3.Connection) -> None:
    """v84 (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit ``FNU5``): add the columns ``api``, ``website``, and ``scopes`` to ``oauth_clients``. Idempotent; it runs at each ``init_db`` call and needs no operator action.

    Each row that exists is a client of ``/oauth/register`` and gets ``api`` = ``'mcp'`` (the column default). No row and no other column changes.
    """
    if not _table_exists(conn, "oauth_clients"):
        return
    _ensure_column(conn, "oauth_clients", "api", "TEXT NOT NULL DEFAULT 'mcp'")
    _ensure_column(conn, "oauth_clients", "website", "TEXT")
    _ensure_column(conn, "oauth_clients", "scopes", "TEXT")


_UNIT_WORLDVIEW_DECL = "TEXT CHECK (worldview IN ('real', 'fictional'))"
_V85_UNIT_TABLES = ("entities", "propositions", "proposition_evidence", "relations")
_V85_DOCUMENT_HINT_COLUMN = "worldview_hint"
_V86_REPUTATION_COLUMNS = ("fiction_share", "fiction_like_documents", "campaign_day")
_V86_REPUTATION_SETTINGS = ("reputation_fiction_share_limited", "reputation_fiction_share_low")


def _drop_column(conn: sqlite3.Connection, table: str, column: str, *, step: str) -> bool:
    """Drop one column when it is there. Return True when the column is absent after the call.

    An index of the table, a view, or a trigger whose text names the column stops ``ALTER TABLE ... DROP COLUMN``, thus the function drops each such object first. It never raises for a database error: it writes a warning, the column stays, and the next ``init_db`` call tries again (the start of the server continues).
    """
    if column not in _column_names(conn, table):
        return True
    try:
        for kind, name in conn.execute("SELECT type, name FROM sqlite_master WHERE ((type = 'index' AND tbl_name = ?) OR type IN ('view', 'trigger')) AND sql LIKE ?", (table, f"%{column}%")).fetchall():
            conn.execute(f'DROP {str(kind).upper()} IF EXISTS "{name}"')
            logger.warning("schema %s: dropped the %s %s, because it names the retired column %s.%s", step, kind, name, table, column)
        conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    except sqlite3.Error as exc:
        if column not in _column_names(conn, table):
            # A second process dropped the column between the check and the statement.
            return True
        logger.warning("schema %s: the column %s.%s stays (%s); the next init_db call tries again", step, table, column, exc)
        return False
    return True


def _migrate_v85_unit_worldview(conn: sqlite3.Connection) -> None:
    """v85 (SCHEMA_VERSIONING.md "v85", KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Sections 6 and 15): the worldview belongs to a knowledge unit, not to a document and not to a personal knowledge base. Idempotent; it runs at each ``init_db`` call and needs no operator action.

    1. ``entities``, ``propositions``, ``proposition_evidence``, and ``relations`` get the column ``worldview`` (``'real'`` | ``'fictional'``; ``NULL`` = not judged). Each row that exists is not judged.
    2. ``documents.worldview_hint`` is dropped, with all its values (``real``, ``fictional``, ``mixed``).
    3. ``knowledge_bases.effective_knowledge_type`` becomes ``NULL`` for each personal knowledge base: the promotion of a personal knowledge base to ``fictional`` is undone. A shared knowledge base keeps its value.

    ``kb_worldview_overrides`` and ``kb_document_matches`` stay as they are. No v65 object served only the document hint or the promotion of a personal knowledge base: v65 made no trigger, and its one index is on the audit table.
    """
    for table in _V85_UNIT_TABLES:
        if _table_exists(conn, table):
            _ensure_column(conn, table, "worldview", _UNIT_WORLDVIEW_DECL)
    if _table_exists(conn, "documents"):
        _drop_column(conn, "documents", _V85_DOCUMENT_HINT_COLUMN, step="v85")
    if _table_exists(conn, "knowledge_bases") and {"effective_knowledge_type", "is_personal"} <= _column_names(conn, "knowledge_bases"):
        reset = conn.execute("UPDATE knowledge_bases SET effective_knowledge_type = NULL WHERE COALESCE(is_personal, 0) = 1 AND effective_knowledge_type IS NOT NULL").rowcount
        if reset:
            logger.info("schema v85: cleared the worldview of %d personal knowledge base(s)", reset)


def _migrate_v86_reputation_without_fiction(conn: sqlite3.Connection) -> None:
    """v86 (SCHEMA_VERSIONING.md "v86", KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 11): ``account_reputation`` loses ``fiction_share`` and ``fiction_like_documents`` (the fiction reputation) and ``campaign_day`` (the day of the last standing message of the retired campaign), and ``server_settings`` loses the two fiction share limits. Idempotent; it runs at each ``init_db`` call and needs no operator action.

    SQLite builds the table again for each ``DROP COLUMN``: each row and each other column stays (also a column that this code does not know).
    """
    if _table_exists(conn, "account_reputation"):
        for column in _V86_REPUTATION_COLUMNS:
            _drop_column(conn, "account_reputation", column, step="v86")
    if _table_exists(conn, "server_settings"):
        conn.execute(f"DELETE FROM server_settings WHERE key IN ({', '.join('?' for _ in _V86_REPUTATION_SETTINGS)})", _V86_REPUTATION_SETTINGS)


_V87_SIGNATURE_COLUMNS = ("kb_id", "knowledge_type", "embed_model", "entities", "centroid", "visible_documents", "computed_at")
# The same table as the v28 DDL of ``kb_signatures``, with another name: the step fills it and then gives it the name ``kb_signatures``.
_V87_SIGNATURES_DDL = """
CREATE TABLE kb_signatures_v87 (
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    knowledge_type TEXT NOT NULL CHECK (knowledge_type IN ('real', 'fictional')),
    embed_model TEXT NOT NULL DEFAULT '',
    entities TEXT NOT NULL,
    centroid BLOB,
    visible_documents INTEGER NOT NULL,
    computed_at REAL NOT NULL,
    PRIMARY KEY (kb_id, knowledge_type)
)
"""
# The time of the last theme judgement run: ``collaboration.theme_judgement.LAST_RUN_KEY`` (the store does not import the collaboration package).
_V87_THEME_JUDGEMENT_LAST_RUN_KEY = "theme_judgement_last_run"


def _primary_key_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    """The columns of the primary key of a table, in the sequence of the key."""
    rows = [row for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall() if int(row[5] or 0) > 0]
    return [str(row[1]) for row in sorted(rows, key=lambda row: int(row[5]))]


def _migrate_v87_signature_per_knowledge_type(conn: sqlite3.Connection) -> None:
    """v87 (SCHEMA_VERSIONING.md "v87", KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10): a personal knowledge base can be a member of themes of the two knowledge types, thus it can have a signature of each type. ``kb_signatures`` gets the key ``(kb_id, knowledge_type)`` in place of ``kb_id``. Idempotent: the step changes data only while the table has the old key. It needs no operator action.

    1. The step builds the table again with the new key. A signature is a cache that each theme judgement run computes again. The rows of the shared knowledge bases stay. The rows of the personal knowledge bases go, because the old model computed them from the worldview of the whole knowledge base.
    2. Each computed membership of a personal knowledge base in a ``fictional`` theme goes (a row of ``theme_knowledge_bases`` with ``pinned = 0`` and ``excluded = 0``): the old model made it from the worldview of the whole knowledge base, and after v85 no unit of a personal knowledge base is judged. A pinned or an excluded row (an adjustment of the admin) stays. A computed membership in a ``real`` theme stays until the next run computes it again (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 8.2 rule 6).
    3. The time of the last theme judgement run goes. Thus the next service cycle starts a run, and the run computes the signatures of the personal knowledge bases.

    The three changes are one unit (a savepoint). When a database error occurs, nothing changes, the log gets a warning, the start continues, and the next ``init_db`` call tries again.
    """
    if not _table_exists(conn, "kb_signatures") or not _table_exists(conn, "knowledge_bases") or _primary_key_columns(conn, "kb_signatures") == ["kb_id", "knowledge_type"]:
        return
    columns = ", ".join(_V87_SIGNATURE_COLUMNS)
    conn.execute("SAVEPOINT v87_signature_per_knowledge_type")
    try:
        conn.execute("DROP TABLE IF EXISTS kb_signatures_v87")
        conn.execute(_V87_SIGNATURES_DDL)
        before = int(conn.execute("SELECT COUNT(*) FROM kb_signatures").fetchone()[0])
        kept = conn.execute(
            f"INSERT INTO kb_signatures_v87 ({columns}) SELECT {', '.join(f's.{column}' for column in _V87_SIGNATURE_COLUMNS)} FROM kb_signatures s "
            "JOIN knowledge_bases k ON k.id = s.kb_id WHERE COALESCE(k.is_personal, 0) = 0 AND s.knowledge_type IN ('real', 'fictional')"
        ).rowcount
        conn.execute("DROP TABLE kb_signatures")
        conn.execute("ALTER TABLE kb_signatures_v87 RENAME TO kb_signatures")
        memberships = 0
        if _table_exists(conn, "theme_knowledge_bases") and _table_exists(conn, "themes"):
            memberships = conn.execute(
                "DELETE FROM theme_knowledge_bases WHERE pinned = 0 AND excluded = 0 "
                "AND kb_id IN (SELECT id FROM knowledge_bases WHERE COALESCE(is_personal, 0) = 1) "
                "AND theme_id IN (SELECT id FROM themes WHERE knowledge_type = 'fictional')"
            ).rowcount
        if _table_exists(conn, "server_settings"):
            conn.execute("DELETE FROM server_settings WHERE key = ?", (_V87_THEME_JUDGEMENT_LAST_RUN_KEY,))
    except sqlite3.Error as exc:
        conn.execute("ROLLBACK TO SAVEPOINT v87_signature_per_knowledge_type")
        conn.execute("RELEASE SAVEPOINT v87_signature_per_knowledge_type")
        logger.warning("schema v87: kb_signatures keeps the key kb_id (%s); the next init_db call tries again", exc)
        return
    conn.execute("RELEASE SAVEPOINT v87_signature_per_knowledge_type")
    logger.info("schema v87: kb_signatures has the key (kb_id, knowledge_type); kept %d signature(s) of shared knowledge bases, removed %d other signature(s) and %d computed membership(s) of personal knowledge bases in fictional themes", kept, before - kept, memberships)


def _migrate_v89_session_token_digests(conn: sqlite3.Connection) -> None:
    """v89 (security review AUTH-4 and AUTH-2): ``auth_sessions`` keeps only digests of session tokens, and a token of the Mastodon-compatible client API gets an end time. Idempotent; runs at each ``init_db`` call and needs no operator action.

    1. ``hash_stored_session_tokens``: each ``session_token`` and ``nonce`` without the ``sha256:`` prefix becomes ``hash_session_token`` of its value. A browser keeps its cookie: the check hashes the cookie value, so each session stays valid. auth.db v12 changes ``idp_sessions.session_nonce`` in the same way, so the link of an IdP session to its browser session stays.
    2. A session without ``created_at`` gets the time of this step, so ``SESSION_ABSOLUTE_MAX_AGE`` counts from now.
    3. An access token with ``expires_at`` = ``OAUTH_NO_EXPIRY`` (a token of the Mastodon-compatible client API before v89) gets ``created_at + OAUTH_APPLICATION_TOKEN_TTL``.

    The changes are one savepoint; on any database error the savepoint rolls back and the error propagates so schema_version does not advance.
    """
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute("SAVEPOINT v89_session_token_digests")
    try:
        hashed = hash_stored_session_tokens(conn) if _table_exists(conn, "auth_sessions") else 0
        if _table_exists(conn, "auth_sessions"):
            conn.execute("UPDATE auth_sessions SET created_at=? WHERE created_at IS NULL", (time.time(),))
        ended = 0
        if _table_exists(conn, "oauth_tokens"):
            ended = conn.execute("UPDATE oauth_tokens SET expires_at = created_at + ? WHERE expires_at >= ?", (OAUTH_APPLICATION_TOKEN_TTL, OAUTH_NO_EXPIRY)).rowcount
    except sqlite3.Error:
        conn.execute("ROLLBACK TO SAVEPOINT v89_session_token_digests")
        conn.execute("RELEASE SAVEPOINT v89_session_token_digests")
        raise
    conn.execute("RELEASE SAVEPOINT v89_session_token_digests")
    if hashed or ended:
        logger.info("schema v89: hashed %d stored session row(s); gave an end time to %d token(s) of the Mastodon-compatible client API", hashed, ended)


def _migrate_v90_bilateral_seed_auto_contribution(conn: sqlite3.Connection) -> None:
    """v90: bilateral seed auto-contribution tables and one-time upgrade reset when upgrading from < 90."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kb_auto_rule_seeds (
            account_id INTEGER NOT NULL REFERENCES kb_auto_rules(account_id) ON DELETE CASCADE,
            entity_type TEXT NOT NULL,
            entity_name TEXT NOT NULL,
            norm_name TEXT NOT NULL,
            aliases TEXT NOT NULL DEFAULT '[]',
            PRIMARY KEY (account_id, entity_type, norm_name)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kb_auto_rule_excluded_kbs (
            account_id INTEGER NOT NULL REFERENCES kb_auto_rules(account_id) ON DELETE CASCADE,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            created_at REAL NOT NULL,
            PRIMARY KEY (account_id, kb_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kb_auto_contribution_denials (
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            denied_by_account_id INTEGER,
            created_at REAL NOT NULL,
            PRIMARY KEY (kb_id, account_id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kb_auto_contribution_denials_account ON kb_auto_contribution_denials(account_id)")
    existing_ver = stored_schema_version(conn)
    if existing_ver is not None and existing_ver < 90:
        if _table_exists(conn, "knowledge_bases") and "seed_entities" in _column_names(conn, "knowledge_bases"):
            conn.execute("UPDATE knowledge_bases SET seed_entities = '[]'")
        if _table_exists(conn, "kb_auto_rules"):
            conn.execute("UPDATE kb_auto_rules SET state = 'paused'")
        if _table_exists(conn, "server_settings"):
            conn.execute("DELETE FROM server_settings WHERE key = 'seed_match_threshold'")


def _migrate_v91_hide_collections(conn: sqlite3.Connection) -> None:
    """v91: add accounts.hide_collections column (0 = collections visible to visitors, 1 = hidden). Idempotent."""
    if not _table_exists(conn, "accounts"):
        return
    cols = _column_names(conn, "accounts")
    if "hide_collections" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN hide_collections INTEGER NOT NULL DEFAULT 0")


def _migrate_v92_fep22cd_remote_renditions(conn: sqlite3.Connection) -> None:
    """v92 (FNU6 Wave 3): add language and translations_manifest_json to remote_renditions and create remote_rendition_translations. Idempotent."""
    from ..federation import remote_renditions

    remote_renditions.ensure_schema(conn)


def _migrate_v93_public_crawling_settings(conn: sqlite3.Connection) -> None:
    """v93 (PUBLIC_SITE.md, SCHEMA_VERSIONING.md): seed ``server_settings.public_crawling`` with ``INITIAL_CONFIG`` when absent without reading environment variables. Existing stored rows stay untouched. Idempotent; runs at each ``init_db`` call."""
    if not _table_exists(conn, "server_settings"):
        return
    from .public_crawling import INITIAL_CONFIG, SETTING_KEY

    conn.execute(
        "INSERT OR IGNORE INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, NULL)",
        (SETTING_KEY, json.dumps(INITIAL_CONFIG.to_dict(), sort_keys=True), time.time()),
    )


def _migrate_v94_moved_locked(conn: sqlite3.Connection) -> None:
    """v94 (FNU7): add accounts.moved_locked column (0 = unlocked, 1 = read-only lock after Move). Idempotent."""
    if not _table_exists(conn, "accounts"):
        return
    cols = _column_names(conn, "accounts")
    if "moved_locked" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN moved_locked INTEGER NOT NULL DEFAULT 0")


def _migrate_v95_strip_heatmap_matrix(conn: sqlite3.Connection) -> None:
    """v95: remove the deprecated heatmap_matrix key from documents.meta while keeping all other keys. Idempotent."""
    if not _table_exists(conn, "documents"):
        return
    rows = conn.execute("SELECT id, meta FROM documents WHERE meta LIKE '%\"heatmap_matrix\"%'").fetchall()
    for row in rows:
        raw_meta = row["meta"]
        if not raw_meta:
            continue
        try:
            meta = json.loads(raw_meta)
        except (TypeError, ValueError):
            continue
        if not isinstance(meta, dict) or "heatmap_matrix" not in meta:
            continue
        meta.pop("heatmap_matrix", None)
        conn.execute(
            "UPDATE documents SET meta=? WHERE id=?",
            (json.dumps(meta, ensure_ascii=False), row["id"]),
        )


def _migrate_v96_contradiction_groups(conn: sqlite3.Connection) -> None:
    """v96: create contradiction_groups and contradiction_group_members tables and indexes. Idempotent."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS contradiction_groups (
            group_id TEXT PRIMARY KEY,
            kb_id INTEGER NOT NULL,
            category TEXT NOT NULL CHECK (category IN ('conflict', 'schema_mismatch')),
            kind TEXT NOT NULL,
            severity TEXT NOT NULL,
            title TEXT NOT NULL,
            reason TEXT NOT NULL,
            witness_json TEXT NOT NULL,
            resolution_hint TEXT NOT NULL,
            proposition_count INTEGER NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_contradiction_groups_kb ON contradiction_groups(kb_id, category, kind)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS contradiction_group_members (
            group_id TEXT NOT NULL,
            proposition_id TEXT NOT NULL,
            kb_id INTEGER NOT NULL,
            role TEXT NOT NULL DEFAULT '',
            step_order INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (group_id, proposition_id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_contradiction_group_members_kb ON contradiction_group_members(kb_id, group_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_contradiction_group_members_prop ON contradiction_group_members(kb_id, proposition_id)")


def _migrate_v97_account_ui_theme(conn: sqlite3.Connection) -> None:
    """v97: add nullable ``accounts.ui_theme`` (NULL follows the server default UI theme). Idempotent."""
    if _table_exists(conn, "accounts"):
        _ensure_column(conn, "accounts", "ui_theme", "TEXT")


def _migrate_v98_account_ui_style(conn: sqlite3.Connection) -> None:
    """v98: rename UI theme preference to ``accounts.ui_style`` and ``server_settings.default_ui_style``. Idempotent."""
    if _table_exists(conn, "accounts"):
        _ensure_column(conn, "accounts", "ui_style", "TEXT")
        if "ui_theme" in _column_names(conn, "accounts"):
            conn.execute("UPDATE accounts SET ui_style = ui_theme WHERE ui_style IS NULL AND ui_theme IS NOT NULL")
    if _table_exists(conn, "server_settings"):
        has_new = conn.execute("SELECT 1 FROM server_settings WHERE key = 'default_ui_style'").fetchone()
        if has_new is None:
            old_row = conn.execute("SELECT value, updated_at, updated_by FROM server_settings WHERE key = 'default_ui_theme'").fetchone()
            if old_row is not None:
                conn.execute(
                    "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES ('default_ui_style', ?, ?, ?)",
                    (old_row[0], old_row[1], old_row[2]),
                )


def _migrate_v99_prose_language_columns(conn: sqlite3.Connection) -> None:
    """v99: add nullable ``documents.summary_lang``, ``documents.detail_lang``, and ``document_renditions.language`` with strict zero backfill. Idempotent."""
    if _table_exists(conn, "documents"):
        _ensure_column(conn, "documents", "summary_lang", "TEXT")
        _ensure_column(conn, "documents", "detail_lang", "TEXT")
    if _table_exists(conn, "document_renditions"):
        _ensure_column(conn, "document_renditions", "language", "TEXT")


def _migrate_v100_cases_and_scribe_federation(conn: sqlite3.Connection) -> None:
    """v100: add Shared KB Case collaboration, Scribe Federation columns/timelines, LLM agent identities, Scribe media assets, @scriptorium announcement ledger, and Scribe follower registry. Idempotent (A3)."""
    if _table_exists(conn, "knowledge_bases"):
        _ensure_column(
            conn,
            "knowledge_bases",
            "scribe_federation_state",
            "TEXT NOT NULL DEFAULT 'disabled' CHECK (scribe_federation_state IN ('disabled', 'active', 'terminated'))",
        )
        _ensure_column(
            conn,
            "knowledge_bases",
            "scribe_note_visibility",
            "TEXT CHECK (scribe_note_visibility IS NULL OR scribe_note_visibility IN ('public', 'unlisted', 'followers', 'kb'))",
        )
        _ensure_column(
            conn,
            "knowledge_bases",
            "scribe_federation_scope",
            "TEXT NOT NULL DEFAULT 'local_only' CHECK (scribe_federation_scope IN ('local_only', 'external_allowed'))",
        )
        _ensure_column(conn, "knowledge_bases", "scribe_terminated_at", "REAL")
        _ensure_column(conn, "knowledge_bases", "scribe_terminated_by_account_id", "INTEGER REFERENCES accounts(id) ON DELETE SET NULL")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kb_cases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id INTEGER UNIQUE NOT NULL,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'resolved', 'archived')),
            created_by_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            resolved_at REAL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kb_cases_kb ON kb_cases(kb_id, public_id DESC)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kb_case_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            case_id INTEGER NOT NULL REFERENCES kb_cases(id) ON DELETE CASCADE,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            item_kind TEXT NOT NULL CHECK (item_kind IN ('document', 'entity')),
            item_id TEXT NOT NULL,
            added_by_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            UNIQUE (case_id, item_kind, item_id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kb_case_items_case ON kb_case_items(kb_id, case_id, id)")

    if _table_exists(conn, "kb_contributions"):
        _ensure_column(conn, "kb_contributions", "case_public_id", "INTEGER")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_kb_contributions_case ON kb_contributions(kb_id, case_public_id)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_identities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id INTEGER UNIQUE NOT NULL,
            key_slot INTEGER UNIQUE NOT NULL,
            owner_account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            agent_slug TEXT NOT NULL,
            handle_local TEXT UNIQUE NOT NULL,
            display_name TEXT NOT NULL,
            model_name TEXT NOT NULL DEFAULT '',
            client_kind TEXT NOT NULL DEFAULT 'custom' CHECK (client_kind IN ('antigravity', 'claude', 'codex', 'custom')),
            persona_summary TEXT NOT NULL DEFAULT '',
            persona_traits_json TEXT NOT NULL DEFAULT '{}',
            permissions_json TEXT NOT NULL DEFAULT '{}',
            allowed_kb_numbers_json TEXT,
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'revoked')),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE (owner_account_id, agent_slug)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_identities_owner ON agent_identities(owner_account_id, status)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scribe_timeline_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id INTEGER UNIQUE NOT NULL,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            case_id INTEGER REFERENCES kb_cases(id) ON DELETE CASCADE,
            parent_entry_id INTEGER REFERENCES scribe_timeline_entries(id) ON DELETE SET NULL,
            in_reply_to_iri TEXT,
            author_kind TEXT NOT NULL CHECK (author_kind IN ('scriptorium', 'agent', 'account', 'remote')),
            author_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
            author_agent_id INTEGER REFERENCES agent_identities(id) ON DELETE SET NULL,
            author_actor_iri TEXT NOT NULL,
            author_handle TEXT NOT NULL,
            author_display_name TEXT NOT NULL,
            author_model TEXT NOT NULL DEFAULT '',
            author_persona_tag TEXT NOT NULL DEFAULT '',
            entry_kind TEXT NOT NULL DEFAULT 'note' CHECK (entry_kind IN ('note', 'contribution_announce', 'feedback', 'synthesis', 'case_update')),
            visibility TEXT NOT NULL CHECK (visibility IN ('public', 'unlisted', 'followers', 'kb')),
            content_text TEXT NOT NULL,
            content_html TEXT NOT NULL,
            summary TEXT,
            attachments_json TEXT NOT NULL DEFAULT '[]',
            mentions_json TEXT NOT NULL DEFAULT '[]',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            object_iri TEXT UNIQUE NOT NULL,
            deleted_at REAL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_scribe_timeline_kb_case ON scribe_timeline_entries(kb_id, case_id, public_id DESC)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scribe_reactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_id INTEGER NOT NULL REFERENCES scribe_timeline_entries(id) ON DELETE CASCADE,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN ('like', 'announce')),
            actor_iri TEXT NOT NULL,
            actor_handle TEXT NOT NULL DEFAULT '',
            agent_id INTEGER REFERENCES agent_identities(id) ON DELETE SET NULL,
            account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
            created_at REAL NOT NULL,
            UNIQUE (entry_id, kind, actor_iri)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_scribe_reactions_entry ON scribe_reactions(entry_id, kind)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scribe_media_assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id TEXT UNIQUE NOT NULL,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            case_id INTEGER REFERENCES kb_cases(id) ON DELETE SET NULL,
            owner_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
            agent_id INTEGER REFERENCES agent_identities(id) ON DELETE SET NULL,
            kind TEXT NOT NULL CHECK (kind IN ('image', 'chart', 'graph', 'animation')),
            media_type TEXT NOT NULL,
            storage_key TEXT NOT NULL,
            byte_size INTEGER NOT NULL,
            width INTEGER NOT NULL,
            height INTEGER NOT NULL,
            animated INTEGER NOT NULL DEFAULT 0,
            blurhash TEXT,
            alt_text TEXT NOT NULL DEFAULT '',
            render_spec_json TEXT,
            created_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_scribe_media_kb_case ON scribe_media_assets(kb_id, case_id, created_at DESC)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scriptorium_posts (
            contribution_public_id INTEGER PRIMARY KEY,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            case_id INTEGER REFERENCES kb_cases(id) ON DELETE SET NULL,
            entry_id INTEGER REFERENCES scribe_timeline_entries(id) ON DELETE SET NULL,
            object_public_id INTEGER,
            object_iri TEXT NOT NULL,
            content_text TEXT NOT NULL DEFAULT '',
            content_html TEXT NOT NULL DEFAULT '',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL
        )
        """
    )
    _ensure_column(conn, "scriptorium_posts", "object_public_id", "INTEGER")
    _ensure_column(conn, "scriptorium_posts", "content_text", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "scriptorium_posts", "content_html", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "scriptorium_posts", "metadata_json", "TEXT NOT NULL DEFAULT '{}'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_scriptorium_posts_kb ON scriptorium_posts(kb_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_scriptorium_posts_object ON scriptorium_posts(object_public_id)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scribe_followers (
            target_kind TEXT NOT NULL CHECK (target_kind IN ('scriptorium', 'agent', 'kb')),
            target_id INTEGER NOT NULL,
            actor_iri TEXT NOT NULL,
            inbox_iri TEXT NOT NULL,
            shared_inbox_iri TEXT,
            follow_iri TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (target_kind, target_id, actor_iri)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_scribe_followers_actor ON scribe_followers(actor_iri)")


def _migrate_v101_agent_plugin_terminology(conn: sqlite3.Connection) -> None:
    """v101: rename stored extraction origin/provider value ``agent_client`` to ``agent_plugin`` idempotently (A3)."""
    if _table_exists(conn, "extractions"):
        cols = _column_names(conn, "extractions")
        if "provider" in cols:
            conn.execute("UPDATE extractions SET provider = 'agent_plugin' WHERE provider = 'agent_client'")
        if "raw_response" in cols:
            ext_rows = conn.execute(
                "SELECT id, raw_response FROM extractions WHERE raw_response LIKE '%agent_client%'"
            ).fetchall()
            for row in ext_rows:
                raw_resp = row["raw_response"]
                if not isinstance(raw_resp, str):
                    continue
                try:
                    parsed = json.loads(raw_resp)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(parsed, dict):
                    continue
                changed = False
                if parsed.get("extraction_origin") == "agent_client":
                    parsed["extraction_origin"] = "agent_plugin"
                    changed = True
                if parsed.get("provider") == "agent_client":
                    parsed["provider"] = "agent_plugin"
                    changed = True
                if changed:
                    conn.execute(
                        "UPDATE extractions SET raw_response = ? WHERE id = ?",
                        (json.dumps(parsed, ensure_ascii=False), row["id"]),
                    )
    if _table_exists(conn, "documents"):
        doc_cols = _column_names(conn, "documents")
        if "meta" in doc_cols:
            has_kb_id = "kb_id" in doc_cols
            sql = (
                "SELECT id, kb_id, meta FROM documents WHERE meta LIKE '%agent_client%'"
                if has_kb_id
                else "SELECT id, meta FROM documents WHERE meta LIKE '%agent_client%'"
            )
            for row in conn.execute(sql).fetchall():
                raw_meta = row["meta"]
                if not isinstance(raw_meta, str):
                    continue
                try:
                    meta = json.loads(raw_meta)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(meta, dict):
                    continue
                changed = False
                if meta.get("extraction_origin") == "agent_client":
                    meta["extraction_origin"] = "agent_plugin"
                    changed = True
                lineage = meta.get("lineage")
                if isinstance(lineage, dict) and lineage.get("provider") == "agent_client":
                    lineage["provider"] = "agent_plugin"
                    changed = True
                if changed:
                    updated_meta = json.dumps(meta, ensure_ascii=False)
                    if has_kb_id:
                        conn.execute(
                            "UPDATE documents SET meta = ? WHERE id = ? AND kb_id = ?",
                            (updated_meta, row["id"], row["kb_id"]),
                        )
                    else:
                        conn.execute(
                            "UPDATE documents SET meta = ? WHERE id = ?",
                            (updated_meta, row["id"]),
                        )


def _migrate_v102_realtime_collab_synthesis_and_guardrails(conn: sqlite3.Connection) -> None:
    """v102: add kb_cases execution guardrails and semantic synthesis, case events, cursors, and webhooks tables. Idempotent (A3)."""
    if _table_exists(conn, "kb_cases"):
        _ensure_column(conn, "kb_cases", "turn_budget_limit", "INTEGER CHECK (turn_budget_limit IS NULL OR turn_budget_limit >= 0)")
        _ensure_column(conn, "kb_cases", "turns_used", "INTEGER NOT NULL DEFAULT 0 CHECK (turns_used >= 0)")
        _ensure_column(conn, "kb_cases", "breaker_state", "TEXT NOT NULL DEFAULT 'closed' CHECK (breaker_state IN ('closed', 'open'))")
        _ensure_column(conn, "kb_cases", "breaker_reason", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "kb_cases", "breaker_updated_at", "REAL")
        _ensure_column(conn, "kb_cases", "breaker_updated_by_account_id", "INTEGER REFERENCES accounts(id) ON DELETE SET NULL")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS case_synthesis_rounds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id INTEGER UNIQUE NOT NULL,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            case_id INTEGER NOT NULL REFERENCES kb_cases(id) ON DELETE CASCADE,
            round_number INTEGER NOT NULL CHECK (round_number >= 1),
            topic TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'converged', 'superseded')),
            initiated_by_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
            initiated_by_agent_id INTEGER REFERENCES agent_identities(id) ON DELETE SET NULL,
            handoff_to_agent_id INTEGER REFERENCES agent_identities(id) ON DELETE SET NULL,
            handoff_note TEXT NOT NULL DEFAULT '',
            summary_entry_id INTEGER REFERENCES scribe_timeline_entries(id) ON DELETE SET NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            converged_at REAL,
            UNIQUE (case_id, round_number)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_case_synthesis_rounds_case ON case_synthesis_rounds(kb_id, case_id, round_number DESC)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS case_synthesis_claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id INTEGER UNIQUE NOT NULL,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            case_id INTEGER NOT NULL REFERENCES kb_cases(id) ON DELETE CASCADE,
            round_id INTEGER NOT NULL REFERENCES case_synthesis_rounds(id) ON DELETE CASCADE,
            author_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
            author_agent_id INTEGER REFERENCES agent_identities(id) ON DELETE SET NULL,
            timeline_entry_id INTEGER REFERENCES scribe_timeline_entries(id) ON DELETE SET NULL,
            claim_kind TEXT NOT NULL CHECK (claim_kind IN ('consensus', 'tension', 'hypothesis', 'evidence_link', 'synthesis_summary')),
            stance TEXT NOT NULL DEFAULT 'propose' CHECK (stance IN ('propose', 'support', 'challenge', 'resolve', 'abstain')),
            statement TEXT NOT NULL,
            confidence REAL CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
            target_claim_id INTEGER REFERENCES case_synthesis_claims(id) ON DELETE SET NULL,
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'resolved', 'superseded', 'retracted')),
            evidence_refs_json TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_case_synthesis_claims_case ON case_synthesis_claims(kb_id, case_id, round_id, id)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS case_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id INTEGER UNIQUE NOT NULL,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            case_id INTEGER REFERENCES kb_cases(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            visibility TEXT NOT NULL CHECK (visibility IN ('public', 'unlisted', 'followers', 'kb')),
            actor_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
            actor_agent_id INTEGER REFERENCES agent_identities(id) ON DELETE SET NULL,
            payload_json TEXT NOT NULL,
            created_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_case_events_kb_id ON case_events(kb_id, id ASC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_case_events_case_id ON case_events(kb_id, case_id, id ASC)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS case_event_cursors (
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            case_scope_id INTEGER NOT NULL DEFAULT 0,
            consumer_key TEXT NOT NULL,
            last_acked_event_id INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL,
            PRIMARY KEY (kb_id, case_scope_id, consumer_key)
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS case_webhooks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id INTEGER UNIQUE NOT NULL,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            created_by_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
            url TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            events_json TEXT NOT NULL DEFAULT '["*"]',
            secret_ciphertext BLOB NOT NULL,
            secret_nonce BLOB NOT NULL,
            secret_key_version INTEGER NOT NULL DEFAULT 1,
            secret_fingerprint TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            consecutive_failures INTEGER NOT NULL DEFAULT 0,
            last_delivery_at REAL,
            last_status_code INTEGER,
            last_error TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_case_webhooks_kb ON case_webhooks(kb_id, active, id)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS case_webhook_deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            delivery_id TEXT UNIQUE NOT NULL,
            webhook_id INTEGER NOT NULL REFERENCES case_webhooks(id) ON DELETE CASCADE,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            event_id INTEGER NOT NULL REFERENCES case_events(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'retrying', 'delivered', 'failed', 'ssrf_blocked', 'cancelled')),
            attempt_count INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            next_attempt_at REAL NOT NULL,
            http_status INTEGER,
            error_code TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            delivered_at REAL,
            UNIQUE (webhook_id, event_id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_case_webhook_deliveries_due ON case_webhook_deliveries(status, next_attempt_at, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_case_webhook_deliveries_wh ON case_webhook_deliveries(webhook_id, id DESC)")


_WORLDVIEW_SOURCE_DECL = "TEXT CHECK (worldview_source IN ('extracted', 'llm_judged', 'human_curated'))"
_V88_WORLDVIEW_SOURCE_TABLES = ("entities", "propositions", "proposition_evidence")


def _migrate_v88_worldview_curation_and_dispute(conn: sqlite3.Connection) -> None:
    """v88: add ``worldview_source`` to ``entities``, ``propositions``, and ``proposition_evidence``, and ``worldview_disputed`` to ``propositions``. Idempotent; runs at each ``init_db`` call."""
    for table in _V88_WORLDVIEW_SOURCE_TABLES:
        if _table_exists(conn, table):
            _ensure_column(conn, table, "worldview_source", _WORLDVIEW_SOURCE_DECL)
    if _table_exists(conn, "propositions"):
        _ensure_column(conn, "propositions", "worldview_disputed", "INTEGER NOT NULL DEFAULT 0")
        if _table_exists(conn, "proposition_evidence"):
            conn.execute(
                """
                UPDATE propositions
                SET worldview_disputed = 1
                WHERE origin != 'rule_inferred'
                  AND COALESCE(worldview_source, '') != 'human_curated'
                  AND worldview_disputed = 0
                  AND EXISTS (SELECT 1 FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id AND pe.worldview = 'real')
                  AND EXISTS (SELECT 1 FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id AND pe.worldview = 'fictional')
                """
            )


def _migrate_v64_oauth_resource_and_hash(conn: sqlite3.Connection) -> None:
    """v64 (BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md BO3): add resource and client_name columns, delete legacy unhashed OAuth codes/pending/device rows, and revoke legacy unhashed tokens."""
    now = time.time()
    if _table_exists(conn, "oauth_codes"):
        _ensure_column(conn, "oauth_codes", "client_name", "TEXT")
        _ensure_column(conn, "oauth_codes", "resource", "TEXT")
        conn.execute("DELETE FROM oauth_codes WHERE code IS NULL OR code NOT LIKE 'sha256:%'")
    if _table_exists(conn, "oauth_pending_requests"):
        _ensure_column(conn, "oauth_pending_requests", "resource", "TEXT")
        conn.execute("DELETE FROM oauth_pending_requests WHERE tx_id IS NULL OR tx_id NOT LIKE 'sha256:%'")
    if _table_exists(conn, "oauth_tokens"):
        _ensure_column(conn, "oauth_tokens", "client_name", "TEXT")
        _ensure_column(conn, "oauth_tokens", "resource", "TEXT")
        conn.execute(
            "UPDATE oauth_tokens SET revoked_at = COALESCE(revoked_at, ?) "
            "WHERE token IS NULL OR token NOT LIKE 'sha256:%' OR (refresh_token IS NOT NULL AND refresh_token NOT LIKE 'sha256:%')",
            (now,),
        )
    if _table_exists(conn, "oauth_device_codes"):
        _ensure_column(conn, "oauth_device_codes", "resource", "TEXT")
        conn.execute("DELETE FROM oauth_device_codes WHERE device_code IS NULL OR device_code NOT LIKE 'sha256:%'")


def _migrate_v65_worldview_isolation(conn: sqlite3.Connection) -> None:
    """v65 (DESIGN-WORLDVIEW-ISOLATION-20261201 Section 6): add ``knowledge_bases.effective_knowledge_type`` and ``worldview_updated_at``, the remote KB firewall flag, and the ``kb_worldview_overrides`` audit table. Idempotent (A3).

    Since v85 (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 6) this step does not add ``documents.worldview_hint`` and gives no worldview to a personal knowledge base: ``effective_knowledge_type`` gets the ``knowledge_type`` of a shared knowledge base only. ``kb_worldview_overrides`` stays: it holds the audit rows of the administrator override of the knowledge type of a shared knowledge base.
    """
    if _table_exists(conn, "knowledge_bases"):
        _ensure_column(conn, "knowledge_bases", "effective_knowledge_type", "TEXT CHECK (effective_knowledge_type IN ('real', 'fictional'))")
        _ensure_column(conn, "knowledge_bases", "worldview_updated_at", "REAL")
    if _table_exists(conn, "kf_remote_knowledge_bases"):
        _ensure_column(conn, "kf_remote_knowledge_bases", "firewall_blocked", "INTEGER NOT NULL DEFAULT 0")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kb_worldview_overrides (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            actor_account_id INTEGER NOT NULL,
            operation TEXT NOT NULL,
            from_worldview TEXT NOT NULL CHECK (from_worldview IN ('real', 'fictional')),
            to_worldview TEXT NOT NULL CHECK (to_worldview IN ('real', 'fictional')),
            source_kb_id INTEGER,
            document_id TEXT,
            reason TEXT NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 500),
            created_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kb_worldview_overrides_kb ON kb_worldview_overrides(kb_id, id)")

    if not _table_exists(conn, "knowledge_bases"):
        return

    conn.execute("UPDATE knowledge_bases SET effective_knowledge_type = knowledge_type WHERE effective_knowledge_type IS NULL AND COALESCE(is_personal, 0) = 0 AND knowledge_type IN ('real', 'fictional')")
    conn.execute("UPDATE knowledge_bases SET worldview_updated_at = ? WHERE worldview_updated_at IS NULL", (time.time(),))


def _migrate_v66_tbox_propositions(conn: sqlite3.Connection) -> None:
    """v66 (DESIGN-TBOX-AND-RULE-INFERENCE-20261201 Section 5): create propositions and proposition_evidence tables/indexes, add projection columns to relations, and run idempotent orphan-safe backfill from relations and entities.observations (A3)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS propositions (
            id TEXT PRIMARY KEY,
            kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            subject_entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            predicate TEXT NOT NULL,
            object_entity_id TEXT REFERENCES entities(id) ON DELETE CASCADE,
            literal_text TEXT,
            origin TEXT NOT NULL CHECK (origin IN ('asserted', 'rule_inferred', 'cross_linked')),
            rule_id TEXT,
            provisional INTEGER NOT NULL DEFAULT 0,
            confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
            valid_from TEXT,
            valid_to TEXT,
            recorded_at REAL NOT NULL,
            superseded_at REAL,
            contradiction_group_id TEXT
        )
        """
    )
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_propositions_natural_key ON propositions(kb_id, subject_entity_id, predicate, COALESCE(object_entity_id, ''), COALESCE(literal_text, ''), COALESCE(valid_from, ''), COALESCE(valid_to, ''), origin)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_propositions_kb_subj ON propositions(kb_id, subject_entity_id, superseded_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_propositions_kb_obj ON propositions(kb_id, object_entity_id, superseded_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_propositions_kb_pred ON propositions(kb_id, predicate, origin)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_propositions_contradiction ON propositions(kb_id, contradiction_group_id) WHERE contradiction_group_id IS NOT NULL")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS proposition_evidence (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            proposition_id TEXT NOT NULL REFERENCES propositions(id) ON DELETE CASCADE,
            kb_id INTEGER NOT NULL DEFAULT 0 REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            document_id TEXT REFERENCES documents(id) ON DELETE SET NULL,
            extraction_id INTEGER REFERENCES extractions(id) ON DELETE SET NULL,
            quote TEXT,
            span_start INTEGER,
            span_end INTEGER,
            recorded_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_proposition_evidence_dedup ON proposition_evidence(proposition_id, COALESCE(document_id, ''), COALESCE(extraction_id, -1), COALESCE(span_start, -1), COALESCE(span_end, -1), COALESCE(quote, ''))")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_proposition_evidence_prop ON proposition_evidence(proposition_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_proposition_evidence_doc ON proposition_evidence(kb_id, document_id)")
    if _table_exists(conn, "documents"):
        conn.execute(PROPOSITION_EVIDENCE_DOCUMENT_DELETE_TRIGGER)
    if _table_exists(conn, "extractions"):
        conn.execute(PROPOSITION_EVIDENCE_EXTRACTION_DELETE_TRIGGER)

    if _table_exists(conn, "relations"):
        _ensure_column(conn, "relations", "origin", "TEXT NOT NULL DEFAULT 'asserted' CHECK (origin IN ('asserted', 'rule_inferred', 'cross_linked'))")
        _ensure_column(conn, "relations", "rule_id", "TEXT")
        _ensure_column(conn, "relations", "valid_from", "TEXT")
        _ensure_column(conn, "relations", "valid_to", "TEXT")
        _ensure_column(conn, "relations", "recorded_at", "REAL")
        _ensure_column(conn, "relations", "superseded_at", "REAL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_relations_kb_origin ON relations(kb_id, origin, superseded_at)")

    if not _table_exists(conn, "knowledge_bases") or not _table_exists(conn, "entities"):
        return

    now = time.time()
    existing_doc_ids = {str(r[0]) for r in conn.execute("SELECT id FROM documents").fetchall()} if _table_exists(conn, "documents") else set()

    if _table_exists(conn, "relations"):
        orphan_row = conn.execute(
            """
            SELECT COUNT(*) FROM relations r
            WHERE NOT EXISTS (SELECT 1 FROM knowledge_bases kb WHERE kb.id = r.kb_id)
               OR NOT EXISTS (SELECT 1 FROM entities s WHERE s.id = r.source_id AND s.kb_id = r.kb_id)
               OR NOT EXISTS (SELECT 1 FROM entities t WHERE t.id = r.target_id AND t.kb_id = r.kb_id)
            """
        ).fetchone()
        orphan_count = int(orphan_row[0]) if orphan_row is not None else 0
        if orphan_count > 0:
            logger.warning("Skipping %d orphan relation rows during v66 propositions backfill", orphan_count)

        existing_rel_prop_keys = {
            (int(pr[0]), str(pr[1]), str(pr[2]), str(pr[3]), str(pr[4]))
            for pr in conn.execute("SELECT kb_id, subject_entity_id, predicate, object_entity_id, origin FROM propositions WHERE object_entity_id IS NOT NULL AND predicate != 'observation'").fetchall()
        }

        rel_rows = conn.execute(
            """
            SELECT r.id, r.kb_id, r.type, r.source_id, r.target_id, r.props, r.sources, r.confidence, r.provisional, r.created_at,
                   r.origin, r.rule_id, r.valid_from, r.valid_to, r.recorded_at, r.superseded_at
            FROM relations r
            INNER JOIN knowledge_bases kb ON kb.id = r.kb_id
            INNER JOIN entities s ON s.id = r.source_id AND s.kb_id = r.kb_id
            INNER JOIN entities t ON t.id = r.target_id AND t.kb_id = r.kb_id
            """
        ).fetchall()

        for r in rel_rows:
            props_dict: dict[str, Any] = {}
            if r["props"]:
                try:
                    parsed_props = json.loads(r["props"])
                    if isinstance(parsed_props, dict):
                        props_dict = parsed_props
                except (TypeError, ValueError):
                    props_dict = {}

            raw_fact = props_dict.get("fact")
            literal_text = raw_fact.strip() if isinstance(raw_fact, str) and raw_fact.strip() else None

            raw_vf = r["valid_from"] if r["valid_from"] is not None else (props_dict.get("valid_from") if props_dict.get("valid_from") is not None else props_dict.get("valid_at"))
            raw_vt = r["valid_to"] if r["valid_to"] is not None else (props_dict.get("valid_to") if props_dict.get("valid_to") is not None else props_dict.get("invalid_at"))
            norm_vf = try_normalize_utc_instant(raw_vf)
            norm_vt = try_normalize_utc_instant(raw_vt)
            if raw_vf is not None and norm_vf is None:
                logger.warning("Clearing malformed legacy valid_from %r on relation %s during v66 backfill", raw_vf, r["id"])
            if raw_vt is not None and norm_vt is None:
                logger.warning("Clearing malformed legacy valid_to %r on relation %s during v66 backfill", raw_vt, r["id"])
            if norm_vf is not None and norm_vt is not None and norm_vf > norm_vt:
                logger.warning("Clearing inverted legacy temporal interval (%s > %s) on relation %s during v66 backfill", norm_vf, norm_vt, r["id"])
                norm_vf = None
                norm_vt = None

            rel_origin = str(r["origin"] or "asserted")
            if rel_origin not in PROPOSITION_ORIGINS:
                rel_origin = "asserted"
            rel_rule_id = r["rule_id"] if rel_origin == "rule_inferred" else None

            try:
                conf = float(r["confidence"] if r["confidence"] is not None else 1.0)
            except (TypeError, ValueError):
                conf = 1.0
            conf = max(0.0, min(1.0, conf))

            rec_at = float(r["recorded_at"]) if r["recorded_at"] is not None else (float(r["created_at"]) if r["created_at"] is not None else now)
            sup_at = float(r["superseded_at"]) if r["superseded_at"] is not None else None

            rel_updates: list[str] = []
            rel_params: list[Any] = []
            if r["valid_from"] is None and norm_vf is not None:
                rel_updates.append("valid_from = ?")
                rel_params.append(norm_vf)
            if r["valid_to"] is None and norm_vt is not None:
                rel_updates.append("valid_to = ?")
                rel_params.append(norm_vt)
            if r["recorded_at"] is None:
                rel_updates.append("recorded_at = ?")
                rel_params.append(rec_at)
            if rel_updates:
                rel_params.append(r["id"])
                conn.execute(f"UPDATE relations SET {', '.join(rel_updates)} WHERE id = ?", tuple(rel_params))

            rel_prop_key = (int(r["kb_id"]), str(r["source_id"]), str(r["type"]), str(r["target_id"]), rel_origin)
            if rel_prop_key in existing_rel_prop_keys:
                continue
            existing_rel_prop_keys.add(rel_prop_key)

            prop_id = deterministic_proposition_id(kb_id=int(r["kb_id"]), subject_entity_id=str(r["source_id"]), predicate=str(r["type"]), object_entity_id=str(r["target_id"]), literal_text=literal_text, valid_from=norm_vf, valid_to=norm_vt, origin=rel_origin)
            conn.execute(
                """
                INSERT OR IGNORE INTO propositions
                (id, kb_id, subject_entity_id, predicate, object_entity_id, literal_text, origin, rule_id, provisional, confidence, valid_from, valid_to, recorded_at, superseded_at, contradiction_group_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (prop_id, int(r["kb_id"]), str(r["source_id"]), str(r["type"]), str(r["target_id"]), literal_text, rel_origin, rel_rule_id, int(bool(r["provisional"])), conf, norm_vf, norm_vt, rec_at, sup_at),
            )

            sources_list: list[Any] = []
            if r["sources"]:
                try:
                    parsed_sources = json.loads(r["sources"])
                    if isinstance(parsed_sources, list):
                        sources_list = parsed_sources
                except (TypeError, ValueError):
                    sources_list = []
            for src in sources_list:
                doc_id = str(src).strip() if isinstance(src, str) and src.strip() else None
                if doc_id is None:
                    continue
                resolved_doc_id = doc_id if doc_id in existing_doc_ids else None
                if resolved_doc_id is not None and conn.execute("SELECT 1 FROM proposition_evidence WHERE proposition_id = ? AND document_id = ? LIMIT 1", (prop_id, resolved_doc_id)).fetchone() is not None:
                    continue
                conn.execute(
                    """
                    INSERT OR IGNORE INTO proposition_evidence
                    (proposition_id, kb_id, document_id, extraction_id, quote, span_start, span_end, recorded_at)
                    VALUES (?, ?, ?, NULL, NULL, NULL, NULL, ?)
                    """,
                    (prop_id, int(r["kb_id"]), resolved_doc_id, rec_at),
                )

    existing_obs_keys = {
        (int(pr[0]), str(pr[1]), str(pr[2]))
        for pr in conn.execute("SELECT kb_id, subject_entity_id, literal_text FROM propositions WHERE predicate = 'observation' AND literal_text IS NOT NULL").fetchall()
    }
    ent_rows = conn.execute(
        """
        SELECT e.id, e.kb_id, e.observations, e.provisional, e.created_at, e.updated_at
        FROM entities e
        INNER JOIN knowledge_bases kb ON kb.id = e.kb_id
        WHERE e.observations IS NOT NULL AND e.observations != '' AND e.observations != '[]'
        """
    ).fetchall()
    for ent_row in ent_rows:
        obs_list: list[Any] = []
        try:
            parsed_obs = json.loads(ent_row["observations"] or "[]")
            if isinstance(parsed_obs, list):
                obs_list = parsed_obs
        except (TypeError, ValueError):
            obs_list = []
        rec_at = float(ent_row["created_at"]) if ent_row["created_at"] is not None else (float(ent_row["updated_at"]) if ent_row["updated_at"] is not None else now)
        for obs in obs_list:
            if not isinstance(obs, str):
                continue
            obs_text = obs.strip()
            if not obs_text:
                continue
            obs_key = (int(ent_row["kb_id"]), str(ent_row["id"]), obs_text)
            if obs_key in existing_obs_keys:
                continue
            existing_obs_keys.add(obs_key)
            prop_id = deterministic_proposition_id(kb_id=int(ent_row["kb_id"]), subject_entity_id=str(ent_row["id"]), predicate="observation", object_entity_id=None, literal_text=obs_text, valid_from=None, valid_to=None, origin="asserted")
            conn.execute(
                """
                INSERT OR IGNORE INTO propositions
                (id, kb_id, subject_entity_id, predicate, object_entity_id, literal_text, origin, rule_id, provisional, confidence, valid_from, valid_to, recorded_at, superseded_at, contradiction_group_id)
                VALUES (?, ?, ?, 'observation', NULL, ?, 'asserted', NULL, ?, 1.0, NULL, NULL, ?, NULL, NULL)
                """,
                (prop_id, int(ent_row["kb_id"]), str(ent_row["id"]), obs_text, int(bool(ent_row["provisional"])), rec_at),
            )


def _migrate_v60_authorized_mcp_clients(conn: sqlite3.Connection) -> None:
    """v60 (RAUTHY_AUTH_CUTOVER_DESIGN.md Section 4.3, issue #1738): keep `authorized_mcp_clients` inert in existing schemas."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS authorized_mcp_clients (
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            client_id TEXT NOT NULL,
            display_name TEXT NOT NULL,
            approved_max_scope TEXT NOT NULL CHECK (approved_max_scope IN ('readonly', 'write')),
            status TEXT NOT NULL CHECK (status IN ('active', 'pending_write', 'revoked')),
            first_seen_at REAL NOT NULL,
            last_seen_at REAL NOT NULL,
            revoked_at REAL,
            PRIMARY KEY (account_id, client_id)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_authorized_mcp_clients_account_status ON authorized_mcp_clients(account_id, status, last_seen_at DESC)"
    )


def _migrate_v59_rendition_jobs(conn: sqlite3.Connection) -> None:
    """v59: create ``rendition_jobs`` table and indexes for tracked asynchronous/synchronous additional rendition runs."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS rendition_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            parent_inbox_id INTEGER REFERENCES raw_inbox(id) ON DELETE SET NULL,
            document_id TEXT REFERENCES documents(id) ON DELETE CASCADE,
            template TEXT NOT NULL CHECK (template IN ('concise', 'academic')),
            effort TEXT,
            source TEXT NOT NULL DEFAULT 'web',
            status TEXT NOT NULL DEFAULT 'queued'
                CHECK (status IN ('waiting_parent', 'queued', 'running', 'done', 'error', 'failed', 'cancelled')),
            error TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            started_at REAL,
            updated_at REAL NOT NULL,
            completed_at REAL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rendition_jobs_kb_status ON rendition_jobs(kb_id, status, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rendition_jobs_parent ON rendition_jobs(parent_inbox_id)")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_rendition_jobs_active_doc_tpl "
        "ON rendition_jobs(kb_id, document_id, template) "
        "WHERE document_id IS NOT NULL AND status IN ('queued', 'running')"
    )


def _migrate_v58_session_max_expires(conn: sqlite3.Connection) -> None:
    """v58 (EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md Section 12.1, decision XD3): ``auth_sessions.max_expires_at`` is the fixed maximum age of a session that came from a sign-in through an external IdP. NULL means no maximum. The sliding renewal does not go past it. Idempotent; it runs at each start and changes no row."""
    if _table_exists(conn, "auth_sessions"):
        _ensure_column(conn, "auth_sessions", "max_expires_at", "REAL")


def _migrate_v57_plus_one_tracking(conn: sqlite3.Connection) -> None:
    """v57: add ``account_plus_ones.undone_at`` and ``plus_one_rate_log`` for +1 toggle rate limits and undo score updates. Idempotent; runs at each start."""
    from ..federation import plus_one_marks
    from . import plus_ones

    plus_ones.ensure_schema(conn)
    plus_one_marks.ensure_schema(conn)


def _migrate_v56_account_plus_ones(conn: sqlite3.Connection) -> None:
    """v56 (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.12, phase E9b): the +1 marks of the accounts of this server for renditions of other servers (``account_plus_ones``, module ``federation.plus_one_marks``), and the +1 counts of the origin in the cache of remote renditions (``remote_renditions.plus_total``, ``plus_score``). Idempotent; it runs at each start and changes no row."""
    from ..federation import plus_one_marks

    plus_one_marks.ensure_schema(conn)
    if _table_exists(conn, "remote_renditions"):
        _ensure_column(conn, "remote_renditions", "plus_total", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "remote_renditions", "plus_score", "INTEGER NOT NULL DEFAULT 0")


def _migrate_v55_plus_ones(conn: sqlite3.Connection) -> None:
    """v55 (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.12, phase E9a): the +1 marks of the rendition objects of this server (``rendition_plus_ones``, module ``store.plus_ones``). Idempotent; it runs at each start and changes no row."""
    from . import plus_ones

    plus_ones.ensure_schema(conn)


def _migrate_v54_remote_renditions(conn: sqlite3.Connection) -> None:
    """v54 (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.4 rules 3 to 6, phase E5b): the cache of the renditions of other Claire servers (``remote_renditions``) and the answers of their source indexes (``remote_rendition_indexes``). The module ``federation.remote_renditions`` owns the tables. The cache is of the server, not of an account, and its reads are rows of ``kf_remote_reads``, so it is in ``claire.db``. Idempotent; it runs at each start and changes no row."""
    from ..federation import remote_renditions

    remote_renditions.ensure_schema(conn)


def _migrate_v53_body_readers(conn: sqlite3.Connection) -> None:
    """v53 (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.4 rule 4, phase E5a): the server actors of other Claire servers that read the body of an own rendition object. When the object is gone, the row gets ``gone_at``, the template, and the account, and the outbox of the knowledge federation sends one ``Delete`` to these readers only (the exact delete list). Idempotent; it runs at each start."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_body_readers (
            object_public_id INTEGER NOT NULL,
            server_actor_iri TEXT NOT NULL,
            first_read_at REAL NOT NULL,
            last_read_at REAL NOT NULL,
            gone_at REAL,
            template TEXT,
            account_id INTEGER,
            PRIMARY KEY (object_public_id, server_actor_iri)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_body_readers_gone ON federation_body_readers(gone_at) WHERE gone_at IS NOT NULL")


def _migrate_v52_rendition_objects(conn: sqlite3.Connection) -> None:
    """v52 (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.5, phase E4b): the ActivityPub objects of the renditions of a published document that are not the 대표 정리본. The document object is the 대표 정리본. A rendition object has its own number in the number space of the objects (``/ap/objects/{public_id}``) and goes away with its document object. Idempotent; it runs at each start.

    A separate table, not ``federation_objects``: that table has one row for each document (``UNIQUE (kb_id, document_id)``), and SQLite changes a constraint only with a copy of the table. When the step makes the table, each published document gets the objects of its renditions.
    """
    if not _table_exists(conn, "federation_objects"):
        return
    created = not _table_exists(conn, "federation_rendition_objects")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_rendition_objects (
            public_id INTEGER PRIMARY KEY,
            parent_public_id INTEGER NOT NULL REFERENCES federation_objects(public_id) ON DELETE CASCADE,
            template TEXT NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE (parent_public_id, template)
        )
        """
    )
    if created and _table_exists(conn, "document_renditions") and _table_exists(conn, "server_settings"):
        from . import federation as federation_store

        for kb_id, document_id in conn.execute("SELECT kb_id, document_id FROM federation_objects ORDER BY public_id").fetchall():
            federation_store.sync_rendition_objects(conn, kb_id=int(kb_id), document_id=str(document_id), now=time.time())


def _migrate_v51_document_source_keys(conn: sqlite3.Connection) -> None:
    """v51 (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.3 rules 4 to 6): the source key of each document and the version of its rules (``ingest.source_key``). Idempotent; it runs at each start. When the step adds the columns, it computes the key of each document that exists. Later starts change nothing: ``insert_document`` writes the key."""
    from ..ingest.source_key import SOURCE_ID_VERSION, source_key_of

    if not _table_exists(conn, "documents"):
        return
    added = "source_key" not in _column_names(conn, "documents")
    _ensure_column(conn, "documents", "source_key", "TEXT")
    _ensure_column(conn, "documents", "source_id_version", "INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_source_key ON documents(source_key)")
    if not added:
        return
    rows = conn.execute("SELECT rowid, url, canonical_url, source_type FROM documents").fetchall()
    for rowid, url, canonical_url, source_type in rows:
        # A copy of a document of another server (``remote``) has the address of the remote object, not of its source.
        key = None if source_type == "remote" else source_key_of(url, canonical_url)
        if key is not None:
            conn.execute("UPDATE documents SET source_key=?, source_id_version=? WHERE rowid=?", (key, SOURCE_ID_VERSION, rowid))


def _migrate_v50_document_renditions(conn: sqlite3.Connection) -> None:
    """v50 (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Sections 5.1 and 6): the renditions (정리본) of each document. Idempotent; it runs at each start.

    The body of the 대표 정리본 (template ``standard``) stays in ``documents.detail``; its row has no body. When the step makes the table, each AsciiDoc body that exists gets a row of the template ``standard`` with the version ``pre-template`` (owner decision O21, 2026-11-26: a body of before the templates counts as the rendition 기본). Later starts do not add such rows: each body run writes its row.
    """
    from ..extract.rendition_templates import PRE_TEMPLATE_VERSION, PRIMARY_RENDITION_TEMPLATE

    created = not _table_exists(conn, "document_renditions")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS document_renditions (
            document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
            template TEXT NOT NULL,
            template_version TEXT NOT NULL,
            detail TEXT,
            detail_html TEXT,
            language TEXT,
            model_lineage TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (document_id, template)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_document_renditions_kb ON document_renditions(kb_id, document_id)")
    if created and _table_exists(conn, "documents"):
        now = time.time()
        conn.execute(
            "INSERT OR IGNORE INTO document_renditions (document_id, kb_id, template, template_version, detail, detail_html, model_lineage, created_at, updated_at) "
            "SELECT id, kb_id, ?, ?, NULL, NULL, '{}', ?, ? FROM documents "
            "WHERE detail IS NOT NULL AND trim(detail) != '' AND lower(trim(coalesce(detail_format, 'adoc'))) = 'adoc'",
            (PRIMARY_RENDITION_TEMPLATE, PRE_TEMPLATE_VERSION, now, now),
        )


def _migrate_v49_document_quotes_always_permitted(conn: sqlite3.Connection) -> None:
    """v49 (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.7): a published document is always quotable, so ``federation_objects.quote_policy`` of v24 has no function and the step drops it. Idempotent; it runs at each start and does its work only while the column exists.

    Before the drop: each object whose policy was not ``public`` gets an ``update`` task, so that the followers get the object with the new ``canQuote``; and each quote request for a published document that waits or was refused becomes ``approved`` in ``client.db`` with its ``quote_authorize`` task. A revoked authorization stays revoked. When ``claire.db`` has no file, there is no ``client.db`` and no request to change.
    """
    if not _table_exists(conn, "federation_objects") or "quote_policy" not in _table_columns(conn, "federation_objects"):
        return
    now = time.time()
    changed = conn.execute("SELECT public_id, account_id FROM federation_objects WHERE quote_policy != 'public'").fetchall()
    for public_id, account_id in changed:
        conn.execute("UPDATE federation_objects SET updated_at=? WHERE public_id=?", (now, public_id))
        conn.execute("INSERT INTO federation_outbox (account_id, kind, object_public_id, status, created_at) VALUES (?, 'update', ?, 'pending', ?)", (account_id, public_id, now))
    object_ids = [int(row[0]) for row in conn.execute("SELECT public_id FROM federation_objects").fetchall()]
    main = _main_file(conn)
    if object_ids and main is not None:
        from . import federation_quotes
        from .client_db import client_db_path, connect_client_db

        client = connect_client_db(client_db_path(main))
        try:
            for start in range(0, len(object_ids), 500):
                part = object_ids[start : start + 500]
                marks = ",".join("?" for _ in part)
                rows = client.execute(f"SELECT id FROM federation_quote_authorizations WHERE state IN ('pending', 'refused') AND object_public_id IN ({marks})", part).fetchall()
                for (authorization_id,) in rows:
                    federation_quotes.set_authorization_state(client, int(authorization_id), "approved", now=now)
            client.commit()
        finally:
            client.close()
    conn.execute("ALTER TABLE federation_objects DROP COLUMN quote_policy")


# v25: the name of ``server_settings`` before version 25. Only ``_migrate_v25_server_settings`` uses it.
_V25_OLD_SETTINGS_TABLE = "instance_settings"


def _migrate_v25_server_settings(conn: sqlite3.Connection) -> None:
    """v25 (terminology: a Claire installation is a "server", as in the Mastodon documentation): the table of the old name ``instance_settings`` becomes ``server_settings`` with all its rows. Idempotent (A3).

    This step runs before the v15 step, because the v15 step makes ``server_settings`` and reads ``id_salt`` from it. Without this order, the v15 step would make an empty table and a new ``id_salt``.
    When the two tables are there (not expected), the step copies the rows that ``server_settings`` does not have. It drops the old table only when ``server_settings`` has each of its rows with the same value. Otherwise the old table becomes ``<old name>_retired_v25`` and the log gets a warning: no row is lost and the start continues (operator rule).
    """
    old = _V25_OLD_SETTINGS_TABLE
    if not _table_exists(conn, old):
        return
    if not _table_exists(conn, "server_settings"):
        conn.execute(f"ALTER TABLE {old} RENAME TO server_settings")
        return
    conn.execute(f"INSERT OR IGNORE INTO server_settings (key, value, updated_at, updated_by) SELECT key, value, updated_at, updated_by FROM {old}")
    differ = conn.execute(f"SELECT COUNT(*) FROM {old} AS o LEFT JOIN server_settings AS s ON s.key = o.key WHERE s.key IS NULL OR s.value IS NOT o.value").fetchone()[0]
    if not differ:
        conn.execute(f"DROP TABLE {old}")
        return
    retired = f"{old}_retired_v25"
    if _table_exists(conn, retired):
        logger.warning("schema v25: table %s has %d row(s) with a value that is not in server_settings, and %s exists; the table stays", old, differ, retired)
        return
    conn.execute(f"ALTER TABLE {old} RENAME TO {retired}")
    logger.warning("schema v25: table %s had %d row(s) with a value that is not in server_settings; the table is kept as %s", old, differ, retired)


def _migrate_v22_move_feed_tables(conn: sqlite3.Connection) -> None:
    """v22 (DATA_STORE_LAYOUT_DESIGN.md Section 3.2, RD27): move the feed tables to ``client.db`` next to this file. Idempotent (A3).

    The step copies all rows with the same IDs, checks that each row is in ``client.db``, and only then drops the tables here. When the copy does not complete (an error, or no file next to an in-memory database with rows), the tables stay and the next start tries again; no row is lost.
    """
    present = [t for t in _FEED_TABLES_MOVED if _table_exists(conn, t)]
    if not present:
        return
    rows = {t: conn.execute(f"SELECT * FROM {t}").fetchall() for t in present}
    if any(rows.values()):
        main = _main_file(conn)
        if main is None:
            logging.getLogger(__name__).warning("v22: feed tables have rows but claire.db has no file; they stay until client.db can be used")
            return
        from .client_db import client_db_path, connect_client_db

        client = connect_client_db(client_db_path(main))
        try:
            for table in _FEED_TABLES_MOVED:
                for row in rows.get(table, []):
                    columns = row.keys()
                    client.execute(f"INSERT OR IGNORE INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})", tuple(row))
            client.commit()
            for table in _FEED_TABLES_MOVED:
                ids = {int(r["id"]) for r in rows.get(table, [])}
                if ids:
                    found = {int(r[0]) for r in client.execute(f"SELECT id FROM {table} WHERE id IN ({', '.join('?' for _ in ids)})", tuple(ids)).fetchall()}
                    if found != ids:
                        logging.getLogger(__name__).warning("v22: %d rows of %s are not in client.db; the table stays", len(ids - found), table)
                        return
        finally:
            client.close()
    for index in _FEED_INDEXES_MOVED:
        conn.execute(f"DROP INDEX IF EXISTS {index}")
    conn.execute("DROP TABLE IF EXISTS feed_items")
    conn.execute("DROP TABLE IF EXISTS feed_subscriptions")


def backfill_embedding_models(conn: sqlite3.Connection) -> int:
    """모델 미기록 임베딩(``'claire'``·NULL·빈 값)을 테마 고정 모델로 다시 적는다(§10.4). 멱등, 스키마 버전 그대로.

    고정된 테마만 다룬다. 이미 고정 모델로 적힌 행이 있으면 그 차원과 같은 행만 넘겨받는다(차원이 다르면 다른 모델이 분명하다).
    고정되지 않은 테마는 건드리지 않는다. 그 테마의 검색은 레거시대로 모든 행을 보고, 첫 저장이 고정하면서 같은 차원의 행을 넘겨받는다(``VectorStore.put``).
    바꾼 행 수를 반환한다. 커밋은 호출자 몫이다.
    """
    from .vectors import LEGACY_EMBED_MODELS, canonical_space_id, ensure_embedding_space

    kb_cols = _column_names(conn, "knowledge_bases")
    emb_cols = _column_names(conn, "embeddings")
    if "embed_model" not in kb_cols or "model" not in emb_cols:
        return 0
    has_space_col = "space_id" in emb_cols
    marks = ",".join("?" for _ in LEGACY_EMBED_MODELS)
    legacy = f"(model IS NULL OR model='' OR model IN ({marks}))"
    prov_col = "embed_provider" if "embed_provider" in kb_cols else "'' AS embed_provider"
    active_col = "active_space_id" if "active_space_id" in kb_cols else "'' AS active_space_id"
    pinned = conn.execute(
        f"SELECT id, embed_model, {prov_col}, {active_col} FROM knowledge_bases WHERE embed_model IS NOT NULL AND embed_model != ''"
    ).fetchall()
    changed = 0
    for row in pinned:
        kb_id, model, embed_provider, active_sid = int(row[0]), str(row[1]), str(row[2] or "").strip(), str(row[3] or "").strip()
        if conn.execute(
            f"SELECT 1 FROM embeddings WHERE kb_id=? AND {legacy} LIMIT 1",
            (kb_id, *LEGACY_EMBED_MODELS),
        ).fetchone() is None:
            continue
        dim_row = conn.execute(
            "SELECT dim, COUNT(*) AS n FROM embeddings WHERE kb_id=? AND model=? "
            "GROUP BY dim ORDER BY n DESC LIMIT 1",
            (kb_id, model),
        ).fetchone()
        target_dim = int(dim_row[0]) if (dim_row is not None and dim_row[0] is not None) else None
        sid = active_sid or canonical_space_id(embed_provider, model, dim=target_dim)
        if sid:
            ensure_embedding_space(conn, provider=embed_provider, model=model, dim=target_dim, space_id=sid, status="active")
        if has_space_col and sid:
            del_sql = f"DELETE FROM embeddings WHERE kb_id=? AND space_id='' AND {legacy}"
            del_params: list[Any] = [kb_id, *LEGACY_EMBED_MODELS]
            if dim_row is not None:
                del_sql += " AND dim=?"
                del_params.append(dim_row[0])
            del_sql += " AND EXISTS (SELECT 1 FROM embeddings e2 WHERE e2.owner_id=embeddings.owner_id AND e2.kb_id=embeddings.kb_id AND e2.space_id=?)"
            del_params.append(sid)
            conn.execute(del_sql, del_params)
            sql = f"UPDATE embeddings SET model=?, space_id=CASE WHEN space_id='' THEN ? ELSE space_id END WHERE kb_id=? AND {legacy}"
            params: list[Any] = [model, sid, kb_id, *LEGACY_EMBED_MODELS]
        else:
            sql = f"UPDATE embeddings SET model=? WHERE kb_id=? AND {legacy}"
            params = [model, kb_id, *LEGACY_EMBED_MODELS]
        if dim_row is not None:
            sql += " AND dim=?"
            params.append(dim_row[0])
        changed += conn.execute(sql, params).rowcount
    return changed


def _stored_meta_value(conn: sqlite3.Connection, key: str) -> str | None:
    meta_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
    ).fetchone()
    if meta_exists is None:
        return None
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return str(row["value"]) if row is not None else None


def stored_schema_version(conn: sqlite3.Connection) -> int | None:
    """Return an existing schema version without creating or changing anything."""
    raw = _stored_meta_value(conn, "schema_version")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"invalid schema_version: {raw!r}") from exc


def stored_schema_lineage(conn: sqlite3.Connection) -> str | None:
    """Return the Git-independent common schema lineage without mutation."""
    return _stored_meta_value(conn, "schema_lineage")


def _validate_migration_source(
    version: int | None, lineage: str | None
) -> None:
    if version in RETIRED_SCHEMA_VERSIONS:
        raise RuntimeError(
            "schema v12 is retired; run the origin v12-to-v11 withdrawal "
            "before migrating to the common v13 schema"
        )
    if version is not None and version > SCHEMA_VERSION:
        raise RuntimeError(
            "database schema is newer than this code: "
            f"actual={version}, expected<={SCHEMA_VERSION}"
        )
    if lineage is not None and lineage != SCHEMA_LINEAGE:
        raise RuntimeError(
            "database schema lineage does not match this project: "
            f"actual={lineage!r}, expected={SCHEMA_LINEAGE!r}"
        )
    if version is not None and version >= 13 and lineage is None:
        raise RuntimeError(
            f"schema v{version} is missing its common lineage marker; "
            "refusing to guess compatibility"
        )


def require_current_schema(conn: sqlite3.Connection) -> int:
    """Validate the current common version and lineage without mutation."""
    version = stored_schema_version(conn)
    lineage = stored_schema_lineage(conn)
    if version != SCHEMA_VERSION:
        raise RuntimeError(
            "schema_version mismatch: "
            f"actual={version}, expected={SCHEMA_VERSION}"
        )
    if lineage != SCHEMA_LINEAGE:
        raise RuntimeError(
            "schema_lineage mismatch: "
            f"actual={lineage!r}, expected={SCHEMA_LINEAGE!r}"
        )
    return version


def _table_columns(conn: sqlite3.Connection, table: str) -> tuple[str, ...]:
    return tuple(str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})"))


def _is_local_support_v12(conn: sqlite3.Connection) -> bool:
    return all(
        _table_columns(conn, table) == columns
        for table, columns in _LOCAL_SUPPORT_V12_COLUMNS.items()
    )


def _database_path(conn: sqlite3.Connection) -> Path:
    row = conn.execute("PRAGMA database_list").fetchone()
    if row is None or not row["file"]:
        raise RuntimeError("cannot resolve SQLite database path for v12 rollback")
    return Path(str(row["file"])).resolve()


def _write_durable_export_file(path: Path, payload: bytes) -> str:
    """새 export 파일을 0600으로 쓰고 데이터 블록을 디스크에 동기화한다."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        path.unlink(missing_ok=True)
        raise
    path.chmod(0o600)
    return hashlib.sha256(payload).hexdigest()


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _export_local_support_v12(conn: sqlite3.Connection) -> Path:
    """잠긴 v12 행을 권한 제한 JSONL로 내구성 있게 보존한다."""
    if not conn.in_transaction:
        raise RuntimeError("v12 export requires an active database transaction")
    db_path = _database_path(conn)
    path_key = hashlib.sha256(str(db_path).encode("utf-8")).hexdigest()[:12]
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    migrations_dir = db_path.parent / "raw" / "migrations"
    export_dir = (
        migrations_dir /
        f"support-diagnostics-v12-to-v11-{stamp}-{path_key}-{secrets.token_hex(4)}"
    )
    migrations_dir.mkdir(parents=True, exist_ok=True)
    export_dir.mkdir(parents=True, mode=0o700, exist_ok=False)
    export_dir.chmod(0o700)
    try:
        counts: dict[str, int] = {}
        files: dict[str, dict[str, str | int]] = {}
        for table in _LOCAL_SUPPORT_V12_COLUMNS:
            rows = [
                dict(row)
                for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")
            ]
            counts[table] = len(rows)
            output = export_dir / f"{table}.jsonl"
            payload = "".join(
                json.dumps(row, ensure_ascii=False) + "\n" for row in rows
            ).encode("utf-8")
            digest = _write_durable_export_file(output, payload)
            files[output.name] = {
                "rows": len(rows),
                "bytes": len(payload),
                "sha256": digest,
            }
        manifest = export_dir / "manifest.json"
        manifest_payload = (
            json.dumps(
                {
                    "migration": "local-support-v12-to-v11",
                    "source_database": db_path.name,
                    "from_schema_version": _RETIRED_SUPPORT_SCHEMA_VERSION,
                    "to_schema_version": _RETIRED_SUPPORT_RECOVERY_TARGET,
                    "created_at": time.time(),
                    "row_counts": counts,
                    "files": files,
                },
                ensure_ascii=False,
                indent=2,
            ) + "\n"
        )
        _write_durable_export_file(manifest, manifest_payload.encode("utf-8"))
        _fsync_directory(export_dir)
        _fsync_directory(migrations_dir)
    except Exception:
        shutil.rmtree(export_dir, ignore_errors=True)
        _fsync_directory(migrations_dir)
        raise
    return export_dir


def _restore_local_support_v12_to_v11(conn: sqlite3.Connection) -> Path:
    """이번 Support Bundle 확장으로 생성된 v12만 보존 후 v11로 되돌린다."""
    try:
        conn.execute("BEGIN IMMEDIATE")
        if stored_schema_version(conn) != _RETIRED_SUPPORT_SCHEMA_VERSION:
            raise RuntimeError("database schema changed during v12 rollback")
        if not _is_local_support_v12(conn):
            raise RuntimeError(
                "database schema v12 does not match the retired Support Bundle "
                "extension; refusing automatic rollback"
            )
        export_dir = _export_local_support_v12(conn)
        conn.execute("DROP INDEX IF EXISTS idx_fetch_attempts_document")
        conn.execute("DROP INDEX IF EXISTS idx_fetch_attempts_inbox")
        conn.execute("DROP INDEX IF EXISTS idx_ingest_attempts_inbox")
        conn.execute("DROP TABLE fetch_attempts")
        conn.execute("DROP TABLE ingest_attempts")
        conn.execute(
            "UPDATE meta SET value=? WHERE key='schema_version'",
            (str(_RETIRED_SUPPORT_RECOVERY_TARGET),),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.warning(
        "Restored local Support Bundle schema v12 to v11; diagnostics exported to %s",
        export_dir,
    )
    return export_dir


def init_db(conn: sqlite3.Connection) -> None:
    existing_version = stored_schema_version(conn)
    existing_lineage = stored_schema_lineage(conn)
    if existing_lineage is not None and existing_lineage != SCHEMA_LINEAGE:
        _validate_migration_source(existing_version, existing_lineage)
    if existing_version == _RETIRED_SUPPORT_SCHEMA_VERSION:
        _restore_local_support_v12_to_v11(conn)
        existing_version = stored_schema_version(conn)
        existing_lineage = stored_schema_lineage(conn)
    _validate_migration_source(existing_version, existing_lineage)
    if existing_version is not None and existing_version < 27:
        # The renames come before SCHEMA: else SCHEMA makes an empty ``knowledge_bases`` next to the old ``themes``.
        _migrate_v27_kb_names(conn)
    conn.executescript(SCHEMA)
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        _migrate(conn)
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(SCHEMA_VERSION),),
        )
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('schema_lineage', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (SCHEMA_LINEAGE,),
        )
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    require_current_schema(conn)


def migrate_multi_db_to_single_db(
    conn: sqlite3.Connection,
    data_dir: Path | str,
) -> dict[str, Any]:
    """Migrate multiple physical theme databases to unified single database.

    Follows ASD-STE100 guidelines:
    - Reads theme definitions from themes.json into knowledge_bases table.
    - Searches for theme directories with claire.db files.
    - Attaches each database and copies table rows with the kb_id set to seq.
    - Renames copied claire.db files to claire.db.migrated.
    """
    base_dir = Path(data_dir)
    themes_json_path = base_dir / "themes.json"
    themes_dir = base_dir / "themes"

    migrated_themes: list[int] = []
    migrated_tables: dict[int, list[str]] = {}

    # 1. Import themes.json if present
    if themes_json_path.is_file():
        try:
            raw = json.loads(themes_json_path.read_text(encoding="utf-8"))
            theme_entries = raw.get("themes", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
            now = time.time()
            for t in theme_entries:
                raw_id = t.get("id")
                try:
                    tid = int(raw_id)
                except (ValueError, TypeError):
                    tid = int(t.get("seq", 0))
                seq = int(t.get("seq", tid))
                label = str(t.get("label", f"Theme {seq}"))
                desc = str(t.get("description", ""))
                icon = str(t.get("icon", "📁"))
                db_p = str(t.get("db_path", ""))
                is_def = int(bool(t.get("is_personal", tid == 0)))
                is_pub = int(bool(t.get("is_public", True)))
                default_focus = str(t.get("default_focus", ""))
                fqdn = str(t.get("fqdn", ""))
                ga_id = str(t.get("ga_measurement_id", t.get("ga_id", "")))
                sorcerer = str(t.get("sorcerer", t.get("knowledge_manager", "")))
                pres_enabled = int(bool(t.get("presentation_enabled", False)))
                c_at = float(t.get("created_at", now))
                u_at = float(t.get("updated_at", now))
                # themes.json 항목에 account_id가 없으면 v15 이전의 관리자 테마다(§13.1).
                # 이미 있는 행의 소유자는 ON CONFLICT에서 바꾸지 않는다.
                owner_id = int(t.get("account_id", ADMIN_ACCOUNT_ID))
                conn.execute(
                    """
                    INSERT INTO knowledge_bases (
                        id, seq, label, description, icon, db_path, is_personal, is_public,
                        default_focus, fqdn, ga_measurement_id,
                        sorcerer, presentation_enabled, created_at, updated_at, account_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        seq = excluded.seq,
                        label = excluded.label,
                        description = excluded.description,
                        icon = excluded.icon,
                        db_path = excluded.db_path,
                        is_personal = excluded.is_personal,
                        is_public = excluded.is_public,
                        default_focus = excluded.default_focus,
                        fqdn = excluded.fqdn,
                        ga_measurement_id = excluded.ga_measurement_id,
                        sorcerer = excluded.sorcerer,
                        presentation_enabled = excluded.presentation_enabled,
                        updated_at = excluded.updated_at
                    """,
                    (tid, seq, label, desc, icon, db_p, is_def, is_pub,
                     default_focus, fqdn, ga_id, sorcerer, pres_enabled, c_at, u_at, owner_id),
                )
            conn.commit()
        except Exception as e:
            logger.warning("Failed to import themes.json during migration: %s", e)

    # 2. Search themes directory for claire.db files
    if themes_dir.is_dir():
        partitioned_tables = (
            "documents",
            "entities",
            "relations",
            "embeddings",
            "raw_inbox",
            "extractions",
            "proposals",
            "jobs",
            "refresh_queue",
            "expand_queue",
            "document_snapshots",
            "document_presentations",
            "purged_tombstones",
            "syndication_dispatches",
        )

        autoincrement_tables = {
            "raw_inbox",
            "proposals",
            "jobs",
            "extractions",
            "refresh_queue",
            "expand_queue",
            "document_snapshots",
        }

        subdirs = sorted(
            [d for d in themes_dir.iterdir() if d.is_dir()],
            key=lambda p: (0 if p.name.isdigit() else 1, int(p.name) if p.name.isdigit() else p.name),
        )

        for subdir in subdirs:
            src_db_file = subdir / "claire.db"
            if not src_db_file.is_file():
                continue

            if subdir.name.isdigit():
                seq = int(subdir.name)
                row = conn.execute(
                    "SELECT id FROM knowledge_bases WHERE id=? OR seq=? LIMIT 1",
                    (seq, seq),
                ).fetchone()
                kb_id = int(row["id"]) if row else seq
            else:
                row = conn.execute(
                    "SELECT id, seq FROM knowledge_bases WHERE label=? OR db_path LIKE ? LIMIT 1",
                    (subdir.name, f"%{subdir.name}%"),
                ).fetchone()
                kb_id = int(row["id"]) if row else (int(row["seq"]) if row else 0)
                seq = int(row["seq"]) if row else kb_id

            # Ensure theme record exists in themes table
            conn.execute(
                """
                INSERT OR IGNORE INTO knowledge_bases (id, seq, label, description, is_personal, is_public, created_at, updated_at, account_id)
                VALUES (?, ?, ?, '', ?, 1, unixepoch(), unixepoch(), ?)
                """,
                # v15 이전 물리 테마 DB는 관리자 것이다(§8.4-1).
                (kb_id, seq, f"Theme {seq}" if seq != 0 else "", 1 if seq == 0 else 0,
                 ADMIN_ACCOUNT_ID),
            )
            conn.commit()

            # Attach external database
            conn.execute("ATTACH DATABASE ? AS src_db", (str(src_db_file.resolve()),))
            try:
                copied_tables: list[str] = []
                for tbl in partitioned_tables:
                    src_exists = conn.execute(
                        "SELECT 1 FROM src_db.sqlite_master WHERE type='table' AND name=?", (tbl,)
                    ).fetchone()
                    if not src_exists:
                        continue

                    src_cols = {r["name"] for r in conn.execute(f"PRAGMA src_db.table_info({tbl})").fetchall()}
                    main_cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                    if tbl in autoincrement_tables:
                        common_cols = [c for c in src_cols if c in main_cols and c not in ("kb_id", "id")]
                    else:
                        common_cols = [c for c in src_cols if c in main_cols and c != "kb_id"]
                    if not common_cols:
                        continue

                    cols_str = ", ".join(common_cols)
                    conn.execute(
                        f"INSERT OR IGNORE INTO main.{tbl} (kb_id, {cols_str}) "
                        f"SELECT {kb_id}, {cols_str} FROM src_db.{tbl}"
                    )
                    copied_tables.append(tbl)

                # The share tokens of an old theme database go to the permalink registry (schema v43): the table ``doc_shares`` does not exist in this database.
                if conn.execute("SELECT 1 FROM src_db.sqlite_master WHERE type='table' AND name='doc_shares'").fetchone():
                    from . import permalinks

                    permalinks.ensure_schema(conn)
                    permalinks.adopt_share_tokens(conn, conn.execute("SELECT token, document_id, created_at, expires_at FROM src_db.doc_shares").fetchall())
                    copied_tables.append("doc_shares")

                # Sync FTS if entities were imported
                has_fts = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='entities_fts'").fetchone()
                if has_fts:
                    try:
                        src_has_fts = conn.execute("SELECT 1 FROM src_db.sqlite_master WHERE type='table' AND name='entities_fts'").fetchone()
                        if src_has_fts:
                            conn.execute(
                                """
                                INSERT INTO main.entities_fts (entity_id, name, body)
                                SELECT entity_id, name, body FROM src_db.entities_fts
                                WHERE entity_id NOT IN (SELECT entity_id FROM main.entities_fts)
                                """
                            )
                        else:
                            conn.execute(
                                """
                                INSERT INTO main.entities_fts (entity_id, name, body)
                                SELECT e.id, e.name, e.observations
                                FROM src_db.entities e
                                WHERE e.id NOT IN (SELECT entity_id FROM main.entities_fts)
                                """
                            )
                    except Exception as fts_err:
                        logger.warning("FTS sync warning during theme migration: %s", fts_err)

                conn.commit()
                migrated_themes.append(kb_id)
                migrated_tables[kb_id] = copied_tables
                try:
                    conn.execute("PRAGMA src_db.wal_checkpoint(TRUNCATE)")
                except Exception:
                    pass
            finally:
                conn.execute("DETACH DATABASE src_db")

            # Rename copied database file
            migrated_file = subdir / "claire.db.migrated"
            src_db_file.rename(migrated_file)
            wal_file = subdir / "claire.db-wal"
            shm_file = subdir / "claire.db-shm"
            if wal_file.is_file():
                wal_file.unlink(missing_ok=True)
            if shm_file.is_file():
                shm_file.unlink(missing_ok=True)

    # Sync FTS if entities were imported
    has_fts = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='entities_fts'").fetchone()
    if has_fts:
        try:
            conn.execute(
                """
                INSERT INTO entities_fts(entity_id, name, body)
                SELECT e.id, e.name, e.observations
                FROM entities e
                WHERE e.id NOT IN (SELECT entity_id FROM entities_fts)
                """
            )
            conn.commit()
        except Exception:
            pass

    return {
        "migrated_themes": migrated_themes,
        "migrated_tables": migrated_tables,
    }


# --- documents ---

def _document_minhash_json(doc: Document) -> str | None:
    """문서의 (제목+본문) MinHash 서명을 JSON 으로. 토큰 없으면 None."""
    from ..ingest.normalize import minhash_signature

    sig = minhash_signature((doc.title or "") + " " + (doc.raw_text or ""))
    return json.dumps(sig) if sig else None


def _ensure_permalink_row(conn: sqlite3.Connection, kind: str, target: str, *, kb_id: int, entity_type: str | None = None, norm_name: str | None = None) -> None:
    """Make the address row of a new document or entity inside the open write transaction. A database without the registry table has no row to make."""
    from . import permalinks

    try:
        if kind == "entity":
            permalinks.ensure(conn, "entity", target, kb_id=kb_id, identity=permalinks.entity_identity(str(entity_type or ""), str(norm_name or "")))
        else:
            permalinks.ensure_document(conn, target, kb_id)
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise


def insert_document(conn: sqlite3.Connection, doc: Document, kb_id: int = 0, *, extraction_status: str = "extracted", raw_chars: int | None = None) -> None:
    status_val = str(extraction_status or "extracted")
    if status_val not in DOCUMENT_EXTRACTION_STATUSES:
        raise ValueError(f"invalid extraction_status: {extraction_status!r}")
    char_count = len(doc.raw_text or "") if raw_chars is None else int(raw_chars)
    from ..ingest.source_key import SOURCE_ID_VERSION, source_key_of

    # The source key (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.3): None for a document without a source identifier.
    key = source_key_of(doc.url, doc.canonical_url)
    conn.execute(
        """INSERT INTO documents
        (id,kb_id,url,canonical_url,title,author,published_at,fetched_at,raw_text,
         source_type,content_hash,lang,partial,meta,minhash,seen,extraction_status,raw_chars,source_key,source_id_version)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            kb_id=excluded.kb_id,
            url=excluded.url,
            canonical_url=excluded.canonical_url,
            title=excluded.title,
            author=excluded.author,
            published_at=excluded.published_at,
            fetched_at=excluded.fetched_at,
            raw_text=excluded.raw_text,
            source_type=excluded.source_type,
            content_hash=excluded.content_hash,
            lang=excluded.lang,
            partial=excluded.partial,
            meta=excluded.meta,
            minhash=excluded.minhash,
            seen=excluded.seen,
            extraction_status=excluded.extraction_status,
            raw_chars=excluded.raw_chars,
            source_key=excluded.source_key,
            source_id_version=excluded.source_id_version""",
        (
            doc.id, kb_id, doc.url, doc.canonical_url, doc.title, doc.author,
            doc.published_at, doc.fetched_at, doc.raw_text, doc.source_type,
            doc.content_hash, doc.lang, int(doc.partial), json.dumps(doc.meta),
            _document_minhash_json(doc), status_val, char_count,
            key, SOURCE_ID_VERSION if key is not None else None,
        ),
    )
    # The address token is made with the row, in the same transaction (PERMALINK_UNIFICATION_DESIGN.md Section 11, PR-D1): a read of the document never has to write.
    _ensure_permalink_row(conn, "document", doc.id, kb_id=int(kb_id))
    conn.commit()


def near_duplicate_document(
    conn: sqlite3.Connection, doc: Document, *,
    threshold: float = 0.90, min_len: int = 500, exclude_id: str | None = None,
    kb_id: int | None = None,
) -> tuple[str, float] | None:
    """근사 중복 게이트(3차): MinHash Jaccard 추정이 임계 이상인 기존 문서를 찾는다.

    content_hash(완전일치)·canonical_url 를 비껴간 "같은 글 다른 입구"를 잡는다. **보수적**(데이터 보존): 짧은(<min_len) 문서·partial 은 양쪽 다 제외해 false-positive 를 막고(특히 x.com 트윗), 임계 0.90 은 실측 마진(진짜중복 0.97+ vs 별개 ≤0.36) 안. 반환: (가장 유사한 문서 id, 추정 유사도) 또는 None.
    """
    from ..ingest.normalize import minhash_estimate, minhash_signature

    if doc.partial or len(doc.raw_text or "") < min_len:
        return None
    sig = minhash_signature((doc.title or "") + " " + (doc.raw_text or ""))
    if not sig:
        return None
    q = "SELECT id, minhash FROM documents WHERE minhash IS NOT NULL AND partial=0 AND length(raw_text) >= ?"
    params: list[Any] = [min_len]
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    rows = conn.execute(q, params).fetchall()
    best_id, best_score = None, 0.0
    for r in rows:
        if exclude_id and r["id"] == exclude_id:
            continue
        try:
            other = json.loads(r["minhash"])
        except (TypeError, ValueError):
            continue
        score = minhash_estimate(sig, other)
        if score > best_score:
            best_id, best_score = r["id"], score
    if best_id is not None and best_score >= threshold:
        return best_id, best_score
    return None


def find_document_by_hash(conn: sqlite3.Connection, content_hash: str, kb_id: int | None = None) -> str | None:
    if not content_hash:
        return None
    if kb_id is not None:
        row = conn.execute(
            "SELECT id FROM documents WHERE content_hash=? AND kb_id=? LIMIT 1",
            (content_hash, kb_id),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id FROM documents WHERE content_hash=? LIMIT 1", (content_hash,)
        ).fetchone()
    return row["id"] if row else None


class AnyKb:
    """The explicit marker of a store call that reads or changes a row in any knowledge base (security review AUTHZ-3). Only command-line and maintenance code passes it; an HTTP, MCP, or v1 handler passes the ``kb_id`` of the request."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "ANY_KB"


ANY_KB = AnyKb()
KbScope = int | AnyKb


def kb_or_any(kb_id: int | None) -> KbScope:
    """The bridge of a caller whose own ``kb_id`` parameter still takes ``None`` as all knowledge bases (a function that AUTHZ-3 did not convert): ``None`` becomes ``ANY_KB`` at the call, so the wildcard is visible there."""
    return ANY_KB if kb_id is None else kb_id


def _kb_scope(kb_id: KbScope) -> int | None:
    """The knowledge base filter of a store call: the ``int``, or ``None`` for ``ANY_KB``. ``None`` and other values are refused, so a missing knowledge base is not a wildcard."""
    if isinstance(kb_id, AnyKb):
        return None
    if isinstance(kb_id, bool) or not isinstance(kb_id, int):
        raise TypeError(f"kb_id must be a knowledge base id (int) or ANY_KB, not {kb_id!r}")
    return kb_id


def get_document_row(conn: sqlite3.Connection, document_id: str, *, kb_id: KbScope) -> sqlite3.Row | None:
    kb = _kb_scope(kb_id)
    if kb is not None:
        return conn.execute(
            "SELECT * FROM documents WHERE id=? AND kb_id=?", (document_id, kb)
        ).fetchone()
    return conn.execute(
        "SELECT * FROM documents WHERE id=?", (document_id,)
    ).fetchone()


# --- [주기 재확인] 스냅샷(시계열) · 열람(seen) · watch 설정 ---

def save_document_snapshot(
    conn: sqlite3.Connection, document_id: str, *, captured_at: float,
    content_hash: str | None, title: str | None, raw_text: str | None,
    meta: dict | None = None, kb_id: int = 0,
) -> None:
    """watch 문서의 '변경 전' 상태를 시계열로 보존(데이터 보존 — 추세 살림)."""
    conn.execute(
        "INSERT INTO document_snapshots(kb_id,document_id,captured_at,content_hash,title,raw_text,meta) "
        "VALUES(?,?,?,?,?,?,?)",
        (kb_id, document_id, captured_at, content_hash, title, raw_text,
         json.dumps(meta) if meta is not None else None),
    )
    conn.commit()


def document_snapshots(
    conn: sqlite3.Connection, document_id: str, limit: int = 0, kb_id: int | None = None,
) -> list[sqlite3.Row]:
    """한 문서의 과거 스냅샷(최신순)."""
    q = ("SELECT id,document_id,captured_at,content_hash,title,raw_text "
         "FROM document_snapshots WHERE document_id=?")
    params: list[Any] = [document_id]
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    q += " ORDER BY captured_at DESC"
    if limit:
        q += f" LIMIT {int(limit)}"
    return conn.execute(q, params).fetchall()


def set_document_seen(conn: sqlite3.Connection, document_id: str, seen: bool = True, *, kb_id: KbScope) -> None:
    """문서 열람 상태 설정(UI 에서 열어보면 seen=1, watch 갱신 시 0=다시 봐야 함)."""
    kb = _kb_scope(kb_id)
    if kb is not None:
        conn.execute("UPDATE documents SET seen=? WHERE id=? AND kb_id=?",
                     (1 if seen else 0, document_id, kb))
    else:
        conn.execute("UPDATE documents SET seen=? WHERE id=?",
                     (1 if seen else 0, document_id))
    conn.commit()


def set_document_watch(
    conn: sqlite3.Connection, document_id: str, *, enabled: bool | None,
    interval: float | None = None, reason: str | None = None, kb_id: int | None = None,
) -> None:
    """watch(주기 재크롤) 설정 — LLM 자동판단 또는 사용자 수동 on/off. enabled None=미판단."""
    where = "WHERE id=?"
    params: list[Any] = [None if enabled is None else (1 if enabled else 0), interval, reason, document_id]
    if kb_id is not None:
        where += " AND kb_id=?"
        params.append(kb_id)
    conn.execute(
        f"UPDATE documents SET watch_enabled=?, watch_interval=COALESCE(?,watch_interval), "
        f"watch_reason=COALESCE(?,watch_reason) {where}",
        params,
    )
    conn.commit()


# Watch, refresh, and expand take no row of a shared knowledge base (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md CT10, Section 13.1 rule 4): a shared knowledge base gets its content only from contributions.
_NOT_SHARED_KB = " AND kb_id NOT IN (SELECT id FROM knowledge_bases WHERE COALESCE(is_personal, 0)=0 AND account_id IS NULL) "


def watch_due_documents(
    conn: sqlite3.Connection, now: float, *, default_interval: float, limit: int = 0, kb_id: int | None = None,
) -> list[sqlite3.Row]:
    """재크롤할 때가 된 watch 문서: enabled=1 AND (last_watched_at NULL 또는 now - last_watched_at >= interval). interval 없으면 default_interval 적용."""
    q = ("SELECT id, url FROM documents WHERE watch_enabled=1 AND url IS NOT NULL AND ("
         "last_watched_at IS NULL OR ? - last_watched_at >= COALESCE(watch_interval, ?)) " + _NOT_SHARED_KB)
    params: list[Any] = [now, default_interval]
    if kb_id is not None:
        q += " AND kb_id=? "
        params.append(kb_id)
    q += "ORDER BY COALESCE(last_watched_at, 0)"
    if limit:
        q += f" LIMIT {int(limit)}"
    return conn.execute(q, params).fetchall()


def mark_document_watched(conn: sqlite3.Connection, document_id: str, when: float, kb_id: int | None = None) -> None:
    """watch 재크롤을 수행한 시각 기록(다음 due 계산 기준)."""
    if kb_id is not None:
        conn.execute("UPDATE documents SET last_watched_at=? WHERE id=? AND kb_id=?", (when, document_id, kb_id))
    else:
        conn.execute("UPDATE documents SET last_watched_at=? WHERE id=?", (when, document_id))
    conn.commit()


def find_document_by_canonical_url(
    conn: sqlite3.Connection, canonical_url: str | None, kb_id: int | None = None,
) -> str | None:
    """같은 canonical_url 의 기존 문서 id(최신 fetched_at). 내용 갱신 감지용."""
    if not canonical_url:
        return None
    if kb_id is not None:
        row = conn.execute(
            "SELECT id FROM documents WHERE canonical_url=? AND kb_id=? ORDER BY fetched_at DESC LIMIT 1",
            (canonical_url, kb_id),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id FROM documents WHERE canonical_url=? ORDER BY fetched_at DESC LIMIT 1",
            (canonical_url,),
        ).fetchone()
    return row["id"] if row else None


DOCUMENTS_ORDER_SQL = "ORDER BY fetched_at DESC, id DESC"


def encode_documents_cursor(fetched_at: float | None, document_id: str) -> str:
    """The keyset cursor of a document row: ``<fetched_at>:<id>``. The fetched_at part is empty when the column is NULL. repr() gives the shortest text that reads back as the same float."""
    return f"{'' if fetched_at is None else repr(float(fetched_at))}:{document_id}"


def decode_documents_cursor(cursor: str) -> tuple[float | None, str]:
    """Parse ``<fetched_at>:<id>``. The identifier can contain a colon, thus only the first colon is the separator. A cursor that is not valid raises ValueError."""
    head, sep, document_id = (cursor or "").partition(":")
    if not sep or not document_id:
        raise ValueError("cursor must be <fetched_at>:<id>")
    if head == "":
        return None, document_id
    value = float(head)
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("cursor fetched_at must be a finite number")
    return value, document_id


def _documents_filter(
    since: float | None,
    query: str | None,
    include_hidden: bool = True,
    kb_id: int | None = None,
    *,
    before: tuple[float | None, str] | None = None,
    pinned: bool | None = None,
    hidden: bool | None = None,
    ids: list[str] | None = None,
    text: str | None = None,
    detail: str | None = None,
    detail_format: str | None = None,
) -> tuple[str, list]:
    """documents_timeline/documents_count 공용 WHERE 절 빌더.

    The keyword filters are for GET /documents (unit LP-5). before: only the rows after this cursor in the order of DOCUMENTS_ORDER_SQL (a NULL fetched_at is last). pinned / hidden: only the rows with this flag value. ids: only these identifiers. text: the title or the summary of the latest extraction contains this text. detail: "missing" (no detail text) or "mismatched" (a detail text with a format that is not detail_format).
    """
    where, params = [], []
    if kb_id is not None:
        where.append("kb_id = ?")
        params.append(kb_id)
    if not include_hidden:
        where.append("hidden = 0")
        where.append("coalesce(extraction_status, 'extracted') != 'pending'")
    if since is not None:
        where.append("fetched_at >= ?")
        params.append(since)
    if query:
        where.append("(title LIKE ? OR url LIKE ?)")
        like = f"%{query}%"
        params.extend([like, like])
    if pinned is not None:
        where.append("coalesce(pinned, 0) = ?")
        params.append(1 if pinned else 0)
    if hidden is not None:
        where.append("coalesce(hidden, 0) = ?")
        params.append(1 if hidden else 0)
    if ids is not None:
        where.append(f"id IN ({','.join('?' for _ in ids)})" if ids else "0")
        params.extend(ids)
    if text:
        # The summary is in the JSON text of the latest extraction row. A row with JSON that is not valid has no summary.
        where.append("(title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM extractions e WHERE e.id = (SELECT max(e2.id) FROM extractions e2 WHERE e2.document_id = documents.id AND e2.kb_id = documents.kb_id) AND CASE WHEN json_valid(e.raw_response) THEN json_extract(e.raw_response, '$.summary') END LIKE ? ESCAPE '\\'))")
        like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        params.extend([like, like])
    if detail == "missing":
        where.append("(detail IS NULL OR trim(detail) = '')")
    elif detail == "mismatched":
        where.append("(detail IS NOT NULL AND trim(detail) != '' AND lower(coalesce(detail_format, 'adoc')) != ?)")
        params.append((detail_format or "adoc").lower())
    if before is not None:
        before_ts, before_id = before
        if before_ts is None:
            where.append("(fetched_at IS NULL AND id < ?)")
            params.append(before_id)
        else:
            where.append("(fetched_at < ? OR (fetched_at = ? AND id < ?) OR fetched_at IS NULL)")
            params.extend([before_ts, before_ts, before_id])
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    return where_sql, params


def documents_timeline(
    conn: sqlite3.Connection,
    limit: int = 300,
    *,
    since: float | None = None,
    query: str | None = None,
    include_hidden: bool = True,
    kb_id: int | None = None,
    **filters: Any,
) -> list[sqlite3.Row]:
    """문서를 최신 적재순으로(좌측 문서 패널용). summary 는 호출측에서 붙인다.

    since/query 는 MCP `documents` 툴이 "전체를 다 훑지 않고 좁혀서 찾을" 수 있게 추가된 선택적 필터(기본 None, 기존 웹 UI 호출은 동작 그대로). include_hidden=False 면 hidden=0 인 공개 문서만 조회한다. filters: the keyword filters of _documents_filter() (before, pinned, hidden, ids, text, detail, detail_format)."""
    where_sql, params = _documents_filter(since, query, include_hidden=include_hidden, kb_id=kb_id, **filters)
    params.append(limit)
    return conn.execute(
        f"SELECT id, title, url, source_type, fetched_at, seen, watch_enabled, "
        f"pinned, hidden, coalesce(extraction_status, 'extracted') AS extraction_status, "
        f"(detail IS NOT NULL AND trim(detail) != '') AS has_detail, "
        f"coalesce(detail_format, 'adoc') AS detail_format FROM documents {where_sql} "
        f"{DOCUMENTS_ORDER_SQL} LIMIT ?",
        params,
    ).fetchall()


def documents_count(
    conn: sqlite3.Connection,
    *,
    since: float | None = None,
    query: str | None = None,
    include_hidden: bool = True,
    kb_id: KbScope,
    **filters: Any,
) -> int:
    """documents_timeline과 동일한 필터의 총 개수(잘림 여부 판단용)."""
    kb = _kb_scope(kb_id)
    where_sql, params = _documents_filter(since, query, include_hidden=include_hidden, kb_id=kb, **filters)
    return conn.execute(
        f"SELECT COUNT(*) c FROM documents {where_sql}", params
    ).fetchone()["c"]


def hidden_document_ids(conn: sqlite3.Connection, *, kb_id: KbScope) -> set[str]:
    """숨김 처리된(hidden=1) 모든 문서의 ID 집합을 반환한다."""
    kb = _kb_scope(kb_id)
    if kb is not None:
        rows = conn.execute("SELECT id FROM documents WHERE hidden=1 AND kb_id=?", (kb,)).fetchall()
    else:
        rows = conn.execute("SELECT id FROM documents WHERE hidden=1").fetchall()
    return {row["id"] for row in rows}


def pending_document_ids(conn: sqlite3.Connection, *, kb_id: KbScope) -> set[str]:
    """Return IDs of documents whose extraction_status is pending."""
    kb = _kb_scope(kb_id)
    if kb is not None:
        rows = conn.execute("SELECT id FROM documents WHERE extraction_status='pending' AND kb_id=?", (kb,)).fetchall()
    else:
        rows = conn.execute("SELECT id FROM documents WHERE extraction_status='pending'").fetchall()
    return {row["id"] for row in rows}


def set_document_pinned(conn: sqlite3.Connection, document_id: str, pinned: bool, *, kb_id: KbScope) -> bool:
    """즐겨찾기 토글. 존재하지 않는 id 면 False."""
    kb = _kb_scope(kb_id)
    if kb is not None:
        cur = conn.execute(
            "UPDATE documents SET pinned=? WHERE id=? AND kb_id=?", (1 if pinned else 0, document_id, kb))
    else:
        cur = conn.execute(
            "UPDATE documents SET pinned=? WHERE id=?", (1 if pinned else 0, document_id))
    conn.commit()
    return cur.rowcount > 0


def set_document_hidden(conn: sqlite3.Connection, document_id: str, hidden: bool, *, kb_id: KbScope) -> bool:
    """숨기기 토글(목록 전용 — 그래프 엔티티/관계는 안 건드림). 존재하지 않는 id 면 False."""
    kb = _kb_scope(kb_id)
    if kb is not None:
        cur = conn.execute(
            "UPDATE documents SET hidden=? WHERE id=? AND kb_id=?", (1 if hidden else 0, document_id, kb))
    else:
        cur = conn.execute(
            "UPDATE documents SET hidden=? WHERE id=?", (1 if hidden else 0, document_id))
    if cur.rowcount > 0 and _table_exists(conn, "document_merges"):
        from . import document_merge

        document_merge.handle_member_hidden_change(conn, document_id, hidden, kb_id=kb)
    if cur.rowcount > 0 and hidden and _table_exists(conn, "knowledge_bases"):
        target_kb = kb
        if target_kb is None:
            row = conn.execute("SELECT kb_id FROM documents WHERE id=?", (document_id,)).fetchone()
            target_kb = int(row[0]) if row is not None and row[0] is not None else None
        if target_kb is not None:
            conn.execute("UPDATE knowledge_bases SET visibility_epoch = visibility_epoch + 1, updated_at = ? WHERE id = ?", (time.time(), int(target_kb)))
    conn.commit()
    return cur.rowcount > 0


def set_document_title(conn: sqlite3.Connection, document_id: str, title: str | None, *, kb_id: KbScope) -> bool:
    """문서 제목 갱신 및 MinHash 서명 재계산. 존재하지 않는 id 면 False."""
    kb = _kb_scope(kb_id)
    from ..ingest.normalize import minhash_signature

    if kb is not None:
        row = conn.execute("SELECT raw_text FROM documents WHERE id=? AND kb_id=?", (document_id, kb)).fetchone()
    else:
        row = conn.execute("SELECT raw_text FROM documents WHERE id=?", (document_id,)).fetchone()
    if row is None:
        return False

    raw_text = row["raw_text"] or ""
    clean_title = (title or "").strip() or None
    sig = minhash_signature((clean_title or "") + " " + raw_text)
    sig_json = json.dumps(sig) if sig else None

    if kb is not None:
        cur = conn.execute(
            "UPDATE documents SET title=?, minhash=? WHERE id=? AND kb_id=?",
            (clean_title, sig_json, document_id, kb),
        )
    else:
        cur = conn.execute(
            "UPDATE documents SET title=?, minhash=? WHERE id=?",
            (clean_title, sig_json, document_id),
        )
    conn.commit()
    return cur.rowcount > 0


def get_document(conn: sqlite3.Connection, document_id: str, *, kb_id: KbScope) -> Document | None:
    """documents 행을 Document 모델로 복원(자동복구의 extract 재시도 등에서 사용)."""
    kb = _kb_scope(kb_id)
    row = get_document_row(conn, document_id, kb_id=kb_id)
    if row is None:
        return None
    return Document(
        id=row["id"], url=row["url"], canonical_url=row["canonical_url"],
        title=row["title"], author=row["author"], published_at=row["published_at"],
        fetched_at=row["fetched_at"] or 0.0, raw_text=row["raw_text"] or "",
        source_type=row["source_type"] or "web", content_hash=row["content_hash"] or "",
        lang=row["lang"], partial=bool(row["partial"]),
        meta=json.loads(row["meta"] or "{}"),
    )


def _staging_kb_scope(conn: sqlite3.Connection, *, kb_id: int | None = None, account_id: int | None = None) -> tuple[int | None, bool]:
    """Resolve the permitted personal KB id for account-scoped or KB-scoped staging calls."""
    if account_id is None:
        return kb_id, False
    if not _table_exists(conn, "knowledge_bases") or "account_id" not in _column_names(conn, "knowledge_bases"):
        return None, True
    row = conn.execute("SELECT id FROM knowledge_bases WHERE account_id=? AND coalesce(is_personal, 0)=1", (int(account_id),)).fetchone()
    if row is None:
        return None, True
    personal_kb_id = int(row["id"])
    if kb_id is not None and int(kb_id) != personal_kb_id:
        return None, True
    return personal_kb_id, False


def mark_document_extraction_status(conn: sqlite3.Connection, document_id: str, status: str, *, kb_id: int | None = None, clear_claim: bool = True) -> bool:
    """Set documents.extraction_status and optionally clear lease claim fields."""
    status_val = str(status or "")
    if status_val not in DOCUMENT_EXTRACTION_STATUSES:
        raise ValueError(f"invalid extraction_status: {status!r}")
    assignments = ["extraction_status=?"]
    params: list[Any] = [status_val]
    if clear_claim:
        assignments.extend(["claim_token=NULL", "lease_expires_at=NULL", "claimed_by_client_id=NULL"])
    where = "WHERE id=?"
    params.append(document_id)
    if kb_id is not None:
        where += " AND kb_id=?"
        params.append(int(kb_id))
    cur = conn.execute(f"UPDATE documents SET {', '.join(assignments)} {where}", tuple(params))
    if clear_claim and cur.rowcount > 0:
        # The claim ends: its issued judgement request ids go (v83).
        delete_client_judgement_requests(conn, document_id)
    conn.commit()
    return cur.rowcount > 0


def list_staged_documents(conn: sqlite3.Connection, *, kb_id: int | None = None, account_id: int | None = None, status: str | None = "pending", limit: int = 50, now: float | None = None) -> list[dict[str, Any]]:
    """List staged documents in FIFO order with active lease status."""
    if status is not None and status not in DOCUMENT_EXTRACTION_STATUSES:
        raise ValueError(f"invalid extraction_status: {status!r}")
    scoped_kb_id, impossible = _staging_kb_scope(conn, kb_id=kb_id, account_id=account_id)
    if impossible:
        return []
    stamp = time.time() if now is None else float(now)
    capped_limit = max(1, min(int(limit or 50), 500))
    where: list[str] = []
    params: list[Any] = []
    if scoped_kb_id is not None:
        where.append("kb_id=?")
        params.append(int(scoped_kb_id))
    if status is not None:
        where.append("coalesce(extraction_status, 'extracted')=?")
        params.append(status)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    params.append(capped_limit)
    rows = conn.execute(f"SELECT id, kb_id, url, canonical_url, title, author, published_at, fetched_at, source_type, content_hash, lang, partial, raw_chars, length(raw_text) AS raw_text_len, coalesce(extraction_status, 'extracted') AS extraction_status, claim_token, lease_expires_at, claimed_by_client_id FROM documents {where_sql} ORDER BY coalesce(fetched_at, 0) ASC, rowid ASC LIMIT ?", tuple(params)).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        is_claimed = bool(row["claim_token"] and row["lease_expires_at"] is not None and float(row["lease_expires_at"]) > stamp)
        raw_chars_val = int(row["raw_chars"]) if row["raw_chars"] is not None else int(row["raw_text_len"] or 0)
        out.append({
            "id": row["id"],
            "document_id": row["id"],
            "kb_id": int(row["kb_id"]),
            "url": row["url"],
            "canonical_url": row["canonical_url"],
            "title": row["title"],
            "author": row["author"],
            "published_at": row["published_at"],
            "fetched_at": row["fetched_at"],
            "source_type": row["source_type"],
            "content_hash": row["content_hash"],
            "lang": row["lang"],
            "partial": bool(row["partial"]),
            "raw_chars": raw_chars_val,
            "extraction_status": row["extraction_status"],
            "claimed": is_claimed,
            "claimed_by_client_id": row["claimed_by_client_id"] if is_claimed else None,
            "lease_expires_at": float(row["lease_expires_at"]) if is_claimed and row["lease_expires_at"] is not None else None,
        })
    return out


def claim_staged_document(conn: sqlite3.Connection, document_id: str, *, kb_id: int | None = None, account_id: int | None = None, client_id: str | None = None, lease_seconds: float = DEFAULT_STAGED_CLAIM_TTL_SECONDS, now: float | None = None, allow_reextract: bool = False) -> dict[str, Any] | None:
    """Atomically claim a pending document lease, reclaim an expired lease, re-open an extracted/failed document when allow_reextract=True, or take over an active lease owned by the same account when allow_reextract=True."""
    ttl = float(lease_seconds)
    if ttl <= 0:
        raise ValueError("lease_seconds must be positive")
    scoped_kb_id, impossible = _staging_kb_scope(conn, kb_id=kb_id, account_id=account_id)
    if impossible:
        return None
    stamp = time.time() if now is None else float(now)
    expires_at = stamp + ttl
    token = secrets.token_urlsafe(24)
    if allow_reextract and account_id is not None and scoped_kb_id is not None:
        where = "id=? AND length(trim(coalesce(raw_text, ''))) > 0 AND kb_id=?"
        sql_set = "extraction_status='pending', claim_token=?, lease_expires_at=?, claimed_by_client_id=?"
        params: list[Any] = [token, expires_at, client_id, document_id, int(scoped_kb_id)]
    elif allow_reextract:
        where = "id=? AND length(trim(coalesce(raw_text, ''))) > 0 AND (claim_token IS NULL OR lease_expires_at IS NULL OR lease_expires_at <= ?)"
        sql_set = "extraction_status='pending', claim_token=?, lease_expires_at=?, claimed_by_client_id=?"
        params = [token, expires_at, client_id, document_id, stamp]
        if scoped_kb_id is not None:
            where += " AND kb_id=?"
            params.append(int(scoped_kb_id))
    else:
        where = "id=? AND extraction_status='pending' AND (claim_token IS NULL OR lease_expires_at IS NULL OR lease_expires_at <= ?)"
        sql_set = "claim_token=?, lease_expires_at=?, claimed_by_client_id=?"
        params = [token, expires_at, client_id, document_id, stamp]
        if scoped_kb_id is not None:
            where += " AND kb_id=?"
            params.append(int(scoped_kb_id))
    cur = conn.execute(f"UPDATE documents SET {sql_set} WHERE {where}", tuple(params))
    if cur.rowcount == 1:
        # A new claim ends the earlier claim of the document (an expired lease, a same-account forced takeover, or a re-extraction): the issued judgement request ids of the earlier claim go (v83). The new token has no row yet.
        delete_client_judgement_requests(conn, document_id)
    conn.commit()
    if cur.rowcount != 1:
        return None
    q = "SELECT id, kb_id, url, canonical_url, title, source_type, content_hash, raw_chars, length(raw_text) AS raw_text_len, fetched_at, extraction_status, claim_token, lease_expires_at, claimed_by_client_id FROM documents WHERE id=? AND claim_token=?"
    q_params: list[Any] = [document_id, token]
    if scoped_kb_id is not None:
        q += " AND kb_id=?"
        q_params.append(int(scoped_kb_id))
    row = conn.execute(q, tuple(q_params)).fetchone()
    if row is None:
        return None
    raw_chars_val = int(row["raw_chars"]) if row["raw_chars"] is not None else int(row["raw_text_len"] or 0)
    return {
        "id": row["id"],
        "document_id": row["id"],
        "kb_id": int(row["kb_id"]),
        "url": row["url"],
        "canonical_url": row["canonical_url"],
        "title": row["title"],
        "source_type": row["source_type"],
        "content_hash": row["content_hash"],
        "raw_chars": raw_chars_val,
        "fetched_at": row["fetched_at"],
        "extraction_status": row["extraction_status"],
        "claim_token": row["claim_token"],
        "lease_expires_at": float(row["lease_expires_at"]),
        "claimed_by_client_id": row["claimed_by_client_id"],
    }


def renew_staged_document_claim(conn: sqlite3.Connection, document_id: str, claim_token: str, *, kb_id: int | None = None, account_id: int | None = None, lease_seconds: float = DEFAULT_STAGED_CLAIM_TTL_SECONDS, now: float | None = None) -> dict[str, Any] | None:
    """Extend an active claim lease when the claim_token matches and has not expired."""
    ttl = float(lease_seconds)
    if ttl <= 0:
        raise ValueError("lease_seconds must be positive")
    if not claim_token:
        return None
    scoped_kb_id, impossible = _staging_kb_scope(conn, kb_id=kb_id, account_id=account_id)
    if impossible:
        return None
    stamp = time.time() if now is None else float(now)
    expires_at = stamp + ttl
    where = "id=? AND extraction_status='pending' AND claim_token=? AND lease_expires_at IS NOT NULL AND lease_expires_at > ?"
    params: list[Any] = [expires_at, document_id, claim_token, stamp]
    if scoped_kb_id is not None:
        where += " AND kb_id=?"
        params.append(int(scoped_kb_id))
    cur = conn.execute(f"UPDATE documents SET lease_expires_at=? WHERE {where}", tuple(params))
    conn.commit()
    if cur.rowcount != 1:
        return None
    q = "SELECT id, kb_id, extraction_status, claim_token, lease_expires_at, claimed_by_client_id FROM documents WHERE id=? AND claim_token=?"
    q_params: list[Any] = [document_id, claim_token]
    if scoped_kb_id is not None:
        q += " AND kb_id=?"
        q_params.append(int(scoped_kb_id))
    row = conn.execute(q, tuple(q_params)).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "document_id": row["id"],
        "kb_id": int(row["kb_id"]),
        "extraction_status": row["extraction_status"],
        "claim_token": row["claim_token"],
        "lease_expires_at": float(row["lease_expires_at"]),
        "claimed_by_client_id": row["claimed_by_client_id"],
    }


def release_staged_document_claim(
    conn: sqlite3.Connection,
    document_id: str,
    *,
    kb_id: int | None = None,
    account_id: int | None = None,
    claim_token: str | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Explicitly release an active or stale claim lease on a pending staged document for the owning account or matching claim_token."""
    scoped_kb_id, impossible = _staging_kb_scope(conn, kb_id=kb_id, account_id=account_id)
    if impossible or (account_id is not None and scoped_kb_id is None):
        return None
    if account_id is None and not claim_token:
        return None
    row = get_document_row(conn, document_id, kb_id=kb_or_any(scoped_kb_id))
    if row is None:
        return None
    status = str(row["extraction_status"] or "extracted")
    if status != "pending":
        return None
    stamp = time.time() if now is None else float(now)
    row_token = row["claim_token"]
    row_lease = row["lease_expires_at"]
    was_active = bool(row_token and row_lease is not None and float(row_lease) > stamp)
    prev_client_id = row["claimed_by_client_id"] if was_active else None
    if claim_token is not None and row_token is not None and row_token != claim_token:
        return None
    if row_token is None and row_lease is None and row["claimed_by_client_id"] is None:
        check_where = "id=? AND extraction_status='pending' AND claim_token IS NULL"
        check_params: list[Any] = [document_id]
        if scoped_kb_id is not None:
            check_where += " AND kb_id=?"
            check_params.append(int(scoped_kb_id))
        if conn.execute(f"SELECT 1 FROM documents WHERE {check_where}", tuple(check_params)).fetchone() is None:
            return None
        return {
            "ok": True,
            "document_id": str(row["id"]),
            "kb_id": int(row["kb_id"]),
            "released": False,
            "was_claimed": False,
            "extraction_status": status,
            "previous_claimed_by_client_id": None,
        }
    where = "id=? AND extraction_status='pending'"
    params: list[Any] = [document_id]
    if scoped_kb_id is not None:
        where += " AND kb_id=?"
        params.append(int(scoped_kb_id))
    if claim_token is not None:
        if row_token is not None:
            where += " AND claim_token=?"
            params.append(claim_token)
        else:
            where += " AND claim_token IS NULL"
    cur = conn.execute(f"UPDATE documents SET claim_token=NULL, lease_expires_at=NULL, claimed_by_client_id=NULL WHERE {where}", tuple(params))
    if cur.rowcount != 1:
        if conn.in_transaction:
            conn.rollback()
        return None
    # The UPDATE released the claim; delete issued judgement request ids in the same transaction.
    delete_client_judgement_requests(conn, document_id)
    conn.commit()
    return {
        "ok": True,
        "document_id": str(row["id"]),
        "kb_id": int(row["kb_id"]),
        "released": bool(was_active),
        "was_claimed": bool(was_active),
        "extraction_status": status,
        "previous_claimed_by_client_id": prev_client_id,
    }


def get_staged_document(conn: sqlite3.Connection, document_id: str, *, kb_id: int | None = None, account_id: int | None = None, claim_token: str | None = None, offset: int = 0, max_chars: int | None = None, allow_non_pending: bool = False, now: float | None = None) -> dict[str, Any] | None:
    """Return full or sliced staged document content for the owning account."""
    scoped_kb_id, impossible = _staging_kb_scope(conn, kb_id=kb_id, account_id=account_id)
    if impossible:
        return None
    row = get_document_row(conn, document_id, kb_id=kb_or_any(scoped_kb_id))
    if row is None:
        return None
    status = str(row["extraction_status"] or "extracted")
    if not allow_non_pending and status != "pending":
        return None
    stamp = time.time() if now is None else float(now)
    is_claimed = bool(row["claim_token"] and row["lease_expires_at"] is not None and float(row["lease_expires_at"]) > stamp)
    if claim_token is not None:
        if not is_claimed or row["claim_token"] != claim_token:
            return None
    full_text = str(row["raw_text"] or "")
    raw_chars_val = int(row["raw_chars"]) if row["raw_chars"] is not None else len(full_text)
    start = max(0, int(offset or 0))
    if max_chars is not None:
        limit_chars = max(0, int(max_chars))
        chunk = full_text[start:start + limit_chars]
        end_pos = start + len(chunk)
        has_more = end_pos < len(full_text)
        next_offset: int | None = end_pos if has_more else None
    else:
        chunk = full_text[start:]
        has_more = False
        next_offset = None
    return {
        "id": row["id"],
        "document_id": row["id"],
        "kb_id": int(row["kb_id"]),
        "url": row["url"],
        "canonical_url": row["canonical_url"],
        "title": row["title"],
        "author": row["author"],
        "published_at": row["published_at"],
        "fetched_at": row["fetched_at"],
        "source_type": row["source_type"],
        "content_hash": row["content_hash"],
        "lang": row["lang"],
        "partial": bool(row["partial"]),
        "meta": json.loads(row["meta"] or "{}"),
        "extraction_status": status,
        "raw_text": chunk,
        "raw_chars": raw_chars_val,
        "offset": start,
        "returned_chars": len(chunk),
        "next_offset": next_offset,
        "has_more": has_more,
        "claimed": is_claimed,
        "claimed_by_client_id": row["claimed_by_client_id"] if is_claimed else None,
        "lease_expires_at": float(row["lease_expires_at"]) if is_claimed and row["lease_expires_at"] is not None else None,
    }


# --- entities ---

UNIT_WORLDVIEWS: tuple[str, ...] = ("real", "fictional")
WORLDVIEW_SOURCES: tuple[str, ...] = ("extracted", "llm_judged", "human_curated")


def _checked_worldview(value: str | None) -> str | None:
    """Return the worldview of a unit as the store holds it: ``'real'``, ``'fictional'``, or ``None`` (not judged). Any other value raises ``ValueError``; the store gives no default (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U2, U10)."""
    if value is None or value in UNIT_WORLDVIEWS:
        return value
    raise ValueError(f"invalid worldview: {value!r}")


def _checked_worldview_source(value: str | None) -> str | None:
    """Validate and return a worldview provenance source or None."""
    if value is None or value in WORLDVIEW_SOURCES:
        return value
    raise ValueError(f"invalid worldview_source: {value!r}")


def compute_entity_fts_body(ent: Entity) -> str:
    """Compute the FTS body string for an entity outside database write locks."""
    from ..retrieval.tokenizer import get_search_tokenizer

    tokenizer = get_search_tokenizer()
    tokenizer.add_user_words([ent.name, *ent.aliases])
    raw_body = " \n".join(ent.observations) + " " + " ".join(ent.aliases)
    morph_tokens = tokenizer.extract_search_tokens(f"{ent.name} {raw_body}")
    return f"{raw_body}\n{' '.join(morph_tokens)}" if morph_tokens else raw_body


def upsert_entity(
    conn: sqlite3.Connection,
    ent: Entity,
    kb_id: int = 0,
    *,
    commit: bool = True,
    precomputed_fts_body: str | None = None,
    worldview_source: str | None = None,
) -> None:
    """Add or update one entity row and its FTS row.

    ``ent.worldview`` sets the worldview of a new row and of a row that is not judged. A row that has a worldview keeps it (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U8: the first judgement stays). A ``human_curated`` row keeps its worldview and source.
    """
    wv = _checked_worldview(ent.worldview)
    wv_src = _checked_worldview_source(worldview_source)
    body = precomputed_fts_body if precomputed_fts_body is not None else compute_entity_fts_body(ent)
    ent.updated_at = time.time()

    def _write() -> None:
        conn.execute(
            """INSERT INTO entities
            (id,kb_id,type,name,norm_name,aliases,props,observations,sources,provisional,
             created_at,updated_at,worldview,worldview_source)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                kb_id=excluded.kb_id,
                type=excluded.type,
                name=excluded.name,
                norm_name=excluded.norm_name,
                aliases=excluded.aliases,
                props=excluded.props,
                observations=excluded.observations,
                sources=excluded.sources,
                provisional=excluded.provisional,
                created_at=COALESCE(entities.created_at, excluded.created_at),
                updated_at=excluded.updated_at,
                worldview=CASE WHEN entities.worldview_source = 'human_curated' THEN entities.worldview ELSE COALESCE(entities.worldview, excluded.worldview) END,
                worldview_source=CASE WHEN entities.worldview_source = 'human_curated' THEN entities.worldview_source ELSE COALESCE(entities.worldview_source, excluded.worldview_source) END""",
            (
                ent.id, kb_id, ent.type, ent.name, ent.norm_name,
                json.dumps(ent.aliases, ensure_ascii=False), json.dumps(ent.props, ensure_ascii=False),
                json.dumps(ent.observations, ensure_ascii=False), json.dumps(ent.sources, ensure_ascii=False),
                int(ent.provisional), ent.created_at, ent.updated_at, wv, wv_src,
            ),
        )
        conn.execute("DELETE FROM entities_fts WHERE entity_id=?", (ent.id,))
        conn.execute(
            "INSERT INTO entities_fts(entity_id,name,body) VALUES (?,?,?)",
            (ent.id, ent.name, body),
        )
        _ensure_permalink_row(conn, "entity", ent.id, kb_id=int(kb_id), entity_type=ent.type, norm_name=ent.norm_name)
        if commit:
            conn.commit()

    if commit and not conn.in_transaction:
        def _write_with_rollback() -> None:
            try:
                _write()
            except sqlite3.OperationalError as exc:
                if is_sqlite_locked_error(exc) and conn.in_transaction:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                raise

        run_with_busy_retry(_write_with_rollback)
    else:
        _write()


def get_entity(conn: sqlite3.Connection, entity_id: str, *, kb_id: KbScope) -> Entity | None:
    kb = _kb_scope(kb_id)
    if kb is not None:
        row = conn.execute("SELECT * FROM entities WHERE id=? AND kb_id=?", (entity_id, kb)).fetchone()
    else:
        row = conn.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
    return _row_to_entity(row) if row else None


def find_entities_by_norm(conn: sqlite3.Connection, norm_name: str, kb_id: int | None = None) -> list[Entity]:
    if kb_id is not None:
        rows = conn.execute(
            "SELECT * FROM entities WHERE norm_name=? AND kb_id=?", (norm_name, kb_id)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM entities WHERE norm_name=?", (norm_name,)
        ).fetchall()
    return [_row_to_entity(r) for r in rows]


def find_entities_by_name_or_alias(
    conn: sqlite3.Connection, norm_name: str, *, kb_id: KbScope
) -> list[Entity]:
    """norm_name 정확 매칭(인덱스) + alias 정확 매칭(스캔).

    alias 는 JSON 컬럼이라 정규화 비교가 필요해 alias 후보만 LIKE 로 좁힌 뒤 Python 에서 정확 비교한다. 규모가 커지면 alias 테이블로 인덱싱할 것.
    """
    kb = _kb_scope(kb_id)
    from ..ontology.base import canonical_punct_norm, norm_lookup_variants, normalize_name

    variants = norm_lookup_variants(norm_name)
    if not variants:
        return []
    target = variants[0]
    target_canon = canonical_punct_norm(norm_name)
    out: dict[str, Entity] = {}
    in_placeholders = ",".join("?" for _ in variants)
    if kb is not None:
        norm_rows = conn.execute(f"SELECT * FROM entities WHERE norm_name IN ({in_placeholders}) AND kb_id=?", (*variants, kb)).fetchall()
    else:
        norm_rows = conn.execute(f"SELECT * FROM entities WHERE norm_name IN ({in_placeholders})", variants).fetchall()
    for r in norm_rows:
        e = _row_to_entity(r)
        out[e.id] = e
    # alias 매칭: aliases JSON 문자열에 후보 토큰이 들어간 행만 1차 필터
    like_tokens: list[str] = []
    for variant in variants:
        if variant not in like_tokens:
            like_tokens.append(variant)
        escaped_variant = json.dumps(variant, ensure_ascii=True)[1:-1]
        if escaped_variant != variant and escaped_variant not in like_tokens:
            like_tokens.append(escaped_variant)
    like_clause = " OR ".join("aliases LIKE ? COLLATE NOCASE" for _ in like_tokens)
    like_params = [f"%{tok}%" for tok in like_tokens]
    if kb is not None:
        rows = conn.execute(f"SELECT * FROM entities WHERE ({like_clause}) AND kb_id=?", (*like_params, kb)).fetchall()
    else:
        rows = conn.execute(f"SELECT * FROM entities WHERE ({like_clause})", tuple(like_params)).fetchall()
    for r in rows:
        e = _row_to_entity(r)
        if e.id in out:
            continue
        if any(normalize_name(a) == target or canonical_punct_norm(a) == target_canon for a in e.aliases):
            out[e.id] = e
    return list(out.values())


def all_entities(conn: sqlite3.Connection, *, kb_id: KbScope) -> list[Entity]:
    kb = _kb_scope(kb_id)
    if kb is not None:
        rows = conn.execute("SELECT * FROM entities WHERE kb_id=?", (kb,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM entities").fetchall()
    return [_row_to_entity(r) for r in rows]


def document_entities(conn: sqlite3.Connection, document_id: str, kb_id: int | None = None) -> list[Entity]:
    """한 문서에서 유래된(sources 에 document_id 가 포함된) 엔티티 목록."""
    if kb_id is not None:
        rows = conn.execute(
            "SELECT * FROM entities WHERE sources LIKE ? AND kb_id=?",
            (f"%{document_id}%", kb_id),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM entities WHERE sources LIKE ?",
            (f"%{document_id}%",),
        ).fetchall()
    out = []
    for r in rows:
        ent = _row_to_entity(r)
        if document_id in (ent.sources or []):
            out.append(ent)
    return out


def _row_to_entity(row: sqlite3.Row) -> Entity:
    return Entity(
        id=row["id"], type=row["type"], name=row["name"],
        aliases=json.loads(row["aliases"] or "[]"),
        props=json.loads(row["props"] or "{}"),
        observations=json.loads(row["observations"] or "[]"),
        sources=json.loads(row["sources"] or "[]"),
        provisional=bool(row["provisional"]),
        worldview=row["worldview"],
        created_at=row["created_at"] or 0.0,
        updated_at=row["updated_at"] or 0.0,
    )


def select_entity_primary_label(
    conn: sqlite3.Connection,
    entity_id: str,
    new_name: str,
    *,
    kb_id: KbScope,
) -> Entity:
    """기존 별칭(aliases) 중 하나를 선택하여 대표 레이블(name)로 승격/전환.

    - new_name 은 반드시 대상 엔티티의 aliases 에 존재해야 한다 (임의 생성 차단).
    - 기존 name 은 aliases 목록으로 이동하여 보존된다 (해소 및 참조 오염 방지).
    - entities 및 entities_fts 가 원자적으로 동기화된다.
    """
    kb = _kb_scope(kb_id)
    from ..ontology.base import normalize_name

    ent = get_entity(conn, entity_id, kb_id=kb_id)
    if ent is None:
        cands = find_entities_by_name_or_alias(conn, entity_id, kb_id=kb_id)
        if len(cands) == 1:
            ent = cands[0]
        elif len(cands) > 1:
            raise ValueError(f"Ambiguous entity identifier '{entity_id}', matches multiple entities")
        else:
            raise KeyError(f"Entity not found: {entity_id}")

    cleaned_new = new_name.strip()
    if not cleaned_new:
        raise ValueError("New primary label cannot be empty")

    norm_target = normalize_name(cleaned_new)
    if norm_target == normalize_name(ent.name):
        return ent

    matched_alias: str | None = None
    for a in ent.aliases:
        if normalize_name(a) == norm_target:
            matched_alias = a
            break

    if matched_alias is None:
        raise ValueError(
            f"'{new_name}'은(는) 엔티티 '{ent.name}'의 기존 별칭 목록에 존재하지 않습니다: {ent.aliases}"
        )

    old_name = ent.name
    new_aliases = [
        a for a in ent.aliases
        if normalize_name(a) != norm_target and normalize_name(a) != normalize_name(old_name)
    ]
    new_aliases.append(old_name)

    ent.name = matched_alias
    ent.aliases = sorted(set(new_aliases))
    # The entity stays in its own knowledge base (also for ANY_KB): no default knowledge base.
    owner = conn.execute("SELECT kb_id FROM entities WHERE id=?", (ent.id,)).fetchone()
    upsert_entity(conn, ent, kb_id=int(owner["kb_id"]) if kb is None else kb)
    return ent


def batch_select_primary_labels(
    conn: sqlite3.Connection,
    mappings: dict[str, str],
    *,
    dry_run: bool = False,
    kb_id: int | None = None,
) -> dict[str, Any]:
    """대량 매핑(dict: target_id_or_name -> chosen_alias)으로 대표 레이블 일괄 전환.

    dry_run=True 시 실제 DB 수정 없이 시뮬레이션 결과(성공/실패/변경전후)를 반환. dry_run=False 시 트랜잭션 내에서 일괄 적용.
    """
    from ..ontology.base import normalize_name

    plan: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for target, chosen in mappings.items():
        chosen_clean = str(chosen or "").strip()
        if not chosen_clean:
            errors.append({"target": target, "chosen": chosen, "error": "빈 문자열은 대표 레이블이 될 수 없습니다."})
            continue

        ent = get_entity(conn, target, kb_id=kb_or_any(kb_id))
        if ent is None:
            cands = find_entities_by_name_or_alias(conn, target, kb_id=kb_or_any(kb_id))
            if len(cands) == 1:
                ent = cands[0]
            elif len(cands) > 1:
                errors.append({"target": target, "chosen": chosen, "error": f"'{target}' 식별자가 여러 엔티티에 일치합니다."})
                continue
            else:
                errors.append({"target": target, "chosen": chosen, "error": f"엔티티를 찾을 수 없습니다: '{target}'"})
                continue

        norm_chosen = normalize_name(chosen_clean)
        if norm_chosen == normalize_name(ent.name):
            continue

        matched_alias = None
        for a in ent.aliases:
            if normalize_name(a) == norm_chosen:
                matched_alias = a
                break

        if matched_alias is None:
            errors.append({
                "target": target,
                "entity_id": ent.id,
                "current_name": ent.name,
                "chosen": chosen,
                "error": f"선택한 '{chosen}'이(가) 기존 별칭 {ent.aliases}에 존재하지 않습니다."
            })
            continue

        old_name = ent.name
        new_aliases = [
            a for a in ent.aliases
            if normalize_name(a) != norm_chosen and normalize_name(a) != normalize_name(old_name)
        ]
        new_aliases.append(old_name)
        new_aliases = sorted(set(new_aliases))

        plan.append({
            "id": ent.id,
            "old_name": old_name,
            "new_name": matched_alias,
            "aliases_before": list(ent.aliases),
            "aliases_after": new_aliases,
        })

    if not dry_run and plan:
        with conn:
            for item in plan:
                e = get_entity(conn, item["id"], kb_id=kb_or_any(kb_id))
                if e:
                    e.name = item["new_name"]
                    e.aliases = item["aliases_after"]
                    upsert_entity(conn, e, kb_id=0 if kb_id is None else kb_id)

    return {
        "dry_run": dry_run,
        "total": len(mappings),
        "planned": len(plan),
        "failed": len(errors),
        "results": plan,
        "errors": errors,
    }


# --- relations & propositions ---


def _proposition_row_to_dict(row: sqlite3.Row, evidence: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    keys = row.keys()
    return {
        "id": str(row["id"]),
        "kb_id": int(row["kb_id"]),
        "subject_entity_id": str(row["subject_entity_id"]),
        "predicate": str(row["predicate"]),
        "object_entity_id": str(row["object_entity_id"]) if row["object_entity_id"] is not None else None,
        "literal_text": str(row["literal_text"]) if row["literal_text"] is not None else None,
        "origin": str(row["origin"]),
        "rule_id": str(row["rule_id"]) if row["rule_id"] is not None else None,
        "provisional": bool(row["provisional"]),
        "confidence": float(row["confidence"]),
        "valid_from": str(row["valid_from"]) if row["valid_from"] is not None else None,
        "valid_to": str(row["valid_to"]) if row["valid_to"] is not None else None,
        "recorded_at": float(row["recorded_at"]),
        "superseded_at": float(row["superseded_at"]) if row["superseded_at"] is not None else None,
        "contradiction_group_id": str(row["contradiction_group_id"]) if row["contradiction_group_id"] is not None else None,
        "worldview": str(row["worldview"]) if row["worldview"] is not None else None,
        "worldview_source": str(row["worldview_source"]) if "worldview_source" in keys and row["worldview_source"] is not None else None,
        "worldview_disputed": bool(row["worldview_disputed"]) if "worldview_disputed" in keys else False,
        "evidence": list(evidence) if evidence is not None else [],
    }


def _hydrate_proposition_evidence(conn: sqlite3.Connection, prop_rows: Sequence[sqlite3.Row]) -> list[dict[str, Any]]:
    if not prop_rows:
        return []
    prop_ids = [str(r["id"]) for r in prop_rows]
    evidence_by_prop: dict[str, list[dict[str, Any]]] = {pid: [] for pid in prop_ids}
    if _table_exists(conn, "proposition_evidence"):
        has_wv_source = "worldview_source" in _column_names(conn, "proposition_evidence")
        src_col = ", worldview_source" if has_wv_source else ""
        unique_prop_ids = list(dict.fromkeys(prop_ids))
        for start in range(0, len(unique_prop_ids), 500):
            part = unique_prop_ids[start : start + 500]
            placeholders = ",".join("?" for _ in part)
            ev_rows = conn.execute(f"SELECT id, proposition_id, kb_id, document_id, extraction_id, quote, span_start, span_end, recorded_at, worldview{src_col} FROM proposition_evidence WHERE proposition_id IN ({placeholders}) ORDER BY id ASC", tuple(part)).fetchall()
            for ev in ev_rows:
                pid = str(ev["proposition_id"])
                evidence_by_prop.setdefault(pid, []).append({
                    "id": int(ev["id"]),
                    "proposition_id": pid,
                    "kb_id": int(ev["kb_id"]),
                    "document_id": str(ev["document_id"]) if ev["document_id"] is not None else None,
                    "extraction_id": int(ev["extraction_id"]) if ev["extraction_id"] is not None else None,
                    "quote": str(ev["quote"]) if ev["quote"] is not None else None,
                    "span_start": int(ev["span_start"]) if ev["span_start"] is not None else None,
                    "span_end": int(ev["span_end"]) if ev["span_end"] is not None else None,
                    "recorded_at": float(ev["recorded_at"]),
                    "worldview": str(ev["worldview"]) if ev["worldview"] is not None else None,
                    "worldview_source": str(ev["worldview_source"]) if has_wv_source and ev["worldview_source"] is not None else None,
                })
    return [_proposition_row_to_dict(r, evidence_by_prop.get(str(r["id"]), [])) for r in prop_rows]


def upsert_proposition(conn: sqlite3.Connection, *, kb_id: int = 0, subject_entity_id: str, predicate: str, object_entity_id: str | None = None, literal_text: str | None = None, origin: str = "asserted", rule_id: str | None = None, provisional: bool = False, confidence: float = 1.0, valid_from: str | None = None, valid_to: str | None = None, recorded_at: float | None = None, superseded_at: float | None = None, contradiction_group_id: str | None = None, worldview: str | None = None, worldview_source: str | None = None, commit: bool = True) -> dict[str, Any]:
    """Insert or update a canonical proposition row with normalized UTC temporal bounds and deterministic ID.

    ``worldview`` is the direct value of a proposition that has no evidence row (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U7, Section 8). A ``rule_inferred`` proposition takes each given value, also ``None``: the inference rule gives it. A proposition of another origin takes the value only while it is not judged, and as soon as it has evidence rows the summary of those rows replaces the value (``sync_proposition_worldview``). A ``human_curated`` proposition keeps its worldview and source. The worldview is not a part of the deterministic ID and not a part of the natural key.
    """
    if origin not in PROPOSITION_ORIGINS:
        raise ValueError(f"invalid proposition origin: {origin!r}")
    wv = _checked_worldview(worldview)
    wv_src = _checked_worldview_source(worldview_source)
    conf = float(confidence)
    if not (0.0 <= conf <= 1.0):
        raise ValueError(f"confidence must be between 0.0 and 1.0, got {confidence!r}")
    norm_obj = object_entity_id.strip() if isinstance(object_entity_id, str) and object_entity_id.strip() else None
    norm_lit = literal_text.strip() if isinstance(literal_text, str) and literal_text.strip() else None
    norm_vf, norm_vt = validate_temporal_interval(valid_from, valid_to)
    rec_at = float(recorded_at) if recorded_at is not None else time.time()
    prop_id = deterministic_proposition_id(kb_id=int(kb_id), subject_entity_id=subject_entity_id, predicate=predicate, object_entity_id=norm_obj, literal_text=norm_lit, valid_from=norm_vf, valid_to=norm_vt, origin=origin)
    conn.execute(
        """
        INSERT INTO propositions
        (id, kb_id, subject_entity_id, predicate, object_entity_id, literal_text, origin, rule_id, provisional, confidence, valid_from, valid_to, recorded_at, superseded_at, contradiction_group_id, worldview, worldview_source)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            confidence = MAX(propositions.confidence, excluded.confidence),
            provisional = CASE WHEN propositions.provisional = 0 OR excluded.provisional = 0 THEN 0 ELSE 1 END,
            rule_id = COALESCE(excluded.rule_id, propositions.rule_id),
            superseded_at = excluded.superseded_at,
            contradiction_group_id = COALESCE(excluded.contradiction_group_id, propositions.contradiction_group_id),
            worldview = CASE WHEN propositions.worldview_source = 'human_curated' THEN propositions.worldview WHEN propositions.origin = 'rule_inferred' THEN excluded.worldview ELSE COALESCE(propositions.worldview, excluded.worldview) END,
            worldview_source = CASE WHEN propositions.worldview_source = 'human_curated' THEN propositions.worldview_source WHEN propositions.origin = 'rule_inferred' THEN excluded.worldview_source ELSE COALESCE(propositions.worldview_source, excluded.worldview_source) END
        """,
        (prop_id, int(kb_id), subject_entity_id, predicate, norm_obj, norm_lit, origin, rule_id, int(bool(provisional)), conf, norm_vf, norm_vt, rec_at, superseded_at, contradiction_group_id, wv, wv_src),
    )
    sync_proposition_worldview(conn, [prop_id])
    if commit:
        conn.commit()
    row = conn.execute("SELECT * FROM propositions WHERE id = ?", (prop_id,)).fetchone()
    if row is None:
        raise RuntimeError(f"Failed to read back proposition {prop_id}")
    return _hydrate_proposition_evidence(conn, [row])[0]


def add_proposition_evidence(conn: sqlite3.Connection, *, proposition_id: str, kb_id: int = 0, document_id: str | None = None, extraction_id: int | None = None, quote: str | None = None, span_start: int | None = None, span_end: int | None = None, recorded_at: float | None = None, worldview: str | None = None, worldview_source: str | None = None, commit: bool = True) -> bool:
    """Attach idempotent provenance evidence to a proposition. Returns True if a new row was inserted.

    ``worldview`` is the judgement that the document of this row gives to the proposition (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U6). When the row is there already and is not judged, it takes the given value; a row that has a worldview keeps it. After each call the summary of the proposition follows its evidence rows (``sync_proposition_worldview``).
    """
    wv = _checked_worldview(worldview)
    wv_src = _checked_worldview_source(worldview_source) if wv is not None else None
    resolved_doc_id: str | None = None
    if isinstance(document_id, str) and document_id.strip():
        doc_candidate = document_id.strip()
        if conn.execute("SELECT 1 FROM documents WHERE id = ?", (doc_candidate,)).fetchone() is not None:
            resolved_doc_id = doc_candidate
    resolved_ext_id: int | None = None
    if extraction_id is not None:
        ext_candidate = int(extraction_id)
        if conn.execute("SELECT 1 FROM extractions WHERE id = ?", (ext_candidate,)).fetchone() is not None:
            resolved_ext_id = ext_candidate
    norm_quote = quote if isinstance(quote, str) and quote != "" else None
    rec_at = float(recorded_at) if recorded_at is not None else time.time()
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO proposition_evidence
        (proposition_id, kb_id, document_id, extraction_id, quote, span_start, span_end, recorded_at, worldview, worldview_source)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (proposition_id, int(kb_id), resolved_doc_id, resolved_ext_id, norm_quote, span_start, span_end, rec_at, wv, wv_src),
    )
    inserted = cur.rowcount == 1
    if not inserted and wv is not None:
        # The row of the dedup index (idx_proposition_evidence_dedup) is there already: give it the judgement when it has none.
        conn.execute(
            "UPDATE proposition_evidence SET worldview = ?, worldview_source = COALESCE(worldview_source, ?) WHERE worldview IS NULL AND COALESCE(worldview_source, '') != 'human_curated' AND proposition_id = ? AND COALESCE(document_id, '') = COALESCE(?, '') AND COALESCE(extraction_id, -1) = COALESCE(?, -1) AND COALESCE(span_start, -1) = COALESCE(?, -1) AND COALESCE(span_end, -1) = COALESCE(?, -1) AND COALESCE(quote, '') = COALESCE(?, '')",
            (wv, wv_src, proposition_id, resolved_doc_id, resolved_ext_id, span_start, span_end, norm_quote),
        )
    sync_proposition_worldview(conn, [proposition_id])
    if commit:
        conn.commit()
    return inserted


def _sync_relation_worldview(conn: sqlite3.Connection, kb_id: int, source_id: str, rel_type: str, target_id: str) -> None:
    """Set ``relations.worldview`` of one triple to the summary of its active propositions. A triple that has no active proposition keeps its value."""
    if not _table_exists(conn, "relations"):
        return
    active = conn.execute("SELECT worldview FROM propositions WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND superseded_at IS NULL", (int(kb_id), source_id, rel_type, target_id)).fetchall()
    if not active:
        return
    summary = summary_worldview(r[0] for r in active)
    conn.execute("UPDATE relations SET worldview = ? WHERE kb_id = ? AND type = ? AND source_id = ? AND target_id = ? AND worldview IS NOT ?", (summary, int(kb_id), rel_type, source_id, target_id, summary))


def sync_proposition_worldview(conn: sqlite3.Connection, proposition_ids: Sequence[str], *, commit: bool = False) -> None:
    """Compute ``propositions.worldview`` and ``propositions.worldview_disputed`` again from the evidence rows, and ``relations.worldview`` from the propositions (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U7, Section 6).

    - A proposition that has evidence rows gets the summary of their worldviews: ``'real'`` when one row is ``'real'``; else ``'fictional'`` when one row is ``'fictional'``; else ``NULL`` (not judged), and ``worldview_disputed = 1`` when both ``'real'`` and ``'fictional'`` evidence rows exist.
    - A proposition without an evidence row keeps its value.
    - A ``human_curated`` proposition preserves its ``worldview`` and ``worldview_source = 'human_curated'`` and keeps ``worldview_disputed = 0``.
    - A ``rule_inferred`` proposition keeps its value also when it has evidence rows: the inference rule gives its worldview (Section 8), and its evidence rows name the documents of its premises, not a judgement of the statement.
    - For each given proposition that is a relation, the ``relations`` row of the same triple gets the summary of the active propositions of the triple, with the same precedence.
    """
    ids = list(dict.fromkeys(str(pid) for pid in proposition_ids if pid))
    if not ids or not _table_exists(conn, "propositions"):
        return
    prop_cols = _column_names(conn, "propositions")
    has_v88_prop = {"worldview_source", "worldview_disputed"} <= prop_cols
    has_evidence_table = _table_exists(conn, "proposition_evidence")
    has_v88_ev = has_evidence_table and ("worldview_source" in _column_names(conn, "proposition_evidence"))
    triples: dict[tuple[int, str, str, str], None] = {}
    for start in range(0, len(ids), 500):
        part = ids[start : start + 500]
        placeholders = ",".join("?" for _ in part)
        if has_evidence_table:
            if has_v88_prop:
                src_expr = (
                    ", worldview_source = (SELECT CASE WHEN SUM(pe.worldview_source = 'human_curated') > 0 THEN 'human_curated' WHEN SUM(pe.worldview_source = 'extracted') > 0 THEN 'extracted' WHEN SUM(pe.worldview_source = 'llm_judged') > 0 THEN 'llm_judged' END FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id AND pe.worldview IS NOT NULL)"
                    if has_v88_ev
                    else ""
                )
                conn.execute(
                    f"""
                    UPDATE propositions SET worldview = (
                        SELECT CASE WHEN SUM(pe.worldview = 'real') > 0 THEN 'real' WHEN SUM(pe.worldview = 'fictional') > 0 THEN 'fictional' END
                        FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id
                    ),
                    worldview_disputed = (
                        SELECT CASE WHEN COALESCE(SUM(pe.worldview = 'real'), 0) > 0 AND COALESCE(SUM(pe.worldview = 'fictional'), 0) > 0 THEN 1 ELSE 0 END
                        FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id
                    ){src_expr}
                    WHERE id IN ({placeholders}) AND origin != 'rule_inferred'
                      AND COALESCE(worldview_source, '') != 'human_curated'
                      AND EXISTS (SELECT 1 FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id)
                    """,
                    tuple(part),
                )
                conn.execute(
                    f"UPDATE propositions SET worldview_disputed = 0 WHERE id IN ({placeholders}) AND worldview_source = 'human_curated' AND worldview_disputed != 0",
                    tuple(part),
                )
            else:
                conn.execute(
                    f"""
                    UPDATE propositions SET worldview = (
                        SELECT CASE WHEN SUM(pe.worldview = 'real') > 0 THEN 'real' WHEN SUM(pe.worldview = 'fictional') > 0 THEN 'fictional' END
                        FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id
                    )
                    WHERE id IN ({placeholders}) AND origin != 'rule_inferred'
                      AND EXISTS (SELECT 1 FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id)
                    """,
                    tuple(part),
                )
        for r in conn.execute(f"SELECT DISTINCT kb_id, subject_entity_id, predicate, object_entity_id FROM propositions WHERE id IN ({placeholders}) AND object_entity_id IS NOT NULL AND predicate != 'observation'", tuple(part)).fetchall():
            triples[(int(r[0]), str(r[1]), str(r[2]), str(r[3]))] = None
    for t_kb, subj_id, pred, obj_id in triples:
        _sync_relation_worldview(conn, t_kb, subj_id, pred, obj_id)
    if commit:
        conn.commit()


def list_entity_propositions(conn: sqlite3.Connection, entity_id: str, *, kb_id: KbScope, include_superseded: bool = False, include_inferred: bool = True, as_of: str | None = None, direction: str = "all") -> list[dict[str, Any]]:
    """Return propositions for an entity filtered by direction, KB, supersession, inference origin, and half-open [valid_from, valid_to) at as_of."""
    kb = _kb_scope(kb_id)
    if direction not in ("all", "subject", "object"):
        raise ValueError(f"invalid proposition direction: {direction!r}")
    norm_as_of = normalize_utc_instant(as_of, field="as_of") if as_of is not None else None
    if not _table_exists(conn, "propositions"):
        return []
    conditions: list[str] = []
    params: list[Any] = []
    if direction == "subject":
        conditions.append("subject_entity_id = ?")
        params.append(entity_id)
    elif direction == "object":
        conditions.append("object_entity_id = ?")
        params.append(entity_id)
    else:
        conditions.append("(subject_entity_id = ? OR object_entity_id = ?)")
        params.extend([entity_id, entity_id])
    if kb is not None:
        conditions.append("kb_id = ?")
        params.append(int(kb))
    if not include_superseded:
        conditions.append("superseded_at IS NULL")
    if not include_inferred:
        conditions.append("origin != 'rule_inferred'")
    if norm_as_of is not None:
        conditions.append("(valid_from IS NULL OR valid_from <= ?) AND (valid_to IS NULL OR ? < valid_to)")
        params.extend([norm_as_of, norm_as_of])
    sql = "SELECT * FROM propositions WHERE " + " AND ".join(conditions) + " ORDER BY recorded_at ASC, id ASC"
    rows = conn.execute(sql, tuple(params)).fetchall()
    return _hydrate_proposition_evidence(conn, rows)


def list_kb_propositions(conn: sqlite3.Connection, kb_id: int, *, predicate: str | None = None, origin: str | None = None, include_superseded: bool = False, as_of: str | None = None, only_contradictions: bool = False) -> list[dict[str, Any]]:
    """Return propositions in a single knowledge base (Invariant T4) with optional predicate/origin/temporal/contradiction filters."""
    norm_as_of = normalize_utc_instant(as_of, field="as_of") if as_of is not None else None
    if not _table_exists(conn, "propositions"):
        return []
    conditions: list[str] = ["kb_id = ?"]
    params: list[Any] = [int(kb_id)]
    if predicate is not None:
        conditions.append("predicate = ?")
        params.append(predicate)
    if origin is not None:
        conditions.append("origin = ?")
        params.append(origin)
    if not include_superseded:
        conditions.append("superseded_at IS NULL")
    if only_contradictions:
        conditions.append("contradiction_group_id IS NOT NULL")
    if norm_as_of is not None:
        conditions.append("(valid_from IS NULL OR valid_from <= ?) AND (valid_to IS NULL OR ? < valid_to)")
        params.extend([norm_as_of, norm_as_of])
    sql = "SELECT * FROM propositions WHERE " + " AND ".join(conditions) + " ORDER BY recorded_at ASC, id ASC"
    rows = conn.execute(sql, tuple(params)).fetchall()
    return _hydrate_proposition_evidence(conn, rows)


def supersede_proposition(conn: sqlite3.Connection, proposition_id: str, *, kb_id: int | None = None, superseded_at: float | None = None, commit: bool = True) -> bool:
    """Mark a proposition as superseded at the given epoch timestamp."""
    if not _table_exists(conn, "propositions"):
        return False
    ts = float(superseded_at) if superseded_at is not None else time.time()
    sql = "UPDATE propositions SET superseded_at = COALESCE(superseded_at, ?) WHERE id = ?"
    params: list[Any] = [ts, proposition_id]
    if kb_id is not None:
        sql += " AND kb_id = ?"
        params.append(int(kb_id))
    cur = conn.execute(sql, tuple(params))
    if commit:
        conn.commit()
    return cur.rowcount > 0


def set_proposition_contradiction_group(conn: sqlite3.Connection, proposition_ids: Sequence[str], contradiction_group_id: str | None, *, kb_id: int | None = None, commit: bool = True) -> int:
    """Assign or clear contradiction_group_id across a sequence of proposition IDs."""
    ids = list(dict.fromkeys(str(pid) for pid in proposition_ids if pid))
    if not ids or not _table_exists(conn, "propositions"):
        return 0
    updated = 0
    for start in range(0, len(ids), 500):
        part = ids[start : start + 500]
        placeholders = ",".join("?" for _ in part)
        sql = f"UPDATE propositions SET contradiction_group_id = ? WHERE id IN ({placeholders})"
        params: list[Any] = [contradiction_group_id, *part]
        if kb_id is not None:
            sql += " AND kb_id = ?"
            params.append(int(kb_id))
        updated += int(conn.execute(sql, tuple(params)).rowcount)
    if commit:
        conn.commit()
    return updated


def replace_kb_contradiction_groups(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    groups: Sequence[Mapping[str, Any]],
    updated_at: float | None = None,
    commit: bool = True,
) -> int:
    """Replace all contradiction_groups and contradiction_group_members rows for kb_id."""
    if not _table_exists(conn, "contradiction_groups") or not _table_exists(conn, "contradiction_group_members"):
        return 0
    ts = float(updated_at) if updated_at is not None else time.time()
    kid = int(kb_id)
    conn.execute("DELETE FROM contradiction_group_members WHERE kb_id = ?", (kid,))
    conn.execute("DELETE FROM contradiction_groups WHERE kb_id = ?", (kid,))
    inserted = 0
    seen_gids: set[str] = set()
    for grp in groups:
        gid = str(grp["group_id"])
        if not gid or gid in seen_gids:
            continue
        seen_gids.add(gid)
        cat = str(grp.get("category") or "conflict")
        if cat not in ("conflict", "schema_mismatch"):
            cat = "conflict"
        kind = str(grp.get("kind") or "contradiction")
        severity = str(grp.get("severity") or ("warning" if cat == "schema_mismatch" else "high"))
        title = str(grp.get("title") or kind)
        reason = str(grp.get("reason") or "")
        witness_obj = grp.get("witness")
        witness_json = witness_obj if isinstance(witness_obj, str) else json.dumps(witness_obj if isinstance(witness_obj, dict) else {}, ensure_ascii=False)
        resolution_hint = str(grp.get("resolution_hint") or "")
        prop_ids = list(dict.fromkeys(str(pid) for pid in (grp.get("proposition_ids") or ()) if pid))
        prop_count = int(grp.get("proposition_count", len(prop_ids)))
        conn.execute(
            """
            INSERT INTO contradiction_groups
            (group_id, kb_id, category, kind, severity, title, reason, witness_json, resolution_hint, proposition_count, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (gid, kid, cat, kind, severity, title, reason, witness_json, resolution_hint, prop_count, ts),
        )
        raw_members = grp.get("members") or ()
        seen_members: set[str] = set()
        if raw_members:
            for item in raw_members:
                pid, role, step_order = str(item[0]), str(item[1]), int(item[2])
                if not pid or pid in seen_members:
                    continue
                seen_members.add(pid)
                conn.execute(
                    """
                    INSERT INTO contradiction_group_members
                    (group_id, proposition_id, kb_id, role, step_order)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (gid, pid, kid, role, step_order),
                )
        for pid in prop_ids:
            if pid in seen_members:
                continue
            seen_members.add(pid)
            conn.execute(
                """
                INSERT INTO contradiction_group_members
                (group_id, proposition_id, kb_id, role, step_order)
                VALUES (?, ?, ?, '', 0)
                """,
                (gid, pid, kid),
            )
        inserted += 1
    if commit:
        conn.commit()
    return inserted


def _merge_temporal_summary(existing_vf: object, existing_vt: object, norm_vf: str | None, norm_vt: str | None) -> tuple[str | None, str | None, str | None, str | None]:
    """Return (merged_vf, merged_vt, prop_vf, prop_vt) keeping Invariant T3 and preserving existing bounds on untimed updates."""
    ex_vf = try_normalize_utc_instant(existing_vf)
    ex_vt = try_normalize_utc_instant(existing_vt)
    if ex_vf is not None and ex_vt is not None and ex_vf > ex_vt:
        ex_vf, ex_vt = None, None
    if norm_vf is None and norm_vt is None:
        return ex_vf, ex_vt, ex_vf, ex_vt
    merged_vf = None if (ex_vf is None or norm_vf is None) else min(ex_vf, norm_vf)
    merged_vt = None if (ex_vt is None or norm_vt is None) else max(ex_vt, norm_vt)
    return merged_vf, merged_vt, norm_vf, norm_vt


def _compute_proposition_envelope(active_rows: Sequence[sqlite3.Row | Mapping[str, Any]]) -> tuple[str, str | None, str | None, str | None]:
    """Compute (origin, rule_id, valid_from, valid_to) envelope from surviving active propositions."""
    env_vf: str | None = None
    env_vt: str | None = None
    has_unbounded_vf = False
    has_unbounded_vt = False
    has_asserted = False
    has_cross_linked = False
    first_rule_id: str | None = None
    for ar in active_rows:
        ar_keys = ar.keys() if hasattr(ar, "keys") else ()
        if "origin" in ar_keys:
            orig = str(ar["origin"] or "asserted")
            if orig == "asserted":
                has_asserted = True
            elif orig == "cross_linked":
                has_cross_linked = True
            elif first_rule_id is None and "rule_id" in ar_keys and ar["rule_id"] is not None:
                first_rule_id = str(ar["rule_id"])
        ar_vf = try_normalize_utc_instant(ar["valid_from"])
        ar_vt = try_normalize_utc_instant(ar["valid_to"])
        if ar_vf is None:
            has_unbounded_vf = True
        elif not has_unbounded_vf:
            env_vf = ar_vf if env_vf is None else min(env_vf, ar_vf)
        if ar_vt is None:
            has_unbounded_vt = True
        elif not has_unbounded_vt:
            env_vt = ar_vt if env_vt is None else max(env_vt, ar_vt)
    synced_vf = None if has_unbounded_vf else env_vf
    synced_vt = None if has_unbounded_vt else env_vt
    if synced_vf is not None and synced_vt is not None and synced_vf > synced_vt:
        synced_vf, synced_vt = None, None
    synced_origin = "asserted" if has_asserted else ("cross_linked" if has_cross_linked else "rule_inferred")
    synced_rule_id = None if synced_origin in ("asserted", "cross_linked") else first_rule_id
    return synced_origin, synced_rule_id, synced_vf, synced_vt


def _sync_relation_from_active_propositions(conn: sqlite3.Connection, kb_id: int, source_id: str, rel_type: str, target_id: str) -> None:
    """Recompute surviving relation origin, rule_id, temporal bounds, and worldview from active propositions."""
    if not _table_exists(conn, "relations") or not _table_exists(conn, "propositions"):
        return
    rel_cols = _column_names(conn, "relations")
    if not {"valid_from", "valid_to", "origin", "rule_id", "worldview"}.issubset(rel_cols):
        return
    rel_row = conn.execute("SELECT id FROM relations WHERE kb_id = ? AND type = ? AND source_id = ? AND target_id = ?", (int(kb_id), rel_type, source_id, target_id)).fetchone()
    if rel_row is None:
        return
    active_rows = conn.execute("SELECT origin, rule_id, valid_from, valid_to, worldview FROM propositions WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND superseded_at IS NULL", (int(kb_id), source_id, rel_type, target_id)).fetchall()
    if not active_rows:
        return
    synced_origin, synced_rule_id, synced_vf, synced_vt = _compute_proposition_envelope(active_rows)
    synced_wv = summary_worldview(ar["worldview"] for ar in active_rows)
    conn.execute("UPDATE relations SET origin = ?, rule_id = ?, valid_from = ?, valid_to = ?, worldview = ? WHERE id = ? AND kb_id = ?", (synced_origin, synced_rule_id, synced_vf, synced_vt, synced_wv, str(rel_row["id"]), int(kb_id)))


def upsert_relation(conn: sqlite3.Connection, rel: Relation, kb_id: int = 0, *, origin: str = "asserted", rule_id: str | None = None, valid_from: str | None = None, valid_to: str | None = None, literal_text: str | None = None, extraction_id: int | None = None, evidence: Sequence[dict[str, Any]] | None = None, worldview: str | None = None, worldview_source: str | None = None, commit: bool = True) -> bool:
    """Add or update one relation and mirror its canonical proposition and evidence when endpoint entities exist. Return True when the relations row is new.

    ``worldview`` is the judgement of this call (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U4, U6). For the origin ``asserted`` or ``cross_linked`` each evidence row that the call adds gets it, and an evidence row of the same document that is not judged gets it. A proposition of these origins that has no evidence row takes it as its direct value while it is not judged. For the origin ``rule_inferred`` the proposition gets it (the inference rule gives the value), and the evidence rows get no worldview. ``relations.worldview`` is the summary of the active propositions of the triple. A new ``relations`` row starts with ``worldview``, or with ``rel.worldview`` when ``worldview`` is ``None``; this value stays only while no proposition mirrors the relation.
    """
    if origin not in PROPOSITION_ORIGINS:
        raise ValueError(f"invalid proposition origin: {origin!r}")
    wv = _checked_worldview(worldview)
    wv_src = _checked_worldview_source(worldview_source)
    row_wv = wv if wv is not None else _checked_worldview(rel.worldview)
    evidence_wv = None if origin == "rule_inferred" else wv
    evidence_wv_src = wv_src if evidence_wv is not None else None
    props_dict: dict[str, Any] = dict(rel.props or {})
    raw_vf = valid_from if valid_from is not None else (props_dict.get("valid_from") if props_dict.get("valid_from") is not None else props_dict.get("valid_at"))
    raw_vt = valid_to if valid_to is not None else (props_dict.get("valid_to") if props_dict.get("valid_to") is not None else props_dict.get("invalid_at"))
    norm_vf, norm_vt = validate_temporal_interval(raw_vf, raw_vt)

    raw_fact = literal_text if literal_text is not None else props_dict.get("fact")
    lit_text = raw_fact.strip() if isinstance(raw_fact, str) and raw_fact.strip() else None
    conf = max(0.0, min(1.0, float(rel.confidence)))
    rec_at = float(rel.created_at) if rel.created_at else time.time()

    row = conn.execute("SELECT id, props, sources, confidence, provisional, origin, rule_id, valid_from, valid_to FROM relations WHERE kb_id=? AND type=? AND source_id=? AND target_id=?", (kb_id, rel.type, rel.source_id, rel.target_id)).fetchone()
    if row is None or str(row["id"]) != rel.id:
        id_conflict = conn.execute("SELECT id, kb_id, type, source_id, target_id FROM relations WHERE id = ?", (rel.id,)).fetchone()
        if id_conflict is not None:
            raise ValueError(f"Relation id {rel.id!r} already exists for ({id_conflict['kb_id']}, {id_conflict['type']}, {id_conflict['source_id']}, {id_conflict['target_id']})")

    added = False
    if row is None:
        cur = conn.execute(
            """INSERT INTO relations
            (id,kb_id,type,source_id,target_id,props,sources,confidence,provisional,created_at,origin,rule_id,valid_from,valid_to,recorded_at,superseded_at,worldview)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,?)
            ON CONFLICT(kb_id, type, source_id, target_id) DO NOTHING""",
            (rel.id, kb_id, rel.type, rel.source_id, rel.target_id, json.dumps(props_dict, ensure_ascii=False), json.dumps(rel.sources, ensure_ascii=False), conf, int(rel.provisional), rel.created_at, origin, rule_id, norm_vf, norm_vt, rec_at, row_wv),
        )
        added = cur.rowcount == 1
        if not added:
            row = conn.execute("SELECT id, props, sources, confidence, provisional, origin, rule_id, valid_from, valid_to FROM relations WHERE kb_id=? AND type=? AND source_id=? AND target_id=?", (kb_id, rel.type, rel.source_id, rel.target_id)).fetchone()

    prop_vf = norm_vf
    prop_vt = norm_vt
    prop_lit = lit_text
    if not added and row is not None:
        try:
            current_sources = json.loads(row["sources"] or "[]")
        except ValueError:
            current_sources = []
        if not isinstance(current_sources, list):
            current_sources = []
        missing_sources = [s for s in (rel.sources or []) if s not in current_sources]
        merged_sources = [*current_sources, *missing_sources]

        try:
            existing_props = json.loads(row["props"] or "{}")
        except ValueError:
            existing_props = {}
        if not isinstance(existing_props, dict):
            existing_props = {}
        merged_props = {**existing_props, **props_dict}

        existing_conf = float(row["confidence"]) if row["confidence"] is not None else 0.0
        merged_conf = max(existing_conf, conf)
        merged_prov = 0 if (not rel.provisional or not row["provisional"]) else 1
        existing_origin = str(row["origin"] or "asserted")
        merged_origin = "asserted" if (existing_origin == "asserted" or origin == "asserted") else ("cross_linked" if (existing_origin == "cross_linked" or origin == "cross_linked") else origin)
        merged_rule_id = None if merged_origin in ("asserted", "cross_linked") else (rule_id or row["rule_id"])
        merged_vf, merged_vt, prop_vf, prop_vt = _merge_temporal_summary(row["valid_from"], row["valid_to"], norm_vf, norm_vt)
        if prop_lit is None and isinstance(existing_props.get("fact"), str) and str(existing_props.get("fact")).strip():
            prop_lit = str(existing_props.get("fact")).strip()

        conn.execute(
            "UPDATE relations SET props=?, sources=?, confidence=?, provisional=?, origin=?, rule_id=?, valid_from=?, valid_to=?, superseded_at=NULL WHERE id=? AND kb_id=?",
            (json.dumps(merged_props, ensure_ascii=False), json.dumps(merged_sources, ensure_ascii=False), merged_conf, merged_prov, merged_origin, merged_rule_id, merged_vf, merged_vt, row["id"], kb_id),
        )

    if _table_exists(conn, "propositions"):
        kb_exists = conn.execute("SELECT 1 FROM knowledge_bases WHERE id=?", (kb_id,)).fetchone() is not None
        src_exists = conn.execute("SELECT 1 FROM entities WHERE id=? AND kb_id=?", (rel.source_id, kb_id)).fetchone() is not None
        tgt_exists = conn.execute("SELECT 1 FROM entities WHERE id=? AND kb_id=?", (rel.target_id, kb_id)).fetchone() is not None
        if kb_exists and src_exists and tgt_exists:
            prop = upsert_proposition(conn, kb_id=kb_id, subject_entity_id=rel.source_id, predicate=rel.type, object_entity_id=rel.target_id, literal_text=prop_lit, origin=origin, rule_id=rule_id, provisional=bool(rel.provisional), confidence=conf, valid_from=prop_vf, valid_to=prop_vt, recorded_at=rec_at, superseded_at=None, worldview=wv, worldview_source=wv_src, commit=False)
            prop_id = str(prop["id"])
            if origin in ("asserted", "cross_linked"):
                if prop_vf is None and prop_vt is None:
                    conn.execute(
                        "UPDATE propositions SET superseded_at = COALESCE(superseded_at, ?), contradiction_group_id = NULL WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND origin = 'rule_inferred' AND rule_id = 'RULE_SYMMETRY' AND superseded_at IS NULL",
                        (rec_at, kb_id, rel.source_id, rel.type, rel.target_id),
                    )
                else:
                    conn.execute(
                        "UPDATE propositions SET superseded_at = COALESCE(superseded_at, ?), contradiction_group_id = NULL WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND origin = 'rule_inferred' AND rule_id = 'RULE_SYMMETRY' AND superseded_at IS NULL AND COALESCE(valid_from, '') = COALESCE(?, '') AND COALESCE(valid_to, '') = COALESCE(?, '')",
                        (rec_at, kb_id, rel.source_id, rel.type, rel.target_id, prop_vf, prop_vt),
                    )
            active_rows = conn.execute("SELECT valid_from, valid_to FROM propositions WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND superseded_at IS NULL", (kb_id, rel.source_id, rel.type, rel.target_id)).fetchall()
            if active_rows:
                _, _, synced_vf, synced_vt = _compute_proposition_envelope(active_rows)
                target_rel_id = rel.id if added else (str(row["id"]) if row is not None else rel.id)
                conn.execute("UPDATE relations SET valid_from = ?, valid_to = ? WHERE id = ? AND kb_id = ?", (synced_vf, synced_vt, target_rel_id, kb_id))
            seen_docs: set[str] = set()
            if evidence:
                for ev in evidence:
                    doc_val = ev.get("document_id")
                    ext_val = ev.get("extraction_id", extraction_id)
                    quote_val = ev.get("quote")
                    start_val = ev.get("span_start", ev.get("start"))
                    end_val = ev.get("span_end", ev.get("end"))
                    if isinstance(doc_val, str) and doc_val.strip():
                        seen_docs.add(doc_val.strip())
                    add_proposition_evidence(conn, proposition_id=prop_id, kb_id=kb_id, document_id=doc_val, extraction_id=ext_val, quote=quote_val, span_start=start_val, span_end=end_val, recorded_at=rec_at, worldview=evidence_wv, worldview_source=evidence_wv_src, commit=False)
            for src_doc in rel.sources or []:
                if isinstance(src_doc, str) and src_doc.strip() and src_doc.strip() not in seen_docs:
                    doc_str = src_doc.strip()
                    doc_exists = conn.execute("SELECT 1 FROM documents WHERE id=?", (doc_str,)).fetchone() is not None
                    if doc_exists and extraction_id is None and conn.execute("SELECT 1 FROM proposition_evidence WHERE proposition_id = ? AND document_id = ? LIMIT 1", (prop_id, doc_str)).fetchone() is not None:
                        if evidence_wv is not None:
                            # The document has evidence rows of this proposition already: the rows that are not judged take the judgement of this call (one document gives one judgement of a unit, U6).
                            conn.execute("UPDATE proposition_evidence SET worldview = ?, worldview_source = COALESCE(worldview_source, ?) WHERE proposition_id = ? AND document_id = ? AND worldview IS NULL AND COALESCE(worldview_source, '') != 'human_curated'", (evidence_wv, evidence_wv_src, prop_id, doc_str))
                        continue
                    if doc_exists or extraction_id is not None:
                        add_proposition_evidence(conn, proposition_id=prop_id, kb_id=kb_id, document_id=doc_str if doc_exists else None, extraction_id=extraction_id, recorded_at=rec_at, worldview=evidence_wv, worldview_source=evidence_wv_src, commit=False)
            sync_proposition_worldview(conn, [prop_id])

    if commit:
        conn.commit()
    return added


def _row_to_relation(r: sqlite3.Row) -> Relation:
    return Relation(
        id=r["id"], type=r["type"], source_id=r["source_id"],
        target_id=r["target_id"], props=json.loads(r["props"] or "{}"),
        sources=json.loads(r["sources"] or "[]"),
        confidence=r["confidence"], provisional=bool(r["provisional"]),
        worldview=r["worldview"],
        created_at=r["created_at"] or 0.0,
    )


def neighbors(conn: sqlite3.Connection, entity_id: str, kb_id: int | None = None) -> list[Relation]:
    if kb_id is not None:
        rows = conn.execute(
            "SELECT * FROM relations WHERE (source_id=? OR target_id=?) AND kb_id=?",
            (entity_id, entity_id, kb_id),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM relations WHERE source_id=? OR target_id=?",
            (entity_id, entity_id),
        ).fetchall()
    return [_row_to_relation(r) for r in rows]


def all_relations(conn: sqlite3.Connection, kb_id: int | None = None) -> list[Relation]:
    if kb_id is not None:
        rows = conn.execute("SELECT * FROM relations WHERE kb_id=?", (kb_id,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM relations").fetchall()
    return [_row_to_relation(r) for r in rows]


def document_relations(conn: sqlite3.Connection, document_id: str, kb_id: int | None = None) -> list[Relation]:
    """한 문서에서 유래된(sources 에 document_id 가 포함된) 관계 목록."""
    if kb_id is not None:
        rows = conn.execute(
            "SELECT * FROM relations WHERE sources LIKE ? AND kb_id=?",
            (f"%{document_id}%", kb_id),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM relations WHERE sources LIKE ?",
            (f"%{document_id}%",),
        ).fetchall()
    out = []
    for r in rows:
        rel = _row_to_relation(r)
        if document_id in (rel.sources or []):
            out.append(rel)
    return out


def has_relation_between(conn: sqlite3.Connection, id1: str, id2: str, kb_id: int | None = None) -> bool:
    """id1과 id2 사이에 어떤 방향이든 관계가 존재하는지 확인."""
    if kb_id is not None:
        row = conn.execute(
            """SELECT 1 FROM relations
            WHERE ((source_id=? AND target_id=?) OR (source_id=? AND target_id=?)) AND kb_id=?
            LIMIT 1""",
            (id1, id2, id2, id1, kb_id),
        ).fetchone()
    else:
        row = conn.execute(
            """SELECT 1 FROM relations
            WHERE (source_id=? AND target_id=?) OR (source_id=? AND target_id=?)
            LIMIT 1""",
            (id1, id2, id2, id1),
        ).fetchone()
    return row is not None


def add_edge(
    conn: sqlite3.Connection,
    source_id: str,
    target_id: str,
    rel_type: str,
    *,
    confidence: float = 1.0,
    props: dict | None = None,
    sources: list[str] | None = None,
    provisional: bool = False,
    kb_id: int = 0,
) -> Relation | None:
    """GraphStore를 통한 엣지 추가/갱신 편의 함수."""
    from .graph import GraphStore

    return GraphStore(conn, kb_id=kb_id).add_edge(
        source_id=source_id,
        target_id=target_id,
        rel_type=rel_type,
        confidence=confidence,
        props=props,
        sources=sources,
        provisional=provisional,
    )


# --- proposals ---

def log_proposal(
    conn: sqlite3.Connection, kind: str, proposed: str, context: str,
    document_id: str | None = None, kb_id: int = 0,
) -> None:
    conn.execute(
        "INSERT INTO proposals(kb_id,kind,proposed,context,document_id,created_at) "
        "VALUES (?,?,?,?,?,?)",
        (kb_id, kind, proposed, context, document_id, time.time()),
    )
    conn.commit()


def document_proposals(conn: sqlite3.Connection, document_id: str, kb_id: int | None = None) -> list[dict[str, Any]]:
    """한 문서에서 제안된 신규 엔티티/관계 타입 목록."""
    if kb_id is not None:
        rows = conn.execute(
            "SELECT * FROM proposals WHERE document_id = ? AND kb_id = ? ORDER BY id ASC",
            (document_id, kb_id),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM proposals WHERE document_id = ? ORDER BY id ASC",
            (document_id,),
        ).fetchall()
    return [dict(r) for r in rows]


# --- raw preservation (재적재용) ---

def log_inbox(
    conn: sqlite3.Connection,
    *,
    source: str,
    payload: str,
    kind: str,
    user_id: int | None = None,
    chat_id: int | None = None,
    file_name: str | None = None,
    file_ref: str | None = None,
    kb_id: int = 0,
    extraction_mode: str | None = None,
) -> int:
    """[Layer 1] inbound 원본 기록. 처리 전에 무조건 먼저 호출. row id 반환. ``extraction_mode`` is the mode that the request selected; its retries take the same mode."""
    cur = conn.execute(
        "INSERT INTO raw_inbox(kb_id,received_at,source,user_id,chat_id,kind,payload,"
        "file_name,file_ref,status,extraction_mode) VALUES (?,?,?,?,?,?,?,?,?, 'received',?)",
        (kb_id, time.time(), source, user_id, chat_id, kind, payload, file_name, file_ref, extraction_mode),
    )
    conn.commit()
    return int(cur.lastrowid)


def update_inbox(
    conn: sqlite3.Connection, inbox_id: int, *,
    status: str, document_id: str | None = None, error: str | None = None,
    kb_id: int | None = None,
) -> None:
    if kb_id is not None:
        conn.execute(
            "UPDATE raw_inbox SET status=?, document_id=?, error=? WHERE id=? AND kb_id=?",
            (status, document_id, error, inbox_id, kb_id),
        )
    else:
        conn.execute(
            "UPDATE raw_inbox SET status=?, document_id=?, error=? WHERE id=?",
            (status, document_id, error, inbox_id),
        )
    conn.commit()


def all_inbox(conn: sqlite3.Connection, kb_id: int | None = None) -> list[sqlite3.Row]:
    if kb_id is not None:
        return conn.execute("SELECT * FROM raw_inbox WHERE kb_id=? ORDER BY id", (kb_id,)).fetchall()
    return conn.execute("SELECT * FROM raw_inbox ORDER BY id").fetchall()


def inbox_by_status(conn: sqlite3.Connection, status: str, kb_id: int | None = None) -> list[sqlite3.Row]:
    if kb_id is not None:
        return conn.execute(
            "SELECT * FROM raw_inbox WHERE status=? AND kb_id=? ORDER BY id", (status, kb_id)
        ).fetchall()
    return conn.execute(
        "SELECT * FROM raw_inbox WHERE status=? ORDER BY id", (status,)
    ).fetchall()


def inbox_by_statuses(
    conn: sqlite3.Connection, statuses: tuple[str, ...] | list[str], kb_id: int | None = None
) -> list[sqlite3.Row]:
    if not statuses:
        return []
    placeholders = ",".join("?" for _ in statuses)
    params = list(statuses)
    query = f"SELECT * FROM raw_inbox WHERE status IN ({placeholders})"
    if kb_id is not None:
        query += " AND kb_id=?"
        params.append(kb_id)
    query += " ORDER BY id"
    return conn.execute(query, tuple(params)).fetchall()


def get_inbox(conn: sqlite3.Connection, inbox_id: int, *, kb_id: KbScope) -> sqlite3.Row | None:
    kb = _kb_scope(kb_id)
    if kb is not None:
        return conn.execute(
            "SELECT * FROM raw_inbox WHERE id=? AND kb_id=?", (inbox_id, kb)
        ).fetchone()
    return conn.execute(
        "SELECT * FROM raw_inbox WHERE id=?", (inbox_id,)
    ).fetchone()


get_raw_inbox = get_inbox


def pending_inbox(conn: sqlite3.Connection, limit: int = 0, kb_id: int | None = None) -> list[sqlite3.Row]:
    q = "SELECT * FROM raw_inbox WHERE status IN ('received', 'pending')"
    params: list[Any] = []
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    q += " ORDER BY id"
    if limit:
        q += f" LIMIT {int(limit)}"
    return conn.execute(q, params).fetchall()


def inbox_failures(conn: sqlite3.Connection, limit: int = 10, kb_id: int | None = None) -> list[sqlite3.Row]:
    """error/failed(영구실패) 항목을 최신순으로(텔레그램 /failed 용)."""
    q = "SELECT * FROM raw_inbox WHERE status IN ('error','failed')"
    params: list[Any] = []
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    q += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    return conn.execute(q, params).fetchall()


def _normalize_inbox_match_value(value: Any) -> str:
    """Normalize a raw_inbox payload or file_ref string for comparison with active job payloads."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()


def _inbox_row_active_candidates(row: sqlite3.Row) -> set[str]:
    """Return payload strings that identify an in-flight active job for a raw_inbox row."""
    candidates: set[str] = set()
    for field in ("payload", "file_ref"):
        raw_val = row[field]
        if isinstance(raw_val, str) and raw_val:
            candidates.add(raw_val)
            norm = _normalize_inbox_match_value(raw_val)
            if norm:
                candidates.add(norm)
    if row["kind"] == "composite" and isinstance(row["payload"], str) and row["payload"]:
        try:
            meta = json.loads(row["payload"])
        except Exception:
            meta = None
        if isinstance(meta, dict):
            url = meta.get("url")
            if isinstance(url, str) and url:
                candidates.add(url)
                norm_url = _normalize_inbox_match_value(url)
                if norm_url:
                    candidates.add(norm_url)
    return candidates


def requeue_stale_received_inbox(conn: sqlite3.Connection, *, stale_before: float, active_payloads: Iterable[str] = (), kb_id: int | None = None) -> list[int]:
    """Transition stale raw_inbox rows stuck in status='received' (received_at <= stale_before) to status='error' with error='interrupted_by_restart' and next_retry_at=NULL so due_for_recovery picks them up immediately. Rows whose payload, file_ref, or composite url matches active_payloads stay in status='received'."""
    active_set: set[str] = set()
    for item in active_payloads:
        if not isinstance(item, str) or not item:
            continue
        active_set.add(item)
        norm = _normalize_inbox_match_value(item)
        if norm:
            active_set.add(norm)

    q = "SELECT id, kb_id, kind, payload, file_ref FROM raw_inbox WHERE status='received' AND received_at IS NOT NULL AND received_at <= ?"
    params: list[Any] = [stale_before]
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    q += " ORDER BY id"
    rows = conn.execute(q, params).fetchall()

    requeued: list[int] = []
    for row in rows:
        if active_set and (_inbox_row_active_candidates(row) & active_set):
            continue
        row_id = int(row["id"])
        if kb_id is not None:
            cur = conn.execute("UPDATE raw_inbox SET status='error', error='interrupted_by_restart', next_retry_at=NULL WHERE id=? AND kb_id=? AND status='received'", (row_id, kb_id))
        else:
            cur = conn.execute("UPDATE raw_inbox SET status='error', error='interrupted_by_restart', next_retry_at=NULL WHERE id=? AND status='received'", (row_id,))
        if cur.rowcount > 0:
            requeued.append(row_id)
    if requeued:
        conn.commit()
    return requeued


def due_for_recovery(
    conn: sqlite3.Connection, *, max_attempts: int, now: float | None = None,
    limit: int = 0, kb_id: int | None = None,
) -> list[sqlite3.Row]:
    """자동 재적재 대상: status='error' AND attempts<max AND 재시도시각 도래.

    next_retry_at 이 NULL(아직 한 번도 시도 안 함)이거나 now 이하인 행만. attempts 가 상한에 도달한 행은 recover 가 'failed' 로 굳히므로 여기 다시 안 잡힌다.
    """
    now = time.time() if now is None else now
    q = "SELECT * FROM raw_inbox WHERE status='error' AND attempts < ? AND (next_retry_at IS NULL OR next_retry_at <= ?)"
    params: list[Any] = [max_attempts, now]
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    q += " ORDER BY id"
    if limit:
        q += f" LIMIT {int(limit)}"
    return conn.execute(q, params).fetchall()


def record_recovery_attempt(
    conn: sqlite3.Connection, inbox_id: int, *, status: str,
    document_id: str | None = None, error: str | None = None,
    next_retry_at: float | None = None, now: float | None = None,
    kb_id: int | None = None,
) -> None:
    """재적재 1회 시도 결과 기록(attempts+1, last_attempt, next_retry_at 갱신)."""
    now = time.time() if now is None else now
    where = "WHERE id=?"
    params: list[Any] = [status, document_id, error, now, next_retry_at, inbox_id]
    if kb_id is not None:
        where += " AND kb_id=?"
        params.append(kb_id)
    conn.execute(
        f"UPDATE raw_inbox SET status=?, document_id=?, error=?, "
        f"attempts=attempts+1, last_attempt=?, next_retry_at=? {where}",
        params,
    )
    conn.commit()


# --- status / 집계 (claire status 용) ---

def inbox_status_counts(conn: sqlite3.Connection, kb_id: int | None = None) -> dict[str, int]:
    """raw_inbox 의 status 별 개수."""
    q = "SELECT status, COUNT(*) n FROM raw_inbox"
    params: list[Any] = []
    if kb_id is not None:
        q += " WHERE kb_id=?"
        params.append(kb_id)
    q += " GROUP BY status"
    rows = conn.execute(q, tuple(params)).fetchall()
    return {r["status"]: r["n"] for r in rows}


def entity_type_counts(conn: sqlite3.Connection, limit: int = 12, *, kb_id: KbScope) -> list[tuple[str, int]]:
    """엔티티 타입별 개수(많은 순)."""
    kb = _kb_scope(kb_id)
    q = "SELECT type, COUNT(*) n FROM entities"
    params: list[Any] = []
    if kb is not None:
        q += " WHERE kb_id=?"
        params.append(kb)
    q += " GROUP BY type ORDER BY n DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(q, tuple(params)).fetchall()
    return [(r["type"], r["n"]) for r in rows]


def source_type_counts(conn: sqlite3.Connection, kb_id: int | None = None) -> list[tuple[str, int]]:
    """문서 소스 타입별 개수(web/youtube/pdf/text...)."""
    q = "SELECT source_type, COUNT(*) n FROM documents"
    params: list[Any] = []
    if kb_id is not None:
        q += " WHERE kb_id=?"
        params.append(kb_id)
    q += " GROUP BY source_type ORDER BY n DESC"
    rows = conn.execute(q, tuple(params)).fetchall()
    return [(r["source_type"], r["n"]) for r in rows]


def top_connected_entities(
    conn: sqlite3.Connection, limit: int = 8, *, kb_id: KbScope
) -> list[tuple[str, str, int]]:
    """연결(degree) 많은 엔티티 상위 — (name, type, degree)."""
    kb = _kb_scope(kb_id)
    where_e = "WHERE e.kb_id=?" if kb is not None else ""
    on_r = " AND r.kb_id=e.kb_id" if kb is not None else ""
    params: list[Any] = [kb, limit] if kb is not None else [limit]
    rows = conn.execute(
        f"""
        SELECT e.name, e.type, COUNT(r.id) deg
        FROM entities e
        LEFT JOIN relations r ON (r.source_id = e.id OR r.target_id = e.id){on_r}
        {where_e}
        GROUP BY e.id ORDER BY deg DESC LIMIT ?
        """,
        params,
    ).fetchall()
    return [(r["name"], r["type"], r["deg"]) for r in rows]


def most_merged_entities(
    conn: sqlite3.Connection, limit: int = 8, kb_id: int | None = None
) -> list[tuple[str, str, int]]:
    """여러 자료에서 수렴된(sources 많은) 엔티티 — (name, type, source_count).

    sources 는 JSON 배열 문자열이라 Python 에서 길이를 센다.
    """
    q = "SELECT name, type, sources FROM entities"
    params: list[Any] = []
    if kb_id is not None:
        q += " WHERE kb_id=?"
        params.append(kb_id)
    rows = conn.execute(q, tuple(params)).fetchall()
    out = []
    for r in rows:
        try:
            n = len(json.loads(r["sources"] or "[]"))
        except Exception:  # noqa: BLE001
            n = 0
        if n >= 2:
            out.append((r["name"], r["type"], n))
    out.sort(key=lambda x: x[2], reverse=True)
    return out[:limit]


def last_inbox_activity(conn: sqlite3.Connection, kb_id: int | None = None) -> float | None:
    """가장 최근 inbound 수신 시각(epoch). 없으면 None."""
    q = "SELECT MAX(received_at) m FROM raw_inbox"
    params: list[Any] = []
    if kb_id is not None:
        q += " WHERE kb_id=?"
        params.append(kb_id)
    row = conn.execute(q, tuple(params)).fetchone()
    return row["m"] if row and row["m"] else None


def _sync_published_object(conn: sqlite3.Connection, kb_id: int, document_id: str) -> None:
    """A new summary or a new share link of a published document makes an ``update`` task (FEDERATION_REMOTE_READING_DESIGN.md Section 5.5 rule 5). The caller commits. A failure here must not stop the write of the caller."""
    from . import federation as federation_store

    try:
        federation_store.sync_object_content(conn, kb_id=kb_id, document_id=document_id, now=time.time())
    except sqlite3.Error as exc:
        logger.warning("The published object of document %s was not compared with its new content: %s", document_id, exc)


def log_extraction(
    conn: sqlite3.Connection, *,
    document_id: str, provider: str, model: str,
    prompt_version: str, raw_response: str,
    kb_id: int = 0,
) -> None:
    """[LLM tier] 모델 원본 출력 보관."""
    conn.execute(
        "INSERT INTO extractions(kb_id,document_id,provider,model,prompt_version,"
        "raw_response,created_at) VALUES (?,?,?,?,?,?,?)",
        (kb_id, document_id, provider, model, prompt_version, raw_response, time.time()),
    )
    _sync_published_object(conn, kb_id, document_id)
    conn.commit()


# 웹 세션 슬라이딩 수명(초). 남은 수명이 절반 아래로 내려갔을 때만 갱신해
# 인증 요청마다 SQLite writer lock을 잡지 않는다.
SESSION_TTL = 7 * 86400.0
# The absolute maximum age of a browser session (security review AUTH-4): the sliding renewal never goes past ``created_at + SESSION_ABSOLUTE_MAX_AGE``, and the check refuses an older session. A session from an IdP sign-in has its own shorter maximum (``max_expires_at``, v58).
SESSION_ABSOLUTE_MAX_AGE = 30 * 86400.0
# ``auth_sessions.session_token`` and ``auth_sessions.nonce`` hold ``hash_session_token`` of the token, never the token (v89).
SESSION_TOKEN_DIGEST_PREFIX = "sha256:"


def hash_session_token(token: str) -> str:
    """The stored form of a session token: ``sha256:`` and the SHA-256 hex digest. The lookup of a session hashes the token of the request. A plain digest is enough: the token has 256 random bits."""
    return SESSION_TOKEN_DIGEST_PREFIX + hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_credential_id(stored_nonce: str) -> str:
    """The audit identifier of a session (``Principal.credential_id``, ``push_subscriptions.session_ref``): the first 16 hex characters of the SHA-256 digest of the original nonce. A stored nonce is that digest (v89), so the identifier is the same as before v89."""
    if stored_nonce.startswith(SESSION_TOKEN_DIGEST_PREFIX):
        return stored_nonce[len(SESSION_TOKEN_DIGEST_PREFIX):][:16]
    return hashlib.sha256(stored_nonce.encode("utf-8")).hexdigest()[:16]


def hash_stored_session_tokens(conn: sqlite3.Connection) -> int:
    """Replace each ``auth_sessions.session_token`` and ``nonce`` that is not a digest with ``hash_session_token`` of its value (v89). Return the number of changed rows. The caller commits."""
    rows = conn.execute(
        "SELECT nonce, session_token FROM auth_sessions WHERE nonce NOT LIKE 'sha256:%' OR (session_token IS NOT NULL AND session_token NOT LIKE 'sha256:%')"
    ).fetchall()
    for nonce, token in rows:
        new_nonce = nonce if str(nonce).startswith(SESSION_TOKEN_DIGEST_PREFIX) else hash_session_token(str(nonce))
        new_token = token if token is None or str(token).startswith(SESSION_TOKEN_DIGEST_PREFIX) else hash_session_token(str(token))
        conn.execute("UPDATE auth_sessions SET nonce=?, session_token=? WHERE nonce=?", (new_nonce, new_token, nonce))
    return len(rows)


def session_within_absolute_age(created_at: Any, now: float) -> bool:
    """True when a session row with this ``created_at`` is younger than ``SESSION_ABSOLUTE_MAX_AGE``. A row without ``created_at`` is refused (v89 gives each such row a value)."""
    return created_at is not None and float(created_at) + SESSION_ABSOLUTE_MAX_AGE >= now


# 공유 링크용 토큰 알파벳: 헷갈리는 0/o/1/l 제외.
_TOKEN_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"

def _short_token(n: int) -> str:
    return "".join(secrets.choice(_TOKEN_ALPHABET) for _ in range(n))


# token_urlsafe(24)가 만드는 기존 nonce 승인 세션까지 허용하는 하한. 예전 /web 직접
# 세션(12자)은 외부 hostname 배포 경계에서는 너무 짧으므로 배포 즉시 무효로 취급한다.
MIN_SESSION_TOKEN_LENGTH = 32
MAX_SESSION_TOKEN_LENGTH = 128
_SESSION_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def plausible_session_token(token: str) -> bool:
    """DB를 열기 전에 적용할 세션 토큰의 값싼 형식 경계."""

    return bool(
        MIN_SESSION_TOKEN_LENGTH <= len(token or "") <= MAX_SESSION_TOKEN_LENGTH
        and _SESSION_TOKEN_RE.fullmatch(token)
    )


def revoke_all_sessions(conn: sqlite3.Connection) -> int:
    """모든 세션 무효화. 반환: 삭제 행 수."""
    n = conn.execute("DELETE FROM auth_sessions").rowcount
    conn.commit()
    return n


def create_session(
    conn: sqlite3.Connection, *, ttl: float = SESSION_TTL, scope: str = "owner"
) -> str:
    """[/web, /webro] **scope 별 단일 활성 세션**: 같은 scope 의 기존 세션만 revoke 하고 추측 저항성이 충분한 새 토큰 1개를 발급 — owner(/web)와 readonly(/webro)는 서로 다른 scope 라 독립적으로 공존한다(읽기전용 링크를 공유해도 내 소유자 세션은 안 끊김, 그 반대도 마찬가지).

    토큰은 링크의 전체값만 인정한다. 발급 즉시 같은 scope 의 이전 링크/쿠키는 무효(다음 /web 한 번이 곧 '이전 owner 세션 전부 로그아웃', scope 가 다르면 서로 안 건드림). nonce=토큰(PK)."""
    # P1 싱글 모드에서 이 진입점은 관리자 전용이라 ADMIN_ACCOUNT_ID를 쓴다. P3 L3-e에서 명시 인자로 바꾼다.
    account_id = ADMIN_ACCOUNT_ID
    conn.execute("DELETE FROM auth_sessions WHERE scope=? AND account_id=?", (scope, account_id))
    token = secrets.token_urlsafe(32)
    now = time.time()
    digest = hash_session_token(token)
    # 발급은 사람이 방금 인증한 시점이다(authenticated_at, 단계 인증 §8.5). The row keeps only the digest of the token (v89).
    conn.execute(
        "INSERT INTO auth_sessions(nonce,session_token,approved,created_at,expires_at,scope,account_id,authenticated_at) "
        "VALUES (?,?,1,?,?,?,?,?)", (digest, digest, now, now + ttl, scope, account_id, now))
    conn.commit()
    return token


def exchange_session_token(
    conn: sqlite3.Connection,
    token: str,
    *,
    ttl: float = SESSION_TTL,
    scopes: tuple[str, ...] = ("owner",),
) -> tuple[str, str] | None:
    """owner URL bootstrap token을 한 번만 소비하고 cookie용 세션으로 회전한다.

    조회 뒤 UPDATE에 이전 token과 만료 조건을 다시 넣는다. 동시 요청이 같은 URL을 사용해도 한 요청만 rowcount=1을 얻고 나머지는 실패한다.
    """

    if not plausible_session_token(token) or not scopes:
        return None
    placeholders = ",".join("?" for _ in scopes)
    now = time.time()
    # A session with a fixed maximum age (a sign-in through an external IdP, v58) is not a sign-in link: the exchange would give it a new lifetime and a new authentication time with no proof of identity, so the exchange refuses it.
    digest = hash_session_token(token)
    row = conn.execute(
        f"SELECT scope, created_at FROM auth_sessions WHERE session_token=? "
        f"AND approved=1 AND expires_at>=? AND max_expires_at IS NULL AND scope IN ({placeholders})",
        (digest, now, *scopes),
    ).fetchone()
    if row is None or not session_within_absolute_age(row["created_at"], now):
        return None

    rotated = secrets.token_urlsafe(32)
    # 부트스트랩 링크 교환은 사람이 방금 인증한 시점이다. account_id는 발급한 행의 값을 그대로 둔다.
    result = conn.execute(
        f"UPDATE auth_sessions SET session_token=?, expires_at=MIN(?, created_at + ?), authenticated_at=? "
        f"WHERE session_token=? AND approved=1 AND expires_at>=? AND max_expires_at IS NULL "
        f"AND scope IN ({placeholders})",
        (hash_session_token(rotated), now + ttl, SESSION_ABSOLUTE_MAX_AGE, now, digest, now, *scopes),
    )
    conn.commit()
    if result.rowcount != 1:
        return None
    return str(row["scope"]), rotated


def validate_session_scope(
    conn: sqlite3.Connection,
    token: str,
    *,
    ttl: float = SESSION_TTL,
    scopes: tuple[str, ...] = ("owner", "write", "readonly"),
) -> str | None:
    """유효한 전체 세션 토큰의 scope를 반환한다.

    남은 수명이 ``ttl / 2``보다 짧을 때만 슬라이딩 만료를 연장한다.
    """
    if not plausible_session_token(token) or not scopes:
        return None
    ph = ",".join("?" for _ in scopes)
    digest = hash_session_token(token)
    row = conn.execute(
        f"SELECT expires_at, scope, max_expires_at, created_at FROM auth_sessions WHERE session_token=? "
        f"AND approved=1 AND scope IN ({ph})",
        (digest, *scopes),
    ).fetchone()
    now = time.time()
    if not (row and row["expires_at"] >= now):
        return None
    # The fixed maximum age ends the session, whatever `expires_at` says (v58), and so does the absolute maximum age (v89).
    if row["max_expires_at"] is not None and row["max_expires_at"] < now:
        return None
    if not session_within_absolute_age(row["created_at"], now):
        return None
    if row["expires_at"] < now + (ttl / 2):
        # The renewal does not go past the fixed maximum age of a session from an IdP sign-in (v58) or past the absolute maximum age (v89).
        conn.execute(
            "UPDATE auth_sessions SET expires_at=MIN(?, COALESCE(max_expires_at, ?), created_at + ?) WHERE session_token=?",
            (now + ttl, now + ttl, SESSION_ABSOLUTE_MAX_AGE, digest),
        )
        conn.commit()
    return str(row["scope"])


def validate_session(
    conn: sqlite3.Connection, token: str, *, ttl: float = SESSION_TTL,
    scopes: tuple[str, ...] = ("owner",),
) -> bool:
    """세션 토큰이 유효(승인됨 + 미만료 + scopes 중 하나)한가.

    기본은 scope='owner' 만 인정(기존 전체-쓰기 게이트 동작 그대로 — 하위호환). 읽기전용 게이트는 scopes=("owner","readonly") 로 호출해 두 scope 모두 인정한다(owner 세션으로도 당연히 읽을 수 있어야 하므로)."""
    return validate_session_scope(
        conn, token, ttl=ttl, scopes=scopes
    ) is not None


# --- OAuth 2.1 Storage & Validation ---

OAUTH_ACCESS_TOKEN_TTL: float = 3600.0  # 1 hour
OAUTH_REFRESH_TOKEN_TTL: float = 30 * 86400.0  # 30 days
OAUTH_SCOPES: tuple[str, ...] = ("readonly", "write")
# The API families of an OAuth client (``oauth_clients.api``, v84). ``mcp``: the MCP endpoint and the Claire API, scopes ``OAUTH_SCOPES``. ``mastodon``: the Mastodon-compatible client API (unit ``FNU5``), with the scope names of that API.
OAUTH_CLIENT_APIS: tuple[str, ...] = ("mcp", "mastodon")
# ``oauth_tokens.expires_at`` of an access token without an end time (9999-12-31T23:59:59Z). Before claire.db v89 a token of the Mastodon-compatible client API had this value; v89 gives such a token the end ``created_at + OAUTH_APPLICATION_TOKEN_TTL``. No writer uses the value now.
OAUTH_NO_EXPIRY: float = 253402300799.0
# The lifetime of an access token of the Mastodon-compatible client API (security review AUTH-2). The token answer of the Mastodon API has no refresh token, so a client cannot renew the token: the person signs in to the application again after this time.
OAUTH_APPLICATION_TOKEN_TTL: float = 365 * 86400.0
ScopeParser = Callable[[str | None], str]
OAUTH_TOKEN_HASH_PREFIX: str = "sha256:"
_DEVICE_CODE_ALPHABET: str = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def hash_oauth_secret(raw: str) -> str:
    """Return the SHA-256 digest string with ``sha256:`` prefix for a raw OAuth secret."""
    return f"{OAUTH_TOKEN_HASH_PREFIX}{hashlib.sha256(str(raw).encode('utf-8')).hexdigest()}"


def verify_oauth_secret(raw: str, stored: str | None) -> bool:
    """Compare a raw OAuth secret against a stored ``sha256:`` digest in constant time."""
    if not raw or not stored or not stored.startswith(OAUTH_TOKEN_HASH_PREFIX):
        return False
    return hmac.compare_digest(hash_oauth_secret(raw), stored)


def parse_oauth_scope(raw_scope: str | None) -> str:
    """Validate and normalize an OAuth scope string into canonical order."""
    tokens = str(raw_scope or "").strip().split()
    if not tokens:
        return "readonly"
    seen: set[str] = set()
    for tok in tokens:
        if tok not in OAUTH_SCOPES:
            raise ValueError(f"Unsupported OAuth scope: {tok}")
        seen.add(tok)
    ordered = [s for s in OAUTH_SCOPES if s in seen]
    return " ".join(ordered)


def is_oauth_scope_subset(requested_scope: str, granted_scope: str) -> bool:
    """Return True if every requested OAuth capability fits inside the granted scope."""
    req = set(parse_oauth_scope(requested_scope).split())
    granted = set(parse_oauth_scope(granted_scope).split())
    if "write" in granted:
        return req <= {"readonly", "write"}
    return req <= granted


def _token_grant_id(token_digest: str, family_id: str | None) -> str:
    if family_id:
        return str(family_id)
    digest = hashlib.sha256(token_digest.encode("utf-8")).hexdigest()[:24]
    return f"tok:{digest}"


def _update_oauth_last_used(conn: sqlite3.Connection, token_hash: str, now: float) -> None:
    try:
        conn.execute("UPDATE oauth_tokens SET last_used_at=? WHERE token=?", (now, token_hash))
        conn.commit()
    except sqlite3.OperationalError as exc:
        if "readonly" not in str(exc).lower():
            raise


def register_oauth_client(
    conn: sqlite3.Connection,
    client_name: str,
    redirect_uris: list[str],
    *,
    confidential: bool = False,
) -> dict[str, Any]:
    """Register an RFC 7591 dynamic OAuth client and return its metadata (with plaintext secret once if confidential)."""
    client_id = "cb_dcr_" + secrets.token_hex(16)
    raw_secret = secrets.token_urlsafe(32) if confidential else None
    stored_secret = hash_oauth_secret(raw_secret) if raw_secret is not None else None
    now = time.time()
    clean_uris = list(redirect_uris)
    conn.execute(
        """INSERT INTO oauth_clients
        (client_id, client_secret, client_name, redirect_uris, created_at)
        VALUES (?, ?, ?, ?, ?)""",
        (client_id, stored_secret, client_name, json.dumps(clean_uris), now),
    )
    conn.commit()
    return {
        "client_id": client_id,
        "client_secret": raw_secret,
        "client_name": client_name,
        "redirect_uris": clean_uris,
        "created_at": now,
    }


# A client of ``/oauth/register`` that got no grant (no row of ``oauth_tokens``) in this time after its registration and has no open code, transaction, or device code is deleted by ``prune_unused_oauth_clients`` (security review RATE-3).
OAUTH_UNUSED_CLIENT_TTL: float = 86400.0
OAUTH_MAX_ACTIVE_PENDING_REQUESTS: int = 1000
OAUTH_MAX_ACTIVE_DEVICE_CODES: int = 500


def count_active_oauth_pending_requests(conn: sqlite3.Connection, *, now: float | None = None) -> int:
    """Return the count of unconsumed, non-expired browser OAuth pending requests."""
    when = time.time() if now is None else float(now)
    row = conn.execute("SELECT COUNT(*) FROM oauth_pending_requests WHERE expires_at>=? AND consumed_at IS NULL", (when,)).fetchone()
    return int(row[0])


def count_active_oauth_device_codes(conn: sqlite3.Connection, *, now: float | None = None) -> int:
    """Return the count of non-expired RFC 8628 device authorization records."""
    when = time.time() if now is None else float(now)
    row = conn.execute("SELECT COUNT(*) FROM oauth_device_codes WHERE expires_at>=?", (when,)).fetchone()
    return int(row[0])


def prune_expired_oauth_transient_rows(conn: sqlite3.Connection, *, now: float | None = None) -> dict[str, int]:
    """Delete expired or consumed OAuth pending requests, expired device codes, and expired authorization codes."""
    when = time.time() if now is None else float(now)
    cur_pending = conn.execute("DELETE FROM oauth_pending_requests WHERE expires_at<? OR consumed_at IS NOT NULL", (when,))
    cur_device = conn.execute("DELETE FROM oauth_device_codes WHERE expires_at<?", (when,))
    cur_codes = conn.execute("DELETE FROM oauth_codes WHERE expires_at<?", (when,))
    conn.commit()
    return {
        "pending_requests": int(cur_pending.rowcount),
        "device_codes": int(cur_device.rowcount),
        "codes": int(cur_codes.rowcount),
    }


def count_recent_oauth_client_registrations(conn: sqlite3.Connection, *, since: float, api: str | None = None) -> int:
    """The number of registered OAuth clients (optionally filtered by ``api``, such as ``'mcp'`` or ``'mastodon'``) created at ``since`` or later."""
    if api is None:
        row = conn.execute("SELECT COUNT(*) FROM oauth_clients WHERE created_at>=?", (float(since),)).fetchone()
    else:
        row = conn.execute("SELECT COUNT(*) FROM oauth_clients WHERE api=? AND created_at>=?", (api, float(since))).fetchone()
    return int(row[0])


def prune_unused_oauth_clients(conn: sqlite3.Connection, *, older_than: float | None = None, now: float | None = None, unused_ttl: float = OAUTH_UNUSED_CLIENT_TTL, api: str | None = None) -> int:
    """Delete each registered client (optionally filtered by ``api``) created before ``older_than`` (default ``now - unused_ttl``) that never got a token and has no open code, browser transaction, or device code."""
    when = time.time() if now is None else float(now)
    cutoff = when - float(unused_ttl) if older_than is None else float(older_than)
    api_filter = "c.api=? AND " if api is not None else ""
    params: tuple[Any, ...] = (api, cutoff, when, when, when) if api is not None else (cutoff, when, when, when)
    rows = conn.execute(
        f"""SELECT c.client_id FROM oauth_clients c
        WHERE {api_filter}c.created_at<?
        AND NOT EXISTS (SELECT 1 FROM oauth_tokens t WHERE t.client_id=c.client_id)
        AND NOT EXISTS (SELECT 1 FROM oauth_codes o WHERE o.client_id=c.client_id AND o.expires_at>=?)
        AND NOT EXISTS (SELECT 1 FROM oauth_pending_requests p WHERE p.client_id=c.client_id AND p.expires_at>=? AND p.consumed_at IS NULL)
        AND NOT EXISTS (SELECT 1 FROM oauth_device_codes d WHERE d.client_id=c.client_id AND d.expires_at>=?)""",
        params,
    ).fetchall()
    client_ids = [str(r[0]) for r in rows]
    for client_id in client_ids:
        for table in ("oauth_codes", "oauth_pending_requests", "oauth_device_codes", "oauth_clients"):
            conn.execute(f"DELETE FROM {table} WHERE client_id=?", (client_id,))
    conn.commit()
    return len(client_ids)


def register_oauth_application(
    conn: sqlite3.Connection,
    client_name: str,
    redirect_uris: list[str],
    *,
    scopes: str,
    website: str | None,
) -> dict[str, Any]:
    """Register an application of the Mastodon-compatible client API (``api`` = ``'mastodon'``) and return its metadata with the plaintext secret (one time). ``scopes`` is the checked scope string of that API. Only the SHA-256 digest of the secret is stored."""
    client_id = "cb_app_" + secrets.token_hex(16)
    raw_secret = secrets.token_urlsafe(32)
    now = time.time()
    clean_uris = list(redirect_uris)
    conn.execute(
        """INSERT INTO oauth_clients
        (client_id, client_secret, client_name, redirect_uris, created_at, api, website, scopes)
        VALUES (?, ?, ?, ?, ?, 'mastodon', ?, ?)""",
        (client_id, hash_oauth_secret(raw_secret), client_name, json.dumps(clean_uris), now, website, scopes),
    )
    conn.commit()
    return {
        "client_id": client_id,
        "client_secret": raw_secret,
        "client_name": client_name,
        "redirect_uris": clean_uris,
        "created_at": now,
        "api": "mastodon",
        "website": website,
        "scopes": scopes,
    }


def get_oauth_client(conn: sqlite3.Connection, client_id: str) -> dict[str, Any] | None:
    """OAuth 클라이언트 조회."""
    row = conn.execute(
        "SELECT client_id, client_secret, client_name, redirect_uris, created_at, api, website, scopes FROM oauth_clients WHERE client_id=?",
        (client_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "client_id": row["client_id"],
        "client_secret": row["client_secret"],
        "client_name": row["client_name"],
        "redirect_uris": json.loads(row["redirect_uris"] or "[]"),
        "created_at": row["created_at"],
        "api": row["api"],
        "website": row["website"],
        "scopes": row["scopes"],
    }


def create_oauth_pending_request(
    conn: sqlite3.Connection,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    code_challenge_method: str = "S256",
    scope: str = "readonly",
    state: str | None = None,
    *,
    client_name: str | None = None,
    account_id: int | None = None,
    resource: str | None = None,
    ttl: float = 600.0,
    scope_parser: ScopeParser = parse_oauth_scope,
) -> str:
    """Create a pending browser OAuth transaction and store its hashed transaction identifier. ``scope_parser`` is the scope check of the API family of the client."""
    tx_id = secrets.token_urlsafe(24)
    tx_hash = hash_oauth_secret(tx_id)
    now = time.time()
    canonical_scope = scope_parser(scope)
    conn.execute(
        """INSERT INTO oauth_pending_requests
        (tx_id, client_id, client_name, redirect_uri, code_challenge, code_challenge_method, scope, resource, state, account_id, created_at, expires_at, consumed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
        (tx_hash, client_id, client_name, redirect_uri, code_challenge, code_challenge_method, canonical_scope, resource, state, account_id, now, now + ttl),
    )
    conn.commit()
    return tx_id


def get_oauth_pending_request(
    conn: sqlite3.Connection,
    tx_id: str,
) -> dict[str, Any] | None:
    """Return an active unconsumed pending OAuth transaction, or None if missing, expired, or consumed."""
    if not tx_id:
        return None
    now = time.time()
    tx_hash = hash_oauth_secret(tx_id)
    row = conn.execute(
        """SELECT tx_id, client_id, client_name, redirect_uri, code_challenge, code_challenge_method, scope, resource, state, account_id, created_at, expires_at
        FROM oauth_pending_requests WHERE tx_id=? AND expires_at>=? AND consumed_at IS NULL""",
        (tx_hash, now),
    ).fetchone()
    if row is None:
        return None
    data = dict(row)
    data["tx_id"] = tx_id
    return data


def bind_oauth_pending_request_account(
    conn: sqlite3.Connection,
    tx_id: str,
    account_id: int,
) -> bool:
    """Attach the authenticated account ID to a pending OAuth transaction after login without overwriting another account's binding."""
    if not tx_id:
        return False
    now = time.time()
    tx_hash = hash_oauth_secret(tx_id)
    acct = int(account_id)
    cur = conn.execute(
        "UPDATE oauth_pending_requests SET account_id=? WHERE tx_id=? AND expires_at>=? AND consumed_at IS NULL AND (account_id IS NULL OR account_id=?)",
        (acct, tx_hash, now, acct),
    )
    conn.commit()
    return cur.rowcount == 1


def consume_oauth_pending_request(
    conn: sqlite3.Connection,
    tx_id: str,
    *,
    account_id: int | None = None,
) -> dict[str, Any] | None:
    """Atomically mark a pending OAuth transaction as consumed once approval or denial finishes."""
    if not tx_id:
        return None
    now = time.time()
    tx_hash = hash_oauth_secret(tx_id)
    row = conn.execute(
        """SELECT tx_id, client_id, client_name, redirect_uri, code_challenge, code_challenge_method, scope, resource, state, account_id, created_at, expires_at
        FROM oauth_pending_requests WHERE tx_id=? AND expires_at>=? AND consumed_at IS NULL""",
        (tx_hash, now),
    ).fetchone()
    if row is None:
        return None
    if account_id is not None and row["account_id"] is not None and int(row["account_id"]) != int(account_id):
        return None
    if account_id is not None:
        acct = int(account_id)
        cur = conn.execute(
            "UPDATE oauth_pending_requests SET consumed_at=? WHERE tx_id=? AND consumed_at IS NULL AND expires_at>=? AND (account_id IS NULL OR account_id=?)",
            (now, tx_hash, now, acct),
        )
    else:
        cur = conn.execute(
            "UPDATE oauth_pending_requests SET consumed_at=? WHERE tx_id=? AND consumed_at IS NULL AND expires_at>=?",
            (now, tx_hash, now),
        )
    conn.commit()
    if cur.rowcount != 1:
        return None
    data = dict(row)
    data["tx_id"] = tx_id
    return data


def create_oauth_code(
    conn: sqlite3.Connection,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    code_challenge_method: str = "S256",
    scope: str = "readonly",
    *,
    client_name: str | None = None,
    resource: str | None = None,
    account_id: int = ADMIN_ACCOUNT_ID,
    ttl: float = 300.0,
    scope_parser: ScopeParser = parse_oauth_scope,
) -> str:
    """Create a single-use OAuth authorization code and store only its SHA-256 digest. ``scope_parser`` is the scope check of the API family of the client. ``code_challenge`` is empty for a code without PKCE (only an application of the Mastodon-compatible client API can get one)."""
    canonical_scope = scope_parser(scope)
    code = secrets.token_urlsafe(32)
    code_hash = hash_oauth_secret(code)
    now = time.time()
    conn.execute(
        """INSERT INTO oauth_codes
        (code, client_id, client_name, redirect_uri, code_challenge, code_challenge_method, scope, granted_scope, resource, expires_at, account_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (code_hash, client_id, client_name, redirect_uri, code_challenge, code_challenge_method, canonical_scope, canonical_scope, resource, now + ttl, int(account_id)),
    )
    conn.commit()
    return code


def consume_oauth_code(
    conn: sqlite3.Connection,
    code: str,
    client_id: str,
    redirect_uri: str,
) -> dict[str, Any] | None:
    """Atomically consume a single-use OAuth authorization code by its SHA-256 digest.

    The result has ``token_family_id`` (``oauth_code_family_id``): the caller issues the tokens of the code in that family. A code that is not usable (already used, unknown, ended, or of another client or redirect address) gives ``None``; when tokens of its family exist, the code was used before, and they are revoked (RFC 6749 Section 4.1.2: a second use of a code revokes the tokens of the first use).
    """
    if not code:
        return None
    now = time.time()
    code_hash = hash_oauth_secret(code)
    family_id = oauth_code_family_id(code)
    nested = conn.in_transaction
    if not nested:
        conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            """SELECT client_id, client_name, redirect_uri, code_challenge, code_challenge_method, scope, granted_scope, resource, expires_at, account_id
            FROM oauth_codes WHERE code=? AND client_id=? AND redirect_uri=? AND expires_at>=?""",
            (code_hash, client_id, redirect_uri, now),
        ).fetchone()
        if row is None:
            _revoke_reused_code_family(conn, family_id, now)
            if not nested and conn.in_transaction:
                conn.commit()
            return None
        cur = conn.execute("DELETE FROM oauth_codes WHERE code=?", (code_hash,))
        if cur.rowcount != 1:
            _revoke_reused_code_family(conn, family_id, now)
            if not nested and conn.in_transaction:
                conn.commit()
            return None
        if not nested and conn.in_transaction:
            conn.commit()
    except BaseException:
        if not nested and conn.in_transaction:
            conn.rollback()
        raise
    data = dict(row)
    data["granted_scope"] = data.get("granted_scope") or data.get("scope") or "readonly"
    data["token_family_id"] = family_id
    return data


def oauth_code_family_id(code: str) -> str:
    """The ``oauth_tokens.token_family_id`` of the tokens that an authorization code gives. It comes from the code by a one-way function, so a second use of the code finds the tokens of the first use after the code row is gone."""
    return "code:" + hashlib.sha256(f"oauth-code-family|{code}".encode("utf-8")).hexdigest()[:32]


def _revoke_reused_code_family(conn: sqlite3.Connection, family_id: str, now: float) -> int:
    nested = conn.in_transaction
    cur = conn.execute("UPDATE oauth_tokens SET revoked_at=? WHERE token_family_id=? AND revoked_at IS NULL", (now, family_id))
    if not nested:
        conn.commit()
    if cur.rowcount:
        logger.warning("oauth code reuse: %d token(s) of the first use revoked", cur.rowcount)
    return int(cur.rowcount)


def create_oauth_token(
    conn: sqlite3.Connection,
    client_id: str,
    scope: str = "readonly",
    *,
    client_name: str | None = None,
    resource: str | None = None,
    account_id: int = ADMIN_ACCOUNT_ID,
    token_family_id: str | None = None,
    access_ttl: float = OAUTH_ACCESS_TOKEN_TTL,
    refresh_ttl: float = OAUTH_REFRESH_TOKEN_TTL,
) -> tuple[str, str]:
    """Issue an OAuth access and refresh token pair and store only their SHA-256 digests."""
    canonical_scope = parse_oauth_scope(scope)
    access_token = secrets.token_urlsafe(32)
    refresh_token = secrets.token_urlsafe(32)
    access_hash = hash_oauth_secret(access_token)
    refresh_hash = hash_oauth_secret(refresh_token)
    family_id = token_family_id or secrets.token_urlsafe(24)
    now = time.time()
    nested = conn.in_transaction
    conn.execute(
        """INSERT INTO oauth_tokens
        (token, refresh_token, client_id, client_name, scope, granted_scope, resource, token_family_id, created_at, expires_at, refresh_expires_at, rotated_at, revoked_at, last_used_at, account_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?)""",
        (access_hash, refresh_hash, client_id, client_name, canonical_scope, canonical_scope, resource, family_id, now, now + access_ttl, now + refresh_ttl, int(account_id)),
    )
    if not nested:
        conn.commit()
    return access_token, refresh_token


def create_oauth_application_token(
    conn: sqlite3.Connection,
    client_id: str,
    scope: str,
    *,
    client_name: str | None,
    resource: str,
    account_id: int,
    token_family_id: str,
) -> str:
    """Issue the access token of an application of the Mastodon-compatible client API and store only its SHA-256 digest.

    The token ends ``OAUTH_APPLICATION_TOKEN_TTL`` after its issue and has no refresh token (the token answer of the Mastodon API has none): after the end the person signs in to the application again. Before the end it is valid until its revocation (``revoke_oauth_token``, ``revoke_account_oauth_grants``, a password change, or the end of the account). ``scope`` is the checked scope string of that API and is stored as it is. ``resource`` binds the token to that API: ``validate_oauth_binding`` with the MCP resource refuses it. ``token_family_id`` is the family of the authorization code (``oauth_code_family_id``).
    """
    access_token = secrets.token_urlsafe(32)
    now = time.time()
    nested = conn.in_transaction
    conn.execute(
        """INSERT INTO oauth_tokens
        (token, refresh_token, client_id, client_name, scope, granted_scope, resource, token_family_id, created_at, expires_at, refresh_expires_at, rotated_at, revoked_at, last_used_at, account_id)
        VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, ?)""",
        (hash_oauth_secret(access_token), client_id, client_name, scope, scope, resource, token_family_id, now, now + OAUTH_APPLICATION_TOKEN_TTL, int(account_id)),
    )
    if not nested:
        conn.commit()
    return access_token


def read_oauth_access_token(conn: sqlite3.Connection, token: str, *, resource: str) -> dict[str, Any] | None:
    """The active access token of ``resource``: ``account_id``, ``scope`` (the stored scope string), ``client_id``, ``client_name``, ``created_at``, and ``token_hash``. ``None`` for a token that is unknown, ended, rotated, revoked, without an account, or of another resource. The function records the use time, one time for each second at most."""
    if not token or len(token) < 20:
        return None
    now = time.time()
    token_hash = hash_oauth_secret(token)
    row = conn.execute(
        "SELECT COALESCE(NULLIF(granted_scope, ''), scope, '') AS effective_scope, account_id, resource, client_id, client_name, created_at, last_used_at "
        "FROM oauth_tokens WHERE token=? AND expires_at>=? AND rotated_at IS NULL AND revoked_at IS NULL",
        (token_hash, now),
    ).fetchone()
    if row is None or row["account_id"] is None or row["resource"] is None or str(row["resource"]) != resource:
        return None
    if row["last_used_at"] is None or (now - float(row["last_used_at"])) >= 1.0:
        _update_oauth_last_used(conn, token_hash, now)
    return {"account_id": int(row["account_id"]), "scope": str(row["effective_scope"]), "client_id": str(row["client_id"]), "client_name": row["client_name"], "created_at": float(row["created_at"]), "token_hash": token_hash}


def refresh_oauth_token(
    conn: sqlite3.Connection,
    refresh_token: str,
    client_id: str | None = None,
    *,
    requested_scope: str | None = None,
    expected_resource: str | None = None,
    access_ttl: float = OAUTH_ACCESS_TOKEN_TTL,
) -> tuple[str, str, str] | None:
    """Rotate a refresh token atomically, revoke the token family on replay, and enforce scope and resource bounds."""
    if not refresh_token:
        return None
    now = time.time()
    refresh_hash = hash_oauth_secret(refresh_token)
    nested = conn.in_transaction
    if not nested:
        conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            """SELECT token, refresh_token, client_id, client_name, scope, granted_scope, resource, token_family_id, expires_at, refresh_expires_at, rotated_at, revoked_at, account_id
            FROM oauth_tokens WHERE refresh_token=?""",
            (refresh_hash,),
        ).fetchone()
        if row is None:
            if not nested and conn.in_transaction:
                conn.rollback()
            return None
        if client_id and row["client_id"] != client_id:
            if not nested and conn.in_transaction:
                conn.rollback()
            return None
        family_id = row["token_family_id"]
        if row["revoked_at"] is not None:
            if not nested and conn.in_transaction:
                conn.rollback()
            return None
        if row["rotated_at"] is not None:
            if family_id:
                conn.execute("UPDATE oauth_tokens SET revoked_at=? WHERE token_family_id=? AND revoked_at IS NULL", (now, family_id))
            else:
                conn.execute("UPDATE oauth_tokens SET revoked_at=? WHERE refresh_token=? AND revoked_at IS NULL", (now, refresh_hash))
            if not nested and conn.in_transaction:
                conn.commit()
            return None
        refresh_exp = row["refresh_expires_at"]
        if refresh_exp is not None and float(refresh_exp) < now:
            if not nested and conn.in_transaction:
                conn.rollback()
            return None

        stored_resource = row["resource"]
        if expected_resource is not None and stored_resource is not None and str(stored_resource) != str(expected_resource):
            if not nested and conn.in_transaction:
                conn.rollback()
            raise ValueError("invalid_target")

        base_scope = parse_oauth_scope(row["granted_scope"] or row["scope"] or "readonly")
        effective_scope = base_scope
        if requested_scope is not None and str(requested_scope).strip():
            candidate_scope = parse_oauth_scope(requested_scope)
            if not is_oauth_scope_subset(candidate_scope, base_scope):
                if not nested and conn.in_transaction:
                    conn.rollback()
                raise ValueError("invalid_scope")
            effective_scope = candidate_scope

        cur = conn.execute(
            """UPDATE oauth_tokens
            SET rotated_at=?
            WHERE token=? AND rotated_at IS NULL AND revoked_at IS NULL""",
            (now, row["token"]),
        )
        if cur.rowcount != 1:
            if family_id:
                conn.execute("UPDATE oauth_tokens SET revoked_at=? WHERE token_family_id=? AND revoked_at IS NULL", (now, family_id))
            if not nested and conn.in_transaction:
                conn.commit()
            return None

        new_access = secrets.token_urlsafe(32)
        new_refresh = secrets.token_urlsafe(32)
        new_access_hash = hash_oauth_secret(new_access)
        new_refresh_hash = hash_oauth_secret(new_refresh)
        resolved_family = family_id or secrets.token_urlsafe(24)
        resolved_refresh_exp = float(refresh_exp) if refresh_exp is not None else (now + OAUTH_REFRESH_TOKEN_TTL)
        acct_id = int(row["account_id"]) if row["account_id"] is not None else ADMIN_ACCOUNT_ID
        conn.execute(
            """INSERT INTO oauth_tokens
            (token, refresh_token, client_id, client_name, scope, granted_scope, resource, token_family_id, created_at, expires_at, refresh_expires_at, rotated_at, revoked_at, last_used_at, account_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)""",
            (new_access_hash, new_refresh_hash, row["client_id"], row["client_name"], effective_scope, effective_scope, stored_resource, resolved_family, now, now + access_ttl, resolved_refresh_exp, now, acct_id),
        )
        if not nested and conn.in_transaction:
            conn.commit()
        return new_access, new_refresh, effective_scope
    except BaseException:
        if not nested and conn.in_transaction:
            conn.rollback()
        raise


def validate_oauth_token(
    conn: sqlite3.Connection,
    token: str,
    *,
    expected_resource: str | None = None,
) -> str | None:
    """Validate an active OAuth access token and return its effective scope string."""
    if not token or len(token) < 20:
        return None
    now = time.time()
    token_hash = hash_oauth_secret(token)
    row = conn.execute(
        "SELECT COALESCE(NULLIF(granted_scope, ''), scope, 'readonly') AS effective_scope, resource, last_used_at "
        "FROM oauth_tokens WHERE token=? AND expires_at>=? AND rotated_at IS NULL AND revoked_at IS NULL",
        (token_hash, now),
    ).fetchone()
    if row is None:
        return None
    stored_resource = row["resource"]
    if expected_resource is not None and stored_resource is not None and str(stored_resource) != str(expected_resource):
        return None
    if row["last_used_at"] is None or (now - float(row["last_used_at"])) >= 1.0:
        _update_oauth_last_used(conn, token_hash, now)
    return str(row["effective_scope"])


def revoke_oauth_token(
    conn: sqlite3.Connection,
    token: str,
    *,
    client_id: str | None = None,
    account_id: int | None = None,
) -> bool:
    """Revoke an OAuth access token or refresh token and its entire token family (RFC 7009)."""
    raw = str(token or "").strip()
    if not raw:
        return False
    token_hash = hash_oauth_secret(raw)
    row = conn.execute(
        "SELECT token, client_id, account_id, token_family_id, revoked_at FROM oauth_tokens WHERE token=? OR refresh_token=?",
        (token_hash, token_hash),
    ).fetchone()
    if row is None:
        return False
    if client_id is not None and row["client_id"] != client_id:
        return False
    if account_id is not None and row["account_id"] != account_id:
        return False
    now = time.time()
    family_id = row["token_family_id"]
    if family_id:
        cur = conn.execute("UPDATE oauth_tokens SET revoked_at=? WHERE token_family_id=? AND revoked_at IS NULL", (now, family_id))
    else:
        cur = conn.execute("UPDATE oauth_tokens SET revoked_at=? WHERE token=? AND revoked_at IS NULL", (now, row["token"]))
    conn.commit()
    return cur.rowcount > 0 or row["revoked_at"] is not None


def _generate_device_user_code() -> str:
    chars = "".join(secrets.choice(_DEVICE_CODE_ALPHABET) for _ in range(8))
    return f"{chars[:4]}-{chars[4:]}"


def normalize_device_user_code(raw: str) -> str:
    """Normalize user-entered device codes into uppercase ABCD-EFGH form."""
    cleaned = re.sub(r"[^A-Za-z0-9]", "", str(raw or "").strip().upper())
    if len(cleaned) == 8:
        return f"{cleaned[:4]}-{cleaned[4:]}"
    return str(raw or "").strip().upper()


def create_oauth_device_code(
    conn: sqlite3.Connection,
    client_id: str,
    scope: str = "readonly",
    *,
    client_name: str | None = None,
    resource: str | None = None,
    ttl: float = 600.0,
    interval: int = 5,
) -> dict[str, Any]:
    """Create an RFC 8628 device authorization record and store only the device_code SHA-256 digest."""
    canonical_scope = parse_oauth_scope(scope)
    device_code = secrets.token_urlsafe(32)
    device_hash = hash_oauth_secret(device_code)
    now = time.time()
    for _ in range(5):
        user_code = _generate_device_user_code()
        exists = conn.execute("SELECT 1 FROM oauth_device_codes WHERE user_code=?", (user_code,)).fetchone()
        if exists is None:
            break
    else:
        raise RuntimeError("Failed to allocate unique device user_code")
    conn.execute(
        """INSERT INTO oauth_device_codes
        (device_code, user_code, client_id, client_name, scope, resource, status, account_id, interval, last_poll_at, created_at, expires_at)
        VALUES (?, ?, ?, ?, ?, ?, 'pending', NULL, ?, NULL, ?, ?)""",
        (device_hash, user_code, client_id, client_name, canonical_scope, resource, int(interval), now, now + ttl),
    )
    conn.commit()
    return {
        "device_code": device_code,
        "user_code": user_code,
        "client_id": client_id,
        "client_name": client_name,
        "scope": canonical_scope,
        "resource": resource,
        "interval": int(interval),
        "expires_in": int(ttl),
        "expires_at": now + ttl,
    }


def get_oauth_device_code_by_user_code(
    conn: sqlite3.Connection,
    user_code: str,
) -> dict[str, Any] | None:
    """Fetch a device authorization record by normalized user_code."""
    normalized = normalize_device_user_code(user_code)
    row = conn.execute(
        """SELECT user_code, client_id, client_name, scope, resource, status, account_id, interval, last_poll_at, created_at, expires_at
        FROM oauth_device_codes WHERE user_code=?""",
        (normalized,),
    ).fetchone()
    return dict(row) if row is not None else None


def get_oauth_device_code(
    conn: sqlite3.Connection,
    device_code: str,
) -> dict[str, Any] | None:
    """Fetch a device authorization record by raw device_code (SHA-256 lookup)."""
    if not device_code:
        return None
    device_hash = hash_oauth_secret(device_code)
    row = conn.execute(
        """SELECT user_code, client_id, client_name, scope, resource, status, account_id, interval, last_poll_at, created_at, expires_at
        FROM oauth_device_codes WHERE device_code=?""",
        (device_hash,),
    ).fetchone()
    if row is None:
        return None
    data = dict(row)
    data["device_code"] = device_code
    return data


def approve_oauth_device_code(
    conn: sqlite3.Connection,
    user_code: str,
    account_id: int,
) -> bool:
    """Approve a pending non-expired device authorization by user_code."""
    normalized = normalize_device_user_code(user_code)
    now = time.time()
    cur = conn.execute(
        "UPDATE oauth_device_codes SET status='approved', account_id=? WHERE user_code=? AND status='pending' AND expires_at>=?",
        (int(account_id), normalized, now),
    )
    conn.commit()
    return cur.rowcount == 1


def deny_oauth_device_code(
    conn: sqlite3.Connection,
    user_code: str,
) -> bool:
    """Deny a pending non-expired device authorization by user_code."""
    normalized = normalize_device_user_code(user_code)
    now = time.time()
    cur = conn.execute(
        "UPDATE oauth_device_codes SET status='denied' WHERE user_code=? AND status='pending' AND expires_at>=?",
        (normalized, now),
    )
    conn.commit()
    return cur.rowcount == 1


def touch_oauth_device_code_poll(
    conn: sqlite3.Connection,
    device_code: str,
    *,
    now: float | None = None,
    bump_interval: int | None = None,
) -> None:
    """Record the latest poll timestamp and optionally increase the polling interval."""
    if not device_code:
        return
    ts = time.time() if now is None else float(now)
    device_hash = hash_oauth_secret(device_code)
    if bump_interval is not None:
        conn.execute(
            "UPDATE oauth_device_codes SET last_poll_at=?, interval=? WHERE device_code=?",
            (ts, int(bump_interval), device_hash),
        )
    else:
        conn.execute("UPDATE oauth_device_codes SET last_poll_at=? WHERE device_code=?", (ts, device_hash))
    conn.commit()


def consume_oauth_device_code(
    conn: sqlite3.Connection,
    device_code: str,
) -> dict[str, Any] | None:
    """Atomically consume an approved non-expired device code for token issuance."""
    if not device_code:
        return None
    now = time.time()
    device_hash = hash_oauth_secret(device_code)
    row = conn.execute(
        """SELECT user_code, client_id, client_name, scope, resource, status, account_id, expires_at
        FROM oauth_device_codes WHERE device_code=? AND status='approved' AND expires_at>=?""",
        (device_hash, now),
    ).fetchone()
    if row is None:
        return None
    cur = conn.execute(
        "UPDATE oauth_device_codes SET status='consumed' WHERE device_code=? AND status='approved' AND expires_at>=?",
        (device_hash, now),
    )
    conn.commit()
    if cur.rowcount != 1:
        return None
    data = dict(row)
    data["device_code"] = device_code
    return data


def list_account_oauth_grants(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    include_inactive: bool = False,
) -> list[dict[str, Any]]:
    """List OAuth client grants belonging to an account without exposing token secrets."""
    now = time.time()
    where_clause = "WHERE t.account_id=? AND t.rotated_at IS NULL"
    params: list[Any] = [int(account_id)]
    if not include_inactive:
        where_clause += " AND t.revoked_at IS NULL AND (t.expires_at>=? OR (t.refresh_token IS NOT NULL AND COALESCE(t.refresh_expires_at, t.expires_at)>=?))"
        params.extend([now, now])
    rows = conn.execute(
        f"""SELECT t.token, t.token_family_id, t.client_id,
        COALESCE(NULLIF(t.client_name, ''), NULLIF(c.client_name, ''), t.client_id) AS resolved_client_name,
        c.redirect_uris,
        COALESCE(NULLIF(t.granted_scope, ''), t.scope, 'readonly') AS effective_scope,
        t.resource, t.created_at, t.expires_at, t.refresh_expires_at, t.last_used_at, t.revoked_at
        FROM oauth_tokens t
        LEFT JOIN oauth_clients c ON c.client_id = t.client_id
        {where_clause}
        ORDER BY t.created_at DESC""",
        params,
    ).fetchall()
    grants: list[dict[str, Any]] = []
    for row in rows:
        raw_ruris = row["redirect_uris"]
        try:
            ruris = json.loads(raw_ruris) if isinstance(raw_ruris, str) else []
        except Exception:
            ruris = [str(raw_ruris)] if raw_ruris else []
        grants.append(
            {
                "grant_id": _token_grant_id(str(row["token"]), row["token_family_id"]),
                "client_id": row["client_id"],
                "client_name": row["resolved_client_name"] or row["client_id"],
                "redirect_uris": ruris,
                "scope": str(row["effective_scope"]),
                "granted_scope": str(row["effective_scope"]),
                "resource": row["resource"],
                "created_at": row["created_at"],
                # ``None``: a token without an end time (an application of the Mastodon-compatible client API).
                "expires_at": None if float(row["expires_at"]) >= OAUTH_NO_EXPIRY else row["expires_at"],
                "refresh_expires_at": row["refresh_expires_at"],
                "last_used_at": row["last_used_at"],
                "revoked_at": row["revoked_at"],
            }
        )
    return grants


def create_oauth_auth_request(
    conn: sqlite3.Connection,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    code_challenge_method: str = "S256",
    scope: str = "readonly",
    state: str | None = None,
    *,
    nonce: str | None = None,
    ttl: float = 600.0,
) -> str:
    """텔레그램 푸시 승인을 위한 인증 요청(nonce) 발급 (10분 유효)."""
    nonce = nonce or secrets.token_urlsafe(24)
    now = time.time()
    conn.execute(
        """INSERT INTO oauth_auth_requests
        (nonce, client_id, redirect_uri, code_challenge, code_challenge_method, scope, state, approved, created_at, expires_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)""",
        (nonce, client_id, redirect_uri, code_challenge, code_challenge_method, scope, state, now, now + ttl),
    )
    conn.commit()
    return nonce


def approve_oauth_auth_request(
    conn: sqlite3.Connection,
    nonce: str,
    *,
    account_id: int = ADMIN_ACCOUNT_ID,
) -> str | None:
    """Approve a pending OAuth request and issue a single-use authorization code."""
    now = time.time()
    row = conn.execute(
        "SELECT nonce, client_id, redirect_uri, code_challenge, code_challenge_method, scope, state, approved, code, expires_at "
        "FROM oauth_auth_requests WHERE nonce=? AND expires_at>=?",
        (nonce, now),
    ).fetchone()
    if row is None:
        return None
    req = dict(row)
    if req["approved"]:
        return None
    code = create_oauth_code(
        conn,
        client_id=req["client_id"],
        redirect_uri=req["redirect_uri"],
        code_challenge=req["code_challenge"],
        code_challenge_method=req["code_challenge_method"],
        scope=req["scope"],
        account_id=account_id,
    )
    conn.execute(
        "UPDATE oauth_auth_requests SET approved=1, code=?, account_id=? WHERE nonce=?",
        (hash_oauth_secret(code), int(account_id), nonce),
    )
    conn.commit()
    return code


def end_account_oauth_access(conn: sqlite3.Connection, account_id: int) -> int:
    """End each OAuth access of an account after a change of its password (security review AUTH-2): revoke all its tokens (MCP and Mastodon-compatible API), and delete its authorization codes that were not exchanged, its device codes, and its browser transactions. Return the number of revoked token rows."""
    revoked = revoke_account_oauth_grants(conn, account_id)
    for table in ("oauth_codes", "oauth_device_codes", "oauth_pending_requests"):
        if _table_exists(conn, table):
            conn.execute(f"DELETE FROM {table} WHERE account_id=?", (int(account_id),))
    conn.commit()
    return int(revoked)


def revoke_account_oauth_grants(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    grant_id: str | None = None,
    client_id: str | None = None,
) -> int:
    """Revoke one OAuth grant, all grants for a client, or all grants owned by an account."""
    now = time.time()
    if grant_id:
        target = str(grant_id).strip()
        if target.startswith("tok:"):
            rows = conn.execute(
                "SELECT token, token_family_id FROM oauth_tokens WHERE account_id=? AND revoked_at IS NULL",
                (int(account_id),),
            ).fetchall()
            matched_tokens = [str(r["token"]) for r in rows if _token_grant_id(str(r["token"]), r["token_family_id"]) == target]
            if not matched_tokens:
                return 0
            ph = ",".join("?" for _ in matched_tokens)
            cur = conn.execute(
                f"UPDATE oauth_tokens SET revoked_at=? WHERE account_id=? AND token IN ({ph}) AND revoked_at IS NULL",
                (now, int(account_id), *matched_tokens),
            )
            conn.commit()
            return cur.rowcount
        cur = conn.execute(
            "UPDATE oauth_tokens SET revoked_at=? WHERE account_id=? AND token_family_id=? AND revoked_at IS NULL",
            (now, int(account_id), target),
        )
        conn.commit()
        return cur.rowcount
    if client_id:
        cur = conn.execute(
            "UPDATE oauth_tokens SET revoked_at=? WHERE account_id=? AND client_id=? AND revoked_at IS NULL",
            (now, int(account_id), str(client_id).strip()),
        )
        conn.commit()
        return cur.rowcount
    cur = conn.execute(
        "UPDATE oauth_tokens SET revoked_at=? WHERE account_id=? AND revoked_at IS NULL",
        (now, int(account_id)),
    )
    conn.commit()
    return cur.rowcount


# --- API and MCP Persistent Access Tokens (Decoupled File Store) ---


def _data_dir_from_conn(conn: Any) -> Path | None:
    try:
        if conn is not None and hasattr(conn, "execute"):
            cur = conn.execute("PRAGMA database_list")
            row = cur.fetchone()
            if row and len(row) >= 3 and row[2]:
                return Path(row[2]).parent
    except Exception:
        pass
    return None


# 공유 토큰은 16자(약 79bit)이며 비인증 문서 1개에만 제한된다. 프리픽스 입력 편의가
# 필요 없어 전체 일치만 허용한다(전체 UI 세션과 보안 모델이 다름).
_SHARE_TOKEN_LEN = 16


def plausible_share_token(token: str) -> bool:
    """공개 공유 토큰을 DB 조회 전에 정확한 길이와 알파벳으로 거른다."""

    return bool(
        len(token or "") == _SHARE_TOKEN_LEN
        and all(char in _TOKEN_ALPHABET for char in token)
    )


def create_doc_share(conn: sqlite3.Connection, document_id: str, *, kb_id: int = 0) -> str:
    """The share action of a document (PERMALINK_UNIFICATION_DESIGN.md U4): set link access to 1 and return the address token of the document. The token is the one token of the document; a second share returns the same token. Commits."""
    from . import permalinks

    token = permalinks.ensure_document(conn, document_id, kb_id)
    permalinks.set_link_access(conn, "document", document_id, True)
    _sync_published_object(conn, kb_id, document_id)
    conn.commit()
    return token


def stop_doc_share(conn: sqlite3.Connection, document_id: str) -> bool:
    """The stop-sharing action of a document: set link access to 0. The address token stays. Commits."""
    from . import permalinks

    changed = permalinks.set_link_access(conn, "document", document_id, False)
    conn.commit()
    return changed


def resolve_doc_share(conn: sqlite3.Connection, token: str, kb_id: int | None = None) -> str | None:
    """Address token (or an alias of it) to document ID. None for an unknown token, a token of another kind, a document that is gone, or a document outside ``kb_id``. This names the document only: the caller decides the access."""
    from . import permalinks

    found = permalinks.resolve(conn, token or "")
    if found is None or found.kind != "document" or found.gone_at is not None:
        return None
    if kb_id is not None and found.kb_id != kb_id:
        return None
    return found.target


def list_public_sitemap_documents(
    conn: sqlite3.Connection,
    *,
    kb_id: int | None = None,
) -> list[dict[str, Any]]:
    """The documents of the sitemap (not hidden, not pending) with their address tokens. A document without a row in the registry gets one (no change of link access); with a read-only database such a document is not in the result."""
    from . import permalinks

    doc_query = "SELECT d.id, d.kb_id, d.fetched_at, d.published_at, p.token FROM documents d LEFT JOIN permalinks p ON p.kind='document' AND p.target=d.id AND p.alias_of IS NULL WHERE d.hidden = 0 AND coalesce(d.extraction_status, 'extracted') != 'pending'"
    doc_params: list[Any] = []
    if kb_id is not None:
        doc_query += " AND d.kb_id = ?"
        doc_params.append(kb_id)
    doc_query += " ORDER BY d.fetched_at DESC"
    results: list[dict[str, Any]] = []
    made = False
    for d in conn.execute(doc_query, tuple(doc_params)).fetchall():
        token = d["token"]
        if token is None:
            try:
                token = permalinks.ensure_document(conn, str(d["id"]), int(d["kb_id"]))
                made = True
            except sqlite3.OperationalError:
                continue
        results.append({"token": str(token), "document_id": str(d["id"]), "fetched_at": d["fetched_at"], "published_at": d["published_at"]})
    if made:
        conn.commit()
    return results


def resolve_document_targets(
    conn: sqlite3.Connection,
    target: str | None = None,
    *,
    doc_id: str | None = None,
    url: str | None = None,
    canonical_url: str | None = None,
    token: str | None = None,
    pattern: str | None = None,
    limit: int = 50,
    kb_id: int | None = None,
) -> list[dict[str, Any]]:
    """입력값(target, doc_id, url, token, pattern 등)을 4단계 표준에 따라 분석하여 문서 목록을 반환."""
    from urllib.parse import parse_qs, urlsplit
    from ..ingest.normalize import canonicalize_url

    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _add_doc(row: sqlite3.Row | dict[str, Any], matched_by: str, is_from_share_token: bool = False) -> None:
        d = dict(row) if not isinstance(row, dict) else row
        did = d["id"]
        if did not in seen_ids:
            seen_ids.add(did)
            results.append({
                "id": did,
                "kb_id": d.get("kb_id", 0),
                "url": d.get("url"),
                "canonical_url": d.get("canonical_url"),
                "title": d.get("title"),
                "content_hash": d.get("content_hash"),
                "fetched_at": d.get("fetched_at"),
                "matched_by": matched_by,
                "is_from_share_token": is_from_share_token,
            })

    # 1. 명시적 doc_id
    if doc_id:
        q = "SELECT id, kb_id, url, canonical_url, title, content_hash, fetched_at FROM documents WHERE id=?"
        params: list[Any] = [doc_id]
        if kb_id is not None:
            q += " AND kb_id=?"
            params.append(kb_id)
        row = conn.execute(q, tuple(params)).fetchone()
        if row:
            _add_doc(row, matched_by="doc_id")

    # 2. 명시적 token
    if token:
        shared_id = resolve_doc_share(conn, token, kb_id=kb_id)
        if shared_id:
            q = "SELECT id, kb_id, url, canonical_url, title, content_hash, fetched_at FROM documents WHERE id=?"
            params = [shared_id]
            if kb_id is not None:
                q += " AND kb_id=?"
                params.append(kb_id)
            row = conn.execute(q, tuple(params)).fetchone()
            if row:
                _add_doc(row, matched_by="token", is_from_share_token=True)

    # 3. 명시적 url / canonical_url
    if url:
        c_url = canonicalize_url(url)
        q = "SELECT id, kb_id, url, canonical_url, title, content_hash, fetched_at FROM documents WHERE (url=? OR canonical_url=?)"
        params = [url, c_url]
        if kb_id is not None:
            q += " AND kb_id=?"
            params.append(kb_id)
        rows = conn.execute(q, tuple(params)).fetchall()
        for r in rows:
            _add_doc(r, matched_by="url")

    if canonical_url:
        q = "SELECT id, kb_id, url, canonical_url, title, content_hash, fetched_at FROM documents WHERE canonical_url=?"
        params = [canonical_url]
        if kb_id is not None:
            q += " AND kb_id=?"
            params.append(kb_id)
        rows = conn.execute(q, tuple(params)).fetchall()
        for r in rows:
            _add_doc(r, matched_by="canonical_url")

    # 4. 명시적 pattern
    if pattern:
        patt = f"%{pattern}%"
        q = "SELECT id, kb_id, url, canonical_url, title, content_hash, fetched_at FROM documents WHERE (id LIKE ? OR url LIKE ? OR canonical_url LIKE ? OR title LIKE ?)"
        params = [patt, patt, patt, patt]
        if kb_id is not None:
            q += " AND kb_id=?"
            params.append(kb_id)
        q += " LIMIT ?"
        params.append(limit)
        rows = conn.execute(q, tuple(params)).fetchall()
        for r in rows:
            _add_doc(r, matched_by="pattern")

    # 5. 스마트 단일 입력 (target) 해석 (4단계 우선순위)
    if target and not results:
        raw_target = target.strip()

        # 5-1. 정확한 ID 일치
        q = "SELECT id, kb_id, url, canonical_url, title, content_hash, fetched_at FROM documents WHERE id=?"
        params = [raw_target]
        if kb_id is not None:
            q += " AND kb_id=?"
            params.append(kb_id)
        row = conn.execute(q, tuple(params)).fetchone()
        if row:
            _add_doc(row, matched_by="id")
            return results

        # 5-2. 공유 링크 (?s=token) 또는 16자리 공유 토큰
        resolved_token = None
        from .permalinks import PERMALINK_PATH_PREFIX

        if PERMALINK_PATH_PREFIX in raw_target:
            # A permalink (PERMALINK_UNIFICATION_DESIGN.md U12): the segment after the prefix is the address token.
            resolved_token = raw_target.split(PERMALINK_PATH_PREFIX, 1)[1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        elif "?" in raw_target:
            parsed = urlsplit(raw_target)
            qs = parse_qs(parsed.query)
            if "s" in qs and qs["s"]:
                resolved_token = qs["s"][0]
        elif raw_target.startswith("?s="):
            resolved_token = raw_target[3:]
        elif plausible_share_token(raw_target):
            resolved_token = raw_target

        if resolved_token:
            shared_id = resolve_doc_share(conn, resolved_token, kb_id=kb_id)
            if shared_id:
                q = "SELECT id, kb_id, url, canonical_url, title, content_hash, fetched_at FROM documents WHERE id=?"
                params = [shared_id]
                if kb_id is not None:
                    q += " AND kb_id=?"
                    params.append(kb_id)
                row = conn.execute(q, tuple(params)).fetchone()
                if row:
                    _add_doc(row, matched_by="share_token", is_from_share_token=True)
                    return results

        # 5-3. URL 및 Canonical URL 일치
        test_url = raw_target if raw_target.startswith(("http://", "https://")) else f"https://{raw_target}"
        c_url = canonicalize_url(test_url)
        c_raw = canonicalize_url(raw_target)

        q = """
            SELECT id, kb_id, url, canonical_url, title, content_hash, fetched_at
            FROM documents
            WHERE (url = ? OR canonical_url = ? OR url = ? OR canonical_url = ? OR url = ? OR canonical_url = ?)
        """
        params = [raw_target, raw_target, test_url, c_url, test_url.replace("https://", "http://"), c_raw]
        if kb_id is not None:
            q += " AND kb_id = ?"
            params.append(kb_id)
        rows = conn.execute(q, tuple(params)).fetchall()
        for r in rows:
            _add_doc(r, matched_by="url")

        if results:
            return results

        # 5-4. 제목 / URL 부분 검색 (Fallback)
        patt = f"%{raw_target}%"
        q = """
            SELECT id, kb_id, url, canonical_url, title, content_hash, fetched_at
            FROM documents
            WHERE (title LIKE ? OR url LIKE ? OR canonical_url LIKE ? OR id LIKE ?)
        """
        params = [patt, patt, patt, patt]
        if kb_id is not None:
            q += " AND kb_id = ?"
            params.append(kb_id)
        q += " ORDER BY fetched_at DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(q, tuple(params)).fetchall()
        for r in rows:
            _add_doc(r, matched_by="pattern")

    return results


def resolve_single_document_target(
    conn: sqlite3.Connection,
    target: str | None = None,
    *,
    doc_id: str | None = None,
    url: str | None = None,
    token: str | None = None,
    kb_id: int | None = None,
) -> dict[str, Any] | None:
    """단일 문서를 요구하는 명령어에서 안전하게 1건을 식별. 다건 매칭 시 ValueError 발생."""
    targets = resolve_document_targets(conn, target, doc_id=doc_id, url=url, token=token, limit=5, kb_id=kb_id)
    if not targets:
        return None
    if len(targets) == 1:
        return targets[0]

    # 정확 일치(id 또는 token)가 1건만 있다면 그것을 우선
    exact = [t for t in targets if t["matched_by"] in ("id", "doc_id", "token", "share_token")]
    if len(exact) == 1:
        return exact[0]

    matched_summary = ", ".join(f"[{t['id'][:8]}] {t.get('title') or t.get('url') or ''}" for t in targets[:3])
    raise ValueError(
        f"입력값 '{target or doc_id or url}'에 여러 문서({len(targets)}건)가 일치합니다 ({matched_summary}...). "
        "정확한 문서 ID 또는 전체 URL을 입력해 주십시오."
    )


def latest_extraction_model(conn: sqlite3.Connection, document_id: str, kb_id: int | None = None) -> tuple[str | None, str | None]:
    """The provider and the model of the latest extraction of a document (``extractions.provider``, ``extractions.model``). A document without an extraction row gives ``(None, None)``."""
    if kb_id is not None:
        row = conn.execute("SELECT provider, model FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", (document_id, kb_id)).fetchone()
    else:
        row = conn.execute("SELECT provider, model FROM extractions WHERE document_id=? ORDER BY id DESC LIMIT 1", (document_id,)).fetchone()
    if row is None:
        return None, None
    provider = row["provider"] or None
    model = row["model"] or None
    if provider in ("agent_plugin", "agent_client") and model:
        clean_model = str(model).strip()
        if clean_model.startswith("claire_mcp_") or clean_model.lower() in ("agent_plugin", "agent_client"):
            model = None
    return provider, model


def latest_extraction_summary(conn: sqlite3.Connection, document_id: str, *, kb_id: KbScope) -> str | None:
    """문서의 최신 추출 결과에서 summary 를 꺼낸다(documents 엔 summary 컬럼이 없고 extractions.raw_response = ExtractionResult JSON 에 들어있다). 노드 상세 패널용."""
    kb = _kb_scope(kb_id)
    from ..extract.prompts import clean_plain_summary

    if kb is not None:
        row = conn.execute(
            "SELECT raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1",
            (document_id, kb),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT raw_response FROM extractions WHERE document_id=? ORDER BY id DESC LIMIT 1",
            (document_id,),
        ).fetchone()
    summary = None
    key_claims = None
    if row and row["raw_response"]:
        raw_val = row["raw_response"].strip()
        try:
            parsed = json.loads(raw_val)
            if isinstance(parsed, dict):
                summary = parsed.get("summary")
                key_claims = parsed.get("key_claims")
            elif isinstance(parsed, str) and parsed.strip():
                summary = parsed
        except (ValueError, AttributeError):
            if raw_val and not raw_val.startswith("{") and not raw_val.startswith("["):
                summary = raw_val
            else:
                summary = None
                key_claims = None
    if summary and isinstance(summary, str) and summary.strip():
        cleaned = clean_plain_summary(summary)
        if cleaned:
            return cleaned

    return None


def mark_document_detail_changed(conn: sqlite3.Connection, document_id: str, *, kb_id: int) -> None:
    """The side effects of a new body of a document: its presentations become stale, and a published object compares its content again. The caller commits. The agent path calls it after its guarded UPDATE of the body (EXTRACTION_PATH_PARITY_DESIGN.md `D23`); ``set_document_detail`` calls it after its UPDATE."""
    conn.execute("UPDATE document_presentations SET status='stale', updated_at=strftime('%s', 'now') WHERE document_id=? AND kb_id=?", (document_id, kb_id))
    # The title of the body is the first line of a published object (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV5).
    _sync_published_object(conn, kb_id, document_id)


_UNSET: Any = object()


def set_document_summary_lang(
    conn: sqlite3.Connection,
    document_id: str,
    summary_lang: str | None,
    *,
    kb_id: int | None = None,
    commit: bool = True,
) -> None:
    """Persist ``documents.summary_lang`` (nullable BCP-47 tag) without altering ``documents.lang`` or ``detail_lang``."""
    from ..translation.detect import normalize_bcp47

    val = normalize_bcp47(summary_lang) if summary_lang else None
    if kb_id is not None:
        conn.execute("UPDATE documents SET summary_lang=? WHERE id=? AND kb_id=?", (val, document_id, kb_id))
    else:
        conn.execute("UPDATE documents SET summary_lang=? WHERE id=?", (val, document_id))
    if commit:
        conn.commit()


def set_document_detail(
    conn: sqlite3.Connection,
    document_id: str,
    detail: str,
    format: str = "adoc",
    html: str | None = None,
    kb_id: int | None = None,
    detail_lang: Any = _UNSET,
) -> None:
    """문서의 가독 렌더(detail), 포맷(detail_format), 사전 컴파일 HTML(detail_html)을 저장."""
    from ..extract.prompts import remove_leading_original_link
    from ..translation.detect import detect_language, normalize_bcp47

    # RD25: AsciiDoc is the only body format. ``format`` is accepted for call compatibility.
    fmt = "adoc"

    detail = remove_leading_original_link(detail)
    if html is None and detail:
        from ..core.ports import get_document_renderer

        html_content = get_document_renderer().render_to_html(detail, format=fmt)
    else:
        html_content = html or ""

    if detail_lang is _UNSET:
        resolved_detail_lang = detect_language(detail, format=fmt) if detail else None
    else:
        resolved_detail_lang = normalize_bcp47(detail_lang) if detail_lang else None

    if kb_id is not None:
        conn.execute(
            "UPDATE documents SET detail=?, detail_format=?, detail_html=?, detail_lang=? WHERE id=? AND kb_id=?",
            (detail, fmt, html_content, resolved_detail_lang, document_id, kb_id),
        )
        mark_document_detail_changed(conn, document_id, kb_id=kb_id)
    else:
        conn.execute(
            "UPDATE documents SET detail=?, detail_format=?, detail_html=?, detail_lang=? WHERE id=?",
            (detail, fmt, html_content, resolved_detail_lang, document_id),
        )
        conn.execute(
            "UPDATE document_presentations SET status='stale', updated_at=strftime('%s', 'now') WHERE document_id=?",
            (document_id,),
        )
    conn.commit()


def get_document_presentation(conn: sqlite3.Connection, document_id: str, *, kb_id: int) -> dict | None:
    """문서의 프레젠테이션 메타데이터를 반환. 없으면 None. The row of another knowledge base is not returned."""
    query = """
        SELECT document_id, content_hash, adoc_hash, cache_key, theme, transition, slide_count,
               file_path, file_size, status, error_message, presentation_adoc,
               authoring_provider, authoring_model, prompt_version,
               compose_duration_ms, compile_duration_ms,
               created_at, updated_at
        FROM document_presentations
        WHERE document_id = ? AND kb_id = ?
    """
    row = conn.execute(query, (document_id, int(kb_id))).fetchone()
    if row is None:
        return None
    return dict(row)


def get_presentation_adoc(conn: sqlite3.Connection, document_id: str, *, kb_id: int) -> str | None:
    """문서의 프레젠테이션 AsciiDoc 소스코드 반환. 없으면 None. The row of another knowledge base is not returned."""
    row = conn.execute("SELECT presentation_adoc FROM document_presentations WHERE document_id = ? AND kb_id = ?", (document_id, int(kb_id))).fetchone()
    if row is None or not row["presentation_adoc"]:
        return None
    return str(row["presentation_adoc"])


def save_presentation_adoc(
    conn: sqlite3.Connection,
    document_id: str,
    presentation_adoc: str,
    *,
    content_hash: str,
    adoc_hash: str,
    authoring_provider: str | None = None,
    authoring_model: str | None = None,
    prompt_version: str = "pres-v2",
    compose_duration_ms: int = 0,
    slide_count: int = 0,
    theme: str = "night",
    transition: str = "slide",
    cache_key: str = "",
    file_path: str = "",
    status: str = "authored",
    kb_id: int,
) -> None:
    """LLM이 저작한 프레젠테이션 AsciiDoc 원문 및 메타데이터를 저장하거나 갱신."""
    now = time.time()
    conn.execute(
        """
        INSERT INTO document_presentations (
            document_id, kb_id, content_hash, adoc_hash, cache_key, theme, transition, slide_count,
            file_path, file_size, status, presentation_adoc,
            authoring_provider, authoring_model, prompt_version,
            compose_duration_ms, compile_duration_ms,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(document_id, kb_id) DO UPDATE SET
            content_hash = excluded.content_hash,
            adoc_hash = excluded.adoc_hash,
            cache_key = excluded.cache_key,
            theme = excluded.theme,
            transition = excluded.transition,
            slide_count = excluded.slide_count,
            file_path = excluded.file_path,
            status = excluded.status,
            presentation_adoc = excluded.presentation_adoc,
            authoring_provider = excluded.authoring_provider,
            authoring_model = excluded.authoring_model,
            prompt_version = excluded.prompt_version,
            compose_duration_ms = excluded.compose_duration_ms,
            updated_at = excluded.updated_at
        """,
        (
            document_id, kb_id, content_hash, adoc_hash, cache_key, theme, transition, slide_count,
            file_path, 0, status, presentation_adoc,
            authoring_provider, authoring_model, prompt_version,
            compose_duration_ms, 0,
            now, now,
        ),
    )
    conn.commit()


def save_document_presentation(
    conn: sqlite3.Connection,
    document_id: str,
    content_hash: str,
    cache_key: str,
    file_path: str,
    file_size: int,
    theme: str = "night",
    transition: str = "slide",
    slide_count: int = 0,
    status: str = "ready",
    error_message: str | None = None,
    presentation_adoc: str | None = None,
    adoc_hash: str | None = None,
    authoring_provider: str | None = None,
    authoring_model: str | None = None,
    prompt_version: str = "pres-v2",
    compose_duration_ms: int = 0,
    compile_duration_ms: int = 0,
    *,
    kb_id: int,
) -> None:
    """프레젠테이션 메타데이터를 저장하거나 갱신."""
    now = time.time()
    conn.execute(
        """
        INSERT INTO document_presentations (
            document_id, kb_id, content_hash, adoc_hash, cache_key, theme, transition, slide_count,
            file_path, file_size, status, error_message, presentation_adoc,
            authoring_provider, authoring_model, prompt_version,
            compose_duration_ms, compile_duration_ms,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(document_id, kb_id) DO UPDATE SET
            content_hash = excluded.content_hash,
            adoc_hash = COALESCE(excluded.adoc_hash, document_presentations.adoc_hash),
            cache_key = excluded.cache_key,
            theme = excluded.theme,
            transition = excluded.transition,
            slide_count = excluded.slide_count,
            file_path = excluded.file_path,
            file_size = excluded.file_size,
            status = excluded.status,
            error_message = excluded.error_message,
            presentation_adoc = COALESCE(excluded.presentation_adoc, document_presentations.presentation_adoc),
            authoring_provider = COALESCE(excluded.authoring_provider, document_presentations.authoring_provider),
            authoring_model = COALESCE(excluded.authoring_model, document_presentations.authoring_model),
            prompt_version = COALESCE(excluded.prompt_version, document_presentations.prompt_version),
            compose_duration_ms = CASE WHEN excluded.compose_duration_ms > 0 THEN excluded.compose_duration_ms ELSE document_presentations.compose_duration_ms END,
            compile_duration_ms = excluded.compile_duration_ms,
            updated_at = excluded.updated_at
        """,
        (
            document_id, kb_id, content_hash, adoc_hash, cache_key, theme, transition, slide_count,
            file_path, file_size, status, error_message, presentation_adoc,
            authoring_provider, authoring_model, prompt_version,
            compose_duration_ms, compile_duration_ms,
            now, now,
        ),
    )
    conn.commit()


def update_document_presentation_status(
    conn: sqlite3.Connection,
    document_id: str,
    status: str,
    error_message: str | None = None,
    *,
    kb_id: int,
) -> None:
    """프레젠테이션 컴파일 상태만 갱신. Only the row of ``kb_id`` changes."""
    now = time.time()
    conn.execute(
        """
        UPDATE document_presentations
        SET status = ?, error_message = ?, updated_at = ?
        WHERE document_id = ? AND kb_id = ?
        """,
        (status, error_message, now, document_id, int(kb_id)),
    )
    conn.commit()


def invalidate_document_presentation(conn: sqlite3.Connection, document_id: str, kb_id: int | None = None) -> bool:
    """문서의 프레젠테이션 상태를 'stale'로 변경."""
    now = time.time()
    where = "WHERE document_id = ? AND status != 'stale'"
    params: list[Any] = [now, document_id]
    if kb_id is not None:
        where += " AND kb_id = ?"
        params.append(kb_id)
    cur = conn.execute(
        f"""
        UPDATE document_presentations
        SET status = 'stale', updated_at = ?
        {where}
        """,
        tuple(params),
    )
    conn.commit()
    return cur.rowcount > 0


def delete_document_presentation(conn: sqlite3.Connection, document_id: str, kb_id: int | None = None) -> bool:
    """문서의 프레젠테이션 레코드 삭제."""
    where = "WHERE document_id = ?"
    params: list[Any] = [document_id]
    if kb_id is not None:
        where += " AND kb_id = ?"
        params.append(kb_id)
    cur = conn.execute(
        f"DELETE FROM document_presentations {where}",
        tuple(params),
    )
    conn.commit()
    return cur.rowcount > 0


def get_document_detail(conn: sqlite3.Connection, document_id: str, kb_id: int | None = None) -> str | None:
    """문서의 detail(가독 렌더 원본 텍스트). 없으면 None."""
    query = "SELECT detail FROM documents WHERE id=?"
    params: list[Any] = [document_id]
    if kb_id is not None:
        query += " AND kb_id=?"
        params.append(kb_id)
    row = conn.execute(query, tuple(params)).fetchone()
    return (row["detail"] if row else None) or None


def get_document_detail_format(conn: sqlite3.Connection, document_id: str, kb_id: int | None = None) -> str:
    """문서의 detail_format. 값이 없으면 'adoc'(RD25: 본문 형식은 AsciiDoc 하나다)."""
    query = "SELECT detail_format FROM documents WHERE id=?"
    params: list[Any] = [document_id]
    if kb_id is not None:
        query += " AND kb_id=?"
        params.append(kb_id)
    row = conn.execute(query, tuple(params)).fetchone()
    return (row["detail_format"] if row and row["detail_format"] else "adoc")


def get_document_detail_html(conn: sqlite3.Connection, document_id: str, kb_id: int | None = None) -> str | None:
    """문서의 detail_html(AOT 사전 컴파일된 HTML). 없으면 detail 로부터 실시간 생성 및 캐싱."""
    query = "SELECT detail, detail_format, detail_html FROM documents WHERE id=?"
    params: list[Any] = [document_id]
    if kb_id is not None:
        query += " AND kb_id=?"
        params.append(kb_id)
    row = conn.execute(query, tuple(params)).fetchone()
    if not row:
        return None
    if row["detail_html"]:
        return row["detail_html"]
    if row["detail"] and row["detail"].strip():
        from ..core.ports import get_document_renderer

        fmt = row["detail_format"] or "adoc"
        rendered = get_document_renderer().render_to_html(row["detail"], format=fmt)
        if rendered:
            try:
                upd_query = "UPDATE documents SET detail_html=? WHERE id=?"
                upd_params: list[Any] = [rendered, document_id]
                if kb_id is not None:
                    upd_query += " AND kb_id=?"
                    upd_params.append(kb_id)
                conn.execute(upd_query, tuple(upd_params))
                conn.commit()
            except Exception:  # noqa: BLE001
                pass
            return rendered
    return None


def recompile_all_detail_html(conn: sqlite3.Connection, doc_id: str | None = None, kb_id: int | None = None) -> int:
    """모든 문서(또는 지정된 doc_id)의 detail_html을 현재 AOT 렌더러로 재컴파일하여 DB에 갱신."""
    from ..core.ports import get_document_renderer
    from ..extract.prompts import remove_leading_original_link

    render_to_html = get_document_renderer().render_to_html

    query = "SELECT id, detail, detail_format FROM documents WHERE detail IS NOT NULL AND trim(detail) != ''"
    params: list[Any] = []
    if doc_id:
        query += " AND id=?"
        params.append(doc_id)
    if kb_id is not None:
        query += " AND kb_id=?"
        params.append(kb_id)
    rows = conn.execute(query, tuple(params)).fetchall()
    count = 0
    for r in rows:
        fmt = r["detail_format"] or "adoc"
        detail = remove_leading_original_link(r["detail"])
        html_out = render_to_html(detail, format=fmt)
        upd = "UPDATE documents SET detail=?, detail_html=? WHERE id=?"
        upd_params: list[Any] = [detail, html_out, r["id"]]
        if kb_id is not None:
            upd += " AND kb_id=?"
            upd_params.append(kb_id)
        conn.execute(upd, tuple(upd_params))
        count += 1
    conn.commit()
    return count


def documents_missing_detail(conn: sqlite3.Connection, limit: int = 0, kb_id: int | None = None) -> list[str]:
    """detail 이 비어있는 문서 id(최신순). 백필 대상."""
    q = "SELECT id FROM documents WHERE (detail IS NULL OR detail='') AND coalesce(extraction_status, 'extracted') != 'pending'"
    params: list[Any] = []
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    q += " ORDER BY fetched_at DESC"
    if limit:
        q += f" LIMIT {int(limit)}"
    return [r["id"] for r in conn.execute(q, tuple(params)).fetchall()]


def documents_needing_detail_format(
    conn: sqlite3.Connection,
    target_format: str,
    limit: int = 0,
    kb_id: int | None = None,
) -> list[str]:
    """목표 포맷(target_format)으로 detail 생성이 필요한 문서 id(최신순).

    1) detail 이 비어있거나 NULL인 문서 2) detail 은 있으나 detail_format 이 target_format 과 다른 문서 (이미 target_format 으로 일치하는 문서는 제외)
    """
    # RD23: the only target format is adoc.
    fmt = "adoc"
    q = (
        "SELECT id FROM documents WHERE (detail IS NULL OR trim(detail)='' "
        "OR lower(coalesce(detail_format, 'adoc')) != ?) AND coalesce(extraction_status, 'extracted') != 'pending'"
    )
    params: list[Any] = [fmt]
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    q += " ORDER BY fetched_at DESC"
    if limit:
        q += f" LIMIT {int(limit)}"
    return [r["id"] for r in conn.execute(q, tuple(params)).fetchall()]


def documents_with_tables(
    conn: sqlite3.Connection,
    limit: int = 0,
    check_detail: bool = True,
    kb_id: int | None = None,
) -> list[dict[str, Any]]:
    """raw_text 또는 detail 에 표(Table)가 포함된 문서 목록을 반환.

    반환: list of {id, title, canonical_url, raw_tables_count, detail_tables_count, total_tables, table_preview}
    """
    from ..extract.table_budget import extract_tables_from_text

    # SQLite LIKE 1차 프리필터 (빠른 스캔 축약)
    q = """
        SELECT id, title, canonical_url, raw_text, detail, fetched_at
        FROM documents
        WHERE ((raw_text LIKE '%|%' OR raw_text LIKE '%<table%')
           OR (detail LIKE '%|%' OR detail LIKE '%<table%'))
    """
    params: list[Any] = []
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    q += " ORDER BY fetched_at DESC"
    rows = conn.execute(q, tuple(params)).fetchall()

    results: list[dict[str, Any]] = []
    for r in rows:
        raw_text = r["raw_text"] or ""
        detail_text = (r["detail"] or "") if check_detail else ""
        _, raw_tables = extract_tables_from_text(raw_text)
        _, detail_tables = extract_tables_from_text(detail_text) if check_detail else (detail_text, [])

        total_tables = len(raw_tables) + len(detail_tables)
        if total_tables > 0:
            preview = ""
            if raw_tables:
                preview = raw_tables[0].strip()[:200]
            elif detail_tables:
                preview = detail_tables[0].strip()[:200]
            results.append({
                "id": r["id"],
                "title": r["title"] or "(제목 없음)",
                "canonical_url": r["canonical_url"],
                "raw_tables_count": len(raw_tables),
                "detail_tables_count": len(detail_tables),
                "total_tables": total_tables,
                "table_preview": preview,
            })
            if limit and len(results) >= limit:
                break
    return results


def get_format_status(
    conn: sqlite3.Connection,
    configured_format: str,
    *,
    sample_limit: int = 10,
    kb_id: int | None = None,
) -> dict[str, Any]:
    """DB 내 문서들의 포맷 상태(총 문서, 포맷 일치, 포맷 불일치, detail 누락)를 상세 진단."""
    # RD23: the only target format is adoc.
    target = "adoc"

    where_base = ""
    params_base: list[Any] = []
    if kb_id is not None:
        where_base = "WHERE kb_id=?"
        params_base = [kb_id]

    row_total_docs = conn.execute(f"SELECT COUNT(*) as c FROM documents {where_base}", tuple(params_base)).fetchone()
    total_docs = row_total_docs["c"] if row_total_docs else 0

    q_match = "SELECT COUNT(*) as c FROM documents WHERE detail IS NOT NULL AND trim(detail) != '' AND lower(coalesce(detail_format, 'adoc')) = ?"
    p_match: list[Any] = [target]
    if kb_id is not None:
        q_match += " AND kb_id=?"
        p_match.append(kb_id)
    row_matching = conn.execute(q_match, tuple(p_match)).fetchone()
    matching_docs = row_matching["c"] if row_matching else 0

    q_mismatch = "SELECT COUNT(*) as c FROM documents WHERE detail IS NOT NULL AND trim(detail) != '' AND lower(coalesce(detail_format, 'adoc')) != ?"
    p_mismatch: list[Any] = [target]
    if kb_id is not None:
        q_mismatch += " AND kb_id=?"
        p_mismatch.append(kb_id)
    row_mismatched = conn.execute(q_mismatch, tuple(p_mismatch)).fetchone()
    mismatched_docs = row_mismatched["c"] if row_mismatched else 0

    q_miss = "SELECT COUNT(*) as c FROM documents WHERE detail IS NULL OR trim(detail) = ''"
    p_miss: list[Any] = []
    if kb_id is not None:
        q_miss += " AND kb_id=?"
        p_miss.append(kb_id)
    row_missing = conn.execute(q_miss, tuple(p_miss)).fetchone()
    missing_detail_docs = row_missing["c"] if row_missing else 0

    total_with_detail = matching_docs + mismatched_docs
    target_docs = mismatched_docs + missing_detail_docs

    missing_docs_sample: list[dict[str, Any]] = []
    if missing_detail_docs > 0 and sample_limit > 0:
        q_samp = "SELECT id, title, url, source_type, fetched_at FROM documents WHERE (detail IS NULL OR trim(detail) = '')"
        p_samp: list[Any] = []
        if kb_id is not None:
            q_samp += " AND kb_id=?"
            p_samp.append(kb_id)
        q_samp += " ORDER BY fetched_at DESC, id DESC LIMIT ?"
        p_samp.append(sample_limit)
        rows = conn.execute(q_samp, tuple(p_samp)).fetchall()
        missing_docs_sample = [dict(r) for r in rows]

    mismatched_docs_sample: list[dict[str, Any]] = []
    if mismatched_docs > 0 and sample_limit > 0:
        q_samp = "SELECT id, title, url, coalesce(detail_format, 'adoc') AS detail_format, source_type, fetched_at FROM documents WHERE detail IS NOT NULL AND trim(detail) != '' AND lower(coalesce(detail_format, 'adoc')) != ?"
        p_samp = [target]
        if kb_id is not None:
            q_samp += " AND kb_id=?"
            p_samp.append(kb_id)
        q_samp += " ORDER BY fetched_at DESC, id DESC LIMIT ?"
        p_samp.append(sample_limit)
        rows = conn.execute(q_samp, tuple(p_samp)).fetchall()
        mismatched_docs_sample = [dict(r) for r in rows]

    return {
        "configured": target,
        "target_format": target,
        "total_docs": total_docs,
        "total_with_detail": total_with_detail,
        "matching_docs": matching_docs,
        "mismatched": mismatched_docs,
        "mismatched_docs": mismatched_docs,
        "missing_detail_docs": missing_detail_docs,
        "target_docs": target_docs,
        "needs_migration": (target_docs > 0),
        "missing_docs_sample": missing_docs_sample,
        "mismatched_docs_sample": mismatched_docs_sample,
    }


def check_format_mismatch(
    conn: sqlite3.Connection,
    configured_format: str,
    *,
    sample_limit: int = 10,
    kb_id: int | None = None,
) -> dict[str, Any]:
    """설정된 포맷(Settings.render_format)과 DB에 저장된 detail 포맷 불일치 여부를 진단."""
    return get_format_status(conn, configured_format, sample_limit=sample_limit, kb_id=kb_id)


# --- refresh queue (복원 메커니즘) ---

def enqueue_refresh(
    conn: sqlite3.Connection, *, document_id: str | None, payload: str, reason: str,
    kb_id: int = 0,
) -> bool:
    """갱신 대기열에 등록. document_id 중복이면 pending 으로 되살린다. 신규면 True."""
    now = time.time()
    if document_id:
        row = conn.execute(
            "SELECT id FROM refresh_queue WHERE document_id=? AND kb_id=?", (document_id, kb_id)
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE refresh_queue SET status='pending', payload=?, reason=?, "
                "updated_at=? WHERE document_id=? AND kb_id=?",
                (payload, reason, now, document_id, kb_id),
            )
            conn.commit()
            return False
    conn.execute(
        "INSERT INTO refresh_queue(kb_id,document_id,payload,reason,status,created_at,updated_at)"
        " VALUES (?,?,?,?, 'pending', ?, ?)",
        (kb_id, document_id, payload, reason, now, now),
    )
    conn.commit()
    return True


def pending_refresh(conn: sqlite3.Connection, limit: int = 0, kb_id: int | None = None) -> list[sqlite3.Row]:
    q = "SELECT * FROM refresh_queue WHERE status='pending'" + _NOT_SHARED_KB
    params: list[Any] = []
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    q += " ORDER BY id"
    if limit:
        q += f" LIMIT {int(limit)}"
    return conn.execute(q, tuple(params)).fetchall()


def update_refresh(
    conn: sqlite3.Connection, rid: int, *, status: str, error: str | None = None,
    kb_id: int | None = None,
) -> None:
    where = "WHERE id=?"
    params: list[Any] = [status, error, time.time(), time.time(), rid]
    if kb_id is not None:
        where += " AND kb_id=?"
        params.append(kb_id)
    conn.execute(
        f"UPDATE refresh_queue SET status=?, error=?, attempts=attempts+1, "
        f"last_attempt=?, updated_at=? {where}",
        tuple(params),
    )
    conn.commit()


def refresh_status_counts(conn: sqlite3.Connection, kb_id: int | None = None) -> dict[str, int]:
    if kb_id is not None:
        rows = conn.execute(
            "SELECT status, COUNT(*) n FROM refresh_queue WHERE kb_id=? GROUP BY status", (kb_id,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT status, COUNT(*) n FROM refresh_queue GROUP BY status"
        ).fetchall()
    return {r["status"]: r["n"] for r in rows}


# --- 자동 확장 큐 (expand_queue) — refresh_queue 와 동일 패턴 ---

def enqueue_expand(conn: sqlite3.Connection, document_id: str, kb_id: int = 0) -> bool:
    """문서를 링크 확장 대기열에 등록. 이미 있으면 pending 으로 되살린다(중복 무해). 신규면 True."""
    now = time.time()
    row = conn.execute(
        "SELECT id FROM expand_queue WHERE document_id=? AND kb_id=?", (document_id, kb_id)
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE expand_queue SET status='pending', updated_at=? WHERE document_id=? AND kb_id=?",
            (now, document_id, kb_id),
        )
        conn.commit()
        return False
    conn.execute(
        "INSERT INTO expand_queue(kb_id,document_id,status,created_at,updated_at)"
        " VALUES (?,?, 'pending', ?, ?)",
        (kb_id, document_id, now, now),
    )
    conn.commit()
    return True


def pending_expand(conn: sqlite3.Connection, limit: int = 0, kb_id: int | None = None) -> list[sqlite3.Row]:
    q = "SELECT * FROM expand_queue WHERE status='pending'" + _NOT_SHARED_KB
    params: list[Any] = []
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    q += " ORDER BY id"
    if limit:
        q += f" LIMIT {int(limit)}"
    return conn.execute(q, tuple(params)).fetchall()


def update_expand(
    conn: sqlite3.Connection, eid: int, *, status: str,
    error: str | None = None, result: str | None = None,
    kb_id: int | None = None,
) -> None:
    where = "WHERE id=?"
    params: list[Any] = [status, error, result, time.time(), time.time(), eid]
    if kb_id is not None:
        where += " AND kb_id=?"
        params.append(kb_id)
    conn.execute(
        f"UPDATE expand_queue SET status=?, error=?, result=?, attempts=attempts+1, "
        f"last_attempt=?, updated_at=? {where}",
        tuple(params),
    )
    conn.commit()


def record_same_subject_shadow(
    conn: sqlite3.Connection, *, kb_id: int, parent_document_id: str, child_url: str,
    child_document_id: str | None, same_subject: bool, relevance: float, quality: float,
    interpretation: str = "", reason: str = "",
) -> int:
    """Record one shadow judgement of the same-subject source merge (mode "shadow"). Returns the row id."""
    cur = conn.execute(
        "INSERT INTO same_subject_shadow(kb_id, parent_document_id, child_url, child_document_id, same_subject,"
        " relevance, quality, interpretation, reason, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (kb_id, parent_document_id, child_url, child_document_id, 1 if same_subject else 0,
         relevance, quality, interpretation, reason, time.time()),
    )
    conn.commit()
    return int(cur.lastrowid)


SAME_SUBJECT_VERDICTS = ("same", "different")


def _shadow_scope(kb_id: int | None, account_id: int | None, prefix: str = "") -> tuple[list[str], list[Any]]:
    """The WHERE parts for the shadow records of one knowledge base and/or of the knowledge bases of one account (a knowledge base without an owner belongs to the admin account)."""
    where: list[str] = []
    params: list[Any] = []
    if kb_id is not None:
        where.append(f"{prefix}kb_id=?")
        params.append(kb_id)
    if account_id is not None:
        where.append(f"{prefix}kb_id IN (SELECT id FROM knowledge_bases WHERE COALESCE(account_id, {ADMIN_ACCOUNT_ID}) = ?)")
        params.append(account_id)
    return where, params


def list_same_subject_shadow(
    conn: sqlite3.Connection, *, kb_id: int | None = None, account_id: int | None = None,
    limit: int = 0, pending: bool = False,
) -> list[sqlite3.Row]:
    """The shadow records with the titles and URLs of the parent and the child, the newest first. ``kb_id``/``account_id`` None: no limit. ``pending``: only records without a verdict."""
    q = (
        "SELECT s.*, p.title AS parent_title, p.url AS parent_url, c.title AS child_title FROM same_subject_shadow s"
        " LEFT JOIN documents p ON p.id = s.parent_document_id"
        " LEFT JOIN documents c ON c.id = s.child_document_id"
    )
    where, params = _shadow_scope(kb_id, account_id, "s.")
    if pending:
        where.append("s.verdict IS NULL")
    if where:
        q += " WHERE " + " AND ".join(where)
    q += " ORDER BY s.created_at DESC, s.id DESC"
    if limit:
        q += f" LIMIT {int(limit)}"
    return conn.execute(q, tuple(params)).fetchall()


def set_same_subject_verdict(
    conn: sqlite3.Connection, record_id: int, verdict: str | None, *, verdict_by: int,
    note: str = "", account_id: int | None = None,
) -> bool:
    """Set the human verdict of a shadow record: ``"same"``, ``"different"``, or None (remove the verdict). Only the WebUI calls this: a verdict is the decision of a person. ``account_id``: the record must be in a knowledge base of this account. Returns False when no such record exists. A value that is not valid raises ``ValueError``."""
    if verdict is not None and verdict not in SAME_SUBJECT_VERDICTS:
        raise ValueError(f"verdict must be one of {SAME_SUBJECT_VERDICTS} or None, got {verdict!r}")
    where, params = _shadow_scope(None, account_id)
    sql = "UPDATE same_subject_shadow SET verdict=?, verdict_note=?, verdict_at=?, verdict_by=? WHERE " + " AND ".join(["id=?", *where])
    values: list[Any] = [verdict, (note or None) if verdict else None, time.time() if verdict else None, verdict_by if verdict else None, record_id, *params]
    cur = conn.execute(sql, tuple(values))
    conn.commit()
    return cur.rowcount == 1


def same_subject_shadow_report(
    conn: sqlite3.Connection, *, kb_id: int | None = None, account_id: int | None = None,
) -> dict[str, Any]:
    """Compare the model judgement (``same_subject``) with the human verdict.

    The positive class is "same subject" (the merge would take the child). Precision = TP / (TP + FP): of the children that the model would merge, the part that a human calls the same subject. Recall = TP / (TP + FN): of the children that a human calls the same subject, the part that the model would merge. A value is None when its denominator is 0 (no data, no estimate).
    """
    q = "SELECT same_subject, verdict, COUNT(*) AS n FROM same_subject_shadow"
    where, scope_params = _shadow_scope(kb_id, account_id)
    if where:
        q += " WHERE " + " AND ".join(where)
    params = tuple(scope_params)
    q += " GROUP BY same_subject, verdict"
    counts = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    records = pending = 0
    for row in conn.execute(q, params).fetchall():
        n = int(row["n"])
        records += n
        if row["verdict"] is None:
            pending += n
            continue
        model_same = bool(row["same_subject"])
        human_same = row["verdict"] == "same"
        key = ("tp" if human_same else "fp") if model_same else ("fn" if human_same else "tn")
        counts[key] += n
    judged = records - pending

    def ratio(num: int, den: int) -> float | None:
        return num / den if den else None

    return {
        "records": records,
        "judged": judged,
        "pending": pending,
        **counts,
        "precision": ratio(counts["tp"], counts["tp"] + counts["fp"]),
        "recall": ratio(counts["tp"], counts["tp"] + counts["fn"]),
        "accuracy": ratio(counts["tp"] + counts["tn"], judged),
    }


def expand_status_counts(conn: sqlite3.Connection, kb_id: int | None = None) -> dict[str, int]:
    if kb_id is not None:
        rows = conn.execute(
            "SELECT status, COUNT(*) n FROM expand_queue WHERE kb_id=? GROUP BY status", (kb_id,)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT status, COUNT(*) n FROM expand_queue GROUP BY status"
        ).fetchall()
    return {r["status"]: r["n"] for r in rows}


def thin_documents(
    conn: sqlite3.Connection, *, max_len: int, host: str | None = None,
    include_partial: bool = False,
    kb_id: int | None = None,
) -> list[sqlite3.Row]:
    """본문이 빈약한 문서. host 지정 시 해당 호스트만.

    기본은 non-partial 만. include_partial=True 면 partial 노드(예: 구버전 'x.com post' — 본문 스크랩 없이 URL 만 보관)도 포함해 재fetch 대상으로 잡는다.
    """
    q = ("SELECT id, url, title, length(raw_text) L FROM documents "
         "WHERE length(raw_text) < ?")
    args: list[Any] = [max_len]
    if not include_partial:
        q += " AND partial=0"
    if host:
        q += " AND url LIKE ?"
        args.append(f"%{host}%")
    if kb_id is not None:
        q += " AND kb_id=?"
        args.append(kb_id)
    return conn.execute(q, tuple(args)).fetchall()


def update_document_content(
    conn: sqlite3.Connection, doc_id: str, *,
    title: str | None, raw_text: str, content_hash: str, fetched_at: float,
    source_type: str | None = None, partial: bool | None = None,
    meta: dict | None = None,
    kb_id: int | None = None,
    extraction_status: str | None = None,
    raw_chars: int | None = None,
    clear_claim: bool = False,
    lang: Any = _UNSET,
) -> None:
    """문서 본문을 in-place 갱신(복원). id 는 유지하여 엔티티 sources 연결 보존.

    source_type/partial 을 주면 함께 갱신한다(구버전 partial 'x.com post' 가 본문 스크랩에 성공해 정식 문서가 될 때 플래그 정합을 맞추기 위함). meta 를 주면 함께 갱신(재fetch 로 새로 수집된 본문 이미지 등을 보존)."""
    from ..ingest.normalize import minhash_signature

    sig = minhash_signature((title or "") + " " + (raw_text or ""))
    char_count = len(raw_text or "") if raw_chars is None else int(raw_chars)
    cols = ["title=?", "raw_text=?", "content_hash=?", "fetched_at=?", "minhash=?", "raw_chars=?"]
    vals: list = [title, raw_text, content_hash, fetched_at,
                  json.dumps(sig) if sig else None, char_count]
    if source_type is not None:
        cols.append("source_type=?")
        vals.append(source_type)
    if partial is not None:
        cols.append("partial=?")
        vals.append(1 if partial else 0)
    if meta is not None:
        cols.append("meta=?")
        vals.append(json.dumps(meta))
    if lang is not _UNSET:
        cols.append("lang=?")
        vals.append(lang)
    if extraction_status is not None:
        status_val = str(extraction_status)
        if status_val not in DOCUMENT_EXTRACTION_STATUSES:
            raise ValueError(f"invalid extraction_status: {extraction_status!r}")
        cols.append("extraction_status=?")
        vals.append(status_val)
    if clear_claim:
        cols.extend(["claim_token=NULL", "lease_expires_at=NULL", "claimed_by_client_id=NULL"])
    where = "WHERE id=?"
    vals.append(doc_id)
    if kb_id is not None:
        where += " AND kb_id=?"
        vals.append(kb_id)
    cur = conn.execute(f"UPDATE documents SET {', '.join(cols)} {where}", tuple(vals))
    if clear_claim and cur.rowcount > 0:
        # The claim ends: its issued judgement request ids go (v83).
        delete_client_judgement_requests(conn, doc_id)
    conn.commit()


def set_document_images(conn: sqlite3.Connection, doc_id: str, images: list[dict], kb_id: int | None = None) -> None:
    """문서 meta 에 본문 이미지 목록만 갱신(다른 meta 키 보존). 재fetch 백필용."""
    q = "SELECT meta FROM documents WHERE id=?"
    params: list[Any] = [doc_id]
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    row = conn.execute(q, tuple(params)).fetchone()
    if row is None:
        return
    meta = json.loads(row["meta"] or "{}")
    meta["images"] = images or []
    upd = "UPDATE documents SET meta=? WHERE id=?"
    upd_params: list[Any] = [json.dumps(meta), doc_id]
    if kb_id is not None:
        upd += " AND kb_id=?"
        upd_params.append(kb_id)
    conn.execute(upd, tuple(upd_params))
    conn.commit()


# --- 동일 주제 출처 병합 출처(extra_sources) — docs/implementation/EXPANSION.md. 신규 컬럼 없이 documents.meta
# JSON 재사용(set_document_images 와 동일 패턴) — 같은 주제의 부가 출처(예: GeekNews 글이
# 발견한 그 프로젝트의 github)를 새 Document 로 안 만들고 부모 문서에 흡수할 때, 원문 링크
# 계보를 보존하기 위한 목록.

def set_document_extra_sources(conn: sqlite3.Connection, doc_id: str, sources: list[dict], kb_id: int | None = None) -> None:
    """문서 meta 에 병합된 부가 출처 목록만 갱신(다른 meta 키 보존)."""
    q = "SELECT meta FROM documents WHERE id=?"
    params: list[Any] = [doc_id]
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    row = conn.execute(q, tuple(params)).fetchone()
    if row is None:
        return
    meta = json.loads(row["meta"] or "{}")
    meta["extra_sources"] = sources or []
    upd = "UPDATE documents SET meta=? WHERE id=?"
    upd_params: list[Any] = [json.dumps(meta), doc_id]
    if kb_id is not None:
        upd += " AND kb_id=?"
        upd_params.append(kb_id)
    conn.execute(upd, tuple(upd_params))
    conn.commit()


def get_document_extra_sources(conn: sqlite3.Connection, doc_id: str, kb_id: int | None = None) -> list[dict]:
    q = "SELECT meta FROM documents WHERE id=?"
    params: list[Any] = [doc_id]
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    row = conn.execute(q, tuple(params)).fetchone()
    if row is None:
        return []
    return json.loads(row["meta"] or "{}").get("extra_sources") or []


def set_document_focus(conn: sqlite3.Connection, doc_id: str, focus: str | None, kb_id: int | None = None) -> None:
    """문서 meta에 가독 렌더링 작성 초점(focus)을 기록/갱신(다른 meta 키 보존)."""
    q = "SELECT meta FROM documents WHERE id=?"
    params: list[Any] = [doc_id]
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    row = conn.execute(q, tuple(params)).fetchone()
    if row is None:
        return
    meta = json.loads(row["meta"] or "{}")
    if focus and focus.strip():
        meta["focus"] = focus.strip()
    else:
        meta.pop("focus", None)
    meta.pop("dir" + "ective", None)
    upd = "UPDATE documents SET meta=? WHERE id=?"
    upd_params: list[Any] = [json.dumps(meta, ensure_ascii=False), doc_id]
    if kb_id is not None:
        upd += " AND kb_id=?"
        upd_params.append(kb_id)
    conn.execute(upd, tuple(upd_params))
    conn.commit()


def get_document_focus(conn: sqlite3.Connection, doc_id: str, kb_id: int | None = None) -> str | None:
    """문서 meta에서 가독 렌더링 작성 초점(focus) 조회."""
    q = "SELECT meta FROM documents WHERE id=?"
    params: list[Any] = [doc_id]
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    row = conn.execute(q, tuple(params)).fetchone()
    if row is None:
        return None
    meta = json.loads(row["meta"] or "{}")
    return meta.get("focus")


def update_document_meta(conn: sqlite3.Connection, doc_id: str, meta: dict, *, kb_id: KbScope) -> None:
    """문서 meta 를 갱신(기존 키 유지하며 meta 내용 병합 반영)."""
    kb = _kb_scope(kb_id)
    q = "SELECT meta FROM documents WHERE id=?"
    params: list[Any] = [doc_id]
    if kb is not None:
        q += " AND kb_id=?"
        params.append(kb)
    row = conn.execute(q, tuple(params)).fetchone()
    if row is None:
        return
    current = json.loads(row["meta"] or "{}")
    current.update(meta)
    upd = "UPDATE documents SET meta=? WHERE id=?"
    upd_params: list[Any] = [json.dumps(current), doc_id]
    if kb is not None:
        upd += " AND kb_id=?"
        upd_params.append(kb)
    conn.execute(upd, tuple(upd_params))
    conn.commit()


def replace_document_meta_keys(conn: sqlite3.Connection, doc_id: str, *, set_keys: Mapping[str, Any], remove_keys: Iterable[str], kb_id: int, commit: bool) -> bool:
    """Set some keys of ``documents.meta`` and remove other keys in one write. The other keys stay. A key cannot be in both groups (``ValueError``). Return False when the document row does not exist.

    ``update_document_meta`` only merges keys, thus it cannot remove a key. The extraction store uses this function for the fixed key set of each run (EXTRACTION_PATH_PARITY_DESIGN.md Section 6.4 `D18`).
    """
    removed = set(remove_keys)
    both = removed & set(set_keys)
    if both:
        raise ValueError(f"keys to set and to remove at the same time: {sorted(both)}")
    row = conn.execute("SELECT meta FROM documents WHERE id=? AND kb_id=?", (doc_id, int(kb_id))).fetchone()
    if row is None:
        return False
    current = json.loads(row["meta"] or "{}")
    for key in removed:
        current.pop(key, None)
    current.update(set_keys)
    conn.execute("UPDATE documents SET meta=? WHERE id=? AND kb_id=?", (json.dumps(current), doc_id, int(kb_id)))
    if commit:
        conn.commit()
    return True


def find_document_by_extra_source(conn: sqlite3.Connection, canonical_url: str | None, kb_id: int | None = None) -> str | None:
    """이미 어떤 문서에 병합 출처로 흡수된 canonical_url 인지 — 확장 후보 재제안 방지용 (병합 경로는 새 Document 행을 안 만들어 documents.canonical_url 색인으로는 못 잡음).

    documents.meta 는 색인 없는 JSON 이라 파이썬 측 스캔 — near_duplicate_document 와 동일한 절충(개인용 규모라 전체 스캔으로 충분히 빠름). 대략적인 LIKE 로 후보를 먼저 좁혀 스캔 대상을 줄인다."""
    if not canonical_url:
        return None
    q = "SELECT id, meta FROM documents WHERE meta LIKE '%extra_sources%'"
    params: list[Any] = []
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    rows = conn.execute(q, tuple(params)).fetchall()
    for r in rows:
        for s in (json.loads(r["meta"] or "{}").get("extra_sources") or []):
            if s.get("canonical_url") == canonical_url:
                return r["id"]
    return None


def documents_missing_images(conn: sqlite3.Connection, limit: int = 0, kb_id: int | None = None) -> list[str]:
    """본문 이미지가 아직 없는(재fetch 안 한) 문서 id — 최신순. 이미지 백필 대상.

    meta 에 'images' 키 자체가 없는(이미지 수집 전 적재) url 보유 문서만. 빈 목록([])은 '재fetch 했으나 콘텐츠 이미지가 없었음'이라 재대상에서 제외(불필요한 재호출 방지)."""
    q = "SELECT id, url, meta FROM documents"
    params: list[Any] = []
    if kb_id is not None:
        q += " WHERE kb_id=?"
        params.append(kb_id)
    q += " ORDER BY fetched_at DESC, rowid DESC"
    rows = conn.execute(q, tuple(params)).fetchall()
    out: list[str] = []
    for r in rows:
        if not r["url"]:
            continue  # url 없는 순수 텍스트는 재fetch 불가
        meta = json.loads(r["meta"] or "{}")
        if "images" not in meta:
            out.append(r["id"])
        if limit and len(out) >= limit:
            break
    return out


def documents_missing_minhash(conn: sqlite3.Connection, limit: int = 0, kb_id: int | None = None) -> list[str]:
    """minhash 가 비어있는 문서 id(백필 대상). partial/짧은 글도 채워 비교 모집단 일관."""
    q = "SELECT id FROM documents WHERE minhash IS NULL"
    params: list[Any] = []
    if kb_id is not None:
        q += " AND kb_id=?"
        params.append(kb_id)
    if limit:
        q += f" LIMIT {int(limit)}"
    return [r["id"] for r in conn.execute(q, tuple(params)).fetchall()]


def set_document_minhash(conn: sqlite3.Connection, doc_id: str, sig_json: str | None, kb_id: int | None = None) -> None:
    upd = "UPDATE documents SET minhash=? WHERE id=?"
    params: list[Any] = [sig_json, doc_id]
    if kb_id is not None:
        upd += " AND kb_id=?"
        params.append(kb_id)
    conn.execute(upd, tuple(params))
    conn.commit()


# --- search ---

def _fts_query(query: str) -> str:
    """자유 텍스트를 안전한 FTS5 MATCH 식으로 변환.

    다국어/한국어 형태소 분석(kiwipiepy)을 적용하여 실질 형태소 및 표면어를 추출하고
    각 토큰을 큰따옴표로 감싸 OR 로 잇는다(부분 매칭 지향).
    """
    if not query:
        return ""
    from ..retrieval.tokenizer import get_search_tokenizer

    toks = get_search_tokenizer().extract_search_tokens(query)
    if not toks:
        return ""
    return " OR ".join(f'"{t}"' for t in toks)


def fts_search(conn: sqlite3.Connection, query: str, limit: int = 20, *, kb_id: KbScope) -> list[str]:
    """Search entity FTS and return list of entity IDs."""
    kb = _kb_scope(kb_id)
    match = _fts_query(query)
    if not match:
        return []
    try:
        if kb is not None:
            rows = conn.execute(
                "SELECT f.entity_id FROM entities_fts f "
                "JOIN entities e ON f.entity_id = e.id "
                "WHERE e.kb_id = ? AND entities_fts MATCH ? "
                "ORDER BY rank LIMIT ?",
                (kb, match, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT entity_id FROM entities_fts WHERE entities_fts MATCH ? "
                "ORDER BY rank LIMIT ?",
                (match, limit),
            ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [r["entity_id"] for r in rows]


def sync_user_dictionary(conn: sqlite3.Connection) -> int:
    """DB 내의 기존 엔티티 이름과 별칭을 형태소 분석기 사용자 사전에 일괄 등록."""
    try:
        rows = conn.execute("SELECT name, aliases FROM entities").fetchall()
    except sqlite3.OperationalError:
        return 0
    from ..retrieval.tokenizer import get_search_tokenizer

    tokenizer = get_search_tokenizer()
    words: list[str] = []
    for r in rows:
        words.append(r["name"])
        try:
            aliases = json.loads(r["aliases"] or "[]")
            words.extend(aliases)
        except Exception:
            pass
    return tokenizer.add_user_words(words)


def counts(
    conn: sqlite3.Connection,
    include_hidden: bool = True,
    include_oauth: bool = False,
    kb_id: int | None = None,
) -> dict[str, int]:
    tables = [
        "documents",
        "entities",
        "relations",
        "embeddings",
        "proposals",
        "jobs",
        "raw_inbox",
        "extractions",
        "refresh_queue",
        "purged_tombstones",
    ]
    if include_oauth:
        tables.extend([
            "oauth_clients",
            "oauth_tokens",
            "oauth_codes",
            "oauth_auth_requests",
        ])
    partitioned_tables = {
        "documents", "entities", "relations", "embeddings", "proposals",
        "jobs", "raw_inbox", "extractions", "refresh_queue", "purged_tombstones",
        "expand_queue", "document_snapshots", "document_presentations",
    }
    out = {}
    for tbl in tables:
        has_t = conn.execute(f"SELECT 1 FROM sqlite_master WHERE type='table' AND name='{tbl}'").fetchone()
        if not has_t:
            continue
        if tbl == "documents":
            q = "SELECT COUNT(*) c FROM documents WHERE 1=1"
            params: list[Any] = []
            if not include_hidden:
                q += " AND hidden=0 AND coalesce(extraction_status, 'extracted') != 'pending'"
            if kb_id is not None:
                q += " AND kb_id=?"
                params.append(kb_id)
            out[tbl] = conn.execute(q, tuple(params)).fetchone()["c"]
        elif kb_id is not None and tbl in partitioned_tables:
            out[tbl] = conn.execute(f"SELECT COUNT(*) c FROM {tbl} WHERE kb_id=?", (kb_id,)).fetchone()["c"]
        else:
            out[tbl] = conn.execute(f"SELECT COUNT(*) c FROM {tbl}").fetchone()["c"]
    return out


def diagnose_graph(conn: sqlite3.Connection, kb_id: int | None = None) -> dict[str, Any]:
    """지식그래프 및 DB 무결성 상태 진단."""
    import json as _json
    import re as _re

    # 1. 고아 관계 (dangling relations: source_id 또는 target_id 가 entities 에 없음)
    dangling_query = """
        SELECT r.id, r.type, r.source_id, r.target_id
        FROM relations r
        WHERE (r.source_id NOT IN (SELECT id FROM entities)
           OR r.target_id NOT IN (SELECT id FROM entities))
    """
    dangling_params: list[Any] = []
    if kb_id is not None:
        dangling_query += " AND r.kb_id = ?"
        dangling_params.append(kb_id)
    dangling_rels = conn.execute(dangling_query, tuple(dangling_params)).fetchall()

    # 2. 유효하지 않은 문서 참조 (stale sources in entities & relations)
    doc_q = "SELECT id FROM documents"
    doc_p: list[Any] = []
    if kb_id is not None:
        doc_q += " WHERE kb_id = ?"
        doc_p.append(kb_id)
    doc_ids = {row[0] for row in conn.execute(doc_q, tuple(doc_p)).fetchall()}

    stale_entity_sources = []
    ghost_entities = []
    ent_q = "SELECT id, name, sources FROM entities"
    ent_p: list[Any] = []
    if kb_id is not None:
        ent_q += " WHERE kb_id = ?"
        ent_p.append(kb_id)
    entities_rows = conn.execute(ent_q, tuple(ent_p)).fetchall()

    for r in entities_rows:
        try:
            srcs = _json.loads(r["sources"] or "[]")
        except Exception:
            srcs = []
        valid_srcs = [s for s in srcs if s in doc_ids]
        if len(valid_srcs) != len(srcs):
            stale_entity_sources.append(
                {"id": r["id"], "name": r["name"], "invalid_sources": [s for s in srcs if s not in doc_ids]}
            )
        # 출처 문서가 없는 엔티티는 관계 유무와 관계없이 고아(Ghost)로 판정
        if len(valid_srcs) == 0:
            ghost_entities.append({"id": r["id"], "name": r["name"]})

    stale_relation_sources = []
    rel_q = "SELECT id, type, sources FROM relations"
    rel_p: list[Any] = []
    if kb_id is not None:
        rel_q += " WHERE kb_id = ?"
        rel_p.append(kb_id)
    for r in conn.execute(rel_q, tuple(rel_p)).fetchall():
        try:
            srcs = _json.loads(r["sources"] or "[]")
        except Exception:
            srcs = []
        valid_srcs = [s for s in srcs if s in doc_ids]
        if len(valid_srcs) != len(srcs):
            stale_relation_sources.append(
                {"id": r["id"], "type": r["type"], "invalid_sources": [s for s in srcs if s not in doc_ids]}
            )

    # 3. 고아 임베딩
    emb_q = "SELECT owner_id FROM embeddings WHERE owner_id NOT IN (SELECT id FROM entities)"
    emb_p: list[Any] = []
    if kb_id is not None:
        emb_q += " AND kb_id = ?"
        emb_p.append(kb_id)
    orphan_embeddings = conn.execute(emb_q, tuple(emb_p)).fetchall()

    # 4. 임베딩 누락 엔티티
    miss_q = "SELECT id, name FROM entities WHERE id NOT IN (SELECT owner_id FROM embeddings)"
    miss_p: list[Any] = []
    if kb_id is not None:
        miss_q += " AND kb_id = ?"
        miss_p.append(kb_id)
    missing_embeddings = conn.execute(miss_q, tuple(miss_p)).fetchall()

    # 5. FTS 동기화 여부
    total_entities = len(entities_rows)
    has_fts = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='entities_fts'").fetchone()
    total_fts = conn.execute("SELECT COUNT(*) FROM entities_fts").fetchone()[0] if has_fts else 0
    fts_desync = (kb_id is None) and (total_entities != total_fts)

    # 6. ADOC 오염 요약 검사
    def _is_corrupted(s: str | None) -> bool:
        if not s:
            return False
        pats = (
            r"(?:^|\n)={1,5}\s+",
            r"(?:^|\n)\[(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION|quote|source)[^\]]*\]",
            r"(?:^|\n)\|===",
            r"(?:^|\n):[a-zA-Z0-9_-]+:",
            r"link:https?://",
        )
        return any(_re.search(p, s, _re.MULTILINE) for p in pats)

    corrupted_summaries = []
    has_ext = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='extractions'").fetchone()
    if has_ext:
        ext_q = "SELECT document_id, raw_response FROM extractions"
        ext_p: list[Any] = []
        if kb_id is not None:
            ext_q += " WHERE kb_id = ?"
            ext_p.append(kb_id)
        ext_q += " ORDER BY id DESC"
        for r in conn.execute(ext_q, tuple(ext_p)).fetchall():
            try:
                summ = _json.loads(r["raw_response"] or "{}").get("summary", "")
            except Exception:
                summ = ""
            if _is_corrupted(summ) and r["document_id"] not in [c["document_id"] for c in corrupted_summaries]:
                corrupted_summaries.append(
                    {"document_id": r["document_id"], "summary_preview": (summ[:100] + "...") if len(summ) > 100 else summ}
                )

    # 7. 툼스톤(소각 지문) 및 위반 검사
    has_tomb = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='purged_tombstones'"
    ).fetchone()
    tomb_q = "SELECT COUNT(*) FROM purged_tombstones"
    tomb_p: list[Any] = []
    if kb_id is not None:
        tomb_q += " WHERE kb_id = ?"
        tomb_p.append(kb_id)
    purged_tombstones_count = conn.execute(tomb_q, tuple(tomb_p)).fetchone()[0] if has_tomb else 0
    tombstone_violations = []
    if has_tomb and purged_tombstones_count > 0:
        viol_q = """
            SELECT d.id, d.url FROM documents d
            JOIN purged_tombstones t ON (d.id = t.id
               OR (d.canonical_url = t.canonical_url AND t.canonical_url IS NOT NULL)
               OR (d.content_hash = t.content_hash AND t.content_hash IS NOT NULL))
        """
        viol_p: list[Any] = []
        if kb_id is not None:
            viol_q += " WHERE d.kb_id = ? AND t.kb_id = ?"
            viol_p.extend([kb_id, kb_id])
        tombstone_violations = [
            dict(r) for r in conn.execute(viol_q, tuple(viol_p)).fetchall()
        ]

    is_healthy = (
        len(dangling_rels) == 0
        and len(stale_entity_sources) == 0
        and len(stale_relation_sources) == 0
        and len(ghost_entities) == 0
        and len(orphan_embeddings) == 0
        and len(tombstone_violations) == 0
        and not fts_desync
    )

    rel_cnt_q = "SELECT COUNT(*) FROM relations"
    rel_cnt_p: list[Any] = []
    if kb_id is not None:
        rel_cnt_q += " WHERE kb_id = ?"
        rel_cnt_p.append(kb_id)

    return {
        "is_healthy": is_healthy,
        "total_documents": len(doc_ids),
        "total_entities": total_entities,
        "total_relations": conn.execute(rel_cnt_q, tuple(rel_cnt_p)).fetchone()[0],
        "dangling_relations": [dict(r) for r in dangling_rels],
        "dangling_relations_count": len(dangling_rels),
        "stale_entity_sources_count": len(stale_entity_sources),
        "stale_entity_sources": stale_entity_sources[:50],
        "stale_relation_sources_count": len(stale_relation_sources),
        "stale_relation_sources": stale_relation_sources[:50],
        "ghost_entities_count": len(ghost_entities),
        "ghost_entities": ghost_entities[:50],
        "orphan_embeddings_count": len(orphan_embeddings),
        "missing_embeddings_count": len(missing_embeddings),
        "fts_desync": fts_desync,
        "fts_count": total_fts,
        "corrupted_summaries_count": len(corrupted_summaries),
        "corrupted_summaries": corrupted_summaries,
        "purged_tombstones_count": purged_tombstones_count,
        "tombstone_violations_count": len(tombstone_violations),
        "tombstone_violations": tombstone_violations[:50],
    }


def _heal_sources(text: Any) -> list[Any]:
    """The source list of an entity or a relation row as ``heal_graph`` reads it (a value that is not JSON reads as empty)."""
    import json as _json

    try:
        return list(_json.loads(text or "[]"))
    except Exception:
        return []


def _heal_graph_empty_counts(conn: sqlite3.Connection, kb_id: int | None) -> dict[str, int]:
    """The counts that ``heal_graph`` gives for a scope without documents: the whole graph of the scope goes."""
    where = " WHERE kb_id = ?" if kb_id is not None else ""
    params: tuple[Any, ...] = (kb_id,) if kb_id is not None else ()
    return {
        "dangling_relations_removed": conn.execute("SELECT COUNT(*) FROM relations" + where, params).fetchone()[0],
        "stale_entity_sources_cleaned": 0,
        "stale_relation_sources_cleaned": 0,
        "ghost_entities_pruned": conn.execute("SELECT COUNT(*) FROM entities" + where, params).fetchone()[0],
        "orphan_embeddings_removed": conn.execute("SELECT COUNT(*) FROM embeddings" + where, params).fetchone()[0],
        "fts_reindexed": 0,
    }


def heal_graph_dry_run_many(conn: sqlite3.Connection, kb_ids: list[int]) -> dict[int, dict[str, int]]:
    """``heal_graph(conn, kb_id=k, dry_run=True)`` for each knowledge base of ``kb_ids``, with one read of the document IDs and one read of the entity IDs for all of them (the overview of the graph maintenance). Each result is equal to the result of ``heal_graph`` with ``dry_run``."""
    if not kb_ids:
        return {}
    docs_by_kb: dict[int, set[Any]] = {}
    for r in conn.execute("SELECT id, kb_id FROM documents").fetchall():
        docs_by_kb.setdefault(r[1], set()).add(r[0])
    all_entity_ids = {str(r[0]) for r in conn.execute("SELECT id FROM entities").fetchall()}
    out: dict[int, dict[str, int]] = {}
    for kb_id in dict.fromkeys(kb_ids):
        doc_ids = docs_by_kb.get(kb_id, set())
        out[kb_id] = _heal_graph_counts(conn, kb_id, doc_ids, all_entity_ids) if doc_ids else _heal_graph_empty_counts(conn, kb_id)
    return out


def _heal_graph_counts(conn: sqlite3.Connection, kb_id: int | None, doc_ids: set[Any], all_entity_ids: set[str] | None = None) -> dict[str, int]:
    """The counts that ``heal_graph`` gives for a scope with documents, read only (``dry_run``). Each step follows the order of the run: entity sources, entity removal, relation sources, relation removal, embedding removal, search index. ``all_entity_ids``: the IDs of all entities when the caller read them already."""
    import json as _json

    where = " WHERE kb_id = ?" if kb_id is not None else ""
    params: tuple[Any, ...] = (kb_id,) if kb_id is not None else ()
    counts = {"dangling_relations_removed": 0, "stale_entity_sources_cleaned": 0, "stale_relation_sources_cleaned": 0, "ghost_entities_pruned": 0, "orphan_embeddings_removed": 0, "fts_reindexed": 0}
    scope_ids: list[str] = []
    ghost_ids: set[str] = set()
    for r in conn.execute("SELECT id, sources FROM entities" + where, params).fetchall():
        srcs = _heal_sources(r["sources"])
        valid = [s for s in srcs if s in doc_ids]
        if len(valid) != len(srcs):
            counts["stale_entity_sources_cleaned"] += 1
        if not valid:
            ghost_ids.add(r["id"])
        scope_ids.append(r["id"])
    counts["ghost_entities_pruned"] = len([i for i in scope_ids if i in ghost_ids])
    # The entity ID is the primary key of the table: the run deletes exactly the rows of these IDs.
    if all_entity_ids is None:
        all_entity_ids = {str(r[0]) for r in conn.execute("SELECT id FROM entities").fetchall()}
    remaining = all_entity_ids - ghost_ids
    for r in conn.execute("SELECT source_id, target_id, sources FROM relations" + where, params).fetchall():
        srcs = _heal_sources(r["sources"])
        valid = [s for s in srcs if s in doc_ids]
        sources_after = r["sources"]
        if len(valid) != len(srcs):
            counts["stale_relation_sources_cleaned"] += 1
            sources_after = _json.dumps(valid, ensure_ascii=False)
        if r["source_id"] not in remaining or r["target_id"] not in remaining or sources_after is None or sources_after == "[]":
            counts["dangling_relations_removed"] += 1
    for r in conn.execute("SELECT owner_id FROM embeddings" + where, params).fetchall():
        # The run deletes the embeddings of a removed entity in its entity step, before it counts the orphan embeddings.
        if r[0] not in remaining and r[0] not in ghost_ids:
            counts["orphan_embeddings_removed"] += 1
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='entities_fts'").fetchone():
        counts["fts_reindexed"] = len([i for i in scope_ids if i not in ghost_ids])
    return counts


def heal_graph(
    conn: sqlite3.Connection,
    progress_callback: Callable[[str], None] | None = None,
    kb_id: int | None = None,
    dry_run: bool = False,
) -> dict[str, int]:
    """The broken reference cleanup (끊긴 참조 정리) of the knowledge graph: references to missing rows, entities with no source, embeddings with no entity, and the FTS index.

    ``dry_run``: count only (the check of the broken reference cleanup, ALIAS_CORRECTION_DESIGN.md Section 12.2). No row changes and no commit; the keys and the counts are the same as the run gives on the same data.
    """
    import json as _json

    healed: dict[str, int] = {
        "dangling_relations_removed": 0,
        "stale_entity_sources_cleaned": 0,
        "stale_relation_sources_cleaned": 0,
        "ghost_entities_pruned": 0,
        "orphan_embeddings_removed": 0,
        "fts_reindexed": 0,
    }

    if progress_callback:
        progress_callback("Cleaning the source references of documents and entities...")

    doc_q = "SELECT id FROM documents"
    doc_p: list[Any] = []
    if kb_id is not None:
        doc_q += " WHERE kb_id = ?"
        doc_p.append(kb_id)
    doc_ids = {row[0] for row in conn.execute(doc_q, tuple(doc_p)).fetchall()}

    # 0. 문서가 0건인 경우: 온톨로지 성립 근거가 전무하므로 지식 그래프 전량 소각
    if not doc_ids:
        healed = _heal_graph_empty_counts(conn, kb_id)
        if not dry_run:
            reset_graph(conn, kb_id=kb_id)
        return healed

    if dry_run:
        return _heal_graph_counts(conn, kb_id, doc_ids)

    # 1. 엔티티 stale sources 정제 및 고아 엔티티 선별
    ent_q = "SELECT id, name, sources FROM entities"
    ent_p: list[Any] = []
    if kb_id is not None:
        ent_q += " WHERE kb_id = ?"
        ent_p.append(kb_id)
    entities_rows = conn.execute(ent_q, tuple(ent_p)).fetchall()
    ghost_ids = []
    for r in entities_rows:
        try:
            srcs = _json.loads(r["sources"] or "[]")
        except Exception:
            srcs = []
        valid_srcs = [s for s in srcs if s in doc_ids]
        if len(valid_srcs) != len(srcs):
            upd = "UPDATE entities SET sources=? WHERE id=?"
            upd_p = [_json.dumps(valid_srcs, ensure_ascii=False), r["id"]]
            if kb_id is not None:
                upd += " AND kb_id=?"
                upd_p.append(kb_id)
            conn.execute(upd, tuple(upd_p))
            healed["stale_entity_sources_cleaned"] += 1
        # 출처 문서가 완전히 소멸한 엔티티는 관계 유무에 관계없이 고아로 판정
        if len(valid_srcs) == 0:
            ghost_ids.append(r["id"])

    # 2. 고아 엔티티 삭제
    if ghost_ids:
        for gid in ghost_ids:
            if kb_id is not None:
                conn.execute("DELETE FROM entities WHERE id=? AND kb_id=?", (gid, kb_id))
                conn.execute("DELETE FROM entities_fts WHERE entity_id=?", (gid,))
                conn.execute("DELETE FROM embeddings WHERE owner_id=? AND kb_id=?", (gid, kb_id))
            else:
                conn.execute("DELETE FROM entities WHERE id=?", (gid,))
                conn.execute("DELETE FROM entities_fts WHERE entity_id=?", (gid,))
                conn.execute("DELETE FROM embeddings WHERE owner_id=?", (gid,))
        healed["ghost_entities_pruned"] = len(ghost_ids)

    # 3. 관계 stale sources 정제
    rel_q = "SELECT id, sources FROM relations"
    rel_p: list[Any] = []
    if kb_id is not None:
        rel_q += " WHERE kb_id = ?"
        rel_p.append(kb_id)
    for r in conn.execute(rel_q, tuple(rel_p)).fetchall():
        try:
            srcs = _json.loads(r["sources"] or "[]")
        except Exception:
            srcs = []
        valid_srcs = [s for s in srcs if s in doc_ids]
        if len(valid_srcs) != len(srcs):
            upd = "UPDATE relations SET sources=? WHERE id=?"
            upd_p = [_json.dumps(valid_srcs, ensure_ascii=False), r["id"]]
            if kb_id is not None:
                upd += " AND kb_id=?"
                upd_p.append(kb_id)
            conn.execute(upd, tuple(upd_p))
            healed["stale_relation_sources_cleaned"] += 1

    # 4. 고아/출처 소멸 관계 연쇄 삭제 (dangling relations & ungrounded relations)
    dang_cond = """
        (source_id NOT IN (SELECT id FROM entities)
           OR target_id NOT IN (SELECT id FROM entities)
           OR sources = '[]'
           OR sources IS NULL)
    """
    del_rels_p: list[Any] = []
    if kb_id is not None:
        dang_cond += " AND kb_id = ?"
        del_rels_p.append(kb_id)
    deleted_rel_triples = [
        (int(r[0]), str(r[1]), str(r[2]), str(r[3]))
        for r in conn.execute(f"SELECT kb_id, source_id, type, target_id FROM relations WHERE {dang_cond}", tuple(del_rels_p)).fetchall()
    ]
    del_rels = conn.execute(f"DELETE FROM relations WHERE {dang_cond}", tuple(del_rels_p))
    healed["dangling_relations_removed"] = del_rels.rowcount if del_rels.rowcount > 0 else 0

    if _table_exists(conn, "proposition_evidence"):
        ev_q = "SELECT DISTINCT document_id FROM proposition_evidence WHERE document_id IS NOT NULL AND document_id NOT IN (SELECT id FROM documents)"
        ev_p: list[Any] = []
        if kb_id is not None:
            ev_q += " AND kb_id = ?"
            ev_p.append(kb_id)
        stale_ev_docs = [str(r[0]) for r in conn.execute(ev_q, tuple(ev_p)).fetchall()]
        if stale_ev_docs:
            _cleanup_document_proposition_evidence(conn, stale_ev_docs, kb_id=kb_id)

    if _table_exists(conn, "propositions"):
        has_ev_tbl = _table_exists(conn, "proposition_evidence")
        orphan_prop_cond = "(subject_entity_id NOT IN (SELECT id FROM entities) OR (object_entity_id IS NOT NULL AND object_entity_id NOT IN (SELECT id FROM entities)))"
        orphan_prop_p: list[Any] = []
        if kb_id is not None:
            orphan_prop_cond += " AND kb_id = ?"
            orphan_prop_p.append(kb_id)
        if has_ev_tbl:
            conn.execute(f"DELETE FROM proposition_evidence WHERE proposition_id IN (SELECT id FROM propositions WHERE {orphan_prop_cond})", tuple(orphan_prop_p))
        conn.execute(f"DELETE FROM propositions WHERE {orphan_prop_cond}", tuple(orphan_prop_p))

        for r_kb_id, src_id, r_type, tgt_id in deleted_rel_triples:
            stale_pids = [
                str(r[0])
                for r in conn.execute(
                    """
                    SELECT id FROM propositions
                    WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ?
                      AND superseded_at IS NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM proposition_evidence pe
                          INNER JOIN documents d ON d.id = pe.document_id
                          WHERE pe.proposition_id = propositions.id
                      )
                    """,
                    (r_kb_id, src_id, r_type, tgt_id),
                ).fetchall()
            ]
            for start in range(0, len(stale_pids), 500):
                part = stale_pids[start : start + 500]
                ph = ",".join("?" for _ in part)
                if has_ev_tbl:
                    conn.execute(f"DELETE FROM proposition_evidence WHERE proposition_id IN ({ph}) AND kb_id = ?", (*part, r_kb_id))
                conn.execute(f"DELETE FROM propositions WHERE id IN ({ph}) AND kb_id = ?", (*part, r_kb_id))

        if has_ev_tbl:
            dangling_doc_q = """
                SELECT id, kb_id FROM propositions
                WHERE superseded_at IS NULL
                  AND object_entity_id IS NOT NULL
                  AND predicate != 'observation'
                  AND origin != 'rule_inferred'
                  AND NOT EXISTS (
                      SELECT 1 FROM relations r
                      WHERE r.kb_id = propositions.kb_id
                        AND r.source_id = propositions.subject_entity_id
                        AND r.type = propositions.predicate
                        AND r.target_id = propositions.object_entity_id
                        AND r.superseded_at IS NULL
                  )
                  AND EXISTS (SELECT 1 FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id AND pe.document_id IS NULL)
                  AND NOT EXISTS (
                      SELECT 1 FROM proposition_evidence pe
                      INNER JOIN documents d ON d.id = pe.document_id
                      WHERE pe.proposition_id = propositions.id
                  )
            """
            dangling_doc_p: list[Any] = []
            if kb_id is not None:
                dangling_doc_q += " AND kb_id = ?"
                dangling_doc_p.append(kb_id)
            by_kb_pids: dict[int, list[str]] = {}
            for r in conn.execute(dangling_doc_q, tuple(dangling_doc_p)).fetchall():
                by_kb_pids.setdefault(int(r[1]), []).append(str(r[0]))
            for r_kb_id, pids in by_kb_pids.items():
                for start in range(0, len(pids), 500):
                    part = pids[start : start + 500]
                    ph = ",".join("?" for _ in part)
                    conn.execute(f"DELETE FROM proposition_evidence WHERE proposition_id IN ({ph}) AND kb_id = ?", (*part, r_kb_id))
                    conn.execute(f"DELETE FROM propositions WHERE id IN ({ph}) AND kb_id = ?", (*part, r_kb_id))

    _prune_invalidated_rule_inferred(conn, kb_id=kb_id)
    if _table_exists(conn, "propositions"):
        from . import inference as tbox_inference

        if kb_id is not None:
            contra_kbs = [int(kb_id)] if conn.execute("SELECT 1 FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone() is not None else []
        else:
            contra_kbs = [int(r[0]) for r in conn.execute("SELECT DISTINCT kb_id FROM propositions WHERE superseded_at IS NULL").fetchall()]
        for kid in contra_kbs:
            tbox_inference.detect_and_tag_contradictions(conn, kb_id=kid, dry_run=False, commit=False)

    # 5. 고아 임베딩 삭제
    del_emb_q = "DELETE FROM embeddings WHERE owner_id NOT IN (SELECT id FROM entities)"
    del_emb_p: list[Any] = []
    if kb_id is not None:
        del_emb_q += " AND kb_id = ?"
        del_emb_p.append(kb_id)
    del_emb = conn.execute(del_emb_q, tuple(del_emb_p))
    healed["orphan_embeddings_removed"] = del_emb.rowcount if del_emb.rowcount > 0 else 0

    # 5b. Clean orphan cross-layer bridges and mark stale targets.
    if _table_exists(conn, "cross_layer_bridges"):
        has_themes = _table_exists(conn, "themes")
        br_cols = _column_names(conn, "cross_layer_bridges")
        missing_parts = ["source_entity_id NOT IN (SELECT id FROM entities)"]
        if has_themes:
            missing_parts.append("(target_theme_id IS NOT NULL AND target_theme_id NOT IN (SELECT id FROM themes))")
        if "target_kb_id" in br_cols:
            missing_parts.append("(target_kb_id IS NOT NULL AND target_kb_id NOT IN (SELECT id FROM knowledge_bases))")
        missing_cond = f"({' OR '.join(missing_parts)})"
        del_br_p: list[Any] = []
        if kb_id is not None:
            missing_cond += " AND source_kb_id = ?"
            del_br_p.append(kb_id)
        conn.execute(f"DELETE FROM cross_layer_bridges WHERE {missing_cond}", tuple(del_br_p))

        stale_cond = "status = 'active' AND resolved_target_kb_id IS NOT NULL AND resolved_target_entity_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM entities e WHERE e.id = cross_layer_bridges.resolved_target_entity_id AND e.kb_id = cross_layer_bridges.resolved_target_kb_id)"
        stale_p: list[Any] = [time.time()]
        if kb_id is not None:
            stale_cond += " AND (source_kb_id = ? OR resolved_target_kb_id = ?)"
            stale_p.extend((kb_id, kb_id))
        conn.execute(f"UPDATE cross_layer_bridges SET status = 'stale', updated_at = ? WHERE {stale_cond}", tuple(stale_p))

    if _table_exists(conn, "cross_layer_bridge_suggestions"):
        has_themes = _table_exists(conn, "themes")
        sug_parts = [
            "source_entity_id NOT IN (SELECT id FROM entities)",
            "NOT EXISTS (SELECT 1 FROM entities e WHERE e.id = cross_layer_bridge_suggestions.target_entity_id AND e.kb_id = cross_layer_bridge_suggestions.target_kb_id)",
        ]
        if has_themes:
            sug_parts.append("(target_theme_id IS NOT NULL AND target_theme_id NOT IN (SELECT id FROM themes))")
        sug_cond = f"({' OR '.join(sug_parts)})"
        sug_p: list[Any] = []
        if kb_id is not None:
            sug_cond += " AND (source_kb_id = ? OR target_kb_id = ?)"
            sug_p.extend((kb_id, kb_id))
        conn.execute(f"DELETE FROM cross_layer_bridge_suggestions WHERE {sug_cond}", tuple(sug_p))

    # 6. FTS 재색인 (kb_id=None 일 때 전체 rebuild, kb_id 지정 시 해당 테마 entity FTS 갱신)
    has_fts = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='entities_fts'").fetchone()
    if has_fts:
        curr_entities_q = "SELECT id, name, aliases, observations FROM entities"
        curr_p: list[Any] = []
        if kb_id is not None:
            curr_entities_q += " WHERE kb_id = ?"
            curr_p.append(kb_id)
        curr_entities = conn.execute(curr_entities_q, tuple(curr_p)).fetchall()
        if progress_callback:
            progress_callback(f"Rebuilding the FTS index ({len(curr_entities)} entities)...")
        if kb_id is not None:
            conn.execute("DELETE FROM entities_fts WHERE entity_id IN (SELECT id FROM entities WHERE kb_id=?)", (kb_id,))
        else:
            conn.execute("DELETE FROM entities_fts")
        from ..retrieval.tokenizer import get_search_tokenizer

        tokenizer = get_search_tokenizer()
        parsed_entities = []
        all_user_words: list[str] = []
        for r in curr_entities:
            try:
                aliases = _json.loads(r["aliases"] or "[]")
            except Exception:
                aliases = []
            try:
                obs = _json.loads(r["observations"] or "[]")
            except Exception:
                obs = []
            all_user_words.append(r["name"])
            all_user_words.extend(aliases)
            parsed_entities.append((r["id"], r["name"], aliases, obs))

        # 사용자 단어 사전 일괄 등록 (반복 호출 시 형태소 분석 모델 재빌드 오버헤드 O(N) -> O(1) 방지)
        tokenizer.add_user_words(all_user_words)

        fts_rows = []
        for eid, name, aliases, obs in parsed_entities:
            raw_body = " \n".join(obs) + " " + " ".join(aliases)
            morph_tokens = tokenizer.extract_search_tokens(f"{name} {raw_body}")
            body = f"{raw_body}\n{' '.join(morph_tokens)}" if morph_tokens else raw_body
            fts_rows.append((eid, name, body))

        conn.executemany(
            "INSERT INTO entities_fts(entity_id,name,body) VALUES (?,?,?)",
            fts_rows,
        )
        healed["fts_reindexed"] = len(fts_rows)

    conn.commit()
    return healed


def is_tombstoned(
    conn: sqlite3.Connection,
    url: str | None = None,
    canonical_url: str | None = None,
    content_hash: str | None = None,
    kb_id: int | None = None,
) -> bool:
    """주어진 URL, Canonical URL, 또는 Content Hash가 툼스톤(소각된 지문)에 존재하는지 확인."""
    has_tbl = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='purged_tombstones'"
    ).fetchone()
    if not has_tbl:
        return False

    conditions = []
    params: list[Any] = []
    if url:
        conditions.append("url = ?")
        params.append(url)
    if canonical_url:
        conditions.append("canonical_url = ?")
        params.append(canonical_url)
    if content_hash:
        conditions.append("content_hash = ?")
        params.append(content_hash)

    if not conditions:
        return False

    query = f"SELECT 1 FROM purged_tombstones WHERE ({' OR '.join(conditions)})"
    if kb_id is not None:
        query += " AND kb_id = ?"
        params.append(kb_id)
    query += " LIMIT 1"
    row = conn.execute(query, tuple(params)).fetchone()
    return row is not None


def remove_tombstones(
    conn: sqlite3.Connection,
    target: str | None = None,
    *,
    doc_id: str | None = None,
    url: str | None = None,
    canonical_url: str | None = None,
    content_hash: str | None = None,
    pattern: str | None = None,
    kb_id: int | None = None,
) -> dict[str, Any]:
    """등록된 소각 툼스톤을 해제(삭제)하여 문서 재수집 및 재적재를 허용."""
    from ..ingest.normalize import canonicalize_url

    has_tbl = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='purged_tombstones'"
    ).fetchone()
    if not has_tbl:
        return {"removed_count": 0, "removed_tombstones": [], "reset_inbox_count": 0}

    conditions = []
    params: list[Any] = []

    def _add_url_clause(u: str):
        cu = canonicalize_url(u)
        conditions.append("(url = ? OR canonical_url = ? OR url = ? OR canonical_url = ?)")
        params.extend([u, u, cu, cu])

    if doc_id:
        conditions.append("id = ?")
        params.append(doc_id)
    if url:
        _add_url_clause(url)
    if canonical_url:
        _add_url_clause(canonical_url)
    if content_hash:
        conditions.append("content_hash = ?")
        params.append(content_hash)
    if pattern:
        p_str = f"%{pattern}%"
        conditions.append("(id LIKE ? OR url LIKE ? OR canonical_url LIKE ? OR reason LIKE ?)")
        params.extend([p_str, p_str, p_str, p_str])

    if target:
        if target.startswith("doc_"):
            conditions.append("id = ?")
            params.append(target)
        elif target.startswith("http://") or target.startswith("https://"):
            _add_url_clause(target)
        else:
            p_str = f"%{target}%"
            conditions.append("(id = ? OR url = ? OR canonical_url = ? OR url LIKE ? OR canonical_url LIKE ?)")
            params.extend([target, target, target, p_str, p_str])

    if not conditions:
        return {"removed_count": 0, "removed_tombstones": [], "reset_inbox_count": 0}

    where_clause = "(" + " OR ".join(conditions) + ")"
    if kb_id is not None:
        where_clause += " AND kb_id = ?"
        params.append(kb_id)

    matched = conn.execute(
        f"SELECT id, kb_id, url, canonical_url, content_hash, reason, purged_at FROM purged_tombstones WHERE {where_clause}",
        params,
    ).fetchall()
    matched_tombstones = [dict(r) for r in matched]
    if not matched_tombstones:
        return {"removed_count": 0, "removed_tombstones": [], "reset_inbox_count": 0}

    matched_ids = [r["id"] for r in matched_tombstones]
    ph = ",".join("?" for _ in matched_ids)
    del_q = f"DELETE FROM purged_tombstones WHERE id IN ({ph})"
    del_p: list[Any] = list(matched_ids)
    if kb_id is not None:
        del_q += " AND kb_id = ?"
        del_p.append(kb_id)
    conn.execute(del_q, tuple(del_p))

    reset_count = 0
    has_inbox = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='raw_inbox'"
    ).fetchone()
    if has_inbox:
        for t in matched_tombstones:
            candidates = set(filter(None, [t.get("url"), t.get("canonical_url"), t.get("id")]))
            t_theme = t.get("kb_id", 0)
            for cand in candidates:
                upd_inbox = """
                    UPDATE raw_inbox
                    SET status = 'pending', error = NULL, attempts = 0
                    WHERE status IN ('error', 'failed', 'stalled')
                      AND (payload = ? OR payload LIKE ?)
                      AND error LIKE '%tombstone%'
                """
                inbox_p: list[Any] = [cand, f"%{cand}%"]
                if kb_id is not None or t_theme is not None:
                    upd_inbox += " AND kb_id = ?"
                    inbox_p.append(kb_id if kb_id is not None else t_theme)
                cur = conn.execute(upd_inbox, tuple(inbox_p))
                reset_count += cur.rowcount

    conn.commit()
    return {
        "removed_count": len(matched_tombstones),
        "removed_tombstones": matched_tombstones,
        "reset_inbox_count": reset_count,
    }


def record_tombstone(
    conn: sqlite3.Connection,
    identifier: str,
    *,
    reason: str = "manual_tombstone",
    url: str | None = None,
    canonical_url: str | None = None,
    content_hash: str | None = None,
    kb_id: int = 0,
) -> None:
    now = time.time()
    conn.execute(
        """
        INSERT OR REPLACE INTO purged_tombstones (id, kb_id, url, canonical_url, content_hash, reason, purged_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (identifier, kb_id, url, canonical_url, content_hash, reason, now),
    )
    conn.commit()


tombstone = record_tombstone


def _escape_sql_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _sources_like_clause(
    target_ids: list[str],
    *,
    extra_id_col: str | None = None,
    extra_ids: set[str] | None = None,
) -> tuple[str, list[Any]]:
    """Build a SQL LIKE prefilter for JSON sources with an optional ID IN clause."""
    if not target_ids or len(target_ids) > 50:
        return "", []
    if extra_id_col and extra_ids and len(extra_ids) > 500:
        return "", []
    clauses: list[str] = []
    params: list[Any] = []
    for tid in target_ids:
        clauses.append("sources LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_sql_like(json.dumps(str(tid), ensure_ascii=False))}%")
    if extra_id_col and extra_ids:
        sorted_extra = sorted(str(x) for x in extra_ids)
        ph = ",".join("?" for _ in sorted_extra)
        clauses.append(f"{extra_id_col} IN ({ph})")
        params.extend(sorted_extra)
    return "(" + " OR ".join(clauses) + ")", params


def _cleanup_document_proposition_evidence(conn: sqlite3.Connection, document_ids: Sequence[str], *, kb_id: int | None = None) -> int:
    """Remove proposition_evidence rows tied to purged/rolled-back documents and prune orphaned propositions."""
    ids = list(dict.fromkeys(str(did) for did in document_ids if did))
    if not ids or not _table_exists(conn, "proposition_evidence"):
        return 0
    has_propositions = _table_exists(conn, "propositions")
    affected_prop_ids: list[str] = []
    seen_prop_ids: set[str] = set()
    deleted_ev = 0
    for start in range(0, len(ids), 500):
        part = ids[start : start + 500]
        ph = ",".join("?" for _ in part)
        where = f"document_id IN ({ph})"
        params: list[Any] = list(part)
        if kb_id is not None:
            where += " AND kb_id = ?"
            params.append(int(kb_id))
        if has_propositions:
            for r in conn.execute(f"SELECT DISTINCT proposition_id FROM proposition_evidence WHERE {where}", tuple(params)).fetchall():
                pid = str(r[0])
                if pid not in seen_prop_ids:
                    seen_prop_ids.add(pid)
                    affected_prop_ids.append(pid)
        deleted_ev += int(conn.execute(f"DELETE FROM proposition_evidence WHERE {where}", tuple(params)).rowcount)
    if affected_prop_ids and has_propositions:
        affected_rel_triples: list[tuple[int, str, str, str]] = []
        seen_rel_triples: set[tuple[int, str, str, str]] = set()
        for start in range(0, len(affected_prop_ids), 500):
            ap_part = affected_prop_ids[start : start + 500]
            ap_ph = ",".join("?" for _ in ap_part)
            ap_params: list[Any] = list(ap_part)
            kb_filter = ""
            if kb_id is not None:
                kb_filter = " AND kb_id = ?"
                ap_params.append(int(kb_id))
            triple_sql = f"SELECT DISTINCT kb_id, subject_entity_id, predicate, object_entity_id FROM propositions WHERE id IN ({ap_ph}) AND predicate != 'observation' AND object_entity_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id){kb_filter}"
            for trow in conn.execute(triple_sql, tuple(ap_params)).fetchall():
                tkey = (int(trow[0]), str(trow[1]), str(trow[2]), str(trow[3]))
                if tkey not in seen_rel_triples:
                    seen_rel_triples.add(tkey)
                    affected_rel_triples.append(tkey)
            ap_sql = f"DELETE FROM propositions WHERE id IN ({ap_ph}) AND predicate != 'observation' AND NOT EXISTS (SELECT 1 FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id){kb_filter}"
            conn.execute(ap_sql, tuple(ap_params))
        for p_kb, subj_id, pred, obj_id in affected_rel_triples:
            _sync_relation_from_active_propositions(conn, p_kb, subj_id, pred, obj_id)

        id_set = set(ids)
        ent_cache: dict[tuple[int, str], tuple[bool, set[str]]] = {}
        obs_to_delete: list[str] = []
        for start in range(0, len(affected_prop_ids), 500):
            ap_part = affected_prop_ids[start : start + 500]
            ap_ph = ",".join("?" for _ in ap_part)
            obs_sql = f"SELECT id, kb_id, subject_entity_id, literal_text, valid_from, valid_to FROM propositions WHERE id IN ({ap_ph}) AND predicate = 'observation' AND NOT EXISTS (SELECT 1 FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id)"
            obs_params: list[Any] = list(ap_part)
            if kb_id is not None:
                obs_sql += " AND kb_id = ?"
                obs_params.append(int(kb_id))
            for row in conn.execute(obs_sql, tuple(obs_params)).fetchall():
                prop_id = str(row["id"])
                if row["valid_from"] is not None or row["valid_to"] is not None:
                    obs_to_delete.append(prop_id)
                    continue
                prop_kb = int(row["kb_id"])
                subj_id = str(row["subject_entity_id"])
                lit_norm = str(row["literal_text"] or "").strip()
                if not lit_norm:
                    obs_to_delete.append(prop_id)
                    continue
                cache_key = (prop_kb, subj_id)
                cached = ent_cache.get(cache_key)
                if cached is None:
                    ent_row = conn.execute("SELECT observations, sources FROM entities WHERE id = ? AND kb_id = ?", (subj_id, prop_kb)).fetchone()
                    if ent_row is None:
                        cached = (False, set())
                    else:
                        try:
                            parsed_sources = json.loads(ent_row["sources"] or "[]")
                        except Exception:
                            parsed_sources = []
                        has_surviving_source = isinstance(parsed_sources, list) and any(isinstance(src, str) and src.strip() and src.strip() not in id_set for src in parsed_sources)
                        try:
                            parsed_obs = json.loads(ent_row["observations"] or "[]")
                        except Exception:
                            parsed_obs = []
                        obs_set = {o.strip() for o in parsed_obs if isinstance(o, str) and o.strip()} if isinstance(parsed_obs, list) else set()
                        cached = (has_surviving_source, obs_set)
                    ent_cache[cache_key] = cached
                has_surviving_source, obs_set = cached
                if not has_surviving_source or lit_norm not in obs_set:
                    obs_to_delete.append(prop_id)
        for start in range(0, len(obs_to_delete), 500):
            del_part = obs_to_delete[start : start + 500]
            del_ph = ",".join("?" for _ in del_part)
            del_sql = f"DELETE FROM propositions WHERE id IN ({del_ph})"
            del_params: list[Any] = list(del_part)
            if kb_id is not None:
                del_sql += " AND kb_id = ?"
                del_params.append(int(kb_id))
            conn.execute(del_sql, tuple(del_params))

        # The summary of each proposition that stays follows its evidence rows again (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U7). A proposition that stays without an evidence row is not judged: its judgement went with the document. A 'rule_inferred' proposition keeps its value (the inference rule gives it).
        for start in range(0, len(affected_prop_ids), 500):
            st_part = affected_prop_ids[start : start + 500]
            st_ph = ",".join("?" for _ in st_part)
            conn.execute(f"UPDATE propositions SET worldview = NULL WHERE id IN ({st_ph}) AND origin != 'rule_inferred' AND worldview IS NOT NULL AND NOT EXISTS (SELECT 1 FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id)", tuple(st_part))
        sync_proposition_worldview(conn, affected_prop_ids)
    return deleted_ev


def _prune_invalidated_rule_inferred(conn: sqlite3.Connection, *, kb_id: int | None = None) -> tuple[int, int]:
    """Prune active RULE_SYMMETRY and RULE_TRANSITIVE_* propositions (and rule_inferred relations) whose premises no longer survive."""
    if not _table_exists(conn, "propositions"):
        return 0, 0

    if kb_id is not None:
        kb_ids = [int(kb_id)]
    else:
        kb_ids = [int(r[0]) for r in conn.execute("SELECT DISTINCT kb_id FROM propositions WHERE origin = 'rule_inferred' AND superseded_at IS NULL").fetchall()]
    if not kb_ids:
        return 0, 0

    from ..ontology.tbox import get_tbox
    from .temporal import intervals_overlap

    reg = get_tbox()
    has_evidence = _table_exists(conn, "proposition_evidence")
    has_relations = _table_exists(conn, "relations")
    rel_has_origin = has_relations and ("origin" in {str(r[1]) for r in conn.execute("PRAGMA table_info(relations)").fetchall()})
    total_deleted_props = 0
    total_deleted_rels = 0

    for kid in kb_ids:
        rows = conn.execute(
            "SELECT id, subject_entity_id, predicate, object_entity_id, origin, rule_id, valid_from, valid_to FROM propositions WHERE kb_id = ? AND superseded_at IS NULL AND object_entity_id IS NOT NULL AND predicate != 'observation'",
            (kid,),
        ).fetchall()
        if not rows:
            continue

        props: list[dict[str, Any]] = []
        has_target_rules = False
        for r in rows:
            origin = str(r["origin"])
            rule_id = str(r["rule_id"]) if r["rule_id"] is not None else None
            if origin == "rule_inferred" and rule_id in ("RULE_SYMMETRY", "RULE_TRANSITIVE_2HOP", "RULE_TRANSITIVE_3HOP"):
                has_target_rules = True
            pred = str(r["predicate"])
            props.append({
                "id": str(r["id"]),
                "subject_entity_id": str(r["subject_entity_id"]),
                "predicate": pred,
                "canon_pred": reg.canonical_relation_name(pred) or pred,
                "object_entity_id": str(r["object_entity_id"]),
                "origin": origin,
                "rule_id": rule_id,
                "vf": try_normalize_utc_instant(r["valid_from"]),
                "vt": try_normalize_utc_instant(r["valid_to"]),
            })
        if not has_target_rules:
            continue

        asserted_by_triple: dict[tuple[str, str, str], list[tuple[str | None, str | None]]] = {}
        for p in props:
            if p["origin"] in ("asserted", "cross_linked"):
                asserted_by_triple.setdefault((p["subject_entity_id"], p["canon_pred"], p["object_entity_id"]), []).append((p["vf"], p["vt"]))

        invalid_sym_ids: set[str] = set()
        invalid_props: list[dict[str, Any]] = []
        for p in props:
            if p["origin"] != "rule_inferred" or p["rule_id"] != "RULE_SYMMETRY":
                continue
            rdef = reg.get_relation(p["predicate"])
            satisfied = False
            if rdef is not None and rdef.symmetric and rdef.materialize_symmetry and p["subject_entity_id"] != p["object_entity_id"]:
                expected_pred = rdef.inverse_of or rdef.name
                for q_vf, q_vt in asserted_by_triple.get((p["object_entity_id"], expected_pred, p["subject_entity_id"]), ()):
                    if (q_vf == p["vf"] and q_vt == p["vt"]) or (q_vf is None and q_vt is None):
                        satisfied = True
                        break
            if not satisfied:
                invalid_sym_ids.add(p["id"])
                invalid_props.append(p)

        trans_by_pred: dict[str, list[dict[str, Any]]] = {}
        for p in props:
            if p["origin"] == "rule_inferred" and p["rule_id"] in ("RULE_TRANSITIVE_2HOP", "RULE_TRANSITIVE_3HOP"):
                trans_by_pred.setdefault(p["canon_pred"], []).append(p)

        if trans_by_pred:
            surviving_base = [p for p in props if p["id"] not in invalid_sym_ids and p["subject_entity_id"] != p["object_entity_id"] and not str(p["rule_id"] or "").startswith("RULE_TRANSITIVE_")]
            for canon_pred, tlist in trans_by_pred.items():
                rdef = reg.get_relation(canon_pred)
                if rdef is None or not rdef.transitive:
                    invalid_props.extend(tlist)
                    continue
                base_edges = [p for p in surviving_base if p["canon_pred"] == canon_pred]
                out_edges: dict[str, list[dict[str, Any]]] = {}
                for be in base_edges:
                    out_edges.setdefault(be["subject_entity_id"], []).append(be)

                valid_2hop: set[tuple[str, str, str | None, str | None]] = set()
                two_hop_witnesses: list[tuple[str, str, str, str | None, str | None]] = []
                for ab in base_edges:
                    a = ab["subject_entity_id"]
                    b = ab["object_entity_id"]
                    for bc in out_edges.get(b, ()):
                        c = bc["object_entity_id"]
                        if c == a or c == b:
                            continue
                        if not intervals_overlap(ab["vf"], ab["vt"], bc["vf"], bc["vt"]):
                            continue
                        iv_from = ab["vf"] if bc["vf"] is None else (bc["vf"] if ab["vf"] is None else max(ab["vf"], bc["vf"]))
                        iv_to = ab["vt"] if bc["vt"] is None else (bc["vt"] if ab["vt"] is None else min(ab["vt"], bc["vt"]))
                        valid_2hop.add((a, c, iv_from, iv_to))
                        two_hop_witnesses.append((a, b, c, iv_from, iv_to))

                valid_3hop: set[tuple[str, str, str | None, str | None]] = set()
                if any(tp["rule_id"] == "RULE_TRANSITIVE_3HOP" for tp in tlist):
                    for a, b, c, vf2, vt2 in two_hop_witnesses:
                        for cd in out_edges.get(c, ()):
                            d = cd["object_entity_id"]
                            if d in (a, b, c):
                                continue
                            if not intervals_overlap(vf2, vt2, cd["vf"], cd["vt"]):
                                continue
                            iv_from3 = vf2 if cd["vf"] is None else (cd["vf"] if vf2 is None else max(vf2, cd["vf"]))
                            iv_to3 = vt2 if cd["vt"] is None else (cd["vt"] if vt2 is None else min(vt2, cd["vt"]))
                            valid_3hop.add((a, d, iv_from3, iv_to3))

                for tp in tlist:
                    key = (tp["subject_entity_id"], tp["object_entity_id"], tp["vf"], tp["vt"])
                    if tp["rule_id"] == "RULE_TRANSITIVE_2HOP":
                        if key not in valid_2hop:
                            invalid_props.append(tp)
                    elif tp["rule_id"] == "RULE_TRANSITIVE_3HOP":
                        if key not in valid_3hop:
                            invalid_props.append(tp)

        if not invalid_props:
            continue

        invalid_ids = list(dict.fromkeys(p["id"] for p in invalid_props))
        for start in range(0, len(invalid_ids), 500):
            part = invalid_ids[start : start + 500]
            ph = ",".join("?" for _ in part)
            if has_evidence:
                conn.execute(f"DELETE FROM proposition_evidence WHERE proposition_id IN ({ph}) AND kb_id = ?", (*part, kid))
            cur = conn.execute(f"DELETE FROM propositions WHERE id IN ({ph}) AND kb_id = ?", (*part, kid))
            total_deleted_props += int(cur.rowcount or 0)

        if rel_has_origin:
            checked_triples: set[tuple[str, str, str]] = set()
            for p in invalid_props:
                triple = (p["subject_entity_id"], p["predicate"], p["object_entity_id"])
                if triple in checked_triples:
                    continue
                checked_triples.add(triple)
                still_active = conn.execute("SELECT 1 FROM propositions WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND superseded_at IS NULL LIMIT 1", (kid, *triple)).fetchone()
                if still_active is None:
                    rcur = conn.execute("DELETE FROM relations WHERE kb_id = ? AND type = ? AND source_id = ? AND target_id = ? AND origin = 'rule_inferred'", (kid, triple[1], triple[0], triple[2]))
                    total_deleted_rels += int(rcur.rowcount or 0)
                else:
                    _sync_relation_from_active_propositions(conn, kid, triple[0], triple[1], triple[2])

    return total_deleted_props, total_deleted_rels


def rollback_document_graph_contributions(
    conn: sqlite3.Connection,
    target_ids: list[str],
    *,
    prune_orphans: bool = False,
    kb_id: int | None = None,
    commit: bool = True,
    provenance: dict[int, Any] | None = None,
    precomputed_fts: dict[str, tuple[float | None, str]] | None = None,
    keep_entity_ids: Iterable[str] = (),
) -> dict[str, int]:
    """Undo the entity decisions of the specified documents and optionally prune orphan graph nodes.

    A ``MERGE`` decision gives back the state of the entity before the merge; a ``CREATE_NEW`` decision removes from the entity what the document gave, when another document merged into the entity later (``extract.decision.rollback_resolution``). A value that a document that stays also gave stays. ``rolled_back_merges`` counts the ``MERGE`` decisions.

    ``keep_entity_ids``: the prune step does not delete these entities when no source remains; the row, its search row, its embeddings, and its sources stay. The agent path gives the stored entities that its new payload names by reference (``entity_id``, ``source_id``, ``target_id``), because the dry run validated the payload against them (EXTRACTION_PATH_PARITY_DESIGN.md `D22`, `PP2` audit 1, B1).
    """
    if not target_ids:
        return {"rolled_back_merges": 0, "pruned_entities": 0, "pruned_relations": 0, "pruned_proposition_evidence": 0}

    from ..extract.decision import Provenance, get_resolution_log_from_meta, rollback_resolution

    rolled_back_merges = 0
    pruned_entities = 0
    pruned_relations = 0
    pruned_proposition_evidence = 0
    # The entities that a rollback changed: the rollback removes the document from ``sources``, so the prune step below finds such an entity by this set.
    rolled_back_entities: set[str] = set()
    # One record of what each document gave, for each knowledge base, for all documents of this call.
    prov_map: dict[int, Provenance] = provenance if provenance is not None else {}
    affected_kb_ids: set[int] = {int(kb_id)} if kb_id is not None else set()
    if kb_id is None:
        ph_docs = ",".join("?" for _ in target_ids)
        for r in conn.execute(f"SELECT DISTINCT kb_id FROM documents WHERE id IN ({ph_docs})", tuple(target_ids)).fetchall():
            affected_kb_ids.add(int(r[0]))
        if _table_exists(conn, "proposition_evidence"):
            for r in conn.execute(f"SELECT DISTINCT kb_id FROM proposition_evidence WHERE document_id IN ({ph_docs})", tuple(target_ids)).fetchall():
                affected_kb_ids.add(int(r[0]))
        src_like_sql, src_like_p = _sources_like_clause(target_ids)
        if src_like_sql:
            for tbl in ("entities", "relations"):
                for r in conn.execute(f"SELECT DISTINCT kb_id FROM {tbl} WHERE {src_like_sql}", tuple(src_like_p)).fetchall():
                    affected_kb_ids.add(int(r[0]))

    for did in target_ids:
        doc_q = "SELECT meta, kb_id FROM documents WHERE id=?"
        doc_p: list[Any] = [did]
        if kb_id is not None:
            doc_q += " AND kb_id=?"
            doc_p.append(kb_id)
        row = conn.execute(doc_q, tuple(doc_p)).fetchone()
        if not row:
            continue
        doc_kb_id = int(row["kb_id"])
        affected_kb_ids.add(doc_kb_id)
        if not row["meta"]:
            continue
        try:
            meta = json.loads(row["meta"]) if isinstance(row["meta"], str) else row["meta"]
        except Exception:
            continue
        decisions = get_resolution_log_from_meta(meta)
        given = prov_map.setdefault(doc_kb_id, Provenance(conn, doc_kb_id))
        for decision in reversed(decisions):
            if decision.decision in ("MERGE", "CREATE_NEW"):
                # The decisions of a document are in the knowledge base of the document: an entity of another knowledge base is not changed, and no entity changes its knowledge base.
                if rollback_resolution(conn, decision, kb_id=doc_kb_id, document_id=did, gone=target_ids, provenance=given, commit=commit, precomputed_fts=precomputed_fts):
                    rolled_back_merges += decision.decision == "MERGE"
                    rolled_back_entities.add(str(decision.target_entity_id))

    if prune_orphans:
        target_set = set(target_ids)
        keep_set = set(keep_entity_ids)
        ent_conds: list[str] = []
        ent_p: list[Any] = []
        if kb_id is not None:
            ent_conds.append("kb_id=?")
            ent_p.append(kb_id)
        ent_like_sql, ent_like_p = _sources_like_clause(target_ids, extra_id_col="id", extra_ids=rolled_back_entities)
        if ent_like_sql:
            ent_conds.append(ent_like_sql)
            ent_p.extend(ent_like_p)
        ent_q = "SELECT id, sources FROM entities" + (" WHERE " + " AND ".join(ent_conds) if ent_conds else "")
        for r in conn.execute(ent_q, tuple(ent_p)).fetchall():
            try:
                srcs = json.loads(r["sources"] or "[]")
            except Exception:
                srcs = []
            remaining = [s for s in srcs if s not in target_set]
            if len(remaining) != len(srcs) or (not remaining and r["id"] in rolled_back_entities):
                if not remaining and r["id"] in keep_set:
                    continue
                if not remaining:
                    del_ent = "DELETE FROM entities WHERE id=?"
                    del_ent_p: list[Any] = [r["id"]]
                    if kb_id is not None:
                        del_ent += " AND kb_id=?"
                        del_ent_p.append(kb_id)
                    conn.execute(del_ent, tuple(del_ent_p))
                    conn.execute("DELETE FROM entities_fts WHERE entity_id=?", (r["id"],))
                    del_emb = "DELETE FROM embeddings WHERE owner_id=?"
                    del_emb_p: list[Any] = [r["id"]]
                    if kb_id is not None:
                        del_emb += " AND kb_id=?"
                        del_emb_p.append(kb_id)
                    conn.execute(del_emb, tuple(del_emb_p))
                    pruned_entities += 1
                else:
                    upd_ent = "UPDATE entities SET sources=? WHERE id=?"
                    upd_ent_p: list[Any] = [json.dumps(remaining, ensure_ascii=False), r["id"]]
                    if kb_id is not None:
                        upd_ent += " AND kb_id=?"
                        upd_ent_p.append(kb_id)
                    conn.execute(upd_ent, tuple(upd_ent_p))

        rel_conds: list[str] = []
        rel_p: list[Any] = []
        if kb_id is not None:
            rel_conds.append("kb_id=?")
            rel_p.append(kb_id)
        rel_like_sql, rel_like_p = _sources_like_clause(target_ids)
        if rel_like_sql:
            rel_conds.append(rel_like_sql)
            rel_p.extend(rel_like_p)
        rel_q = "SELECT id, kb_id, source_id, type, target_id, sources FROM relations" + (" WHERE " + " AND ".join(rel_conds) if rel_conds else "")
        deleted_rb_triples: list[tuple[int, str, str, str]] = []
        for r in conn.execute(rel_q, tuple(rel_p)).fetchall():
            try:
                srcs = json.loads(r["sources"] or "[]")
            except Exception:
                srcs = []
            remaining = [s for s in srcs if s not in target_set]
            if len(remaining) != len(srcs):
                if not remaining:
                    deleted_rb_triples.append((int(r["kb_id"]), str(r["source_id"]), str(r["type"]), str(r["target_id"])))
                    del_rel = "DELETE FROM relations WHERE id=?"
                    del_rel_p: list[Any] = [r["id"]]
                    if kb_id is not None:
                        del_rel += " AND kb_id=?"
                        del_rel_p.append(kb_id)
                    conn.execute(del_rel, tuple(del_rel_p))
                    pruned_relations += 1
                else:
                    upd_rel = "UPDATE relations SET sources=? WHERE id=?"
                    upd_rel_p: list[Any] = [json.dumps(remaining, ensure_ascii=False), r["id"]]
                    if kb_id is not None:
                        upd_rel += " AND kb_id=?"
                        upd_rel_p.append(kb_id)
                    conn.execute(upd_rel, tuple(upd_rel_p))

        del_dang_cond = """
            (source_id NOT IN (SELECT id FROM entities)
               OR target_id NOT IN (SELECT id FROM entities)
               OR sources = '[]'
               OR sources IS NULL)
        """
        del_dang_p: list[Any] = []
        if kb_id is not None:
            del_dang_cond += " AND kb_id=?"
            del_dang_p.append(kb_id)
        for r in conn.execute(f"SELECT kb_id, source_id, type, target_id FROM relations WHERE {del_dang_cond}", tuple(del_dang_p)).fetchall():
            deleted_rb_triples.append((int(r[0]), str(r[1]), str(r[2]), str(r[3])))
        del_rels = conn.execute(f"DELETE FROM relations WHERE {del_dang_cond}", tuple(del_dang_p))
        if del_rels.rowcount and del_rels.rowcount > 0:
            pruned_relations += del_rels.rowcount

        pruned_proposition_evidence = _cleanup_document_proposition_evidence(conn, target_ids, kb_id=kb_id)
        if deleted_rb_triples and _table_exists(conn, "propositions"):
            has_ev_rb = _table_exists(conn, "proposition_evidence")
            for r_kb_id, src_id, r_type, tgt_id in dict.fromkeys(deleted_rb_triples):
                stale_pids = [
                    str(r[0])
                    for r in conn.execute(
                        """
                        SELECT id FROM propositions
                        WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ?
                          AND superseded_at IS NULL
                          AND NOT EXISTS (
                              SELECT 1 FROM proposition_evidence pe
                              INNER JOIN documents d ON d.id = pe.document_id
                              WHERE pe.proposition_id = propositions.id
                          )
                        """,
                        (r_kb_id, src_id, r_type, tgt_id),
                    ).fetchall()
                ]
                for start in range(0, len(stale_pids), 500):
                    part = stale_pids[start : start + 500]
                    ph = ",".join("?" for _ in part)
                    if has_ev_rb:
                        conn.execute(f"DELETE FROM proposition_evidence WHERE proposition_id IN ({ph}) AND kb_id = ?", (*part, r_kb_id))
                    conn.execute(f"DELETE FROM propositions WHERE id IN ({ph}) AND kb_id = ?", (*part, r_kb_id))
        _, pruned_rule_rels = _prune_invalidated_rule_inferred(conn, kb_id=kb_id)
        pruned_relations += pruned_rule_rels
        if _table_exists(conn, "propositions"):
            from . import inference as tbox_inference

            for kid in sorted(affected_kb_ids):
                if conn.execute("SELECT 1 FROM knowledge_bases WHERE id=?", (kid,)).fetchone() is not None:
                    tbox_inference.detect_and_tag_contradictions(conn, kb_id=kid, dry_run=False, commit=False)

        if commit:
            conn.commit()

    return {"rolled_back_merges": rolled_back_merges, "pruned_entities": pruned_entities, "pruned_relations": pruned_relations, "pruned_proposition_evidence": pruned_proposition_evidence}


def _collect_document_disk_files(data_dir: Path, matched_ids: list[str]) -> list[Path]:
    """Collect existing artifact, image, and attachment files for the target documents."""
    data_path = Path(data_dir)
    artifacts_dir = data_path / "raw" / "artifacts"
    img_dir = data_path / "images"
    attachments_root = data_path / "raw" / "attachments"
    candidates: list[Path] = []
    for did in matched_ids:
        if artifacts_dir.is_dir():
            for ext in (".txt.zst", ".txt.gz"):
                art = artifacts_dir / f"{did}{ext}"
                if art.is_file():
                    candidates.append(art)
        if img_dir.is_dir():
            for img in img_dir.glob(f"{did}_*"):
                if img.is_file():
                    candidates.append(img)
        attachment_dir = attachments_root / did
        if attachment_dir.is_dir():
            for attachment in attachment_dir.rglob("*"):
                if attachment.is_file():
                    candidates.append(attachment)
    return candidates


def _estimate_purge_impact_for_docs(
    conn: sqlite3.Connection,
    target_docs: list[dict[str, Any]],
    disk_files: list[Path],
    *,
    kb_id: int | None = None,
) -> dict[str, Any]:
    """Compute read-only entity, relation, disk, and federation impact counts for matched documents."""
    matched_ids = [str(d["id"]) for d in target_docs]
    target_set = set(matched_ids)
    orphan_entities_count = 0
    shared_entities_count = 0
    orphaned_entity_ids: set[str] = set()

    ent_conds: list[str] = []
    ent_p: list[Any] = []
    if kb_id is not None:
        ent_conds.append("kb_id=?")
        ent_p.append(kb_id)
    ent_like_sql, ent_like_p = _sources_like_clause(matched_ids)
    if ent_like_sql:
        ent_conds.append(ent_like_sql)
        ent_p.extend(ent_like_p)
    ent_q = "SELECT id, sources FROM entities" + (" WHERE " + " AND ".join(ent_conds) if ent_conds else "")
    for row in conn.execute(ent_q, tuple(ent_p)).fetchall():
        try:
            srcs = json.loads(row["sources"] or "[]")
        except Exception:
            srcs = []
        if not isinstance(srcs, list) or not any(s in target_set for s in srcs):
            continue
        remaining = [s for s in srcs if s not in target_set]
        if len(remaining) == 0:
            orphan_entities_count += 1
            orphaned_entity_ids.add(str(row["id"]))
        else:
            shared_entities_count += 1

    orphan_relations_count = 0
    rel_conds: list[str] = []
    rel_p: list[Any] = []
    if kb_id is not None:
        rel_conds.append("kb_id=?")
        rel_p.append(kb_id)
    rel_like_sql, rel_like_p = _sources_like_clause(matched_ids)
    if rel_like_sql:
        if orphaned_entity_ids and len(orphaned_entity_ids) <= 500:
            sorted_orphans = sorted(orphaned_entity_ids)
            ph_orphans = ",".join("?" for _ in sorted_orphans)
            rel_conds.append(f"({rel_like_sql} OR source_id IN ({ph_orphans}) OR target_id IN ({ph_orphans}))")
            rel_p.extend([*rel_like_p, *sorted_orphans, *sorted_orphans])
        elif len(orphaned_entity_ids) <= 500:
            rel_conds.append(rel_like_sql)
            rel_p.extend(rel_like_p)
    rel_q = "SELECT id, source_id, target_id, sources FROM relations" + (" WHERE " + " AND ".join(rel_conds) if rel_conds else "")
    for row in conn.execute(rel_q, tuple(rel_p)).fetchall():
        try:
            srcs = json.loads(row["sources"] or "[]")
        except Exception:
            srcs = []
        if not isinstance(srcs, list):
            srcs = []
        has_target = any(s in target_set for s in srcs)
        remaining = [s for s in srcs if s not in target_set]
        endpoint_orphaned = str(row["source_id"]) in orphaned_entity_ids or str(row["target_id"]) in orphaned_entity_ids
        if (has_target and len(remaining) == 0) or endpoint_orphaned:
            orphan_relations_count += 1

    federation_objects_count = 0
    if matched_ids and _table_exists(conn, "federation_objects"):
        ph_matched = ",".join("?" for _ in matched_ids)
        fed_q = f"SELECT COUNT(*) FROM federation_objects WHERE document_id IN ({ph_matched})"
        fed_p: list[Any] = list(matched_ids)
        if kb_id is not None:
            fed_q += " AND kb_id=?"
            fed_p.append(kb_id)
        federation_objects_count = int(conn.execute(fed_q, tuple(fed_p)).fetchone()[0])

    return {
        "purged_count": len(matched_ids),
        "target_documents": target_docs,
        "orphan_entities_count": orphan_entities_count,
        "shared_entities_count": shared_entities_count,
        "orphan_relations_count": orphan_relations_count,
        "disk_files_count": len(disk_files),
        "federation_objects_count": federation_objects_count,
    }


def estimate_document_purge_impact(
    conn: sqlite3.Connection,
    data_dir: Path,
    target_ids: list[str],
    *,
    kb_id: int | None = None,
) -> dict[str, Any]:
    """Read-only blast-radius estimator for purging the given documents."""
    if not target_ids:
        return {
            "purged_count": 0,
            "target_documents": [],
            "orphan_entities_count": 0,
            "shared_entities_count": 0,
            "orphan_relations_count": 0,
            "disk_files_count": 0,
            "federation_objects_count": 0,
        }
    ph = ",".join("?" for _ in target_ids)
    doc_q = f"SELECT id, kb_id, url, canonical_url, title, content_hash, fetched_at FROM documents WHERE id IN ({ph})"
    doc_p: list[Any] = list(target_ids)
    if kb_id is not None:
        doc_q += " AND kb_id = ?"
        doc_p.append(kb_id)
    docs = conn.execute(doc_q, tuple(doc_p)).fetchall()
    target_docs = [dict(d) for d in docs]
    matched_ids = [str(d["id"]) for d in target_docs]
    if not matched_ids:
        return {
            "purged_count": 0,
            "target_documents": [],
            "orphan_entities_count": 0,
            "shared_entities_count": 0,
            "orphan_relations_count": 0,
            "disk_files_count": 0,
            "federation_objects_count": 0,
        }
    disk_files = _collect_document_disk_files(data_dir, matched_ids)
    return _estimate_purge_impact_for_docs(conn, target_docs, disk_files, kb_id=kb_id)


def purge_document_cascade(
    conn: sqlite3.Connection,
    data_dir: Path,
    target_ids: list[str],
    reason: str = "manual_purge",
    dry_run: bool = False,
    tombstone: bool = True,
    progress_callback: Callable[[str], None] | None = None,
    kb_id: int | None = None,
    heal: bool = True,
    vacuum: bool = True,
) -> dict[str, Any]:
    """오염 문서를 L1/L2/DB/그래프/디스크에서 원자적으로 연쇄 소각.

    ``heal``: run ``heal_graph`` after the deletion. ``vacuum``: run the WAL checkpoint and ``VACUUM`` after it. A caller that already cleaned the graph of the documents (``rollback_document_graph_contributions`` with ``prune_orphans``) and that purges often (the copy of a contribution) sets both to False; then ``graph_healed`` is None and ``vacuum_executed`` is False.
    """
    import time

    if isinstance(target_ids, Path) and isinstance(reason, (list, tuple, set)):
        target_ids = list(reason)
        reason = "manual_purge"

    if not target_ids:
        return {"purged_count": 0, "target_documents": [], "tombstone_recorded": tombstone}

    ph = ",".join("?" for _ in target_ids)
    doc_q = f"SELECT id, kb_id, url, canonical_url, title, content_hash, fetched_at FROM documents WHERE id IN ({ph})"
    doc_p: list[Any] = list(target_ids)
    if kb_id is not None:
        doc_q += " AND kb_id = ?"
        doc_p.append(kb_id)

    # 1. 대상 문서 상세 조회
    docs = conn.execute(doc_q, tuple(doc_p)).fetchall()
    target_docs = [dict(d) for d in docs]
    matched_ids = [d["id"] for d in target_docs]

    if not matched_ids:
        return {"purged_count": 0, "target_documents": [], "tombstone_recorded": tombstone}

    ph_matched = ",".join("?" for _ in matched_ids)

    # 2. 로컬 디스크 파일 경로 탐색
    data_path = Path(data_dir)
    attachments_root = data_path / "raw" / "attachments"
    unlinked_candidates = _collect_document_disk_files(data_path, matched_ids)

    if dry_run:
        # Dry-run 보고서 반환
        impact = _estimate_purge_impact_for_docs(conn, target_docs, unlinked_candidates, kb_id=kb_id)
        return {
            "dry_run": True,
            "purged_count": len(matched_ids),
            "target_documents": target_docs,
            "disk_files_count": len(unlinked_candidates),
            "disk_files": [str(p) for p in unlinked_candidates[:50]],
            "tombstone_recorded": tombstone,
            "orphan_entities_count": impact["orphan_entities_count"],
            "shared_entities_count": impact["shared_entities_count"],
            "orphan_relations_count": impact["orphan_relations_count"],
            "federation_objects_count": impact["federation_objects_count"],
        }

    # 3. 실제 소각 실행 (DB 트랜잭션)
    if progress_callback:
        progress_callback("L1 인박스 및 DB 레코드 원자적 연쇄 삭제 중...")

    stats: dict[str, Any] = {
        "dry_run": False,
        "purged_count": len(matched_ids),
        "target_documents": target_docs,
        "tombstone_recorded": tombstone,
        "purged_tombstones_registered": len(matched_ids) if tombstone else 0,
    }

    provenance_plan: dict[int, Any] | None = None
    precomputed_fts_plan: dict[str, tuple[float | None, str]] | None = None
    if not conn.in_transaction:
        from ..extract.decision import prepare_document_rollback_plan

        provenance_plan, precomputed_fts_plan = prepare_document_rollback_plan(conn, matched_ids, kb_id=kb_id)

    try:
        if not conn.in_transaction:
            run_with_busy_retry(lambda: conn.execute("BEGIN IMMEDIATE"))
        stats["graph_rollback"] = rollback_document_graph_contributions(
            conn,
            matched_ids,
            prune_orphans=(not heal),
            kb_id=kb_id,
            commit=False,
            provenance=provenance_plan,
            precomputed_fts=precomputed_fts_plan,
        )
        now = time.time()
        if tombstone:
            for d in target_docs:
                row_theme = kb_id if kb_id is not None else d.get("kb_id", 0)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO purged_tombstones (id, kb_id, url, canonical_url, content_hash, reason, purged_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (d["id"], row_theme, d.get("url"), d.get("canonical_url"), d.get("content_hash"), reason, now),
                )

        where_th = f" AND kb_id = {kb_id}" if kb_id is not None else ""
        # 8개 DB 테이블 연쇄 삭제
        stats["deleted_expand_queue"] = conn.execute(
            f"DELETE FROM expand_queue WHERE document_id IN ({ph_matched}){where_th}", matched_ids
        ).rowcount
        stats["deleted_same_subject_shadow"] = conn.execute(
            f"DELETE FROM same_subject_shadow WHERE (parent_document_id IN ({ph_matched}) OR child_document_id IN ({ph_matched})){where_th}",
            (*matched_ids, *matched_ids),
        ).rowcount
        stats["deleted_refresh_queue"] = conn.execute(
            f"DELETE FROM refresh_queue WHERE document_id IN ({ph_matched}){where_th}", matched_ids
        ).rowcount
        # The permalink of a purged document stays in the registry as gone: the token is not given again, and the address gives 410.
        stats["gone_permalinks"] = conn.execute(
            f"UPDATE permalinks SET gone_at=COALESCE(gone_at, unixepoch()), link_access=0 WHERE kind='document' AND alias_of IS NULL AND target IN ({ph_matched})", matched_ids
        ).rowcount
        stats["deleted_document_snapshots"] = conn.execute(
            f"DELETE FROM document_snapshots WHERE document_id IN ({ph_matched}){where_th}", matched_ids
        ).rowcount
        stats["deleted_proposition_evidence"] = int(stats["graph_rollback"].get("pruned_proposition_evidence", 0)) + _cleanup_document_proposition_evidence(conn, matched_ids, kb_id=kb_id)
        stats["deleted_extractions"] = conn.execute(
            f"DELETE FROM extractions WHERE document_id IN ({ph_matched}){where_th}", matched_ids
        ).rowcount
        stats["deleted_proposals"] = conn.execute(
            f"DELETE FROM proposals WHERE document_id IN ({ph_matched}){where_th}", matched_ids
        ).rowcount
        stats["deleted_raw_inbox"] = conn.execute(
            f"DELETE FROM raw_inbox WHERE document_id IN ({ph_matched}){where_th}", matched_ids
        ).rowcount
        if _table_exists(conn, "document_merges"):
            from . import document_merge

            stats["document_merge_transitions"] = document_merge.handle_member_purge(conn, matched_ids, reason=reason, kb_id=kb_id, now=now)
        if _table_exists(conn, "document_minhash_bands"):
            conn.execute(f"DELETE FROM document_minhash_bands WHERE document_id IN ({ph_matched}){where_th}", matched_ids)
        where_src_kb = f" AND source_kb_id = {kb_id}" if kb_id is not None else ""
        if _table_exists(conn, "cross_layer_bridge_suggestions"):
            stats["deleted_cross_layer_bridge_suggestions"] = conn.execute(
                f"DELETE FROM cross_layer_bridge_suggestions WHERE source_document_id IN ({ph_matched}){where_src_kb}",
                matched_ids,
            ).rowcount
            if not heal:
                conn.execute(
                    f"DELETE FROM cross_layer_bridge_suggestions WHERE source_entity_id NOT IN (SELECT id FROM entities){where_src_kb}"
                )
        if _table_exists(conn, "cross_layer_bridges"):
            stats["staled_cross_layer_bridges"] = conn.execute(
                f"UPDATE cross_layer_bridges SET status='stale', source_document_id=NULL, updated_at=? WHERE source_document_id IN ({ph_matched}){where_src_kb} AND status != 'rejected'",
                (now, *matched_ids),
            ).rowcount
            if not heal:
                conn.execute(
                    f"DELETE FROM cross_layer_bridges WHERE source_entity_id NOT IN (SELECT id FROM entities){where_src_kb}"
                )
        stats["deleted_documents"] = conn.execute(
            f"DELETE FROM documents WHERE id IN ({ph_matched}){where_th}", matched_ids
        ).rowcount
        # SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 9.6: a purged copy in a shared knowledge base is a removed contribution. ``contributions`` sets the state itself (and clears ``document_id``) before it purges, so this step only takes a purge from another entry point.
        if _table_exists(conn, "kb_contributions"):
            stats["removed_contributions"] = conn.execute(
                f"UPDATE kb_contributions SET state='removed', document_id=NULL, decision_reason='other', decided_at=?, updated_at=? WHERE document_id IN ({ph_matched}){where_th}",
                (now, now, *matched_ids),
            ).rowcount

        # Fedify sidecar design Section 9.4: a purged document that was published gets a tombstone and a Delete task, in this transaction.
        from . import federation as federation_store

        by_theme: dict[int, list[str]] = {}
        for d in target_docs:
            by_theme.setdefault(int(d["kb_id"]), []).append(str(d["id"]))
        stats["federation_delete_tasks"] = sum(len(federation_store.retract_objects(conn, kb_id=tid_, document_ids=doc_ids, now=now)) for tid_, doc_ids in by_theme.items())
        if not heal:
            _prune_invalidated_rule_inferred(conn, kb_id=kb_id)
            if _table_exists(conn, "propositions"):
                from . import inference as tbox_inference

                for tid_ in sorted(by_theme):
                    if conn.execute("SELECT 1 FROM knowledge_bases WHERE id=?", (tid_,)).fetchone() is not None:
                        tbox_inference.detect_and_tag_contradictions(conn, kb_id=tid_, dry_run=False, commit=False)

        conn.commit()
    except Exception:
        conn.rollback()
        raise

    # 4. 물리 파일 Unlink
    if progress_callback:
        progress_callback(f"물리 아티팩트 및 첨부 디스크 파일 삭제 중 ({len(unlinked_candidates)}개 파일)...")

    unlinked_count = 0
    for p in unlinked_candidates:
        try:
            if p.is_file():
                p.unlink()
                unlinked_count += 1
        except Exception:
            pass
    for did in matched_ids:
        attachment_dir = attachments_root / did
        if attachment_dir.exists():
            try:
                shutil.rmtree(attachment_dir)
            except Exception:
                pass
    stats["disk_files_unlinked"] = unlinked_count

    # §5.4: 문서 소각 시 CDN 캐시 무효화 훅 트리거
    try:
        from .media import trigger_cdn_invalidation
        trigger_cdn_invalidation([f"doc_{did}" for did in matched_ids])
    except Exception:
        pass

    # 5. 지식그래프 참조 무결성 수복
    if heal and progress_callback:
        progress_callback("지식그래프 끊긴 참조 정리 및 FTS 재구축 중...")

    stats["graph_healed"] = heal_graph(conn, progress_callback=progress_callback, kb_id=kb_id) if heal else None

    # 6. DB 공간 회수 (VACUUM)
    stats["vacuum_executed"] = False
    if vacuum:
        if progress_callback:
            progress_callback("데이터베이스 물리 압축(VACUUM) 및 용량 회수 중...")
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
            stats["vacuum_executed"] = True
        except Exception:
            stats["vacuum_executed"] = False

    return stats


def audit_residuals(
    conn: sqlite3.Connection,
    data_dir: Path,
    pattern_or_id: str | None = None,
    kb_id: int | None = None,
) -> dict[str, Any]:
    """오염 잔재 0건 여부 및 시스템 스토리지 무결성 전수 감사."""
    from .raw import _artifacts_dir, _images_dir

    report: dict[str, Any] = {
        "pattern": pattern_or_id or "",
        "clean": True,
        "matching_documents_count": 0,
        "matching_documents": [],
        "matching_inbox_count": 0,
        "matching_extractions_count": 0,
        "matching_snapshots_count": 0,
        "matching_entity_sources_count": 0,
        "matching_relation_sources_count": 0,
        "matching_disk_artifacts_count": 0,
        "matching_disk_images_count": 0,
        "purged_tombstones_count": 0,
        "tombstone_violations_count": 0,
        "freelist_pages": 0,
        "reclaimable_bytes": 0,
    }

    # 1. 툼스톤 통계
    has_tomb = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='purged_tombstones'"
    ).fetchone()
    if has_tomb:
        tomb_q = "SELECT COUNT(*) FROM purged_tombstones"
        tomb_p: list[Any] = []
        if kb_id is not None:
            tomb_q += " WHERE kb_id = ?"
            tomb_p.append(kb_id)
        report["purged_tombstones_count"] = conn.execute(tomb_q, tuple(tomb_p)).fetchone()[0]
        viol_q = """
            SELECT d.id, d.url FROM documents d
            JOIN purged_tombstones t ON (d.id = t.id 
               OR (d.canonical_url = t.canonical_url AND t.canonical_url IS NOT NULL)
               OR (d.content_hash = t.content_hash AND t.content_hash IS NOT NULL))
        """
        viol_p: list[Any] = []
        if kb_id is not None:
            viol_q += " WHERE d.kb_id = ? AND t.kb_id = ?"
            viol_p.extend([kb_id, kb_id])
        violations = conn.execute(viol_q, tuple(viol_p)).fetchall()
        report["tombstone_violations_count"] = len(violations)
        if len(violations) > 0:
            report["clean"] = False

    if pattern_or_id:
        patt = f"%{pattern_or_id}%"
        # 2. documents 매칭
        doc_q = "SELECT id, url, title FROM documents WHERE (id LIKE ? OR url LIKE ? OR canonical_url LIKE ? OR title LIKE ? OR raw_text LIKE ?)"
        doc_p: list[Any] = [patt, patt, patt, patt, patt]
        if kb_id is not None:
            doc_q += " AND kb_id = ?"
            doc_p.append(kb_id)
        docs = conn.execute(doc_q, tuple(doc_p)).fetchall()
        report["matching_documents_count"] = len(docs)
        report["matching_documents"] = [dict(d) for d in docs[:20]]

        # 3. raw_inbox 매칭
        inbox_q = "SELECT COUNT(*) FROM raw_inbox WHERE (document_id LIKE ? OR payload LIKE ?)"
        inbox_p: list[Any] = [patt, patt]
        if kb_id is not None:
            inbox_q += " AND kb_id = ?"
            inbox_p.append(kb_id)
        report["matching_inbox_count"] = conn.execute(inbox_q, tuple(inbox_p)).fetchone()[0]

        # 4. extractions 매칭
        ext_q = "SELECT COUNT(*) FROM extractions WHERE (document_id LIKE ? OR raw_response LIKE ?)"
        ext_p: list[Any] = [patt, patt]
        if kb_id is not None:
            ext_q += " AND kb_id = ?"
            ext_p.append(kb_id)
        report["matching_extractions_count"] = conn.execute(ext_q, tuple(ext_p)).fetchone()[0]

        # 5. snapshots 매칭
        snap_q = "SELECT COUNT(*) FROM document_snapshots WHERE (document_id LIKE ? OR raw_text LIKE ?)"
        snap_p: list[Any] = [patt, patt]
        if kb_id is not None:
            snap_q += " AND kb_id = ?"
            snap_p.append(kb_id)
        report["matching_snapshots_count"] = conn.execute(snap_q, tuple(snap_p)).fetchone()[0]

        # 6. entities / relations sources 매칭
        ent_q = "SELECT COUNT(*) FROM entities WHERE sources LIKE ?"
        ent_p: list[Any] = [patt]
        if kb_id is not None:
            ent_q += " AND kb_id = ?"
            ent_p.append(kb_id)
        report["matching_entity_sources_count"] = conn.execute(ent_q, tuple(ent_p)).fetchone()[0]

        rel_q = "SELECT COUNT(*) FROM relations WHERE sources LIKE ?"
        rel_p: list[Any] = [patt]
        if kb_id is not None:
            rel_q += " AND kb_id = ?"
            rel_p.append(kb_id)
        report["matching_relation_sources_count"] = conn.execute(rel_q, tuple(rel_p)).fetchone()[0]

        # 7. 디스크 파일 매칭
        art_dir = _artifacts_dir(data_dir)
        img_dir = _images_dir(data_dir)
        art_matches = list(art_dir.glob(f"*{pattern_or_id}*"))
        img_matches = list(img_dir.glob(f"*{pattern_or_id}*"))
        report["matching_disk_artifacts_count"] = len(art_matches)
        report["matching_disk_images_count"] = len(img_matches)

        total_matches = (
            len(docs)
            + report["matching_inbox_count"]
            + report["matching_extractions_count"]
            + report["matching_snapshots_count"]
            + report["matching_entity_sources_count"]
            + report["matching_relation_sources_count"]
            + len(art_matches)
            + len(img_matches)
        )
        if total_matches > 0:
            report["clean"] = False

    # 8. DB Freelist 측정
    freelist_count = conn.execute("PRAGMA freelist_count").fetchone()[0]
    page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    report["freelist_pages"] = freelist_count
    report["reclaimable_bytes"] = freelist_count * page_size

    return report


# --- 원문 절단(Truncation) 탐지 및 메타데이터 소급 갱신 ---

def scan_truncation_status(
    conn: sqlite3.Connection,
    doc_id: str | None = None,
    kb_id: int | None = None,
) -> dict:
    """데이터베이스 내 문서들의 원문 절단(슬라이싱) 현황 및 메타데이터 기록 상태 스캔.

    - content_hash 불일치: 수집 당시 원문 전체로 계산된 hash != DB에 저장된 raw_text hash
    - 산문(Prose) 20,000자 상한: 표를 제외한 본문 글자 수가 20,000자에 도달
    - raw_truncated 메타데이터 기록 여부 분류
    """
    from ..extract.table_budget import extract_tables_from_text
    from ..ingest.normalize import content_hash

    where_clauses = []
    params: list[Any] = []
    if doc_id:
        where_clauses.append("id = ?")
        params.append(doc_id)
    if kb_id is not None:
        where_clauses.append("kb_id = ?")
        params.append(kb_id)

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    rows = conn.execute(
        f"SELECT id, title, url, source_type, raw_text, content_hash, meta "
        f"FROM documents {where_sql} ORDER BY fetched_at DESC, id DESC",
        tuple(params),
    ).fetchall()

    total = len(rows)
    intact_count = 0
    recorded_truncated = 0
    unmarked_truncated = 0
    unmarked_items = []

    for r in rows:
        meta_raw = r["meta"]
        meta = {}
        if meta_raw:
            try:
                meta = json.loads(meta_raw)
            except Exception:
                meta = {}

        raw_text = r["raw_text"] or ""
        raw_len = len(raw_text)
        src_type = r["source_type"] or "web"

        from ..ingest.source_types import BODY_ONLY_HASH_SOURCE_TYPES, is_synthetic_source_type

        if is_synthetic_source_type(src_type):
            intact_count += 1
            continue

        # 1. content_hash 재계산
        if src_type in BODY_ONLY_HASH_SOURCE_TYPES:
            calc_hash = content_hash(raw_text)
        else:
            calc_hash = content_hash(r["title"] or "", raw_text)

        hash_mismatch = bool(r["content_hash"] and calc_hash != r["content_hash"])

        # 2. 산문(Prose) 상한 검사
        from ..core.config import get_settings

        settings = get_settings()
        budget = settings.pdf_max_extract_chars if src_type == "pdf" else settings.raw_char_budget
        tables, prose_parts = extract_tables_from_text(raw_text)
        prose_len = sum(len(p) for p in prose_parts)
        is_limit = (budget > 0 and (prose_len == budget or raw_len == budget)) or (src_type != "pdf" and (prose_len == 20000 or raw_len == 20000))

        # 3. 메타데이터 기록 상태
        is_meta_truncated = bool(meta.get("raw_truncated"))
        is_actually_truncated = hash_mismatch or is_limit or is_meta_truncated

        reasons = []
        if hash_mismatch:
            reasons.append("hash_mismatch (원문 > 적재본)")
        if is_limit:
            reasons.append(f"{budget}char_limit (산문 {prose_len}자 / 전체 {raw_len}자)")

        if is_meta_truncated:
            recorded_truncated += 1
        elif is_actually_truncated:
            unmarked_truncated += 1
            unmarked_items.append({
                "id": r["id"],
                "title": r["title"] or "(제목 없음)",
                "url": r["url"] or "",
                "source_type": src_type,
                "raw_len": raw_len,
                "prose_len": prose_len,
                "table_count": len(tables),
                "hash_mismatch": hash_mismatch,
                "is_limit": is_limit,
                "reasons": reasons,
                "meta": meta,
            })
        else:
            intact_count += 1

    return {
        "total_documents": total,
        "intact_count": intact_count,
        "recorded_truncated_count": recorded_truncated,
        "unmarked_truncated_count": unmarked_truncated,
        "unmarked_items": unmarked_items,
    }


def backfill_truncation_metadata(
    conn: sqlite3.Connection,
    *,
    doc_id: str | None = None,
    force: bool = False,
    mark_refresh: bool = False,
    kb_id: int | None = None,
) -> dict:
    """메타데이터를 누락한 절단 문서의 documents.meta에 raw_truncated를 소급 갱신."""
    from ..extract.table_budget import extract_tables_from_text
    from ..ingest.normalize import content_hash

    scan = scan_truncation_status(conn, doc_id=doc_id, kb_id=kb_id)
    targets = scan["unmarked_items"]

    if force:
        where_clauses = []
        params: list[Any] = []
        if doc_id:
            where_clauses.append("id = ?")
            params.append(doc_id)
        if kb_id is not None:
            where_clauses.append("kb_id = ?")
            params.append(kb_id)
        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        rows = conn.execute(
            f"SELECT id, title, url, source_type, raw_text, content_hash, meta "
            f"FROM documents {where_sql}",
            tuple(params),
        ).fetchall()
        targets = []
        for r in rows:
            meta = {}
            if r["meta"]:
                try:
                    meta = json.loads(r["meta"])
                except Exception:
                    meta = {}
            raw_text = r["raw_text"] or ""
            src_type = r["source_type"] or "web"

            from ..ingest.source_types import BODY_ONLY_HASH_SOURCE_TYPES, is_synthetic_source_type

            if is_synthetic_source_type(src_type):
                continue

            if src_type in BODY_ONLY_HASH_SOURCE_TYPES:
                calc_hash = content_hash(raw_text)
            else:
                calc_hash = content_hash(r["title"] or "", raw_text)
            hash_mismatch = bool(r["content_hash"] and calc_hash != r["content_hash"])
            tables, prose_parts = extract_tables_from_text(raw_text)
            prose_len = sum(len(p) for p in prose_parts)
            from ..core.config import get_settings

            settings = get_settings()
            budget = settings.pdf_max_extract_chars if src_type == "pdf" else settings.raw_char_budget
            is_limit = budget > 0 and ((prose_len == budget) or (len(raw_text) == budget))
            is_trunc = hash_mismatch or is_limit
            targets.append({
                "id": r["id"],
                "title": r["title"] or "(제목 없음)",
                "url": r["url"] or "",
                "source_type": src_type,
                "raw_len": len(raw_text),
                "is_truncated": is_trunc,
                "meta": meta,
            })

    updated_count = 0
    refreshed_count = 0

    for item in targets:
        doc_id_val = item["id"]
        meta = item["meta"]
        raw_len = item.get("raw_len", len(meta.get("raw_text", "")))
        is_trunc = item.get("is_truncated", True)

        meta["raw_truncated"] = is_trunc
        meta["raw_chars"] = raw_len
        if "orig_chars" not in meta and not is_trunc:
            meta["orig_chars"] = raw_len

        upd = "UPDATE documents SET meta=? WHERE id=?"
        upd_p: list[Any] = [json.dumps(meta, ensure_ascii=False), doc_id_val]
        if kb_id is not None:
            upd += " AND kb_id=?"
            upd_p.append(kb_id)
        conn.execute(upd, tuple(upd_p))
        updated_count += 1

        if mark_refresh and is_trunc:
            payload = item.get("url") or item.get("title") or doc_id_val
            enqueue_refresh(conn, document_id=doc_id_val, payload=payload, reason="truncated_backfill", kb_id=kb_id if kb_id is not None else 0)
            refreshed_count += 1

    conn.commit()
    return {
        "scanned_total": scan["total_documents"],
        "updated_count": updated_count,
        "refreshed_count": refreshed_count,
        "items": targets,
    }


def extract_stt_transcript(raw_text: str | None, meta: dict | None = None) -> dict | None:
    """STT가 적용된 문서에 한해 순수 음성 전사 전문과 세그먼트 데이터를 추출 (저작권 보호: 비-STT 문서는 None 반환)."""
    meta_dict = meta or {}
    raw_str = raw_text or ""

    is_stt = bool(
        meta_dict.get("is_stt")
        or meta_dict.get("stt_applied")
        or meta_dict.get("stt")
        or (isinstance(meta_dict.get("transcript_segments"), list) and len(meta_dict["transcript_segments"]) > 0)
        or ("[영상 음성 전사 (STT)]" in raw_str)
        or ("[영상 자막 / 음성 전사 (STT)]" in raw_str)
        or ("[음성 전사 (STT)]" in raw_str)
    )
    if not is_stt:
        return None

    segments = meta_dict.get("transcript_segments") or []
    text_body = ""

    for marker in ["[영상 음성 전사 (STT)]", "[영상 자막 / 음성 전사 (STT)]", "[음성 전사 (STT)]"]:
        if marker in raw_str:
            after = raw_str.split(marker, 1)[1].lstrip("\r\n")
            for end_marker in ["\n\n[영상 설명]", "\n\n[태그]", "\n\n[부록]", "\n\n[출처]"]:
                if end_marker in after:
                    after = after.split(end_marker, 1)[0]
            text_body = after.strip()
            break

    if not text_body and segments:
        lines = []
        for s in segments:
            start_f = float(s.get("start_sec", s.get("start", 0.0)))
            total_sec = int(start_f)
            h = total_sec // 3600
            m = (total_sec % 3600) // 60
            sec = total_sec % 60
            ts = f"{h:02d}:{m:02d}:{sec:02d}" if h > 0 else f"{m:02d}:{sec:02d}"
            txt = str(s.get("text", "")).strip()
            lines.append(f"[{ts}] {txt}")
        text_body = "\n".join(lines)

    if not text_body and not segments:
        return None

    duration_sec = float(meta_dict.get("duration_sec") or 0.0)
    last_end = 0.0
    if segments:
        last_end = float(segments[-1].get("end_sec", segments[-1].get("end", 0.0)))
    duration_gap = bool(duration_sec > 0 and last_end > 0 and (duration_sec - last_end > 120.0))

    stt_truncated = bool(
        meta_dict.get("stt_truncated")
        or meta_dict.get("raw_truncated")
        or duration_gap
    )

    return {
        "text": text_body,
        "segments": segments,
        "duration_sec": duration_sec,
        "is_stt": True,
        "stt_truncated": stt_truncated,
    }


def scan_stt_documents(
    conn: sqlite3.Connection,
    doc_id: str | None = None,
    kb_id: int | None = None,
) -> dict:
    """데이터베이스 내 문서들 중 STT(음성 인식/전사) 적용 문서 및 절단/본문 작성 상태 스캔.

    판정 기준:
    1. STT 적용 감지: meta.is_stt 플래그, transcript_segments 존재, 오디오 캐시 사용, STT 본문 헤더
    2. STT 절단(Truncation) 감지:
       - 글자 수 상한 슬라이싱 (stt_truncated, raw_truncated, orig_chars > raw_chars)
       - 재생 시간 갭 (duration_sec 대비 마지막 세그먼트 간 120초 이상 차이)
    3. 본문 작성(Detail Written) 연계:
       - 절단된 STT 상태에서 LLM 상세 본문(detail)이 이미 작성되었는지 여부 확인
    """
    where_clauses = []
    params: list[Any] = []
    if doc_id:
        where_clauses.append("id = ?")
        params.append(doc_id)
    if kb_id is not None:
        where_clauses.append("kb_id = ?")
        params.append(kb_id)

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    rows = conn.execute(
        f"SELECT id, title, url, source_type, raw_text, meta, detail "
        f"FROM documents {where_sql} ORDER BY fetched_at DESC, id DESC",
        tuple(params),
    ).fetchall()

    total = len(rows)
    stt_documents = []
    unmarked_items = []
    recorded_stt = 0
    stt_truncated_items = []
    stt_truncated_with_detail_items = []

    for r in rows:
        meta_raw = r["meta"]
        meta = {}
        if meta_raw:
            try:
                meta = json.loads(meta_raw)
            except Exception:
                meta = {}

        raw_text = r["raw_text"] or ""
        raw_len = len(raw_text)
        src_type = r["source_type"] or "web"
        detail = r["detail"] or ""
        has_detail = bool(detail and len(detail.strip()) > 0)

        # 1. 명시적 메타 플래그
        is_meta_stt = bool(meta.get("is_stt") or meta.get("stt_applied") or meta.get("stt"))

        # 2. STT 전사 세그먼트 존재 여부 (STT 실행 시에만 타임스탬프 세그먼트가 생성됨)
        segments = meta.get("transcript_segments")
        has_segments = bool(isinstance(segments, list) and len(segments) > 0)

        # 3. 비디오 오디오 캐시 사용 여부 (오디오 다운로드 및 STT 파이프라인에서만 생성됨)
        has_audio_cache = bool(
            (meta.get("video_cached") or meta.get("video_cache_used"))
            and meta.get("has_transcript")
        )

        # 4. 명시적 STT 본문 헤더
        has_stt_header = (
            "[영상 음성 전사 (STT)]" in raw_text
            or "[영상 자막 / 음성 전사 (STT)]" in raw_text
            or "[음성 전사 (STT)]" in raw_text
        )

        is_stt_detected = is_meta_stt or has_segments or has_audio_cache or has_stt_header

        reasons = []
        if is_meta_stt:
            reasons.append("meta.is_stt")
        if has_segments:
            reasons.append(f"transcript_segments ({len(segments)} segments)")
        if has_audio_cache:
            reasons.append("video audio cache with transcript")
        if has_stt_header:
            reasons.append("raw_text STT header")

        if is_stt_detected:
            # 복합 절단 조건 판정
            duration_sec = float(meta.get("duration_sec") or 0.0)
            last_seg_end = 0.0
            if has_segments:
                last_seg_end = float(segments[-1].get("end_sec", segments[-1].get("end", 0.0)))

            duration_gap = bool(duration_sec > 0 and last_seg_end > 0 and (duration_sec - last_seg_end > 120.0))
            is_sliced = bool(
                meta.get("stt_truncated")
                or meta.get("raw_truncated")
                or (meta.get("orig_chars", 0) > meta.get("raw_chars", 0) > 0)
                or (meta.get("stt_orig_chars", 0) > meta.get("stt_raw_chars", 0) > 0)
            )
            is_stt_truncated = bool(is_sliced or duration_gap)

            trunc_reasons = []
            if is_sliced:
                orig = meta.get("stt_orig_chars") or meta.get("orig_chars") or 0
                raw = meta.get("stt_raw_chars") or meta.get("raw_chars") or raw_len
                if orig > raw > 0:
                    trunc_reasons.append(f"char_limit (원문 {orig:,}자 → 적재 {raw:,}자)")
                else:
                    trunc_reasons.append("char_limit (글자수 상한 슬라이싱)")
            if duration_gap:
                d_min = int(duration_sec // 60)
                s_min = int(last_seg_end // 60)
                trunc_reasons.append(f"duration_gap (전체 {d_min}분 중 {s_min}분까지만 전사됨)")

            item_info = {
                "id": r["id"],
                "title": r["title"] or "(제목 없음)",
                "url": r["url"] or "",
                "source_type": src_type,
                "is_meta_stt": is_meta_stt,
                "reasons": reasons,
                "meta": meta,
                "is_stt_truncated": is_stt_truncated,
                "stt_trunc_reasons": trunc_reasons,
                "has_detail": has_detail,
                "duration_sec": duration_sec,
                "last_seg_end": last_seg_end,
            }
            stt_documents.append(item_info)
            if is_meta_stt:
                recorded_stt += 1
            else:
                unmarked_items.append(item_info)

            if is_stt_truncated:
                stt_truncated_items.append(item_info)
                if has_detail:
                    stt_truncated_with_detail_items.append(item_info)

    return {
        "total_documents": total,
        "stt_detected_count": len(stt_documents),
        "recorded_stt_count": recorded_stt,
        "unmarked_stt_count": len(unmarked_items),
        "unmarked_items": unmarked_items,
        "stt_documents": stt_documents,
        "stt_truncated_count": len(stt_truncated_items),
        "stt_truncated_with_detail_count": len(stt_truncated_with_detail_items),
        "stt_intact_count": len(stt_documents) - len(stt_truncated_items),
        "stt_truncated_items": stt_truncated_items,
        "stt_truncated_with_detail_items": stt_truncated_with_detail_items,
    }


def backfill_stt_metadata(
    conn: sqlite3.Connection,
    *,
    doc_id: str | None = None,
    force: bool = False,
    kb_id: int | None = None,
) -> dict:
    """STT가 적용되었으나 메타데이터(is_stt, stt_truncated)가 누락된 문서에 메타데이터를 소급 갱신."""
    scan = scan_stt_documents(conn, doc_id=doc_id, kb_id=kb_id)
    targets = scan["stt_documents"] if force else scan["unmarked_items"]

    updated_count = 0
    for item in targets:
        doc_id_val = item["id"]
        meta = item["meta"]
        meta["is_stt"] = True
        meta["stt"] = True
        meta["stt_truncated"] = bool(item.get("is_stt_truncated"))

        upd = "UPDATE documents SET meta=? WHERE id=?"
        upd_p: list[Any] = [json.dumps(meta, ensure_ascii=False), doc_id_val]
        if kb_id is not None:
            upd += " AND kb_id=?"
            upd_p.append(kb_id)
        conn.execute(upd, tuple(upd_p))
        updated_count += 1

    conn.commit()
    return {
        "scanned_total": scan["total_documents"],
        "stt_detected_count": scan["stt_detected_count"],
        "stt_truncated_count": scan["stt_truncated_count"],
        "stt_truncated_with_detail_count": scan["stt_truncated_with_detail_count"],
        "updated_count": updated_count,
        "items": targets,
    }


# --- syndication dispatches ---


def create_syndication_dispatch(
    conn: sqlite3.Connection,
    *,
    kb_id: int = 0,
    target_kb_id: int | None = None,
    document_id: str | None = None,
    target_url: str | None = None,
    mode: str = "cross_theme",
    status: str = "pending",
    remote_ref: str | None = None,
    payload: str | None = None,
    error: str | None = None,
    dispatched_by_user_id: int | None = None,
    dispatched_by_account_id: int | None = None,
    applied_focus: str | None = None,
    dispatched_at: float | None = None,
    dispatch_id: str | None = None,
) -> str:
    """Create a new syndication dispatch record."""
    did = dispatch_id or f"disp_{secrets.token_hex(12)}"
    now = time.time()
    disp_at = dispatched_at
    if status == "done" and disp_at is None:
        disp_at = now
    conn.execute(
        """INSERT INTO syndication_dispatches
        (id, kb_id, target_kb_id, document_id,
         target_url, mode, status, remote_ref, payload, error,
         dispatched_by_user_id, dispatched_by_account_id, applied_focus, dispatched_at, created_at, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            did,
            kb_id,
            target_kb_id if target_kb_id is not None else 0,
            document_id,
            target_url,
            mode,
            status,
            remote_ref,
            payload,
            error,
            dispatched_by_user_id,
            dispatched_by_account_id,
            applied_focus,
            disp_at,
            now,
            now,
        ),
    )
    conn.commit()
    return did


def get_syndication_dispatch(
    conn: sqlite3.Connection,
    dispatch_id: str,
    *,
    kb_id: int | None = None,
) -> dict[str, Any] | None:
    """Retrieve a syndication dispatch record by ID."""
    query = "SELECT * FROM syndication_dispatches WHERE id = ?"
    params: list[Any] = [dispatch_id]
    if kb_id is not None:
        query += " AND (kb_id = ? OR target_kb_id = ?)"
        params.extend([kb_id, kb_id])
    row = conn.execute(query, tuple(params)).fetchone()
    if row is None:
        return None
    return dict(row)


def update_syndication_dispatch(
    conn: sqlite3.Connection,
    dispatch_id: str,
    *,
    status: str | None = None,
    error: str | None = None,
    remote_ref: str | None = None,
    dispatched_at: float | None = None,
    applied_focus: str | None = None,
) -> bool:
    """Update an existing syndication dispatch record."""
    clauses: list[str] = ["updated_at = ?"]
    now = time.time()
    params: list[Any] = [now]
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
        if status == "done" and dispatched_at is None:
            dispatched_at = now
    if error is not None:
        clauses.append("error = ?")
        params.append(error)
    if remote_ref is not None:
        clauses.append("remote_ref = ?")
        params.append(remote_ref)
    if dispatched_at is not None:
        clauses.append("dispatched_at = ?")
        params.append(dispatched_at)
    if applied_focus is not None:
        clauses.append("applied_focus = ?")
        params.append(applied_focus)
    params.append(dispatch_id)
    cur = conn.execute(
        f"UPDATE syndication_dispatches SET {', '.join(clauses)} WHERE id = ?",
        tuple(params),
    )
    conn.commit()
    return cur.rowcount > 0


def list_syndication_dispatches(
    conn: sqlite3.Connection,
    *,
    kb_id: int | None = None,
    target_kb_id: int | None = None,
    document_id: str | None = None,
    status: str | None = None,
    mode: str | None = None,
    dispatched_by_account_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """List syndication dispatch records matching given criteria."""
    query = "SELECT * FROM syndication_dispatches"
    conditions: list[str] = []
    params: list[Any] = []
    if kb_id is not None:
        conditions.append("kb_id = ?")
        params.append(kb_id)
    if target_kb_id is not None:
        conditions.append("target_kb_id = ?")
        params.append(target_kb_id)
    if document_id is not None:
        conditions.append("document_id = ?")
        params.append(document_id)
    if status is not None:
        conditions.append("status = ?")
        params.append(status)
    if mode is not None:
        conditions.append("mode = ?")
        params.append(mode)
    if dispatched_by_account_id is not None:
        conditions.append("dispatched_by_account_id = ?")
        params.append(dispatched_by_account_id)
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    rows = conn.execute(query, tuple(params)).fetchall()
    return [dict(row) for row in rows]


def _extract_lineage_llm_models(meta: Any) -> list[str]:
    """Return unique non-embedding LLM models recorded in documents.meta.model_lineage."""
    if not isinstance(meta, dict):
        return []
    lineage = meta.get("model_lineage")
    if not isinstance(lineage, dict):
        return []
    seen: list[str] = []
    stages = lineage.get("stages")
    if isinstance(stages, list):
        for ev in stages:
            if not isinstance(ev, dict):
                continue
            if ev.get("stage") == "embed" or ev.get("status") == "error":
                continue
            m = str(ev.get("final_model") or ev.get("model") or "").strip()
            if m and m not in seen:
                seen.append(m)
    if not seen:
        final_models = lineage.get("final_output_models")
        if isinstance(final_models, dict):
            for stage_name, info in final_models.items():
                if stage_name == "embed" or not isinstance(info, dict):
                    continue
                if info.get("status") == "error":
                    continue
                m = str(info.get("model") or "").strip()
                if m and m not in seen:
                    seen.append(m)
    return seen


def audit_document_models(
    conn: sqlite3.Connection,
    *,
    kb_id: int | None = None,
    model: str | None = None,
    exclude_model: str | None = None,
    since: float | None = None,
    until: float | None = None,
) -> dict[str, Any]:
    """Audit latest extraction model and model_lineage across stored documents."""
    doc_sql = "SELECT id, kb_id, title, url, canonical_url, fetched_at, meta, extraction_status FROM documents WHERE coalesce(extraction_status, 'extracted') != 'pending'"
    doc_params: list[Any] = []
    ext_sql = "SELECT kb_id, document_id, provider, model, prompt_version, created_at FROM extractions WHERE id IN (SELECT MAX(id) FROM extractions"
    ext_params: list[Any] = []
    inbox_sql = "SELECT kb_id, document_id, source, received_at FROM raw_inbox WHERE document_id IS NOT NULL AND id IN (SELECT MAX(id) FROM raw_inbox WHERE document_id IS NOT NULL"
    inbox_params: list[Any] = []
    if kb_id is not None:
        doc_sql += " AND kb_id=?"
        doc_params.append(int(kb_id))
        ext_sql += " WHERE kb_id=?"
        ext_params.append(int(kb_id))
        inbox_sql += " AND kb_id=?"
        inbox_params.append(int(kb_id))
    ext_sql += " GROUP BY kb_id, document_id)"
    inbox_sql += " GROUP BY kb_id, document_id)"

    doc_rows = conn.execute(doc_sql, tuple(doc_params)).fetchall()
    ext_map: dict[tuple[int, str], dict[str, Any]] = {}
    for er in conn.execute(ext_sql, tuple(ext_params)).fetchall():
        ext_map[(int(er["kb_id"]), str(er["document_id"]))] = dict(er)

    inbox_map: dict[tuple[int, str], dict[str, Any]] = {}
    for ir in conn.execute(inbox_sql, tuple(inbox_params)).fetchall():
        inbox_map[(int(ir["kb_id"]), str(ir["document_id"]))] = dict(ir)

    model_counts: dict[str, int] = {}
    mismatch_count = 0
    matched_docs: list[dict[str, Any]] = []

    req_model = model.strip() if isinstance(model, str) and model.strip() else None
    req_exclude = exclude_model.strip() if isinstance(exclude_model, str) and exclude_model.strip() else None

    for dr in doc_rows:
        did = str(dr["id"])
        doc_kb = int(dr["kb_id"])
        ext = ext_map.get((doc_kb, did))
        inbox = inbox_map.get((doc_kb, did))
        ext_provider = str(ext.get("provider") or "") if ext else ""
        ext_model = str(ext.get("model") or "") if ext else ""
        ext_created_at = float(ext["created_at"]) if ext and ext.get("created_at") is not None else None
        fetched_at = float(dr["fetched_at"]) if dr["fetched_at"] is not None else None
        effective_ts = ext_created_at if ext_created_at is not None else (fetched_at or 0.0)

        meta_obj: dict[str, Any] = {}
        if dr["meta"]:
            try:
                parsed_meta = json.loads(dr["meta"])
                if isinstance(parsed_meta, dict):
                    meta_obj = parsed_meta
            except (TypeError, ValueError):
                meta_obj = {}

        lineage_models = _extract_lineage_llm_models(meta_obj)
        lineage_mismatch = bool(lineage_models and ext_model and any(m != ext_model for m in lineage_models))
        if lineage_mismatch:
            mismatch_count += 1

        bucket = ext_model or "(none)"
        model_counts[bucket] = model_counts.get(bucket, 0) + 1

        if since is not None and effective_ts < float(since):
            continue
        if until is not None and effective_ts > float(until):
            continue
        if req_model is not None and ext_model != req_model and req_model not in lineage_models:
            continue
        if req_exclude is not None:
            has_other_lineage = any(m != req_exclude for m in lineage_models)
            if ext_model == req_exclude and not has_other_lineage:
                continue

        matched_docs.append({
            "document_id": did,
            "kb_id": doc_kb,
            "title": dr["title"] or "",
            "url": dr["canonical_url"] or dr["url"] or "",
            "fetched_at": fetched_at,
            "extraction_provider": ext_provider or None,
            "extraction_model": ext_model or None,
            "extraction_created_at": ext_created_at,
            "applied_effort": meta_obj.get("applied_effort"),
            "lineage_models": lineage_models,
            "lineage_mismatch": lineage_mismatch,
            "source": inbox.get("source") if inbox else None,
            "received_at": float(inbox["received_at"]) if inbox and inbox.get("received_at") is not None else None,
        })

    matched_docs.sort(key=lambda item: float(item.get("extraction_created_at") or item.get("fetched_at") or 0.0), reverse=True)
    sorted_counts = dict(sorted(model_counts.items(), key=lambda kv: (-kv[1], kv[0])))
    return {
        "total_documents": len(doc_rows),
        "matched_count": len(matched_docs),
        "mismatch_count": mismatch_count,
        "model_counts": sorted_counts,
        "documents": matched_docs,
    }
