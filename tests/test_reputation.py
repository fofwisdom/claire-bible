"""Reputation (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 8.6, unit CT-11; KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 11).

Completion criteria: the level comes only from the approval rate; the level changes the theme attachment, the pending limit, the queue order, and the direct contribution; fiction in the personal knowledge base does not change the level.
"""

from __future__ import annotations

import time

import pytest

from tests.test_contributions import EXTRACTION, _contribute, _personal_document, world  # noqa: F401 (fixtures)

from claire.collaboration import contributions, reputation
from claire.core import ids
from claire.store import db as dbm
from claire.store import kb_collab
from claire.store import themes as themes_store

ANN, BEN, CHO = 2, 3, 4


def _fictional_theme(world, label: str = "Novels") -> dict:  # noqa: F811
    conn = dbm.connect(world.settings.db_file)
    try:
        theme = themes_store.create_theme(conn, label=label, knowledge_type="fictional")
        themes_store.update_theme(conn, theme["id"], state="active")
        conn.commit()
        return theme
    finally:
        conn.close()


def _mark_fiction(world, account_id: int, documents: list[str], theme_id: int) -> None:  # noqa: F811
    """The theme match of the documents is the ``fictional`` theme (the match of unit CT-5 has its own tests)."""
    kb_id = world.manager.personal_kb_for(account_id).id
    conn = dbm.connect(world.settings.db_file)
    try:
        for document in documents:
            themes_store.save_document_match(conn, document_id=document, kb_id=kb_id, theme_id=theme_id, knowledge_type="fictional", score=0.9)
        conn.commit()
    finally:
        conn.close()


def _documents(world, account_id: int, count: int, prefix: str) -> list[str]:  # noqa: F811
    return [_personal_document(world.settings, world.manager, account_id, f"{prefix} note number {i} about a subject. " * 3, extraction=EXTRACTION) for i in range(count)]


def _decide(world, account_id: int, *, approved: int = 0, rejected: int = 0) -> None:  # noqa: F811
    """Decisions of other accounts on contributions of the account in the shared knowledge base of the world: ``approved`` approvals of ann, and ``rejected`` rejections with a reason code that counts."""
    conn = dbm.connect(world.settings.db_file)
    try:
        ts = time.time() - 86400
        first_ms = time.time_ns() // 1_000_000  # one public ID for each row
        for index in range(approved + rejected):
            is_approved = index < approved
            number = kb_collab.add_contribution(conn, kb_id=world.kb["id"], document_id=None, origin="direct", state="visible" if is_approved else "rejected", contributor_account_id=account_id, approved_at=ts if is_approved else None, approved_by_account_id=ANN if is_approved else None, now=ts, now_ms=first_ms + index)
            kb_collab.update_contribution(conn, number, now=ts, decided_at=ts, **({} if is_approved else {"decision_reason": "spam"}))
        conn.commit()
    finally:
        conn.close()


def _reputation(world, account_id: int) -> reputation.Reputation:  # noqa: F811
    conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        return reputation.compute(conn, account_id)
    finally:
        conn.close()


def test_approval_rate_and_level_rules() -> None:
    # Fewer decisions than the minimum: no value.
    assert reputation.approval_rate([(1, True)] * 9, min_decisions=10) == (None, 9)
    # One knowledge base: its own rate.
    assert reputation.approval_rate([(1, True)] * 6 + [(1, False)] * 6, min_decisions=10) == (0.5, 12)
    # The knowledge base 1 has 10 of 12 decisions (all rejected), but it counts for one third (4): (0 * 4 + 1 + 1) / (4 + 1 + 1).
    rate, count = reputation.approval_rate([(1, False)] * 10 + [(2, True), (3, True)], min_decisions=10)
    assert count == 12 and rate == pytest.approx(2 / 6)
    settings = dict(reputation.SETTINGS)
    assert [reputation.level_of(rate, settings) for rate in (None, 0.5, 0.49, 0.2, 0.19)] == ["good", "good", "limited", "limited", "low"]
    assert [reputation.pending_limit(settings, name) for name in reputation.LEVELS] == [100, 20, 5]
    assert [reputation.auto_contribution_limit(settings, name) for name in reputation.LEVELS] == [None, 10, 0]
    assert [reputation.queue_rank(name) for name in ("good", "limited", "low", None)] == [0, 1, 2, 3]
    with pytest.raises(ValueError):
        reputation._checked("pending_limit_low", 0)
    with pytest.raises(ValueError):
        reputation._checked("reputation_approval_rate_low", 1.5)


def test_e2e_approval_rate_sets_the_level_and_its_effects(world) -> None:  # noqa: F811
    client = world.client
    documents = _documents(world, BEN, 4, "Ben")
    assert (_reputation(world, BEN).level, _reputation(world, BEN).approval_rate) == ("good", None)
    # Three approvals of ten decisions: 0.3, thus ``limited``.
    _decide(world, BEN, approved=3, rejected=7)
    assert _reputation(world, BEN).level == "limited"
    mine = client.get("/api/reputation", headers=world.ben).json()
    assert mine == {"level": "limited", "approval_rate": pytest.approx(0.3), "decisions": 10, "worldview_rejections": 0, "limits": {"pending": 20, "auto_documents": 10}}
    # ``limited``: a member still contributes directly.
    assert _contribute(world, world.ben, documents[3]).json()["contribution"]["state"] == "visible"

    # Ten more rejections: 3 of 20, thus ``low``.
    _decide(world, BEN, rejected=10)
    assert _reputation(world, BEN).level == "low"
    # ``low``: the direct contribution of a member waits for approval; the copy is hidden.
    waiting = _contribute(world, world.ben, documents[2])
    assert waiting.status_code == 201 and waiting.json()["contribution"]["state"] == "pending"
    assert client.get(f"{world.base}/contributions?state=pending").json()["contributions"] == []
    # The reviewer sees the level of the contributor; the contributor and other readers do not.
    queue = client.get(f"{world.base}/contributions?state=pending", headers=world.ann).json()["contributions"]
    assert [c["contributor_reputation"] for c in queue] == [{"level": "low", "approval_rate": pytest.approx(0.15)}]
    assert "contributor_reputation" not in client.get(f"{world.base}/contributions?state=pending", headers=world.ben).json()["contributions"][0]
    # The pending limit of the level ``low``.
    assert client.put("/api/admin/reputations/settings", json={"pending_limit_low": 1}, headers=world.admin).json()["settings"]["pending_limit_low"] == 1
    limited = _contribute(world, world.ben, documents[1])
    assert (limited.status_code, limited.json()["error"]) == (409, "pending_limit")

    # Only the account and the admin see a reputation.
    assert client.get("/api/reputation").status_code in (401, 404)
    assert client.get("/api/admin/reputations", headers=world.ben).status_code == 404
    listing = client.get("/api/admin/reputations", headers=world.admin).json()
    assert set(listing["settings"]) == set(reputation.SETTINGS)
    listed = {row["display_name"]: row for row in listing["accounts"]}
    assert (listed["Ben"]["level"], listed["Ann"]["level"]) == ("low", "good")
    assert set(listed["Ben"]) == {"account", "display_name", "level", "approval_rate", "decisions", "worldview_rejections"}
    assert client.put("/api/admin/reputations/settings", json={"pending_limit_low": 0}, headers=world.admin).status_code == 400
    assert client.put("/api/admin/reputations/settings", json={"unknown": 1}, headers=world.admin).status_code == 400
    # A setting of the fiction share is not a setting.
    assert client.put("/api/admin/reputations/settings", json={"reputation_fiction_share_low": 0.5}, headers=world.admin).status_code == 400


def test_e2e_fiction_in_the_personal_knowledge_base_does_not_change_the_level(world) -> None:  # noqa: F811
    """KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 11: a personal knowledge base takes fiction. Documents with a ``fictional`` theme match do not lower the level and do not change the limits."""
    theme = _fictional_theme(world)
    documents = _documents(world, BEN, 2, "Story")
    _mark_fiction(world, BEN, documents, theme["id"])
    assert world.client.get("/api/reputation", headers=world.ben).json() == {"level": "good", "approval_rate": None, "decisions": 0, "worldview_rejections": 0, "limits": {"pending": 100, "auto_documents": None}}


def test_low_level_of_a_reviewer_waits_for_approval_and_the_queue_order(world) -> None:  # noqa: F811
    client = world.client
    # cho becomes a member; ann (the moderator) gets the level ``low``.
    assert client.post(f"{world.base}/membership", headers=world.cho).status_code == 201
    ann_documents = _documents(world, ANN, 2, "Ann")
    _decide(world, ANN, rejected=10)
    assert _reputation(world, ANN).level == "low"
    first = _contribute(world, world.ann, ann_documents[1]).json()["contribution"]
    assert (first["state"], first["approved"]) == ("pending", False)
    # cho has ``good`` and contributes later; a pending contribution of cho comes first in the queue.
    cho_document = _documents(world, CHO, 1, "Cho")[0]
    personal = world.manager.personal_kb_for(CHO).id
    conn = dbm.connect(world.settings.db_file)
    try:
        contributions.contribute_direct(conn, kb_id=world.kb["id"], source_kb_id=personal, source_document_id=cho_document, contributor_account_id=CHO, approved=False, pending=True, now=time.time() + 60)
        conn.commit()
    finally:
        conn.close()
    queue = client.get(f"{world.base}/contributions?state=pending", headers=world.admin).json()["contributions"]
    assert [(c["contributor"]["display_name"], c["contributor_reputation"]["level"]) for c in queue] == [("Cho", "good"), ("Ann", "low")]
    # The admin has no reputation rule.
    admin_document = _documents(world, 1, 1, "Admin")[0]
    assert _contribute(world, world.admin, admin_document).json()["contribution"]["approved"] is True


def test_approval_rate_from_decisions(world) -> None:  # noqa: F811
    """Ten decisions of other accounts with counted reason codes give a rate; a rejection with another reason code and the approval of the contributor itself do not count."""
    conn = dbm.connect(world.settings.db_file)
    try:
        now = time.time()
        clock = iter(range(int(now * 1000), int(now * 1000) + 100))  # one public ID for each row

        def _row(state: str, *, reason: str | None = None, approved_by: int | None = None, age_days: float = 1.0) -> None:
            ts = now - age_days * 86400
            number = kb_collab.add_contribution(conn, kb_id=world.kb["id"], document_id=None, origin="direct", state=state, contributor_account_id=BEN, approved_at=ts if approved_by else None, approved_by_account_id=approved_by, now=ts, now_ms=next(clock))
            if state in ("rejected", "removed"):
                kb_collab.update_contribution(conn, number, now=ts, decision_reason=reason, decided_at=ts)
            elif approved_by is not None and approved_by != BEN:
                kb_collab.update_contribution(conn, number, now=ts, decided_at=ts)  # the approval of a reviewer (``contributions.approve``) sets the decision time

        for _ in range(2):
            _row("visible", approved_by=ANN)
        for _ in range(8):
            _row("rejected", reason="spam")
        _row("rejected", reason="duplicate")  # the reason code does not count
        _row("rejected", reason="other")
        _row("visible", approved_by=BEN)  # the contributor approved it itself
        _row("rejected", reason="spam", age_days=200)  # before the window
        conn.commit()
        current = reputation.compute(conn, BEN, now=now)
        assert (current.decisions, current.approval_rate, current.level) == (10, pytest.approx(0.2), "limited")
        _row("rejected", reason="low_quality")
        conn.commit()
        assert reputation.compute(conn, BEN, now=now).level == "low"
    finally:
        conn.close()


def test_low_level_has_no_theme_attachment_and_is_no_curation_source(world) -> None:  # noqa: F811
    client = world.client
    documents = _documents(world, BEN, 2, "Ben")
    ben_kb = world.manager.personal_kb_for(BEN)
    conn = dbm.connect(world.settings.db_file)
    try:
        places = themes_store.create_theme(conn, label="Places", knowledge_type="real")
        for kb_id in (world.kb["id"], ben_kb.id):
            themes_store.add_theme_member(conn, theme_id=places["id"], kb_id=kb_id, source="computed")
        conn.commit()
    finally:
        conn.close()
    number = ids.format_public_id(places["number"])
    body = {"source": ids.format_public_id(ben_kb.number), "documents": [documents[0]]}
    labels = lambda: [(kb["label"], kb.get("limited")) for kb in client.get(f"/themes/{number}/", headers={"Accept": "application/json"}).json()["knowledge_bases"]]  # noqa: E731
    assert labels() == [("Cities", None), (ben_kb.label, False)]
    # ``limited``: the personal knowledge base stays in the theme with a mark.
    _decide(world, BEN, approved=3, rejected=7)
    assert _reputation(world, BEN).level == "limited" and labels() == [("Cities", None), (ben_kb.label, True)]
    # ``low``: the theme page does not list it, and it is no curation source.
    _decide(world, BEN, rejected=10)
    assert _reputation(world, BEN).level == "low" and labels() == [("Cities", None)]
    refused = client.post(f"{world.base}/curations", json=body, headers=world.ann)
    assert (refused.status_code, refused.json()) == (409, {"error": "source_not_in_theme"})


def test_worldview_penalty_weight_and_strikes_unit() -> None:
    """Weighted wrong_knowledge_type penalties and strike escalation preserve backward-compatible interfaces."""
    settings = dict(reputation.SETTINGS)
    assert settings["reputation_worldview_penalty_weight"] == 2.0
    assert settings["reputation_worldview_strikes_limited"] == 2
    assert settings["reputation_worldview_strikes_low"] == 4

    # Weighted 3-tuples with reason strings or numeric weights penalize wrong_knowledge_type at 2.0 by default.
    rate_reason, count_reason = reputation.approval_rate([(1, True)] * 8 + [(1, False, "wrong_knowledge_type")] * 2, min_decisions=10)
    rate_weight, count_weight = reputation.approval_rate([(1, True)] * 8 + [(1, False, 2.0)] * 2, min_decisions=10)
    rate_spam, count_spam = reputation.approval_rate([(1, True)] * 8 + [(1, False, "spam")] * 2, min_decisions=10)
    assert (count_reason, count_weight, count_spam) == (10, 10, 10)
    assert rate_reason == pytest.approx(8 / 12)
    assert rate_weight == pytest.approx(8 / 12)
    assert rate_spam == pytest.approx(0.8)

    # Custom penalty weight applies cleanly.
    rate_heavy, _ = reputation.approval_rate([(1, True)] * 8 + [(1, False, "wrong_knowledge_type")] * 2, min_decisions=10, worldview_penalty_weight=4.0)
    assert rate_heavy == pytest.approx(8 / 16)

    # Strike escalation triggers even when rate is None (below min_decisions) or high, and never weakens rate-based low.
    assert reputation.level_of(None, settings, worldview_rejections=1) == "good"
    assert reputation.level_of(None, settings, worldview_rejections=2) == "limited"
    assert reputation.level_of(0.9, settings, worldview_rejections=2) == "limited"
    assert reputation.level_of(0.1, settings, worldview_rejections=2) == "low"
    assert reputation.level_of(None, settings, worldview_rejections=4) == "low"
    assert reputation.level_of(0.9, settings, worldview_rejections=4) == "low"

    # Backward-compatible level_of call without new keys in settings.
    legacy_settings = {"reputation_approval_rate_limited": 0.5, "reputation_approval_rate_low": 0.2}
    assert reputation.level_of(0.6, legacy_settings) == "good"
    assert reputation.level_of(0.3, legacy_settings) == "limited"

    # Validation for the new admin settings.
    assert reputation._checked("reputation_worldview_penalty_weight", 1.0) == 1.0
    assert reputation._checked("reputation_worldview_penalty_weight", 10.0) == 10.0
    assert reputation._checked("reputation_worldview_strikes_limited", 1) == 1
    assert reputation._checked("reputation_worldview_strikes_low", 4) == 4
    for bad_key, bad_val in (
        ("reputation_worldview_penalty_weight", 0.5),
        ("reputation_worldview_penalty_weight", 10.5),
        ("reputation_worldview_penalty_weight", True),
        ("reputation_worldview_penalty_weight", float("nan")),
        ("reputation_worldview_strikes_limited", 0),
        ("reputation_worldview_strikes_limited", 1.5),
        ("reputation_worldview_strikes_low", 0),
    ):
        with pytest.raises(ValueError):
            reputation._checked(bad_key, bad_val)

    rep = reputation.Reputation(account_id=BEN, level="limited", approval_rate=0.6, decisions=10, worldview_rejections=2)
    assert rep.to_dict() == {"level": "limited", "approval_rate": 0.6, "decisions": 10, "worldview_rejections": 2}


def test_e2e_worldview_stewardship_reputation_and_remote_actor(world) -> None:  # noqa: F811
    """wrong_knowledge_type rejections/removals weigh 2x, escalate on strikes, expose admin settings, and apply to remote actors while leaving personal KB fiction untouched."""
    client = world.client
    now = time.time()
    conn = dbm.connect(world.settings.db_file)
    try:
        clock = iter(range(int(now * 1000), int(now * 1000) + 200))

        def _add_decision(account_id: int | None, state: str, *, reason: str | None = None, remote_credit: str | None = None) -> None:
            ts = now - 3600
            if remote_credit is None:
                number = kb_collab.add_contribution(
                    conn,
                    kb_id=world.kb["id"],
                    document_id=None,
                    origin="direct",
                    state=state,
                    contributor_account_id=account_id,
                    approved_at=ts if state == "visible" else None,
                    approved_by_account_id=ANN if state == "visible" else None,
                    now=ts,
                    now_ms=next(clock),
                )
            else:
                number = kb_collab.add_contribution(
                    conn,
                    kb_id=world.kb["id"],
                    document_id=None,
                    origin="direct",
                    state=state,
                    contributor_account_id=None,
                    approved_at=ts if state == "visible" else None,
                    approved_by_account_id=ANN if state == "visible" else None,
                    remote={"source_kb_iri": None, "source_iri": f"{remote_credit}/documents/{number_suffix(clock)}", "root_iri": f"{remote_credit}/documents/root", "credit_iri": remote_credit},
                    now=ts,
                    now_ms=next(clock),
                )
            if state in ("rejected", "removed"):
                kb_collab.update_contribution(conn, number, now=ts, decision_reason=reason, decided_at=ts)
            else:
                kb_collab.update_contribution(conn, number, now=ts, decided_at=ts)

        def number_suffix(c) -> int:
            return next(c)

        # 2 wrong_knowledge_type rejections with < min_decisions (only 2 total) drops Ben to limited.
        _add_decision(BEN, "rejected", reason="wrong_knowledge_type")
        _add_decision(BEN, "removed", reason="wrong_knowledge_type")
        conn.commit()
        decisions = kb_collab.decisions_of_account(conn, BEN, since=now - 86400, origins=reputation.OWN_ORIGINS, reasons=reputation.COUNTED_REASONS)
        assert decisions == [
            {"kb_id": world.kb["id"], "approved": False, "reason": "wrong_knowledge_type"},
            {"kb_id": world.kb["id"], "approved": False, "reason": "wrong_knowledge_type"},
        ]
        rep_two = reputation.compute(conn, BEN, now=now)
        assert (rep_two.level, rep_two.approval_rate, rep_two.decisions, rep_two.worldview_rejections) == ("limited", None, 2, 2)

        # Add 8 approvals (10 total decisions): rate is 8 / (8 + 2*2) = 8/12, level remains limited via strike count 2.
        for _ in range(8):
            _add_decision(BEN, "visible")
        conn.commit()
        rep_ten = reputation.compute(conn, BEN, now=now)
        assert rep_ten.decisions == 10
        assert rep_ten.worldview_rejections == 2
        assert rep_ten.approval_rate == pytest.approx(8 / 12)
        assert rep_ten.level == "limited"

        # 2 more wrong_knowledge_type rejections (total 4 strikes): level drops to low even though unweighted rate would be 8/12.
        _add_decision(BEN, "rejected", reason="wrong_knowledge_type")
        _add_decision(BEN, "removed", reason="wrong_knowledge_type")
        conn.commit()
        rep_four = reputation.compute(conn, BEN, now=now)
        assert rep_four.decisions == 12
        assert rep_four.worldview_rejections == 4
        assert rep_four.approval_rate == pytest.approx(8 / 16)
        assert rep_four.level == "low"

        # Remote actor stewardship decisions carry reason and use the same weighted penalty & strike escalation.
        remote_iri = "https://remote.example/ap/actors/1"
        _add_decision(None, "visible", remote_credit=remote_iri)
        _add_decision(None, "rejected", reason="wrong_knowledge_type", remote_credit=remote_iri)
        _add_decision(None, "removed", reason="wrong_knowledge_type", remote_credit=remote_iri)
        conn.commit()
        remote_decisions = kb_collab.decisions_of_remote_actor(conn, remote_iri, since=now - 86400, reasons=reputation.COUNTED_REASONS)
        assert remote_decisions == [
            {"kb_id": world.kb["id"], "approved": True, "reason": None},
            {"kb_id": world.kb["id"], "approved": False, "reason": "wrong_knowledge_type"},
            {"kb_id": world.kb["id"], "approved": False, "reason": "wrong_knowledge_type"},
        ]
        assert reputation.compute_remote(conn, remote_iri, now=now) == ("limited", None, 3)
        for _ in range(7):
            _add_decision(None, "visible", remote_credit=remote_iri)
        conn.commit()
        r_level, r_rate, r_count = reputation.compute_remote(conn, remote_iri, now=now)
        assert (r_level, r_count) == ("limited", 10)
        assert r_rate == pytest.approx(8 / 12)
    finally:
        conn.close()

    # E2E API checks: /api/reputation shows low limits (pending=5, auto_documents=0) and worldview_rejections=4.
    mine = client.get("/api/reputation", headers=world.ben).json()
    assert mine["level"] == "low"
    assert mine["worldview_rejections"] == 4
    assert mine["limits"] == {"pending": 5, "auto_documents": 0}

    # Admin can configure the 3 new settings and invalid values fail with 400.
    updated = client.put(
        "/api/admin/reputations/settings",
        json={"reputation_worldview_penalty_weight": 3.5, "reputation_worldview_strikes_limited": 3, "reputation_worldview_strikes_low": 5},
        headers=world.admin,
    )
    assert updated.status_code == 200
    assert updated.json()["settings"]["reputation_worldview_penalty_weight"] == 3.5
    assert updated.json()["settings"]["reputation_worldview_strikes_limited"] == 3
    assert updated.json()["settings"]["reputation_worldview_strikes_low"] == 5
    assert client.put("/api/admin/reputations/settings", json={"reputation_worldview_penalty_weight": 12.0}, headers=world.admin).status_code == 400
    assert client.put("/api/admin/reputations/settings", json={"reputation_worldview_strikes_low": 0}, headers=world.admin).status_code == 400

    # With strikes_low=5 and weight=3.5, 4 wrong_knowledge_type rejections and 8 approvals yield 8 / (8 + 14) = 8/22 (< 0.5, >= 0.2 -> limited).
    mine_after = client.get("/api/reputation", headers=world.ben).json()
    assert mine_after["level"] == "limited"
    assert mine_after["approval_rate"] == pytest.approx(8 / 22)
    assert mine_after["worldview_rejections"] == 4
