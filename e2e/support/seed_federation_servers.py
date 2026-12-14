"""Seed the known servers of e2e/federation_servers.spec.js (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 6 to 11).

The spec calls this script in its beforeAll, after e2e/seed_db.py made the database and while the E2E server runs. Each spec file gets its own server and seed (scripts/e2e.sh), thus the other specs never see these rows.

The script uses the store functions of the known servers and of the moderation rules. It first removes the rows of its domains, thus a second call (a new worker after a failed test) gives the same state.

- kbase.claire.example: a Claire server (software ``claire-bible`` with a server actor).
- big.social.example: a server of other software with NodeInfo data.
- unsigned.example: a server that is not verified (refused requests without a valid signature).
- lab.claire.example: a Claire server that is ``failing`` (3 failed UTC days).
- fedi.old.example: a server that is ``unavailable`` (7 failed UTC days).
- loud.example: a server with a rule ``limit`` and one follower.
- gone.example: a server without a rule, for the purge.
- spam.example: a rule ``suspend`` whose domain is not a known server.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import claire_bible.bootstrap

claire_bible.bootstrap.configure()

from claire.federation import known_servers  # noqa: E402
from claire.store import db as dbm  # noqa: E402
from claire.store import federation as federation_store  # noqa: E402

DAY = 86400.0
ADMIN_ID = 1
SESSION_NONCE = "e2e-fedservers1-nonce"
SESSION_TOKEN = "e2e-fedservers1-token-0123456789abc"
# The domains of this seed, and the domains that the spec adds. The seed removes their rows first.
DOMAINS = ("kbase.claire.example", "big.social.example", "unsigned.example", "lab.claire.example", "fedi.old.example", "loud.example", "gone.example", "spam.example", "new.example")
LOUD_FOLLOWER = "https://loud.example/users/noisy"


def _fail_days(conn, domain: str, *, first_day: float, days: int, error: str) -> None:
    """One good delivery, then one failed delivery on each of ``days`` different UTC days."""
    known_servers.record_delivery_results(conn, domain, succeeded=1, failed=0, last_success_at=first_day - DAY, last_failure_at=None, last_error=None, now=first_day - DAY)
    for n in range(days):
        at = first_day + n * DAY
        known_servers.record_delivery_results(conn, domain, succeeded=0, failed=1, last_success_at=None, last_failure_at=at, last_error=error, now=at)


def seed(db_path: Path) -> None:
    now = time.time()
    # Noon UTC of a day: each failure of _fail_days is on a different UTC day.
    noon = (now // DAY) * DAY + DAY / 2
    conn = dbm.connect(db_path)
    try:
        for domain in DOMAINS:
            known_servers.remove_server(conn, domain)
            federation_store.remove_moderation_rule(conn, domain)
        federation_store.remove_followers_of_actor(conn, LOUD_FOLLOWER)

        known_servers.note_contact(conn, "kbase.claire.example", source="remote_contribution", now=now - 18 * DAY, inbound=True)
        known_servers.record_read(conn, "kbase.claire.example", server_actor_iri="https://kbase.claire.example/ap/actors/server", software_name=known_servers.CLAIRE_SOFTWARE_NAME, software_version="0.42.0", shared_kb_count=3, user_count=12, now=now - DAY / 4)

        known_servers.note_contact(conn, "big.social.example", source="existing_data", now=now - 26 * DAY, inbound=True)
        known_servers.record_read(conn, "big.social.example", server_actor_iri=None, software_name="mastodon", software_version="4.5.3", shared_kb_count=None, user_count=48211, now=now - 2 * DAY)

        known_servers.note_rejected(conn, "unsigned.example", reason="invalidSignature", verified=False, count=3, now=now - DAY / 8)

        known_servers.note_contact(conn, "lab.claire.example", source="local_curation", now=now - 11 * DAY, inbound=True)
        known_servers.record_read(conn, "lab.claire.example", server_actor_iri="https://lab.claire.example/ap/actors/server", software_name=known_servers.CLAIRE_SOFTWARE_NAME, software_version="0.41.2", shared_kb_count=1, user_count=2, now=now - 3 * DAY)
        _fail_days(conn, "lab.claire.example", first_day=noon - 3 * DAY, days=3, error="timeout")

        known_servers.note_contact(conn, "fedi.old.example", source="existing_data", now=now - 26 * DAY, inbound=True)
        known_servers.record_read(conn, "fedi.old.example", server_actor_iri=None, software_name="mastodon", software_version="4.2.1", shared_kb_count=None, user_count=310, now=now - 15 * DAY)
        _fail_days(conn, "fedi.old.example", first_day=noon - 9 * DAY, days=7, error="dns")

        known_servers.note_contact(conn, "loud.example", source="remote_activity", now=now - 9 * DAY, inbound=True)
        known_servers.record_read(conn, "loud.example", server_actor_iri=None, software_name="misskey", software_version="2026.10.0", shared_kb_count=None, user_count=920, now=now - DAY)
        federation_store.set_moderation_rule(conn, "loud.example", severity="limit", reject_media=True, reject_reports=False, obfuscate=False, note="멘션 스팸이 반복됨", public_comment="", by=ADMIN_ID, now=now - 2 * DAY)
        federation_store.upsert_follower(conn, account_id=ADMIN_ID, actor_iri=LOUD_FOLLOWER, inbox_iri=LOUD_FOLLOWER + "/inbox", shared_inbox_iri="https://loud.example/inbox", salt=b"e2e-federation-servers", now=now - 5 * DAY)

        known_servers.note_contact(conn, "gone.example", source="local_delivery", now=now - 4 * DAY)

        federation_store.set_moderation_rule(conn, "spam.example", severity="suspend", reject_media=False, reject_reports=False, obfuscate=True, note="자동 가입 스팸 서버", public_comment="스팸", by=ADMIN_ID, now=now - 7 * DAY)

        # The session of the spec: the administrator account with a recent sign-in, thus a change needs no step-up during the run.
        # The server keeps only the digest of a session token (claire.db v89); the spec sends the clear token as its cookie.
        conn.execute("INSERT OR REPLACE INTO auth_sessions(nonce, session_token, approved, created_at, expires_at, scope, authenticated_at, account_id) VALUES (?,?,1,?,?,?,?,?)", (dbm.hash_session_token(SESSION_NONCE), dbm.hash_session_token(SESSION_TOKEN), time.time(), 2500000000.0, "owner", now, ADMIN_ID))
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("usage: seed_federation_servers.py (CLAIRE_DB_PATH selects the database)")
    db_path = os.environ.get("CLAIRE_DB_PATH")
    if not db_path:
        raise SystemExit("CLAIRE_DB_PATH must name the database of the E2E server")
    seed(Path(db_path))
