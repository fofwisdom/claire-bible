"""Unit tests for BO5 pure standard OIDC cleanup and BO8 Rauthy retirement migration."""

from __future__ import annotations

import json
from pathlib import Path

from claire.store import accounts as accounts_store
from claire.store import auth_db, db as dbm


def test_idp_providers_ignores_hosted_domain_and_skips_github(tmp_path: Path, caplog) -> None:
    """Verify legacy hosted_domain keys are ignored, legacy github entries are skipped with a warning, and GITHUB_ISSUER is removed."""
    assert not hasattr(auth_db, "GITHUB_ISSUER")

    auth_dir = tmp_path / "auth"
    auth_dir.mkdir(parents=True, exist_ok=True)
    idp_file = auth_dir / "idp_providers.json"
    idp_file.write_text(
        json.dumps(
            {
                "version": 3,
                "providers": [
                    {
                        "id": "keycloak",
                        "type": "oidc",
                        "display_name": "Keycloak",
                        "client_id": "claire",
                        "enabled": True,
                        "allow_signup": True,
                        "issuer": "https://kc.example.org/realms/main",
                        "scopes": ["openid", "email", "profile"],
                        "hosted_domain": "example.com",
                        "tenant_id": "tenant-123",
                    },
                    {
                        "id": "github",
                        "type": "github",
                        "display_name": "GitHub",
                        "client_id": "gh-1",
                        "enabled": True,
                        "allow_signup": True,
                        "issuer": "",
                        "scopes": ["read:user"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    auth_db._WARNED_IDP_ENTRIES.clear()
    with caplog.at_level("WARNING", logger="claire.store.auth_db"):
        entries = auth_db.load_idp_providers(tmp_path)

    assert len(entries) == 1
    assert entries[0].id == "keycloak"
    assert entries[0].type == "oidc"
    assert entries[0].tenant_id == "tenant-123"
    assert not hasattr(entries[0], "hosted_domain")
    assert "github" in caplog.text.lower()

    auth_db.save_idp_providers(tmp_path, entries)
    saved = json.loads(idp_file.read_text(encoding="utf-8"))
    assert len(saved["providers"]) == 1
    assert "hosted_domain" not in saved["providers"][0]
    assert saved["providers"][0]["tenant_id"] == "tenant-123"


def test_retire_rauthy_auth_state_cases_and_idempotency(tmp_path: Path) -> None:
    """Verify Rauthy retirement cleans Rauthy state, protects active accounts without lockouts, keeps inert tables, and is idempotent."""
    claire_conn = dbm.connect(str(tmp_path / "claire.db"))
    dbm.init_db(claire_conn)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(tmp_path))
    try:
        store = accounts_store.AccountStore(claire_conn)
        # Account 1: setup_required admin initially; complete setup for Case A (has local password + Rauthy link).
        admin = store.complete_setup(1, username="admin", display_name="Admin")
        auth_db.set_password(auth_conn, admin.id, "CorrectLocalPass#2026", username="admin")
        auth_db.link_account_identity(auth_conn, iss="https://auth.claire.example/auth/v1", sub="r-admin", account_id=admin.id, provider_id="rauthy", created_account=False)

        # Case B: active user with Rauthy link AND remaining Keycloak OIDC link, no local password.
        case_b = store.create_member(username="oidcuser", display_name="OIDC User")
        auth_db.link_account_identity(auth_conn, iss="https://auth.claire.example/auth/v1", sub="r-b", account_id=case_b.id, provider_id="rauthy", created_account=False)
        auth_db.link_account_identity(auth_conn, iss="https://kc.example.org/realms/main", sub="kc-b", account_id=case_b.id, provider_id="keycloak", created_account=True)

        # Case C: active user created via Rauthy with neither local password nor remaining OIDC link.
        case_c = store.create_member(username="rauthyonly", display_name="Rauthy Only")
        auth_db.link_account_identity(auth_conn, iss="https://auth.claire.example/auth/v1", sub="r-c", account_id=case_c.id, provider_id="rauthy", created_account=True)

        # Suspended account with no password or external identity must not receive a recovery password.
        suspended = store.create_member(username="suspendeduser", display_name="Suspended")
        store.suspend(suspended.id)

        # Seed Rauthy and Keycloak secrets, sessions, grants, gates, emails, and idp_providers.json.
        from claire.store.secrets import SecretService

        sec = SecretService(key_path=tmp_path / "auth" / "master.key")
        auth_db.save_idp_providers(
            tmp_path,
            [
                auth_db.IdpProviderMeta(id="rauthy", type="oidc", display_name="Rauthy", client_id="claire", issuer="https://auth.claire.example/auth/v1"),
                auth_db.IdpProviderMeta(id="keycloak", type="oidc", display_name="Keycloak", client_id="claire-kc", issuer="https://kc.example.org/realms/main"),
            ],
        )
        # Inject a legacy github entry directly into idp_providers.json to verify cleanup.
        idp_path = tmp_path / "auth" / "idp_providers.json"
        raw_idp = json.loads(idp_path.read_text(encoding="utf-8"))
        raw_idp["providers"].append({"id": "gh", "type": "github", "display_name": "GitHub", "client_id": "gh"})
        idp_path.write_text(json.dumps(raw_idp), encoding="utf-8")

        auth_db.set_idp_client_secret(auth_conn, "rauthy", "rauthy-secret", secret_service=sec)
        auth_db.set_idp_client_secret(auth_conn, "keycloak", "kc-secret", secret_service=sec)
        auth_db.record_idp_session(auth_conn, session_nonce="n-rauthy", account_id=case_c.id, provider_id="rauthy", iss="https://auth.claire.example/auth/v1", sub="r-c", sid="sid-1", id_token="tok", expires_at=9999999999.0)
        auth_db.record_idp_session(auth_conn, session_nonce="n-kc", account_id=case_b.id, provider_id="keycloak", iss="https://kc.example.org/realms/main", sub="kc-b", sid="sid-2", id_token="tok", expires_at=9999999999.0)
        auth_db.store_idp_account_grant(auth_conn, account_id=case_c.id, provider_id="rauthy", iss="https://auth.claire.example/auth/v1", sub="r-c", token="rt-rauthy", secret_service=sec)
        auth_db.store_idp_account_grant(auth_conn, account_id=case_b.id, provider_id="keycloak", iss="https://kc.example.org/realms/main", sub="kc-b", token="rt-kc", secret_service=sec)
        auth_db.create_rauthy_admin_gate(auth_conn, account_id=admin.id, session_nonce="sess-1", rauthy_sub="r-admin")
        auth_db.set_account_email(auth_conn, case_c.id, "rauthyonly@claire.test.org", source="oidc_signup", rauthy_synced=True)

        result = auth_db.retire_rauthy_auth_state(tmp_path, auth_conn, claire_conn)
        assert result["rauthy_removed"] is True
        assert result["deleted_identities"] == 3
        assert result["deleted_secrets"] == 1
        assert result["deleted_sessions"] == 1
        assert result["deleted_grants"] == 1
        assert result["revoked_gates"] == 1
        assert len(result["recovery_passwords"]) == 1

        rec = result["recovery_passwords"][0]
        assert rec["account_id"] == case_c.id
        assert rec["username"] == "rauthyonly"
        assert len(rec["password"]) == 24
        auth_db.check_password_policy(rec["password"], username="rauthyonly")
        assert auth_db.verify_password(auth_conn, case_c.id, rec["password"]) is True
        assert auth_db.verify_password(auth_conn, admin.id, "CorrectLocalPass#2026") is True
        assert auth_db.has_password(auth_conn, case_b.id) is False
        assert auth_db.has_password(auth_conn, suspended.id) is False

        # Verify admin_audit recorded the recovery password event without leaking username or password.
        audits = auth_db.list_admin_audit(auth_conn, limit=10)
        assert any(a["action"] == "migration.rauthy_retire.recovery_password" and a["target_account_id"] == case_c.id for a in audits)

        # Verify Keycloak provider and links survived while Rauthy and GitHub were removed.
        remaining_providers = auth_db.load_idp_providers(tmp_path, include_secrets=True)
        assert [p.id for p in remaining_providers] == ["keycloak"]
        assert remaining_providers[0].client_secret == "kc-secret"
        assert len(auth_db.list_account_identities(auth_conn, account_id=case_b.id)) == 1
        assert auth_db.list_account_identities(auth_conn, account_id=case_c.id) == []

        # Verify account_emails preserves address with rauthy_synced reset to False, and rauthy_admin_gates remains inert.
        email_rec = auth_db.get_account_email(auth_conn, case_c.id)
        assert email_rec is not None and email_rec.email == "rauthyonly@claire.test.org" and email_rec.rauthy_synced is False
        assert auth_db.list_active_rauthy_admin_gates(auth_conn) == []
        gate_row = auth_conn.execute("SELECT revoked_at, role_revoked_at FROM rauthy_admin_gates WHERE account_id=?", (admin.id,)).fetchone()
        assert gate_row is not None and gate_row[0] is not None and gate_row[1] is not None

        # Verify idempotency on second run.
        second = auth_db.retire_rauthy_auth_state(tmp_path, auth_conn, claire_conn)
        assert second == {
            "rauthy_removed": False,
            "deleted_identities": 0,
            "deleted_secrets": 0,
            "deleted_sessions": 0,
            "deleted_grants": 0,
            "revoked_gates": 0,
            "recovery_passwords": [],
        }
    finally:
        auth_conn.close()
        claire_conn.close()
