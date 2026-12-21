"""Server texts and inputs of TIME_AND_LOG_UNIFICATION_DESIGN TL6b (U1, U4, U6, U7) and the `claire preflight` notes.

The tests run with the process clock in `Asia/Seoul`: a result that depends on the clock of the host is then wrong by 9 hours.
"""

from __future__ import annotations

import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from claire.core.config import Settings
from claire.ontology.base import Document
from claire.store import db as dbm
from claire.store.accounts import AccountStore
from tests.auth_helpers import issue_session_token

NOV_1_UTC = datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def seoul_clock(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TZ", "Asia/Seoul")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _zone_of(zone_account_id: int, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the account ``zone_account_id`` the selected time zone ``name`` where the zone reader reads the account store (the column comes with TL6)."""

    class _StoreWithZone(AccountStore):
        def get(self, account_id: int) -> Any:
            account = super().get(account_id)
            return SimpleNamespace(id=account.id, time_zone=name if account_id == zone_account_id else None, time_zone_seen=None)

    monkeypatch.setattr("claire.store.account_time_zone.AccountStore", _StoreWithZone)


# --- U6: inputs without an offset are UTC ---------------------------------


def test_cli_since_without_offset_is_utc(seoul_clock):
    from claire.cli import _parse_since_timestamp, build_parser

    args = build_parser().parse_args(["regenerate", "--since", "2026-11-01"])
    assert _parse_since_timestamp(args.since) == NOV_1_UTC
    assert _parse_since_timestamp("2026-11-01T09:00:00+09:00") == NOV_1_UTC
    assert _parse_since_timestamp(str(int(NOV_1_UTC))) == NOV_1_UTC
    with pytest.raises(ValueError):
        _parse_since_timestamp("yesterday")


def test_mcp_since_without_offset_is_utc_and_output_is_tr1(seoul_clock):
    from claire.api.mcp_tools import doc_list_impl

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    # One document 1 hour before UTC midnight, one 1 hour after. A Seoul reading of "2026-11-01" (15:00 UTC of 31 October) would include both.
    dbm.insert_document(conn, Document(id="before", url="https://example.com/b", title="B", raw_text="b", source_type="web", content_hash="hb", fetched_at=NOV_1_UTC - 3600))
    dbm.insert_document(conn, Document(id="after", url="https://example.com/a", title="A", raw_text="a", source_type="web", content_hash="ha", fetched_at=NOV_1_UTC + 3600))
    out = doc_list_impl(conn, since="2026-11-01")
    assert [d["id"] for d in out["documents"]] == ["after"]
    assert out["documents"][0]["fetched_at"] == "2026-11-01T01:00:00.000Z"
    assert "error" in doc_list_impl(conn, since="yesterday")


def test_telemetry_since_without_offset_is_utc(tmp_path: Path, seoul_clock):
    from claire.store.telemetry import query_mcp_telemetry, query_telemetry, record_mcp_telemetry, record_telemetry

    record_telemetry(tmp_path, provider="mock", call_type="extract", status="SUCCESS", timestamp=NOV_1_UTC - 3600)
    record_telemetry(tmp_path, provider="mock", call_type="extract", status="SUCCESS", timestamp=NOV_1_UTC + 3600)
    assert [r["timestamp"] for r in query_telemetry(tmp_path, since="2026-11-01")] == [NOV_1_UTC + 3600]
    record_mcp_telemetry(tmp_path, call_type="tool_call", tool_name="doc_list", status="success", duration_ms=1, now_epoch=NOV_1_UTC - 3600)
    record_mcp_telemetry(tmp_path, call_type="tool_call", tool_name="doc_list", status="success", duration_ms=1, now_epoch=NOV_1_UTC + 3600)
    assert [r["timestamp"] for r in query_mcp_telemetry(tmp_path, since="2026-11-01")] == [NOV_1_UTC + 3600]
    # A text that is not a time is refused, not changed into "now" or "all".
    with pytest.raises(ValueError):
        query_telemetry(tmp_path, since="yesterday")
    with pytest.raises(ValueError):
        query_mcp_telemetry(tmp_path, since="yesterday")


# --- U1: Telegram bundle lists --------------------------------------------


def _support_handler(settings: Settings):
    from claire.telegram.bot import build_app

    app = build_app(settings)
    return next(h.callback for h in app.handlers[0] if getattr(h.callback, "__name__", "") == "on_support")


async def _list_text(on_support) -> str:
    msg = AsyncMock()
    msg.reply_text = AsyncMock()
    update = MagicMock()
    update.effective_user = SimpleNamespace(id=100, language_code="ko")
    update.effective_message = msg
    ctx = MagicMock()
    ctx.args = ["bundle", "list"]
    await on_support(update, ctx)
    return msg.reply_text.call_args[0][0]


async def test_bot_bundle_list_with_and_without_account_zone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seoul_clock):
    expires_at = time.time() + 23 * 3600 + 120
    monkeypatch.setattr(
        "claire.ops.support_bundle.list_active_support_bundles",
        lambda data_dir: [{"bundle_id": "sb_1", "token": "tok1", "days_covered": 1, "size_bytes": 1024, "created_at": expires_at - 6 * 3600, "expires_at": expires_at, "account_id": None}],
    )
    settings = Settings(db_path=str(tmp_path / "claire.db"), telegram_bot_token="12345:fake_token_for_test", _env_file=None)
    conn = dbm.connect(settings.db_file)
    dbm.init_db(conn)
    conn.close()
    on_support = _support_handler(settings)

    # Without a zone: a duration from now, no clock time.
    text = await _list_text(on_support)
    assert "sb_1" in text and "23시간 후 만료" in text
    assert re.search(r"\d{2}:\d{2}", text) is None

    # With the zone of the account: the local time with the offset.
    _zone_of(dbm.ADMIN_ACCOUNT_ID, "America/New_York", monkeypatch)
    text = await _list_text(on_support)
    local = datetime.fromtimestamp(expires_at, tz=ZoneInfo("America/New_York"))
    offset = local.strftime("%z")
    assert f"{local.strftime('%Y-%m-%d %H:%M')} (UTC{offset[:3]}:{offset[3:]}) 만료" in text


def test_expiry_text_english_plural_and_past():
    from claire.i18n import use_locale
    from claire.telegram.time_text import expiry_text

    with use_locale("en"):
        assert expiry_text(1000 + 3600, None, now=1000) == "expires in 1 hour"
        assert expiry_text(1000 + 5 * 60, None, now=1000) == "expires in 5 minutes"
        assert expiry_text("1970-01-01T00:00:00Z", None, now=1000) == "expired"


# --- U7: Markdown export ---------------------------------------------------


def test_export_date_uses_the_zone_of_the_account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seoul_clock):
    from claire.api.server import create_app
    from claire.store import permalinks

    db_file = tmp_path / "claire.db"
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    # 2027-01-15T08:00:00Z: in Honolulu (UTC-10:00) it is 2027-01-14 22:00.
    conn.execute("INSERT INTO documents (id, title, raw_text, fetched_at, detail, detail_format) VALUES ('doc-z', 'Z', 'raw', 1800000000.0, '== A', 'adoc')")
    token = permalinks.ensure_document(conn, "doc-z", 0)
    conn.commit()
    conn.close()
    settings = Settings(db_path=str(db_file), environment="development", fqdn="127.0.0.1:8765", _env_file=None)
    owner = {"Cookie": f"claire_session={issue_session_token(db_file, scope='owner')}"}
    with TestClient(create_app(settings), base_url=settings.public_url) as client:
        assert "\ndate: 2027-01-15\n" in client.get(f"/silvercord/{token}/export/markdown", headers=owner).text
        _zone_of(dbm.ADMIN_ACCOUNT_ID, "Pacific/Honolulu", monkeypatch)
        assert "\ndate: 2027-01-14\n" in client.get(f"/silvercord/{token}/export/markdown", headers=owner).text


# --- U4 and preflight -----------------------------------------------------


def test_status_text_gives_tr1_and_duration(tmp_path: Path, seoul_clock):
    from claire.ops.status import build_status_text

    settings = Settings(db_path=str(tmp_path / "claire.db"), _env_file=None)
    conn = dbm.connect(settings.db_file)
    dbm.init_db(conn)
    conn.execute("INSERT INTO raw_inbox (payload, status, received_at) VALUES ('x', 'done', ?)", (time.time() - 300,))
    conn.commit()
    conn.close()
    text = build_status_text(settings, full=False)
    line = next(ln for ln in text.splitlines() if "최근 수신" in ln)
    assert line.rstrip().endswith("(5 minutes ago)") and "Z (" in line


def test_preflight_notes_for_tz_and_log_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    from claire.cli import _preflight_time_notes, cmd_preflight
    from claire.core.config import get_settings

    env_file = tmp_path / ".env"
    env_file.write_text("TZ=Asia/Seoul\n", encoding="utf-8")
    monkeypatch.setitem(Settings.model_config, "env_file", env_file)  # ty: ignore[invalid-argument-type]
    monkeypatch.setenv("TZ", "Asia/Seoul")
    monkeypatch.delenv("CLAIRE_LOG_DIR", raising=False)
    monkeypatch.setenv("CLAIRE_DB_PATH", str(tmp_path / "claire.db"))
    get_settings.cache_clear()
    try:
        assert cmd_preflight(SimpleNamespace()) == 0
    finally:
        get_settings.cache_clear()
    out = capsys.readouterr().out
    assert "process environment TZ=Asia/Seoul" in out and f"{env_file}: TZ=Asia/Seoul" in out
    assert "The TZ line of the env file has no effect. You can remove it." in out
    assert "CLAIRE_LOG_DIR is not set" in out and "writes no log file" in out
    assert "preflight: OK" in out

    env_file.write_text("CLAIRE_ENVIRONMENT=development\n", encoding="utf-8")
    monkeypatch.setenv("TZ", "UTC")
    lines = _preflight_time_notes(SimpleNamespace(log_dir=tmp_path / "logs"))
    assert lines == [f"log directory     : {tmp_path / 'logs'}"]
