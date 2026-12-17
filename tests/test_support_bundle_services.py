"""The Support Bundle members of the subsystems after format 3 (support_bundle_services.py) and the records of the worker loops (loop_runtime.py).

The end-to-end test makes a bundle from a data directory with claire.db, client.db, auth.db, the loop records, the sidecar heartbeat, and the runtime files, and reads the archive. The unit tests cover the file I/O of loop_runtime and of the state record of the Web Push task.

The notification member (support_bundle_notifications.py) has its own end-to-end test: a data directory with notifications, devices, a queue, and the VAPID key pair row.
"""

from __future__ import annotations

import io
import json
import re
import sys
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from compression import zstd

from claire.core.timefmt import utc_text
from claire.notifications import sender
from claire.ops import loop_runtime
from claire.store import auth_db, client_db
from claire.store import db as dbm
from claire.ops.support_bundle import create_support_bundle

TELEGRAM_TOKEN = "123456789:AAEexampleexampleexampleexample-_xyz"
FEED_URL = "https://private.example/feeds/secret-list.xml"
ID_SALT = "salt-value-that-must-not-leak-0123456789"
S3_SECRET = "s3-secret-value-0123456789"
GEMINI_KEY = "AIza-gemini-key-0123456789"
PUSH_PATH_A = "send/capability-of-device-a-0123456789"
PUSH_PATH_B = "wpush/v2/capability-of-device-b-0123456789"
PUSH_P256DH = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
PUSH_AUTH = "BTBZMqHH6r4Tts7J_aSIgg"
ACTOR_NAME = "dana@other.example"
FOW_ACTOR = "http://127.0.0.1:8765/ap/actors/716412345678901234"
FOW_GATEWAY_ACTOR = "http://127.0.0.1:8765/.well-known/apgateway/did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV/ap/actors/716412345678901234"
OTHER_ACTOR = "http://127.0.0.1:8765/ap/actors/816412345678901234"


def _journal(at: float, host: str, kind: str, activity_id: str, actor: str, signature: str, status: int, knock: int) -> dict[str, Any]:
    """One record of the delivery journal of the sidecar (contract 1.26)."""
    return {"at": at, "host": host, "inbox": "personal", "kind": "account", "type": kind, "activity_id": activity_id, "actor": actor, "object_id": None, "signature": signature, "status": status, "error": None, "knock": knock, "attempt": 1}


@dataclass
class StubSettings:
    db_file: Path
    data_dir: Path
    environment: str = "development"
    public_url: str = "http://127.0.0.1:8765"
    telemetry_retention_days: int = 30
    inject_host: str = "127.0.0.1"
    inject_port: int = 8765
    provider: str = "mock"
    log_dir: Path | None = None

    @property
    def effective_provider(self) -> str:
        return "mock"

    @property
    def plugins_dir(self) -> Path:
        return self.data_dir / "var-plugins"

    def model_dump(self) -> dict[str, Any]:
        return {"environment": self.environment}


def _seed(data_dir: Path, now: float) -> StubSettings:
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.execute("INSERT OR REPLACE INTO server_settings (key, value, updated_at, updated_by) VALUES ('id_salt', ?, ?, NULL)", (ID_SALT, now))
    conn.execute(
        "INSERT OR REPLACE INTO server_settings (key, value, updated_at, updated_by) VALUES ('media_storage', ?, ?, 1)",
        (json.dumps({"mode": "s3", "bucket": "claire", "access_key": "AKIAEXAMPLE", "secret": {"ciphertext": S3_SECRET}}), now),
    )
    conn.execute(
        "INSERT INTO kf_outbox (activity_iri, kind, signer, recipient, recipient_domain, status, attempts, error_code, next_attempt_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("https://a.example/act/1", "offer", "1", "https://b.example/actor", "b.example", "pending", 3, "http_503", now - 7200, now - 600),
    )
    conn.execute(
        "INSERT INTO federation_known_servers (domain, source, created_at, error_count, last_error, last_error_at) VALUES (?,?,?,?,?,?)",
        ("b.example", "admin", now - 86400, 4, "timeout reading https://b.example/kb/9/?token=abc", now - 60),
    )
    conn.execute(
        "INSERT INTO expand_queue (document_id, status, attempts, error, created_at, updated_at, kb_id) VALUES (?,?,?,?,?,?,?)",
        ("doc-1", "error", 2, "fetch failed: HTTP 404", now - 300, now - 300, 0),
    )
    conn.commit()
    conn.close()

    cconn = client_db.connect_client_db(client_db.client_db_path(db_file))
    cconn.execute(
        "INSERT INTO feed_subscriptions (account_id, url, title, last_polled_at, next_poll_at, last_status, last_error, failure_count, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (7, FEED_URL, "Private list", now - 100, now - 7200, 403, f"HTTP 403 for {FEED_URL}", 5, now - 86400, now - 100),
    )
    cconn.execute(
        "INSERT INTO federation_client_outbox (account_id, kind, status, error_code, created_at) VALUES (?,?,?,?,?)",
        (7, "follow", "rejected", "remote_gone", now - 50),
    )
    cconn.commit()
    cconn.close()

    aconn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    aconn.execute(
        "INSERT INTO account_telegram_bots (account_id, key_id, ciphertext, nonce, key_version, fingerprint, bot_id, bot_username, status, last_error, status_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (7, "k1", b"cipher-bytes", b"nonce-bytes", 1, "fp-0001", 42, "alice_bot", "error", f"getMe failed: https://api.telegram.org/bot{TELEGRAM_TOKEN}/getMe 401", now - 30, now - 1000, now - 30),
    )
    aconn.execute(
        "INSERT INTO account_backup_policies (account_id, schedule, keep, last_run_at, last_status, last_error, updated_at) VALUES (?,?,?,?,?,?,?)",
        (7, "daily", 3, now - 3600, "error", "disk full", now - 3600),
    )
    aconn.commit()
    aconn.close()

    run_dir = data_dir / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "federation_heartbeat.json").write_text(json.dumps({"received_at": now - 20, "contract_version": "1.8", "sidecar_version": "0.9.1", "queue_depth": 2, "self_check": {}}), encoding="utf-8")
    recorder = loop_runtime.LoopRecorder(data_dir, "expand", interval=900)
    recorder.cycle_failed("provider timeout")
    old = loop_runtime.LoopRecorder(data_dir, "refresh", interval=3600)
    old.state["last_cycle_at"] = now - 5 * 3600
    old._write()
    (data_dir / "providers.json").write_text(json.dumps({"version": 1, "active_provider": "gemini", "providers": {"gemini": {"api_key": GEMINI_KEY, "model": "gemini-x"}}}), encoding="utf-8")
    (data_dir / "ingest_limits.json").write_text(json.dumps({"version": 1, "limits": {"expand_max": 5}}), encoding="utf-8")
    return StubSettings(db_file=db_file, data_dir=data_dir)


def _members(path: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with open(path, "rb") as handle, zstd.ZstdFile(handle, "rb") as reader, tarfile.open(fileobj=reader, mode="r|") as tar:
        for member in tar:
            data = tar.extractfile(member)
            if data is not None:
                out[member.name.split("/", 1)[1]] = data.read()
    return out


def test_support_bundle_has_the_subsystem_members_without_secrets(tmp_path: Path):
    now = time.time()
    settings = _seed(tmp_path, now)
    info = create_support_bundle(settings, days=1, now_epoch=now)
    members = _members(info.filepath)
    blob = b"".join(members.values()).decode("utf-8", errors="replace")

    for secret in (TELEGRAM_TOKEN, FEED_URL, ID_SALT, S3_SECRET, GEMINI_KEY, "AKIAEXAMPLE", "cipher-bytes", "fp-0001", "token=abc"):
        assert secret not in blob, secret

    services = json.loads(members["diagnostics/services.json"])
    plugins = json.loads(members["diagnostics/plugins.json"])
    assert {"core_commit", "plugins", "process_reports"} <= set(plugins)
    assert services["worker_loops"]["expand"]["state"] == "recent"
    assert services["worker_loops"]["expand"]["last_error"] == "provider timeout"
    assert services["worker_loops"]["refresh"]["state"] == "overdue"
    assert services["worker_loops"]["recover"] == {"state": "absent"}
    assert services["fedify_sidecar"]["heartbeat"]["sidecar_version"] == "0.9.1"
    assert 0 < services["fedify_sidecar"]["heartbeat_age_seconds"] < 60

    runtime = json.loads(members["diagnostics/runtime_config.json"])
    assert runtime["providers_json"]["providers"]["gemini"]["model"] == "gemini-x"
    assert runtime["ingest_limits_json"]["limits"]["expand_max"] == 5
    assert runtime["server_settings"]["media_storage"]["value"]["bucket"] == "claire"
    assert runtime["server_settings"]["id_salt"]["value"] == "***REDACTED***"

    server = json.loads(members["federation/server_queues.json"])
    assert server["federation_objects"] == {"total": 0}
    assert any(f["code"] == "SIDECAR_SIGNED_CHECK_FAILED" for f in server["heartbeat_findings"]) is False
    assert server["kf_outbox"]["groups"][0]["status"] == "pending"
    assert server["kf_outbox_errors"] == [{"error_code": "http_503", "recipient_domain": "b.example", "count": 1, "last_at": server["kf_outbox_errors"][0]["last_at"]}]
    assert server["kf_outbox_retries"]["pending_overdue_1h"] == 1
    known = server["federation_known_servers"][0]
    assert known["domain"] == "b.example" and known["error_count"] == 4 and "[URL]" in known["last_error"]

    client = json.loads(members["federation/client_db.json"])
    assert client["quick_check"] == "ok"
    assert client["client_meta"]["schema_version"] == str(client_db.CLIENT_SCHEMA_VERSION)
    assert client["federation_notes"] == {"total": 0, "active": 0, "deleted": 0, "published_in_period": 0}
    assert client["federation_object_reactions"]["by_kind"] == {}
    assert client["federation_quote_authorizations"] == {"by_state": {}}
    assert client["feeds"]["failing"] == 1 and client["feeds"]["poll_overdue_1h"] == 1
    assert client["feeds"]["by_last_status"][0]["last_status"] == 403
    assert client["feeds"]["error_samples"][0]["error"] == "HTTP 403 for [URL]"
    assert client["federation_client_outbox_errors"][0]["error_code"] == "remote_gone"

    auth = json.loads(members["accounts/auth_db.json"])
    assert auth["quick_check"] == "ok"
    bot = auth["telegram_bots"][0]
    assert (bot["account_id"], bot["bot_username"], bot["status"]) == (7, "alice_bot", "error")
    assert "ciphertext" not in bot and "fingerprint" not in bot
    assert auth["backup_policies"][0]["last_error"] == "disk full"

    workers = json.loads(members["pipeline/worker_queues.json"])
    expand = workers[str(settings.db_file)]["expand_queue"]
    assert expand["groups"][0]["status"] == "error" and expand["max_attempts"] == 2
    assert expand["admin_error_samples"][0]["error"] == "fetch failed: HTTP 404"

    shared = json.loads(members["pipeline/shared_kb.json"])
    assert "kb_contributions" in shared

    warnings = json.loads(members["diagnostics/collector_warnings.json"])
    assert not [w for w in warnings if w["code"].endswith(("_COLLECTOR_FAILED", "_UNREADABLE"))], warnings


def test_support_bundle_reports_absent_subsystem_databases(tmp_path: Path):
    now = time.time()
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()
    info = create_support_bundle(StubSettings(db_file=db_file, data_dir=tmp_path), days=1, now_epoch=now)
    members = _members(info.filepath)
    assert json.loads(members["federation/client_db.json"])["state"] == "absent"
    assert json.loads(members["accounts/auth_db.json"])["state"] == "absent"
    assert json.loads(members["diagnostics/auth_idp.json"])["state"] == "absent"
    assert json.loads(members["diagnostics/auth_idp.json"])["findings"] == []
    services = json.loads(members["diagnostics/services.json"])
    assert services["fedify_sidecar"]["heartbeat"] is None
    assert {loop["state"] for loop in services["worker_loops"].values()} == {"absent"}
    # The collectors open the databases read-only: they do not make client.db or auth.db.
    assert not (tmp_path / "client.db").exists() and not (tmp_path / "auth" / "auth.db").exists()


def test_loop_runtime_writes_the_log_and_the_state(tmp_path: Path, monkeypatch):
    from claire.core.config import get_settings

    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    monkeypatch.setenv("CLAIRE_LOG_DIR", str(tmp_path / "log"))
    get_settings.cache_clear()
    try:
        recorder = loop_runtime.start_loop(tmp_path, "recover", interval=600)
    finally:
        get_settings.cache_clear()
    try:
        print("[recover] 2 tried, 1 recovered", flush=True)
        sys.stdout.write("partial ")
        sys.stdout.write("line\n")
        recorder.cycle_ok({"tried": 2, "recovered": 1})
    finally:
        logger = loop_runtime.logging.getLogger("claire.loop.recover")
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
    assert "[recover] 2 tried, 1 recovered" in out.getvalue()
    lines = (tmp_path / "log" / "claire" / "recover-loop.log").read_text(encoding="utf-8").splitlines()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z INFO  \[claire\.loop\.recover\] \[recover\] 2 tried, 1 recovered", lines[0])
    assert lines[1].endswith("Z INFO  [claire.loop.recover] partial line")
    state = json.loads(loop_runtime.loop_state_path(tmp_path, "recover").read_text(encoding="utf-8"))
    assert (state["loop"], state["cycles"], state["last_cycle_ok"], state["last_summary"]) == ("recover", 1, True, {"tried": 2, "recovered": 1})
    read = loop_runtime.read_loop_states(tmp_path, now=time.time())
    assert read["recover"]["state"] == "recent" and read["expand"] == {"state": "absent"}


# --- notifications/summary.json ---------------------------------------------------------------------------------------


def _bundle_members(settings: Any, now: float) -> dict[str, bytes]:
    return _members(create_support_bundle(settings, days=1, now_epoch=now).filepath)


def _seed_notifications(settings: StubSettings, now: float) -> None:
    """Account 1 (the admin of a new database): two unread notifications, one of them of an unknown kind; two devices (one fails, and none has a session in effect); one message that waits for 10 minutes; one kind without push; the VAPID row."""
    conn = dbm.connect_existing(settings.db_file)
    conn.execute("UPDATE accounts SET username='owner1', status='active' WHERE id=1")
    conn.execute("INSERT INTO kb_contributions (public_id, kb_id, document_id, origin, state, contributed_at, updated_at) VALUES (901, 0, 'doc-901', 'bulk', 'pending', ?, ?)", (now, now))
    conn.commit()
    conn.close()
    cconn = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    cconn.execute("INSERT INTO notifications (id, account_id, kind, params_json, target_path, group_key, count, created_at, updated_at) VALUES (1, 1, 'kf_contribution_pending', ?, '/moderation/kb/77?tab=queue', 'kb:5', 3, ?, ?)", (json.dumps({"actor": ACTOR_NAME, "kb": "Cities"}), now - 900, now - 700))
    cconn.execute("INSERT INTO notifications (id, account_id, kind, params_json, target_path, count, created_at, updated_at, read_at, pushed_at) VALUES (2, 1, 'ap_follower', '{}', '/account/federation', 1, ?, ?, ?, ?)", (now - 5 * 86400, now - 5 * 86400, now - 86400, now - 5 * 86400))
    cconn.execute("INSERT INTO notifications (id, account_id, kind, params_json, target_path, count, created_at, updated_at) VALUES (3, 1, 'kind_of_a_newer_version', '{}', '/', 1, ?, ?)", (now - 60, now - 60))
    for sub_id, endpoint, failures, error, success in ((1, f"https://fcm.googleapis.com/{PUSH_PATH_A}", 0, None, now - 3600), (2, f"https://updates.push.services.mozilla.com/{PUSH_PATH_B}", 3, "http_403", None)):
        cconn.execute(
            "INSERT INTO push_subscriptions (id, account_id, endpoint, p256dh, auth, label, session_ref, created_at, last_success_at, failure_count, last_error) VALUES (?, 1, ?, ?, ?, 'Chrome · Linux', 'ref-of-a-session-that-ended', ?, ?, ?, ?)",
            (sub_id, endpoint, PUSH_P256DH, PUSH_AUTH, now - 86400, success, failures, error),
        )
    cconn.execute("INSERT INTO push_queue (notification_id, subscription_id, attempts, next_attempt_at) VALUES (1, 2, 2, ?)", (now - 600,))
    cconn.execute("INSERT INTO notification_push_off (account_id, kind) VALUES (1, 'ap_follower')")
    cconn.commit()
    cconn.close()
    aconn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    aconn.execute("INSERT INTO server_key_pairs (name, public_key, private_ciphertext, private_nonce, key_version, created_at) VALUES ('webpush_vapid', 'public-key-text', ?, ?, 1, ?)", (b"vapid-cipher-bytes", b"vapid-nonce", now - 86400))
    aconn.commit()
    aconn.close()


def test_support_bundle_has_the_notification_member_with_findings_and_no_capability(tmp_path: Path, monkeypatch):
    now = time.time()
    settings = _seed(tmp_path, now)
    _seed_notifications(settings, now)
    monkeypatch.setattr(sender, "vapid_subject", lambda _settings: "http://claire.example")
    members = _bundle_members(settings, now)
    blob = b"".join(members.values()).decode("utf-8", errors="replace")
    # No endpoint path (the capability of a device), no subscription key, no key material, no parameter of a notification, no entry address.
    for secret in (PUSH_PATH_A, PUSH_PATH_B, PUSH_P256DH, PUSH_AUTH, "vapid-cipher-bytes", "public-key-text", ACTOR_NAME, "/moderation/kb/77", "ref-of-a-session-that-ended"):
        assert secret not in blob, secret

    summary = json.loads(members["notifications/summary.json"])
    assert summary["readiness"] == {"public_origin": True, "origin_scheme": "http", "vapid_pair": {"state": "present", "created_at": summary["readiness"]["vapid_pair"]["created_at"]}}
    assert summary["sender_task"] == {"state": "absent"}
    assert summary["notifications"] == {"total": 3, "unread": 2, "accounts_with_unread": 1, "accounts_with_unread_and_no_device": 0}
    kinds = {row["kind"]: row for row in summary["notifications_by_kind"]}
    pending = kinds["kf_contribution_pending"]
    assert (pending["channel"], pending["class"], pending["notifications"], pending["unread"], pending["events"], pending["made_in_period"], pending["unread_never_sent"]) == ("activitypub", "request", 1, 1, 3, 1, 1)
    assert (kinds["ap_follower"]["unread"], kinds["ap_follower"]["made_in_period"]) == (0, 0)
    assert kinds["kind_of_a_newer_version"]["known"] is False
    queue = summary["push_queue"]
    assert (queue["messages"], queue["due_now"], queue["retrying"], queue["max_attempts"], queue["by_kind"]) == (1, 1, 1, 2, [{"kind": "kf_contribution_pending", "messages": 1, "max_attempts": 2}])
    assert 590 < queue["oldest_due_age_seconds"] < 660
    subs = summary["push_subscriptions"]
    assert (subs["devices"], subs["accounts"], subs["failing"], subs["max_failures_in_sequence"], subs["without_session_in_effect"]) == (2, 1, 1, 3, 2)
    assert [(row["push_service"], row["devices"], row["failing"], row["never_sent"]) for row in subs["by_push_service"]] == [("fcm.googleapis.com", 1, 0, 0), ("updates.push.services.mozilla.com", 1, 1, 1)]
    assert subs["last_errors"] == [{"error": "http_403", "devices": 1}]
    assert summary["push_off"] == [{"kind": "ap_follower", "accounts": 1}]
    assert summary["scan"]["contribution"] == {"first_scan_at": None, "told": 0, "pending_contributions": 1, "pending_not_told": 1}
    [top] = summary["accounts_with_most_unread"]
    assert (top["unread"], top["devices"], top["queued_messages"]) == (2, 2, 1) and top["account"]
    codes = [finding["code"] for finding in summary["findings"]]
    assert codes == ["ORIGIN_NOT_HTTPS", "SENDER_TASK_NOT_RUNNING", "QUEUE_OVERDUE", "DEVICES_FAILING", "DEVICES_WITHOUT_SESSION", "UNKNOWN_KINDS", "SCAN_NEVER_RAN"]
    assert json.loads(members["manifest.json"])["notification_findings"] == codes

    # The liveness of the task is with the other services, and the row counts of tables with a secret word in the name are counts, not a mask.
    assert json.loads(members["diagnostics/services.json"])["api_tasks"] == {"web_push": {"state": "absent"}}
    auth_counts = json.loads(members["accounts/auth_db.json"])["row_counts"]
    assert auth_counts["server_key_pairs"] == 1 and auth_counts["provider_key_decryptions"] == 0
    client_counts = json.loads(members["federation/client_db.json"])["row_counts"]
    assert (client_counts["notifications"], client_counts["push_subscriptions"], client_counts["push_queue"]) == (3, 2, 1)
    warnings = json.loads(members["diagnostics/collector_warnings.json"])
    assert not [w for w in warnings if w["code"].startswith("NOTIFICATIONS")], warnings


def test_notification_member_without_a_public_origin_and_with_a_running_task(tmp_path: Path, monkeypatch):
    now = time.time()
    settings = _seed(tmp_path, now)
    _seed_notifications(settings, now)
    monkeypatch.setattr(sender, "vapid_subject", lambda _settings: None)
    recorder = sender.TaskRecorder(tmp_path, interval=5.0, now=now - 30)
    recorder.cycle_ok(sender.SendReport(sent=2, dropped=1, errors=["http_403"]), told_contributions=1, now=now - 20)
    members = _bundle_members(settings, now)
    summary = json.loads(members["notifications/summary.json"])
    task = summary["sender_task"]
    assert (task["state"], task["totals"], task["last_work"]["sent"]) == ("recent", {"sent": 2, "retried": 0, "dropped": 1, "removed_subscriptions": 0, "told_contributions": 1}, 2)
    assert task["last_send_errors"][0]["error"] == "http_403" and 15 < task["age_seconds"] < 30
    codes = [finding["code"] for finding in summary["findings"]]
    assert codes[0] == "NO_PUBLIC_ORIGIN" and "SENDER_TASK_NOT_RUNNING" not in codes and "ORIGIN_NOT_HTTPS" not in codes


def test_notification_member_reports_an_absent_or_old_client_db(tmp_path: Path):
    now = time.time()
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()
    settings = StubSettings(db_file=db_file, data_dir=tmp_path)
    summary = json.loads(_bundle_members(settings, now)["notifications/summary.json"])
    assert summary["client_db"]["state"] == "absent" and summary["sender_task"] == {"state": "absent"} and summary["readiness"]["vapid_pair"]["state"] == "absent"
    assert not (tmp_path / "client.db").exists() and not (tmp_path / "auth" / "auth.db").exists()
    # A client.db of version 8 (before the notifications): the member says that the tables are absent, and the collector does not fail.
    cconn = client_db.connect_client_db(client_db.client_db_path(db_file))
    for table in ("notifications", "push_subscriptions", "push_queue", "notification_push_off", "notification_scan_seen"):
        cconn.execute(f"DROP TABLE {table}")
    cconn.commit()
    cconn.close()
    members = _bundle_members(settings, now + 1)
    summary = json.loads(members["notifications/summary.json"])
    assert summary["client_db"]["state"] == "no_notification_tables" and [f["code"] for f in summary["findings"]] == ["NOTIFICATION_TABLES_ABSENT"]
    assert not [w for w in json.loads(members["diagnostics/collector_warnings.json"]) if w["code"].startswith("NOTIFICATIONS")]


def test_web_push_task_state_file_is_written_with_a_limit_and_read_with_its_age(tmp_path: Path):
    assert sender.read_task_state(tmp_path, now=100.0) == {"state": "absent"}
    recorder = sender.TaskRecorder(tmp_path, interval=5.0, now=1000.0)
    path = sender.task_state_path(tmp_path)
    assert json.loads(path.read_text())["started_at"] == 1000.0
    # A cycle without work in the write interval does not write the file; a cycle with work, a failed cycle, and the end of the interval do.
    recorder.cycle_ok(sender.SendReport(), told_contributions=0, now=1005.0)
    assert json.loads(path.read_text())["cycles"] == 0
    recorder.cycle_ok(sender.SendReport(sent=1), told_contributions=0, now=1010.0)
    assert (json.loads(path.read_text())["cycles"], json.loads(path.read_text())["last_work_at"]) == (2, 1010.0)
    recorder.cycle_ok(sender.SendReport(), told_contributions=0, now=1010.0 + sender.STATE_WRITE_INTERVAL)
    assert json.loads(path.read_text())["cycles"] == 3
    recorder.cycle_failed("OperationalError", now=1100.0)
    state = sender.read_task_state(tmp_path, now=1110.0)
    assert (state["state"], state["last_cycle_ok"], state["last_error"], state["failed_cycles"], state["totals"]["sent"]) == ("recent", False, "OperationalError", 1, 1)
    assert sender.read_task_state(tmp_path, now=1100.0 + 2 * sender.STATE_WRITE_INTERVAL + 61)["state"] == "overdue"
    path.write_text("not json", encoding="utf-8")
    assert sender.read_task_state(tmp_path, now=1110.0)["state"] == "unreadable"


def test_account_and_server_bundles_include_safe_federation_diagnostics(tmp_path: Path):
    from claire.ops.account_support_bundle import create_account_support_bundle
    from claire.store import accounts as accounts_store

    now = time.time()
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    store = accounts_store.AccountStore(conn)
    store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
    store.set_setting("mode", "network", updated_by=1)
    conn.execute("INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (7, 716412345678901234, 'fow', 'member', 'active', 'FoW', 1, ?, ?, ?)", (now - 1000, now - 1000, now - 1000))
    conn.execute("INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (8, 816412345678901234, 'other', 'member', 'active', 'Other', 1, ?, ?, ?)", (now - 1000, now - 1000, now - 1000))
    conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (70, 70, 'fow kb', 1, 1, ?, ?, 7, 516412345678901234)", (now - 500, now - 500))
    conn.execute("INSERT INTO federation_followers (public_id, account_id, actor_iri, inbox_iri, created_at, updated_at) VALUES (916412345678901234, 7, 'https://secret-remote.example/users/r1', 'https://secret-remote.example/users/r1/inbox', ?, ?)", (now - 300, now - 300))
    conn.execute("INSERT INTO federation_followers (public_id, account_id, actor_iri, inbox_iri, created_at, updated_at) VALUES (926412345678901234, 8, 'https://secret-other.example/users/r2', 'https://secret-other.example/users/r2/inbox', ?, ?)", (now - 300, now - 300))
    conn.execute("INSERT INTO federation_outbox (account_id, kind, status, error_code, created_at) VALUES (7, 'create', 'rejected', 'object_not_found', ?)", (now - 120,))
    conn.execute("INSERT INTO federation_outbox (account_id, kind, status, error_code, created_at) VALUES (8, 'create', 'rejected', 'other_account_err', ?)", (now - 120,))
    # A refusal before the period of the bundle: it stays in the totals and is not in the finding.
    conn.execute("INSERT INTO federation_outbox (account_id, kind, status, error_code, created_at) VALUES (7, 'create', 'rejected', 'old_err', ?)", (now - 9 * 86400,))
    conn.commit()
    conn.close()

    cconn = client_db.connect_client_db(client_db.client_db_path(db_file))
    cconn.execute("INSERT INTO federation_following (account_id, request, actor_iri, state, created_at, updated_at) VALUES (7, '@bob@remote.example', 'https://secret-remote.example/users/bob', 'accepted', ?, ?)", (now - 200, now - 200))
    cconn.execute("INSERT INTO federation_client_outbox (account_id, kind, target_iri, status, error_code, created_at) VALUES (7, 'note', 'https://secret-remote.example/obj/1', 'rejected', 'delivery_failed', ?)", (now - 90,))
    cconn.execute("INSERT INTO federation_client_outbox (account_id, kind, target_iri, status, error_code, created_at) VALUES (8, 'note', 'https://secret-other.example/obj/2', 'rejected', 'other_client_err', ?)", (now - 90,))
    cconn.execute("INSERT INTO federation_client_outbox (account_id, kind, target_iri, status, error_code, created_at) VALUES (7, 'fetch_context', 'https://secret-remote.example/obj/3', 'rejected', 'old_err', ?)", (now - 9 * 86400,))
    cconn.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at, quote_policy) VALUES (117660457792953794, 7, 'SECRET NOTE TEXT ALPHA', '<p>SECRET NOTE HTML ALPHA</p>', ?, ?, 'public')", (now - 60, now - 60))
    cconn.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at, quote_policy) VALUES (217660457792953794, 8, 'OTHER ACCOUNT NOTE TEXT', '<p>OTHER</p>', ?, ?, 'public')", (now - 60, now - 60))
    cconn.execute("INSERT INTO federation_object_reactions (object_public_id, account_id, kind, actor_iri, activity_iri, received_at) VALUES (117660457792953794, 7, 'announce', 'https://secret-remote.example/users/bob', 'https://secret-remote.example/act/1', ?)", (now - 30,))
    cconn.execute("INSERT INTO federation_object_reactions (object_public_id, account_id, kind, actor_iri, activity_iri, received_at) VALUES (217660457792953794, 8, 'like', 'https://secret-other.example/users/z', 'https://secret-other.example/act/2', ?)", (now - 30,))
    cconn.execute("INSERT INTO federation_quote_authorizations (account_id, object_public_id, quoting_object_iri, quoting_actor_iri, request_iri, state, created_at, updated_at) VALUES (7, 117660457792953794, 'https://secret-remote.example/q/1', 'https://secret-remote.example/users/bob', 'https://secret-remote.example/qr/1', 'pending', ?, ?)", (now - 20, now - 20))
    cconn.commit()
    cconn.close()

    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "federation_heartbeat.json").write_text(
        json.dumps(
            {
                "received_at": now - 15,
                "contract_version": "1.18",
                "sidecar_version": "0.1.0",
                "queue_depth": 0,
                "self_check": {"ok": True, "answer": None},
                "knowledge_self_check": {
                    "checked_at": now - 15,
                    "failed_paths": [],
                    "answers": [],
                    "signed": {
                        "draft_cavage": {"result": "ok", "answer": None},
                        "rfc9421": {"result": "failed", "answer": {"problem": "signature_invalid", "status": 404}},
                    },
                },
                "traffic": {
                    "window_seconds": 86400,
                    "inbound_verified": {"count": 2, "hosts": 1, "last_at": now - 20},
                    "inbound_rejected": {"count": 38, "last_at": now - 18},
                    "deliveries": {"succeeded": 1, "failed": {"dns": 0, "tls": 0, "timeout": 0, "http_4xx": 0, "http_5xx": 2, "other": 0}, "last_success_at": now - 25},
                },
                # Contract 1.26: the Accept of fow to its follower got 401 in the two signature forms; the follower host is at a private address for the key check; the other account has its own delivery and decision.
                "diagnostics": {
                    "window_seconds": 86400,
                    "deliveries": [
                        # The actor of fow is a FEP-ef61 Compatible Identifier: the gateway prefix does not hide the journal of the account.
                        _journal(now - 30, "secret-remote.example", "Accept", f"{FOW_GATEWAY_ACTOR}#accepts/00112233445566778899aabbccddeeff", FOW_GATEWAY_ACTOR, "draft-cavage", 401, 2),
                        _journal(now - 31, "secret-remote.example", "Accept", f"{FOW_ACTOR}#accepts/00112233445566778899aabbccddeeff", FOW_ACTOR, "rfc9421", 401, 1),
                        _journal(now - 40, "secret-other.example", "Create", f"{OTHER_ACTOR.replace('actors/816412345678901234', 'objects/217660457792953794')}#create", OTHER_ACTOR, "rfc9421", 202, 1),
                    ],
                    "inbound_rejections": [{"at": now - 50, "host": "secret-remote.example", "inbox": "personal", "type": "Follow", "reason": "key_address_refused", "signature": "draft-cavage"}],
                    "inbound_rejected_by": [
                        {"host": "secret-remote.example", "reason": "key_address_refused", "type": "Follow", "count": 5, "last_at": now - 50},
                        {"host": "stranger.example", "reason": "invalid_signature", "type": "Create", "count": 2, "last_at": now - 60},
                        {"host": "secret-other.example", "reason": "key_address_refused", "type": "Like", "count": 1, "last_at": now - 70},
                        # Deletes of remote accounts that deleted themselves: their key is gone (410). Normal traffic, not in the finding count.
                        {"host": "gone.example", "reason": "key_fetch_failed:410", "type": "Delete", "count": 30, "last_at": now - 80},
                    ],
                    "inbound_decisions": [
                        {"at": now - 55, "host": "secret-remote.example", "inbox": "personal", "type": "Like", "decision": "ignored", "reason": "no_object", "recipient": "716412345678901234", "object_id": None},
                        {"at": now - 56, "host": "secret-other.example", "inbox": "personal", "type": "Follow", "decision": "rejected", "reason": "other_account_decision", "recipient": "816412345678901234", "object_id": OTHER_ACTOR},
                    ],
                },
            }
        ),
        encoding="utf-8",
    )

    settings: Any = StubSettings(db_file=db_file, data_dir=tmp_path)
    acct_info = create_account_support_bundle(settings, account_id=7, days=1, now_epoch=now)
    acct_members = _members(acct_info.filepath)
    acct_blob = b"\n".join(acct_members.values()).decode("utf-8", errors="replace")
    # The host of a follower or of a followed account is in the bundle (contract 1.26); a remote actor address, a host of another account, and the journal of another account are not.
    for forbidden in ("SECRET NOTE TEXT ALPHA", "SECRET NOTE HTML ALPHA", "OTHER ACCOUNT NOTE TEXT", "secret-remote.example/", "secret-other.example", "stranger.example", "gone.example", "other_account_err", "other_client_err", "other_account_decision", "217660457792953794", "816412345678901234"):
        assert forbidden not in acct_blob, forbidden

    fed = json.loads(acct_members["federation/summary.json"])
    acct_manifest = json.loads(acct_members["manifest.json"])
    assert fed["actor"]["is_actor"] is True and fed["actor"]["handle"] == "@fow@127.0.0.1:8765"
    accept = {"at": utc_text(now - 30), "status": 401, "error": None, "signature": "draft-cavage", "knock": 2, "attempt": 1, "delivered": False}
    assert fed["followers"] == {"total": 1, "items": [{"host": "secret-remote.example", "inbox": "personal", "created_at": utc_text(now - 300), "accept": accept}]}
    assert fed["sidecar"]["diagnostics"] == "present"
    assert [(d["host"], d["type"], d["signature"], d["status"], d["knock"]) for d in fed["sidecar"]["deliveries_recent"]] == [("secret-remote.example", "Accept", "draft-cavage", 401, 2), ("secret-remote.example", "Accept", "rfc9421", 401, 1)]
    assert fed["sidecar"]["traffic"]["inbound_rejected_by"] == {
        "hosts": [{"host": "secret-remote.example", "reason": "key_address_refused", "type": "Follow", "count": 5, "last_at": utc_text(now - 50)}],
        "other_hosts": {"count": 33, "by_reason": {"invalid_signature": 2, "key_address_refused": 1, "key_fetch_failed:410": 30}},
    }
    assert fed["sidecar"]["inbound_decisions_recent"] == [{"at": utc_text(now - 55), "host": "secret-remote.example", "inbox": "personal", "type": "Like", "decision": "ignored", "reason": "no_object", "object_id": None}]
    assert next(r for r in fed["outbox_tasks"]["by_kind_status"] if r["status"] == "rejected")["newest_error_code"] == "object_not_found"
    messages = {f["code"]: f["message"] for f in fed["findings"]}
    assert "secret-remote.example (401, draft-cavage)" in messages["ACCEPT_NOT_DELIVERED"]
    assert "secret-remote.example: key_address_refused 5" in messages["INBOUND_REJECTED_FROM_FOLLOWER_HOST"]
    assert "secret-remote.example (5), other hosts (1)" in messages["INBOUND_KEY_ADDRESS_REFUSED"] and "EXTERNAL_ACCESS.md" in messages["INBOUND_KEY_ADDRESS_REFUSED"]
    assert fed["notes"]["total"] == 1 and fed["notes"]["recent"][0]["public_id"] == "117660457792953794" and fed["notes"]["recent"][0]["announces"] == 1
    assert fed["reactions"]["by_kind"] == {"announce": 1}
    assert fed["quotes"]["by_state"] == {"pending": 1}
    assert fed["sidecar"]["signed_checks"]["rfc9421"] == {"result": "failed", "problem": "signature_invalid", "status": 404}
    assert fed["sidecar"]["traffic"]["inbound_rejected_count"] == 38 and fed["sidecar"]["traffic"]["deliveries_failed_total"] == 2
    # The account bundle names no host in the Follow finding: the host can be of another account.
    assert messages["INBOUND_FOLLOW_REJECTED"].startswith("Follow requests failed the signature check in the last 24 hours (host: reason count): all hosts: key_address_refused 5.")
    assert messages["INBOUND_SIGNATURES_REJECTED"].startswith("8 inbound signed requests failed verification in the last 24 hours (type and reason: ") and "30 Deletes of gone remote accounts" in messages["INBOUND_SIGNATURES_REJECTED"]
    expected_codes = {"SIDECAR_SIGNED_CHECK_FAILED", "INBOUND_SIGNATURES_REJECTED", "INBOUND_FOLLOW_REJECTED", "DELIVERIES_FAILED", "OUTBOX_TASKS_REJECTED", "CLIENT_OUTBOX_TASKS_REJECTED", "ACCEPT_NOT_DELIVERED", "INBOUND_REJECTED_FROM_FOLLOWER_HOST", "INBOUND_KEY_ADDRESS_REFUSED"}
    assert {f["code"] for f in fed["findings"]} == expected_codes
    rejected_messages = {f["code"]: f["message"] for f in fed["findings"] if f["code"].endswith("OUTBOX_TASKS_REJECTED")}
    assert rejected_messages == {"OUTBOX_TASKS_REJECTED": "1 account outbox tasks were rejected in the period of the bundle.", "CLIENT_OUTBOX_TASKS_REJECTED": "1 client outbox tasks were rejected in the period of the bundle."}
    assert {"kind": "fetch_context", "status": "rejected", "count": 1, "newest_error_code": "old_err"} == {k: v for k, v in next(r for r in fed["client_outbox_tasks"]["by_kind_status"] if r["kind"] == "fetch_context").items() if k != "newest_at"}
    assert acct_manifest["counts"]["federation_findings"] == len(expected_codes)
    assert acct_manifest["counts"]["federation_notes"] == 1

    srv_members = _members(create_support_bundle(settings, days=1, now_epoch=now).filepath)
    srv_manifest = json.loads(srv_members["manifest.json"])
    srv_client = json.loads(srv_members["federation/client_db.json"])
    assert set(srv_manifest["federation_findings"]) == {"SIDECAR_SIGNED_CHECK_FAILED", "INBOUND_SIGNATURES_REJECTED", "INBOUND_FOLLOW_REJECTED", "DELIVERIES_FAILED", "INBOUND_KEY_ADDRESS_REFUSED"}
    srv_heartbeat = {f["code"]: f["message"] for f in json.loads(srv_members["federation/server_queues.json"])["heartbeat_findings"]}
    assert "(host: reason count): secret-remote.example: key_address_refused 5." in srv_heartbeat["INBOUND_FOLLOW_REJECTED"]
    assert srv_client["federation_notes"]["total"] == 2
    assert srv_client["federation_object_reactions"]["by_kind"] == {"announce": 1, "like": 1}
    assert srv_client["federation_quote_authorizations"] == {"by_state": {"pending": 1}}


def test_support_bundle_collect_auth_idp_reports_safe_oauth_and_oidc_counts(tmp_path: Path):
    from claire.ops import support_bundle_services as services

    now = time.time()
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    secret_client = "super-secret-client-secret-777"
    raw_token = "raw-oauth-access-token-secret-999"
    raw_refresh = "raw-oauth-refresh-token-secret-888"
    raw_code = "raw-oauth-code-secret-666"
    raw_device = "raw-oauth-device-secret-555"
    secret_pw_hash = "scrypt$super-secret-hash-444"
    secret_client_oidc = "oidc-client-secret-333"

    conn.execute(
        "INSERT INTO oauth_clients (client_id, client_secret, client_name, redirect_uris, created_at) VALUES (?, ?, ?, ?, ?)",
        ("cb_dcr_1", f"sha256:{'a' * 64}", "Test MCP Client", '["https://client.example/cb"]', now - 100),
    )
    conn.execute(
        "INSERT INTO oauth_tokens (token, refresh_token, client_id, scope, granted_scope, token_family_id, created_at, expires_at, revoked_at, rotated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
        (f"sha256:{'b' * 64}", f"sha256:{'c' * 64}", "cb_dcr_1", "readonly", "readonly", "fam-1", now - 50, now + 3600),
    )
    conn.execute(
        "INSERT INTO oauth_tokens (token, refresh_token, client_id, scope, granted_scope, token_family_id, created_at, expires_at, revoked_at, rotated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
        (f"sha256:{'d' * 64}", f"sha256:{'e' * 64}", "cb_dcr_1", "write", "write", "fam-2", now - 500, now + 3600, now - 10),
    )
    conn.execute(
        "INSERT INTO oauth_codes (code, client_id, redirect_uri, code_challenge, code_challenge_method, scope, granted_scope, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (raw_code, "cb_dcr_1", "https://client.example/cb", "chall", "S256", "readonly", "readonly", now + 300),
    )
    conn.execute(
        "INSERT INTO oauth_device_codes (device_code, user_code, client_id, scope, status, interval, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (raw_device, "ABCD-EFGH", "cb_dcr_1", "readonly", "pending", 5, now - 10, now + 600),
    )
    conn.execute(
        "INSERT INTO oauth_pending_requests (tx_id, client_id, redirect_uri, code_challenge, code_challenge_method, scope, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("tx-1", "cb_dcr_1", "https://client.example/cb", "chall", "S256", "readonly", now - 10, now + 600),
    )
    conn.commit()
    conn.close()

    aconn = auth_db.connect_auth_db(auth_db.auth_db_path(tmp_path))
    try:
        auth_db.save_idp_providers(
            tmp_path,
            [
                auth_db.IdpProviderMeta(id="keycloak", type="oidc", display_name="Keycloak", client_id="claire-kc", enabled=True, allow_signup=True, issuer="https://sso.example/realms/main"),
                auth_db.IdpProviderMeta(id="disabled", type="oidc", display_name="Disabled", client_id="claire-dis", enabled=False, allow_signup=False, issuer="https://dis.example/"),
            ],
        )
        aconn.execute(
            "INSERT INTO account_passwords (account_id, algo, params, salt, hash, updated_at) VALUES (1, 'scrypt', '{}', X'00', ?, ?)",
            (secret_pw_hash.encode("utf-8"), now),
        )
        aconn.execute("INSERT INTO account_identities (iss, sub, account_id, provider_id, created_account, linked_at, last_login_at) VALUES ('https://sso.example/realms/main', 'sub-1', 1, 'keycloak', 0, ?, ?)", (now, now))
        aconn.commit()
    finally:
        aconn.close()

    stub: Any = StubSettings(db_file=db_file, data_dir=tmp_path)
    info = create_support_bundle(stub, days=1, now_epoch=now)
    members = _members(info.filepath)
    raw_auth_idp = members["diagnostics/auth_idp.json"].decode("utf-8")
    for forbidden in (secret_client, raw_token, raw_refresh, raw_code, raw_device, secret_pw_hash, secret_client_oidc, "ABCD-EFGH", "https://sso.example", "claire-kc", "sub-1", "rauthy"):
        assert forbidden not in raw_auth_idp

    auth_idp = json.loads(raw_auth_idp)
    manifest = json.loads(members["manifest.json"])
    assert auth_idp["state"] == "present"
    assert auth_idp["oidc_providers"] == {"present": True, "total": 2, "enabled": 1, "allow_signup": 1}
    assert auth_idp["local_and_idp_counts"] == {"state": "present", "passwords": 1, "identities": 1, "emails": 0, "idp_sessions": 0}
    assert auth_idp["oauth"] == {
        "oauth_clients": 1,
        "oauth_tokens": 2,
        "active_oauth_tokens": 1,
        "active_oauth_codes": 1,
        "active_oauth_device_codes": 1,
        "active_oauth_pending_requests": 1,
    }
    assert auth_idp["findings"] == []
    assert manifest["auth_findings"] == []

    report, warnings = services.collect_auth_idp(stub, now=now)
    assert warnings == []
    assert report == auth_idp


def test_collect_document_merge_and_server_bundle_member(tmp_path: Path) -> None:
    from claire.ops import support_bundle_services as services
    from claire.store.telemetry import record_document_merge_telemetry

    now = time.time()
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, source_type, raw_text, content_hash, fetched_at, extraction_status) VALUES ('d1', 0, 'https://a.example/1', 'https://a.example/1', 'Doc 1', 'web', 'alpha', 'h1', ?, 'extracted')",
            (now,),
        )
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, source_type, raw_text, content_hash, fetched_at, extraction_status) VALUES ('d2', 0, 'https://a.example/2', 'https://a.example/2', 'Doc 2', 'web', 'alpha', 'h2', ?, 'extracted')",
            (now,),
        )
        conn.execute(
            "INSERT INTO document_merge_candidates (kb_id, set_key, member_ids, signals, status, created_at, updated_at) VALUES (0, 'sk1', '[\"d1\",\"d2\"]', '[\"url\"]', 'open', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO document_merge_proposals (kb_id, candidate_id, kind, member_ids, member_content_hashes, judgement, status, created_at) VALUES (0, 1, 'duplicate', '[\"d1\",\"d2\"]', '{\"d1\":\"h1\",\"d2\":\"h2\"}', '{}', 'applied', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO document_merges (kb_id, kind, proposal_id, representative_document_id, applied_at, applied_by) VALUES (0, 'duplicate', 1, 'd1', ?, 1)",
            (now,),
        )
        conn.execute(
            "INSERT INTO document_merge_runs (trigger, kb_scope, status, consecutive_errors, started_at, finished_at) VALUES ('manual', 'all', 'done', 0, ?, ?)",
            (now - 5, now),
        )
        conn.execute(
            "INSERT OR REPLACE INTO server_settings (key, value, updated_at, updated_by) VALUES ('document_merge.sweep_enabled', '0', ?, 1)",
            (now,),
        )
        conn.commit()
    finally:
        conn.close()

    record_document_merge_telemetry(
        tmp_path,
        kb_id=0,
        candidate_id=1,
        provider="gemini",
        model="gemini-3.1-flash-lite",
        status="valid",
        relation="duplicate",
        confidence=0.95,
        latency_ms=120,
    )

    stub: Any = StubSettings(db_file=db_file, data_dir=tmp_path)
    report, warnings = services.collect_document_merge(stub, since=now - 3600)
    assert warnings == []
    assert report["candidates"]["total"] == 1
    assert report["proposals"]["total"] == 1
    assert report["merges"] == {"open_total": 1, "open_by_kind": {"duplicate": 1}, "split_total": 0}
    assert report["exclusions_total"] == 0
    assert len(report["recent_runs"]) == 1 and report["recent_runs"][0]["status"] == "done"
    assert report["settings"]["document_merge.sweep_enabled"] == 0
    assert report["telemetry_calls"] == {"total_in_period": 1, "by_status": {"valid": 1}, "by_relation": {"duplicate": 1}, "by_failure_reason": {}}

    info = create_support_bundle(stub, days=1, now_epoch=now)
    members = _members(info.filepath)
    assert "pipeline/document_merge.json" in members
    assert json.loads(members["pipeline/document_merge.json"]) == report
