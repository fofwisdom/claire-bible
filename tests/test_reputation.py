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
    assert mine == {"level": "limited", "approval_rate": pytest.approx(0.3), "decisions": 10, "limits": {"pending": 20, "auto_documents": 10}}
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
    assert set(listed["Ben"]) == {"account", "display_name", "level", "approval_rate", "decisions"}
    assert client.put("/api/admin/reputations/settings", json={"pending_limit_low": 0}, headers=world.admin).status_code == 400
    assert client.put("/api/admin/reputations/settings", json={"unknown": 1}, headers=world.admin).status_code == 400
    # A setting of the fiction share is not a setting.
    assert client.put("/api/admin/reputations/settings", json={"reputation_fiction_share_low": 0.5}, headers=world.admin).status_code == 400


def test_e2e_fiction_in_the_personal_knowledge_base_does_not_change_the_level(world) -> None:  # noqa: F811
    """KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 11: a personal knowledge base takes fiction. Documents with a ``fictional`` theme match do not lower the level and do not change the limits."""
    theme = _fictional_theme(world)
    documents = _documents(world, BEN, 2, "Story")
    _mark_fiction(world, BEN, documents, theme["id"])
    assert world.client.get("/api/reputation", headers=world.ben).json() == {"level": "good", "approval_rate": None, "decisions": 0, "limits": {"pending": 100, "auto_documents": None}}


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
