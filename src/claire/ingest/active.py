"""Global active ingest and multi-slot job state manager.

Shares real-time progress and volatile telemetry across processes through
active_jobs/<job_id>.json and active_ingest.json under the data directory.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..core.secret_scrub import scrub_exception, scrub_text

logger = logging.getLogger(__name__)

_STATE_FILENAME = "active_ingest.json"
_JOBS_DIRNAME = "active_jobs"
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CANCEL_SUFFIX = ".cancel.json"
_MAX_EXPENSIVE_JOBS = 4  # server.py 동시 고가 작업 최대 슬롯 수
_STALE_TIMEOUT_SEC = 600.0  # 10분 이상 갱신 없는 작업은 크래시로 간주
_COMPLETED_RETENTION_SEC = 30.0  # 완료 후 30초간 클라이언트에 완료 상태 유지
_MAX_JOB_EVENTS = 16  # Keep only the most recent volatile events per active job.

_local = threading.local()


def empty_job_counts() -> dict[str, int]:
    """Return a fresh volatile counter dict for an active job."""
    return {
        "entities_created": 0,
        "entities_linked": 0,
        "relations_added": 0,
    }


def _normalize_job_counts(counts: dict[str, Any] | None) -> dict[str, int]:
    base = empty_job_counts()
    if not isinstance(counts, dict):
        return base
    for key in base:
        val = counts.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            base[key] = max(0, int(val))
    return base


def increment_job_counts_for_decision(counts: dict[str, Any] | None, decision: str) -> dict[str, int]:
    """Return a copy of volatile job counts updated from a real decision event."""
    next_counts = _normalize_job_counts(counts)
    dec = (decision or "").strip().upper()
    if dec == "CREATE_NEW":
        next_counts["entities_created"] += 1
    elif dec == "MERGE":
        next_counts["entities_linked"] += 1
    elif dec == "CROSS_LINK":
        next_counts["relations_added"] += 1
    return next_counts


def _normalize_job_event(event: dict[str, Any]) -> dict[str, Any]:
    raw_ts = event.get("ts")
    ts = float(raw_ts) if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) else time.time()
    stage = str(event.get("stage") or "progress")
    if stage == "decision":
        raw_score = event.get("score")
        score = float(raw_score) if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool) else None
        raw_cand = event.get("candidate")
        return {
            "ts": ts,
            "stage": "decision",
            "entity": scrub_text(str(event.get("entity") or "")),
            "decision": str(event.get("decision") or ""),
            "candidate": scrub_text(str(raw_cand)) if raw_cand is not None else None,
            "score": score,
            "reason": scrub_text(str(event.get("reason") or "")),
        }
    return {
        "ts": ts,
        "stage": stage,
        "msg": scrub_text(str(event.get("msg") or "")),
    }


def _append_job_event(state: dict[str, Any], event: dict[str, Any]) -> None:
    events = state.get("events")
    if not isinstance(events, list):
        events = []
    events.append(_normalize_job_event(event))
    if len(events) > _MAX_JOB_EVENTS:
        events = events[-_MAX_JOB_EVENTS:]
    state["events"] = events


class JobHandle:
    """활성 작업에 대한 갱신 핸들."""

    def __init__(
        self,
        data_dir: Path | str | None,
        state: dict[str, Any],
        is_reentrant: bool = False,
    ) -> None:
        self.data_dir = data_dir
        self.state = state
        self.is_reentrant = is_reentrant

    @property
    def job_id(self) -> str:
        return str(self.state.get("job_id") or "")

    def update(
        self,
        *,
        msg: str | None = None,
        stage: str | None = None,
        title: str | None = None,
        doc_id: str | None = None,
        result: dict[str, Any] | None = None,
        event: dict[str, Any] | None = None,
        counts: dict[str, Any] | None = None,
    ) -> None:
        if msg is not None:
            self.state["msg"] = scrub_text(msg)
        if stage is not None:
            self.state["stage"] = stage
        if title is not None:
            self.state["title"] = title
        if doc_id is not None:
            self.state["doc_id"] = doc_id
        if result is not None:
            self.state["result"] = result
        if event is not None:
            _append_job_event(self.state, event)
        if counts is not None:
            self.state["counts"] = _normalize_job_counts(counts)
        self.state["updated_at"] = time.time()
        _save_job(self.data_dir, self.state)
        _sync_active_ingest(self.data_dir)

    def append_event(self, event: dict[str, Any]) -> None:
        """Append one volatile factual event and keep at most _MAX_JOB_EVENTS entries."""
        _append_job_event(self.state, event)
        self.state["updated_at"] = time.time()
        _save_job(self.data_dir, self.state)
        _sync_active_ingest(self.data_dir)

    def to_dict(self) -> dict[str, Any]:
        return dict(self.state)


def _get_state_file(data_dir: Path | str | None) -> Path:
    p = Path(data_dir) if data_dir else Path("data")
    p.mkdir(parents=True, exist_ok=True)
    return p / _STATE_FILENAME


def _get_jobs_dir(data_dir: Path | str | None) -> Path:
    p = Path(data_dir) if data_dir else Path("data")
    jobs_dir = p / _JOBS_DIRNAME
    jobs_dir.mkdir(parents=True, exist_ok=True)
    return jobs_dir


def _job_file_path(data_dir: Path | str | None, job_id: str) -> Path:
    jobs_dir = _get_jobs_dir(data_dir)
    return jobs_dir / f"{job_id}.json"


def _save_job(data_dir: Path | str | None, data: dict[str, Any]) -> None:
    job_id = data.get("job_id")
    if not job_id:
        return
    f = _job_file_path(data_dir, job_id)
    _atomic_write(f, data)


def _job_matches_account(job: dict[str, Any], account_id: int) -> bool:
    job_acc = job.get("account_id")
    if job_acc is not None:
        try:
            return int(job_acc) == account_id
        except (ValueError, TypeError):
            return False
    tid = job.get("kb_id")
    if tid is not None:
        try:
            from ..store.knowledge_base import get_kb_manager
            tm = get_kb_manager()
            theme = tm.get_kb(int(tid))
            return getattr(theme, "account_id", None) == account_id
        except Exception:
            pass
    return False


def _is_valid_job_id(job_id: str) -> bool:
    return isinstance(job_id, str) and bool(_JOB_ID_RE.match(job_id))


def _cancel_file_path(data_dir: Path | str | None, job_id: str) -> Path:
    return _get_jobs_dir(data_dir) / f"{job_id}{_CANCEL_SUFFIX}"


def request_job_cancel(
    data_dir: Path | str | None,
    job_id: str,
    *,
    tombstone: bool = False,
    reason: str = "queue_running_cancel",
) -> dict[str, Any] | None:
    """Write a sibling cancel marker for an active job."""
    if not _is_valid_job_id(job_id):
        return None
    p = Path(data_dir) if data_dir else Path("data")
    job_file = p / _JOBS_DIRNAME / f"{job_id}.json"
    if not job_file.is_file():
        return None
    try:
        job = json.loads(job_file.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(job, dict) or not job.get("active"):
        return None
    marker = {
        "job_id": job_id,
        "requested_at": time.time(),
        "tombstone": bool(tombstone),
        "reason": str(reason or "queue_running_cancel"),
    }
    _atomic_write(_cancel_file_path(data_dir, job_id), marker)
    return marker


def get_job_cancel_request(data_dir: Path | str | None, job_id: str) -> dict[str, Any] | None:
    """Read the cancel marker for a job if it exists."""
    if not _is_valid_job_id(job_id):
        return None
    p = Path(data_dir) if data_dir else Path("data")
    cancel_file = p / _JOBS_DIRNAME / f"{job_id}{_CANCEL_SUFFIX}"
    if not cancel_file.is_file():
        return None
    try:
        data = json.loads(cancel_file.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def clear_job_cancel_request(data_dir: Path | str | None, job_id: str) -> None:
    """Delete the cancel marker for a job when it exists."""
    if not _is_valid_job_id(job_id):
        return
    p = Path(data_dir) if data_dir else Path("data")
    cancel_file = p / _JOBS_DIRNAME / f"{job_id}{_CANCEL_SUFFIX}"
    try:
        cancel_file.unlink(missing_ok=True)
    except Exception:
        pass


def get_active_jobs(data_dir: Path | str | None = None, account_id: int | None = None) -> list[dict[str, Any]]:
    """현재 활성화되어 있거나 최근 완료된 작업 목록 반환 (최대 _MAX_EXPENSIVE_JOBS개)."""
    p = Path(data_dir) if data_dir else Path("data")
    jobs_dir = p / _JOBS_DIRNAME
    jobs: list[dict[str, Any]] = []
    now = time.time()
    active_ids: set[str] = set()

    if jobs_dir.is_dir():
        for f in jobs_dir.glob("*.json"):
            if f.name.endswith(_CANCEL_SUFFIX) or ".tmp." in f.name:
                continue
            try:
                text = f.read_text(encoding="utf-8")
                if not text.strip():
                    continue
                job = json.loads(text)
                if not isinstance(job, dict):
                    continue
                jid = str(job.get("job_id") or f.stem)

                if job.get("active"):
                    updated_at = float(job.get("updated_at") or job.get("started_at") or 0)
                    if now - updated_at > _STALE_TIMEOUT_SEC:
                        try:
                            f.unlink(missing_ok=True)
                        except Exception:
                            pass
                        clear_job_cancel_request(data_dir, jid)
                        continue
                    active_ids.add(jid)
                    cancel_req = get_job_cancel_request(data_dir, jid)
                    job["cancel_requested"] = bool(cancel_req)
                    job["cancel_tombstone"] = bool(cancel_req.get("tombstone")) if cancel_req else False
                else:
                    clear_job_cancel_request(data_dir, jid)
                    job["cancel_requested"] = False
                    job["cancel_tombstone"] = False
                    job["events"] = []
                    completed_at = float(job.get("completed_at") or 0)
                    if now - completed_at > _COMPLETED_RETENTION_SEC:
                        try:
                            f.unlink(missing_ok=True)
                        except Exception:
                            pass
                        continue
                if account_id is not None and not _job_matches_account(job, account_id):
                    continue
                jobs.append(job)
            except Exception as e:
                logger.debug("Failed to read job file %s: %s", f, e)
                continue

        for cf in jobs_dir.glob(f"*{_CANCEL_SUFFIX}"):
            cid = cf.name[: -len(_CANCEL_SUFFIX)]
            if not _is_valid_job_id(cid) or cid not in active_ids:
                try:
                    cf.unlink(missing_ok=True)
                except Exception:
                    pass

    # active_ingest.json에 존재하는 단일 작업이 active_jobs 디렉터리에 없는 경우 동기화 (레거시 단일 슬롯 쓰기 호환)
    single = get_active_ingest(data_dir)
    if single and isinstance(single, dict):
        if account_id is None or _job_matches_account(single, account_id):
            single_id = single.get("job_id")
            if not single_id:
                if single.get("active") and not any(j.get("active") for j in jobs):
                    jobs.append(single)
                elif not single.get("active") and not jobs:
                    jobs.append(single)

    # 활성 작업 우선 정렬, 최신 갱신 순
    jobs.sort(
        key=lambda j: (
            1 if j.get("active") else 0,
            float(j.get("updated_at") or j.get("started_at") or 0),
        ),
        reverse=True,
    )
    return jobs[:_MAX_EXPENSIVE_JOBS]


# Fields of a job that only the account of the job gets: the raw payload (a URL, a file path, or the text of a note) and the internal account and inbox IDs.
_OWNER_ONLY_JOB_FIELDS = ("payload", "account_id", "inbox_id")


def jobs_for_requester(
    jobs: list[dict[str, Any]],
    *,
    account_id: int | None,
    kb_id: int,
    sees_kb_jobs: bool,
) -> list[dict[str, Any]]:
    """Return the jobs that one requester may see, in the order of ``jobs``.

    - A job of the requester's account (``_job_matches_account``): the full job.
    - When ``sees_kb_jobs`` is true, another job of the knowledge base ``kb_id``: a copy without ``_OWNER_ONLY_JOB_FIELDS``. The caller sets ``sees_kb_jobs`` only for a requester who sees the hidden documents of that knowledge base.
    - Each other job is not returned. ``account_id`` None (an anonymous requester) has no own jobs.
    """
    visible: list[dict[str, Any]] = []
    for job in jobs:
        if account_id is not None and _job_matches_account(job, account_id):
            visible.append(job)
            continue
        if not sees_kb_jobs:
            continue
        try:
            job_kb_id = int(job.get("kb_id") or 0)
        except (TypeError, ValueError):
            continue
        if job_kb_id != kb_id:
            continue
        visible.append({key: value for key, value in job.items() if key not in _OWNER_ONLY_JOB_FIELDS})
    return visible


def get_active_jobs_for_account(
    account_id: int,
    data_dir: Path | str | None = None,
) -> list[dict[str, Any]]:
    """특정 계정(account_id) 기준으로 필터링된 활성 작업 목록 반환."""
    return get_active_jobs(data_dir=data_dir, account_id=account_id)


def get_primary_active_job(
    data_dir: Path | str | None = None,
    kb_id: int | None = None,
    *,
    jobs: list[dict[str, Any]] | None = None,
    account_id: int | None = None,
) -> dict[str, Any] | None:
    """요청된 테마의 우선 활성 작업 반환 (해당 테마 작업이 없으면 전체 중 최신 작업).

    jobs 를 주면 그 목록 안에서만 고른다(권한으로 걸러진 목록). 이때는 전 테마 공용인
    레거시 active_ingest.json 으로 폴백하지 않는다.
    """
    if jobs is None:
        jobs = get_active_jobs(data_dir, account_id=account_id)
        if not jobs:
            if account_id is not None:
                single = get_active_ingest(data_dir)
                if single and _job_matches_account(single, account_id):
                    return single
                return None
            return get_active_ingest(data_dir)
    elif not jobs:
        return None

    # 1. 요청 테마의 활성 작업
    if kb_id is not None:
        for j in jobs:
            if j.get("active") and j.get("kb_id") == kb_id:
                return j

    # 2. 전체 활성 작업 중 최신
    for j in jobs:
        if j.get("active"):
            return j

    # 3. 요청 테마의 완료 보존 작업
    if kb_id is not None:
        for j in jobs:
            if j.get("kb_id") == kb_id:
                return j

    # 4. 전체 완료 보존 작업 중 최신
    return jobs[0] if jobs else None


def _sync_active_ingest(data_dir: Path | str | None) -> None:
    """하위 호환성을 위해 primary 작업을 active_ingest.json에 동기화."""
    try:
        primary = get_primary_active_job(data_dir)
        state_file = _get_state_file(data_dir)
        if primary:
            _atomic_write(state_file, primary)
        elif state_file.exists():
            current = get_active_ingest(data_dir)
            if current and current.get("active"):
                _atomic_write(state_file, {"active": False, "completed_at": time.time()})
    except Exception as e:
        logger.debug("Failed to sync active ingest state: %s", e)


def get_active_ingest(data_dir: Path | str | None = None) -> dict[str, Any] | None:
    """현재 활성화되어 있거나 방금 완료된 단일 적재 상태 반환 (하위 호환성)."""
    try:
        f = _get_state_file(data_dir)
        if not f.exists():
            return None
        text = f.read_text(encoding="utf-8")
        if not text.strip():
            return None
        data = json.loads(text)
        now = time.time()

        if data.get("active"):
            updated_at = float(data.get("updated_at") or data.get("started_at") or 0)
            if now - updated_at > _STALE_TIMEOUT_SEC:
                return None
            return data

        # 완료된 상태인 경우 30초 이내면 전달
        completed_at = float(data.get("completed_at") or 0)
        if now - completed_at < _COMPLETED_RETENTION_SEC:
            data["events"] = []
            return data
        return None
    except Exception as e:
        logger.debug("Failed to read active ingest state: %s", e)
        return None


@contextmanager
def active_job(
    data_dir: Path | str | None,
    *,
    kind: str,
    payload: str,
    kb_id: int = 0,
    theme_label: str = "",
    doc_id: str | None = None,
    title: str | None = None,
    source: str = "web",
    account_id: int | None = None,
    inbox_id: int | None = None,
    rendition_job_id: int | None = None,
    template: str | None = None,
    job_id: str | None = None,
) -> Iterator[JobHandle]:
    """멀티 슬롯 활성 작업 컨텍스트 관리자.

    동일 스레드 내 재진입(reentrant) 호출 시 바깥 작업의 job_id 및 테마 정보를 보호하며,
    내부 호출은 상태 파일의 덮어쓰기 없이 진행 상태만 공유 갱신한다.
    """
    current_job: JobHandle | None = getattr(_local, "current_job", None)
    if current_job is not None:
        _local.depth = getattr(_local, "depth", 1) + 1
        inner_handle = JobHandle(data_dir, current_job.state, is_reentrant=True)
        if doc_id and not current_job.state.get("doc_id"):
            current_job.state["doc_id"] = doc_id
        if title and (not current_job.state.get("title") or current_job.state["title"] == current_job.state.get("payload")):
            current_job.state["title"] = title
        if account_id is not None and current_job.state.get("account_id") is None:
            current_job.state["account_id"] = account_id
        if inbox_id is not None and current_job.state.get("inbox_id") is None:
            current_job.state["inbox_id"] = inbox_id
        try:
            yield inner_handle
        finally:
            _local.depth -= 1
        return

    _local.depth = 1
    job_id = job_id if (job_id and _is_valid_job_id(job_id)) else f"j_{secrets.token_hex(4)}"
    clean_payload = re.sub(r"\s+", " ", (payload or "")).strip()
    short_title = title or (clean_payload[:80] + "…" if len(clean_payload) > 80 else clean_payload)
    if account_id is None:
        try:
            from ..store.knowledge_base import get_kb_manager
            tm = get_kb_manager()
            theme = tm.get_kb(kb_id)
            account_id = getattr(theme, "account_id", None)
        except Exception:
            pass
    now = time.time()
    is_rendition = kind == "rendition"
    is_purge = kind == "purge"
    if is_purge:
        default_msg = "문서 소각 준비 중…"
        initial_stage = "purge"
        stages = ["purge", "done"]
    elif is_rendition:
        default_msg = f"{template} 정리본 생성 중…" if template else "원문 분석 및 엔티티 대조 준비 중…"
        initial_stage = "detail"
        stages = ["detail", "done"]
    else:
        default_msg = "원문 분석 및 엔티티 대조 준비 중…"
        initial_stage = "init"
        stages = ["fetch", "extract", "resolve", "detail", "done"]
    state = {
        "active": True,
        "job_id": job_id,
        "kind": kind,
        "payload": clean_payload,
        "source": source,
        "kb_id": kb_id,
        "theme_label": theme_label,
        "account_id": account_id,
        "inbox_id": inbox_id,
        "rendition_job_id": rendition_job_id,
        "template": template,
        "doc_id": doc_id,
        "title": short_title,
        "stage": initial_stage,
        "stages": stages,
        "msg": default_msg,
        "events": [],
        "counts": empty_job_counts(),
        "started_at": now,
        "updated_at": now,
        "completed_at": None,
        "result": None,
    }
    handle = JobHandle(data_dir, state, is_reentrant=False)
    _local.current_job = handle
    _save_job(data_dir, state)
    _sync_active_ingest(data_dir)
    try:
        yield handle
        now = time.time()
        handle.state["active"] = False
        handle.state["events"] = []
        if not handle.state.get("completed_at"):
            handle.state["completed_at"] = now
        handle.state["updated_at"] = now
        if handle.state.get("stage") not in ("error", "done", "cancelled"):
            handle.state["stage"] = "done"
            if not handle.state.get("msg"):
                handle.state["msg"] = "작업 완료"
        _save_job(data_dir, handle.state)
        _sync_active_ingest(data_dir)
    except Exception as exc:
        now = time.time()
        handle.state["active"] = False
        handle.state["events"] = []
        handle.state["completed_at"] = now
        handle.state["updated_at"] = now
        handle.state["stage"] = "error"
        handle.state["msg"] = f"작업 오류: {scrub_exception(exc)}"
        _save_job(data_dir, handle.state)
        _sync_active_ingest(data_dir)
        raise
    finally:
        clear_job_cancel_request(data_dir, job_id)
        _local.current_job = None
        _local.depth = 0


def set_active_ingest(
    data_dir: Path | str | None,
    *,
    payload: str,
    source: str = "web",
    kb_id: int = 0,
    theme_label: str = "",
    title: str | None = None,
    account_id: int | None = None,
) -> None:
    """새 적재 작업 시작 시 호출 (하위 호환성 유지)."""
    current_job: JobHandle | None = getattr(_local, "current_job", None)
    if current_job is not None:
        if title:
            current_job.state["title"] = title
        if account_id is not None and current_job.state.get("account_id") is None:
            current_job.state["account_id"] = account_id
        current_job.state["updated_at"] = time.time()
        _save_job(data_dir, current_job.state)
        _sync_active_ingest(data_dir)
        return

    f = _get_state_file(data_dir)
    now = time.time()
    clean_payload = re.sub(r"\s+", " ", (payload or "")).strip()
    short_title = title or (clean_payload[:80] + "…" if len(clean_payload) > 80 else clean_payload)
    if account_id is None:
        try:
            from ..store.knowledge_base import get_kb_manager
            tm = get_kb_manager()
            theme = tm.get_kb(kb_id)
            account_id = getattr(theme, "account_id", None)
        except Exception:
            pass
    job_id = f"j_{secrets.token_hex(4)}"
    state = {
        "active": True,
        "job_id": job_id,
        "kind": "ingest",
        "payload": clean_payload,
        "source": source,
        "kb_id": kb_id,
        "theme_label": theme_label,
        "account_id": account_id,
        "title": short_title,
        "stage": "init",
        "stages": ["fetch", "extract", "resolve", "detail", "done"],
        "msg": "원문 분석 및 엔티티 대조 준비 중…",
        "events": [],
        "counts": empty_job_counts(),
        "started_at": now,
        "updated_at": now,
        "completed_at": None,
        "result": None,
    }
    _save_job(data_dir, state)
    _atomic_write(f, state)


def update_active_ingest(
    data_dir: Path | str | None,
    *,
    msg: str | None = None,
    stage: str | None = None,
    title: str | None = None,
    doc_id: str | None = None,
    result: dict[str, Any] | None = None,
    event: dict[str, Any] | None = None,
    counts: dict[str, Any] | None = None,
) -> None:
    """Update the active job message, stage, or volatile telemetry."""
    current_job: JobHandle | None = getattr(_local, "current_job", None)
    if current_job is not None:
        current_job.update(
            msg=msg,
            stage=stage,
            title=title,
            doc_id=doc_id,
            result=result,
            event=event,
            counts=counts,
        )
        return

    f = _get_state_file(data_dir)
    current = get_active_ingest(data_dir) or {}
    if not current.get("active"):
        return
    if msg is not None:
        current["msg"] = scrub_text(msg)
    if stage is not None:
        current["stage"] = stage
    if title is not None:
        current["title"] = title
    if doc_id is not None:
        current["doc_id"] = doc_id
    if result is not None:
        current["result"] = result
    if event is not None:
        _append_job_event(current, event)
    if counts is not None:
        current["counts"] = _normalize_job_counts(counts)
    current["updated_at"] = time.time()
    _atomic_write(f, current)
    if current.get("job_id"):
        _save_job(data_dir, current)


def clear_active_ingest(
    data_dir: Path | str | None,
    *,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """적재 완료 또는 실패 시 호출 (하위 호환성 유지)."""
    current_job: JobHandle | None = getattr(_local, "current_job", None)
    if current_job is not None:
        if getattr(_local, "depth", 1) > 1:
            if result:
                current_job.state["result"] = result
            return
        now = time.time()
        current_job.state["active"] = False
        current_job.state["events"] = []
        current_job.state["completed_at"] = now
        current_job.state["updated_at"] = now
        if current_job.state.get("stage") == "cancelled":
            pass
        elif error:
            current_job.state["msg"] = f"적재 오류: {scrub_text(error)}"
            current_job.state["stage"] = "error"
        else:
            current_job.state["msg"] = "적재 및 대조 완료"
            current_job.state["stage"] = "done"
        if result:
            current_job.state["result"] = result
            if result.get("title"):
                current_job.state["title"] = result["title"]
        _save_job(data_dir, current_job.state)
        _sync_active_ingest(data_dir)
        if current_job.job_id:
            clear_job_cancel_request(data_dir, current_job.job_id)
        return

    f = _get_state_file(data_dir)
    current = get_active_ingest(data_dir) or {}
    now = time.time()
    current["active"] = False
    current["events"] = []
    current["completed_at"] = now
    current["updated_at"] = now
    if current.get("stage") == "cancelled":
        pass
    elif error:
        current["msg"] = f"적재 오류: {scrub_text(error)}"
        current["stage"] = "error"
    else:
        current["msg"] = "적재 및 대조 완료"
        current["stage"] = "done"
    if result:
        current["result"] = result
        if result.get("title"):
            current["title"] = result["title"]
    _atomic_write(f, current)
    if current.get("job_id"):
        _save_job(data_dir, current)
        clear_job_cancel_request(data_dir, str(current["job_id"]))


def _atomic_write(file_path: Path, data: dict[str, Any]) -> None:
    tmp = file_path.with_name(f"{file_path.name}.tmp.{secrets.token_hex(4)}")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(file_path)
    except Exception as e:
        logger.debug("Failed to write active state to %s: %s", file_path, e)
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
