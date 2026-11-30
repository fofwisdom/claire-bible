"""Status check at the IdP for accounts created through an IdP (external IdP completion design XA13 to XA17, Section 8.2).

Goal (owner refinement of XD3): when the IdP removes or suspends a person, each Claire service of the account that the IdP created stops.

- Claire keeps the grant of the latest IdP sign-in of such an account, encrypted in auth.db (`idp_account_grants`): the offline refresh token of an `oidc` IdP entry, or the access token of a `github` entry.
- A scheduler in the API process uses the grant every 15 minutes. `invalid_grant` (GitHub: 401) means that the IdP does not accept the person now: Claire suspends the account at once (owner principle OP1). Another failure changes no account.
- A logout token for such an account starts the same check at once.
- The person returns by a new sign-in through the IdP (XA16, in `idp.py`).
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

from ...store import accounts as accounts_store
from ...store import auth_db
from ...store import db as dbm
from ...store.secrets import get_secret_service
from ..oidc import GitHubAdapter, OidcDiscoveryError, OidcError, OidcInvalidGrantError, OidcTokenError
from .common import AccountsContext, build_context, open_auth_db, open_db

log = logging.getLogger("claire.api.idp_status")

# The time between two status checks of all accounts (XA13).
IDP_ACCOUNT_CHECK_INTERVAL_SECONDS = 900.0
# The first cycle runs this time after the start of the API process.
IDP_ACCOUNT_CHECK_START_DELAY_SECONDS = 60.0

# The check that a logout token starts waits this time after the answer to the IdP. An IdP can send the logout token before it completes its own action (measured with Keycloak: "sign out all sessions"), and a check in that moment reads the state of before. The result of this check still depends on the IdP; the scheduler is the guarantee.
IDP_LOGOUT_CHECK_DELAY_SECONDS = 2.0

# One check at a time for one account in this process: an IdP that gives single-use refresh tokens (Authentik) refuses the second use of a token, so the scheduler and the check after a logout token must not use one token together (XM3).
_ACCOUNT_LOCKS: dict[int, asyncio.Lock] = {}


def _data_dir(ctx: AccountsContext) -> Path:
    return ctx.data_dir or ctx.auth_db_file.parent.parent


def _secret_service(ctx: AccountsContext) -> Any:
    return get_secret_service(_data_dir(ctx) / "auth" / "master.key")


def offline_grant_token(token_data: dict[str, Any], requested_scopes: tuple[str, ...]) -> str | None:
    """The refresh token of a token response when it is an offline grant, else None (XM6).

    Keycloak gives a refresh token also without `offline_access` (it dies with the browser session), so the token alone is not the proof. The `scope` of the response must have `offline_access`; when the response has no `scope`, the scopes of the request count (RFC 6749 Section 5.1).
    """
    refresh_token = token_data.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        return None
    scope = token_data.get("scope")
    granted = scope.split() if isinstance(scope, str) else list(requested_scopes)
    return refresh_token if "offline_access" in granted else None


def store_grant(ctx: AccountsContext, auth_conn: sqlite3.Connection, *, account_id: int, provider_id: str, iss: str, sub: str, token: str) -> None:
    """Store the grant of the latest IdP sign-in of an account created through an IdP."""
    auth_db.store_idp_account_grant(auth_conn, account_id=account_id, provider_id=provider_id, iss=iss, sub=sub, token=token, secret_service=_secret_service(ctx))


def _account_status(ctx: AccountsContext, account_id: int) -> str | None:
    conn = open_db(ctx, readonly=True)
    try:
        row = conn.execute("SELECT status FROM accounts WHERE id = ?", (account_id,)).fetchone()
        return None if row is None else str(row[0])
    finally:
        conn.close()


def _suspend_for_idp(ctx: AccountsContext, account_id: int, provider_id: str, trigger: str) -> str:
    """XA15: suspend an `active` account whose grant the IdP refused. The suspension deletes its sessions, OAuth tokens, codes, and pending authorization requests; each service needs an `active` account."""
    auth_conn = open_auth_db(ctx)
    try:
        # The mark goes in first: an account that is suspended with no mark could not return by a new sign-in (XA16). A mark on an account that stays `active` has no effect.
        auth_db.set_idp_grant_suspended(auth_conn, account_id, time.time())
        conn = open_db(ctx)
        try:
            try:
                accounts_store.AccountStore(conn).suspend(account_id)
            except accounts_store.AccountStateError as exc:
                # The administrator account, or an account that changed its status in this moment: Claire changes nothing.
                auth_db.set_idp_grant_suspended(auth_conn, account_id, None)
                log.warning("IdP status check: account %d is not suspended: %s", account_id, exc)
                return "error:cannot_suspend"
        finally:
            conn.close()
        try:
            auth_db.record_admin_audit(auth_conn, actor_account_id=account_id, action="account.suspend_idp", target_account_id=account_id, detail={"provider": provider_id, "trigger": trigger})
        except sqlite3.Error:
            log.exception("IdP status check: the audit record of the suspension of account %d was not written", account_id)
    finally:
        auth_conn.close()
    log.warning("IdP status check: the IdP entry %s refused the grant of account %d; the account is suspended", provider_id, account_id)
    return "invalid_grant"


def grant_entry(entries: list[auth_db.IdpProviderMeta], grant: auth_db.IdpAccountGrant) -> auth_db.IdpProviderMeta | None:
    """The IdP entry whose client got the grant: the entry with the ID of the grant, when it still serves the issuer of the grant. Two entries can serve one issuer with different clients (XM12), and an IdP refuses a refresh token that another client sends. When that entry is gone, the first entry that serves the issuer (an entry that got a new ID)."""
    serving = [entry for entry in entries if auth_db.served_issuer(entry) == auth_db.issuer_key(grant.iss)]
    return next((entry for entry in serving if entry.id == grant.provider_id), serving[0] if serving else None)


async def check_account(ctx: AccountsContext, account_id: int, *, trigger: str = "scheduler") -> str:
    """Check one account at its IdP now. Return `ok`, `invalid_grant` (the account is suspended), `error:<code>` (nothing changed), or `skipped` (no grant, or the account is not `active`). `trigger` tells the audit record what started the check: `scheduler` or `logout_token`."""
    lock = _ACCOUNT_LOCKS.setdefault(account_id, asyncio.Lock())
    async with lock:
        return await _check_account_locked(ctx, account_id, trigger)


async def _check_account_locked(ctx: AccountsContext, account_id: int, trigger: str) -> str:
    from .idp import forget_auth_client, get_auth_client

    def _load() -> tuple[auth_db.IdpAccountGrant | None, str | None, Any]:
        auth_conn = open_auth_db(ctx)
        try:
            grant = auth_db.get_idp_account_grant(auth_conn, account_id, secret_service=_secret_service(ctx))
        finally:
            auth_conn.close()
        if grant is None:
            return None, None, None
        return grant, _account_status(ctx, account_id), grant_entry(auth_db.load_idp_providers(_data_dir(ctx), include_secrets=True), grant)

    def _record(result: str) -> str:
        auth_conn = open_auth_db(ctx)
        try:
            auth_db.record_idp_grant_check(auth_conn, account_id, result)
        finally:
            auth_conn.close()
        return result

    grant, status, entry = await asyncio.to_thread(_load)
    if grant is None or status != "active":
        return "skipped"
    token = grant.token
    if token is None:
        return await asyncio.to_thread(_record, "error:grant_unreadable")
    if entry is None:
        # The IdP entry of the grant is not in the list now. Claire cannot ask the IdP; the account stays as it is.
        return await asyncio.to_thread(_record, "error:no_idp_entry")
    client = get_auth_client(entry, data_dir=ctx.data_dir or ctx.auth_db_file.parent.parent)

    def _store(new_token: str) -> None:
        # The new refresh token must not be lost: the IdP can refuse the old one from now (XM3). A database error gets two more tries.
        for attempt in range(3):
            try:
                auth_conn = open_auth_db(ctx)
                try:
                    store_grant(ctx, auth_conn, account_id=account_id, provider_id=entry.id, iss=grant.iss, sub=grant.sub, token=new_token)
                finally:
                    auth_conn.close()
                return
            except sqlite3.Error:
                if attempt == 2:
                    raise
                time.sleep(0.2)

    async def _use_grant() -> None:
        if isinstance(client, GitHubAdapter):
            await client.check_access_token(token)
            return
        token_data = await client.refresh(token)
        new_token = token_data.get("refresh_token")
        if isinstance(new_token, str) and new_token and new_token != token:
            # The new refresh token goes into auth.db before each other step (XM3).
            await asyncio.to_thread(_store, new_token)

    # The request to the IdP and the write of its answer are one step that a stop of the process must not cut: a new refresh token that the IdP gave and Claire did not store would suspend the person at the next start.
    use = asyncio.ensure_future(_use_grant())
    try:
        await asyncio.shield(use)
    except asyncio.CancelledError:
        if not use.done():
            try:
                await use
            except BaseException:  # noqa: BLE001
                pass
        raise
    except OidcInvalidGrantError:
        result = await asyncio.to_thread(_suspend_for_idp, ctx, account_id, entry.id, trigger)
        return await asyncio.to_thread(_record, result)
    except OidcTokenError as exc:
        return await asyncio.to_thread(_record, f"error:{exc.code}")
    except OidcDiscoveryError:
        forget_auth_client(entry.id)
        return await asyncio.to_thread(_record, "error:discovery")
    except OidcError:
        return await asyncio.to_thread(_record, "error:idp")
    except sqlite3.Error:
        log.exception("IdP status check: the new grant of account %d was not stored", account_id)
        return "error:store"
    return await asyncio.to_thread(_record, "ok")


# Results that tell that the IdP of an entry does not answer now. The other accounts of that entry wait for the next cycle: each of them would wait for the same timeout.
_ENTRY_DOWN_RESULTS = frozenset({"error:network", "error:timeout", "error:discovery"})


async def run_cycle(ctx: AccountsContext) -> dict[str, int]:
    """Check each account that has a grant, one at a time. Return the number of accounts for each result kind."""

    def _grants() -> list[tuple[int, str]]:
        auth_conn = open_auth_db(ctx)
        try:
            # The kept tokens of signups that were not completed hold a grant: delete the expired rows also while the server runs.
            auth_db.prune_expired_idp_rows(auth_conn)
            return [(grant.account_id, grant.provider_id) for grant in auth_db.list_idp_account_grants(auth_conn)]
        finally:
            auth_conn.close()

    counts: dict[str, int] = {}
    down: set[str] = set()
    for account_id, provider_id in await asyncio.to_thread(_grants):
        if provider_id in down:
            counts["skipped"] = counts.get("skipped", 0) + 1
            continue
        try:
            result = await check_account(ctx, account_id)
        except Exception:  # noqa: BLE001
            # One account with an error that was not expected does not stop the checks of the other accounts.
            log.exception("IdP status check: the check of account %d failed", account_id)
            result = "error:unexpected"
        if result in _ENTRY_DOWN_RESULTS:
            down.add(provider_id)
        kind = result.split(":", 1)[0]
        counts[kind] = counts.get(kind, 0) + 1
    return counts


async def run_scheduler(settings: Any) -> None:
    """Run the status check in the API process until the task is cancelled: the first cycle one minute after the start, then every 15 minutes."""
    from ..security import WebRuntimeConfig

    await asyncio.sleep(IDP_ACCOUNT_CHECK_START_DELAY_SECONDS)
    while True:
        try:
            counts = await run_cycle(build_context(settings, WebRuntimeConfig.from_settings(settings)))
            if counts.get("invalid_grant") or counts.get("error"):
                log.info("IdP status check cycle: %s", counts)
        except Exception as exc:  # noqa: BLE001
            log.warning("IdP status check cycle failed: %s", type(exc).__name__)
        await asyncio.sleep(IDP_ACCOUNT_CHECK_INTERVAL_SECONDS)


IDP_GRANT_UPGRADE_DONE_KEY = "idp_grant_upgrade_done"


def end_sessions_of_accounts_without_grant(db_file: Path | str, data_dir: Path | str) -> int:
    """Upgrade step at the start (XA17): delete the browser sessions of each account that an IdP signup created and that has no grant, so the next sign-in through the IdP stores a grant. Return the number of such accounts that had sessions.

    The step acts one time for one auth.db (`meta` key `idp_grant_upgrade_done`): a later start does not sign out an account that still has no grant; `/admin/idp` lists such accounts as accounts outside the check. The step needs no operator action, and an error here does not stop the start: the next start tries again.
    """
    try:
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
        try:
            if auth_conn.execute("SELECT 1 FROM meta WHERE key = ?", (IDP_GRANT_UPGRADE_DONE_KEY,)).fetchone() is not None:
                return 0
            with_grant = {grant.account_id for grant in auth_db.list_idp_account_grants(auth_conn)}
            without_grant = sorted({link.account_id for link in auth_db.accounts_created_through_idp(auth_conn)} - with_grant)
            ended = 0
            if without_grant:
                conn = dbm.connect_existing(Path(db_file))
                try:
                    for account_id in without_grant:
                        ended += 1 if conn.execute("DELETE FROM auth_sessions WHERE account_id = ?", (account_id,)).rowcount else 0
                    conn.commit()
                finally:
                    conn.close()
            # The mark goes in after the sessions are gone: a stop between the two steps repeats the step, which is safe.
            with auth_conn:
                auth_conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (IDP_GRANT_UPGRADE_DONE_KEY, str(time.time())))
        finally:
            auth_conn.close()
        if without_grant:
            log.info("IdP status check: %d account(s) that an IdP signup created have no grant; ended the browser sessions of %d of them", len(without_grant), ended)
        return ended
    except Exception as exc:  # noqa: BLE001
        log.warning("The upgrade step for accounts with no IdP grant did not complete: %s: %s", type(exc).__name__, exc)
        return 0


def status_report(ctx: AccountsContext) -> dict[str, Any]:
    """The state of the status check for `/admin/idp`: the accounts created through an IdP that have no grant (outside the check), the accounts whose last check failed with its time, and the accounts that the check suspended."""
    auth_conn = open_auth_db(ctx)
    try:
        links = auth_db.accounts_created_through_idp(auth_conn)
        grants = {grant.account_id: grant for grant in auth_db.list_idp_account_grants(auth_conn)}
    finally:
        auth_conn.close()
    account_ids = sorted({link.account_id for link in links} | set(grants))
    refs: dict[int, dict[str, Any]] = {}
    if account_ids:
        conn = open_db(ctx, readonly=True)
        try:
            placeholders = ",".join("?" for _ in account_ids)
            for row in conn.execute(f"SELECT id, public_id, username, status FROM accounts WHERE id IN ({placeholders})", account_ids):
                refs[int(row[0])] = {"public_id": str(row[1]), "username": row[2], "status": str(row[3])}
        finally:
            conn.close()
    entry_of = {link.account_id: link.provider_id for link in links}

    def _item(account_id: int, **extra: Any) -> dict[str, Any]:
        ref = refs.get(account_id, {"public_id": None, "username": None, "status": "unknown"})
        return {**ref, "entry": grants[account_id].provider_id if account_id in grants else entry_of.get(account_id), **extra}

    outside = [_item(account_id) for account_id in account_ids if account_id not in grants and refs.get(account_id, {}).get("status") == "active"]
    failures = [_item(grant.account_id, result=grant.last_check_result, at=grant.last_check_at) for grant in grants.values() if grant.last_check_result is not None and grant.last_check_result.startswith("error:") and refs.get(grant.account_id, {}).get("status") == "active"]
    suspended = [_item(grant.account_id, at=grant.suspended_by_idp_at) for grant in grants.values() if grant.suspended_by_idp_at is not None and refs.get(grant.account_id, {}).get("status") == "suspended"]
    return {"interval_seconds": int(IDP_ACCOUNT_CHECK_INTERVAL_SECONDS), "checked_accounts": sum(1 for account_id in grants if refs.get(account_id, {}).get("status") == "active"), "outside_check": outside, "failures": failures, "suspended_by_idp": suspended}
