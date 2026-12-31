"""Tests for deterministic zero-LLM Scribe rich media validation and rendering."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from claire.collaboration import scribe_media
from claire.core.config import Settings
from claire.store import accounts as accounts_store, db as dbm, kb_cases
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.media import LocalMediaStore


def _make_png(width: int, height: int, *, exif_orientation: int | None = None) -> bytes:
    img = Image.new("RGB", (width, height), (40, 120, 200))
    buf = io.BytesIO()
    if exif_orientation is not None:
        exif = Image.Exif()
        exif[274] = exif_orientation  # Orientation tag
        img.save(buf, format="PNG", exif=exif)
    else:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _make_animated_gif(frames: int = 3) -> bytes:
    imgs = [Image.new("RGB", (64, 48), (i * 60, 80, 160)) for i in range(frames)]
    buf = io.BytesIO()
    imgs[0].save(buf, format="GIF", save_all=True, append_images=imgs[1:], duration=100, loop=0)
    return buf.getvalue()


def test_validate_uploaded_media_strips_exif_resizes_and_rejects_svg() -> None:
    # Reject inline SVG
    with pytest.raises(scribe_media.ScribeMediaError) as exc_svg:
        scribe_media.validate_uploaded_media(b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
    assert exc_svg.value.status == 415
    assert exc_svg.value.code == "unsupported_media_type"

    # Reject > 8 MiB
    with pytest.raises(scribe_media.ScribeMediaError) as exc_big:
        scribe_media.validate_uploaded_media(b"0" * (scribe_media.SCRIBE_IMAGE_MAX_BYTES + 1))
    assert exc_big.value.status == 413

    # Resize > 2048px and strip EXIF
    oversized = _make_png(2400, 1200, exif_orientation=6)
    res = scribe_media.validate_uploaded_media(oversized)
    assert res.media_type == "image/png"
    assert res.width <= 2048 and res.height <= 2048
    assert res.animated is False
    assert len(res.blurhash) >= 6
    with Image.open(io.BytesIO(res.body)) as decoded:
        assert not decoded.getexif()

    # Animated GIF preserved
    anim_res = scribe_media.validate_uploaded_media(_make_animated_gif(4))
    assert anim_res.media_type == "image/gif"
    assert anim_res.animated is True


def test_deterministic_chart_graph_and_animation_rendering() -> None:
    bar_spec = {
        "chart_type": "bar",
        "title": "Evidence Confidence",
        "labels": ["Doc A", "Doc B", "Doc C"],
        "values": [0.7, 0.9, 0.55],
    }
    chart1 = scribe_media.render_chart_png(bar_spec)
    chart2 = scribe_media.render_chart_png(bar_spec)
    assert chart1.body == chart2.body
    assert chart1.media_type == "image/png"
    assert chart1.width == 800 and chart1.height == 480

    line_chart = scribe_media.render_chart_png(
        {
            "chart_type": "line",
            "series": [{"name": "A", "values": [1, 3, 2]}, {"name": "B", "values": [2, 2, 4]}],
            "labels": ["T1", "T2", "T3"],
        }
    )
    assert line_chart.media_type == "image/png"

    scatter_chart = scribe_media.render_chart_png(
        {"chart_type": "scatter", "points": [[1, 2], [3, 4], [5, 1]]}
    )
    assert scatter_chart.media_type == "image/png"

    graph = scribe_media.render_graph_png(
        {
            "title": "Entity Links",
            "nodes": [{"id": "n1", "label": "Alice", "group": "person"}, {"id": "n2", "label": "Org", "group": "org"}],
            "edges": [{"source": "n1", "target": "n2", "label": "works_at"}],
            "highlight_id": "n1",
        }
    )
    assert graph.media_type == "image/png"
    with pytest.raises(scribe_media.ScribeMediaError):
        scribe_media.render_graph_png({"nodes": [{"id": "a"}], "edges": [{"source": "a", "target": "missing"}]})

    anim = scribe_media.render_animation(
        {
            "format": "webp",
            "width": 400,
            "height": 300,
            "frames": [
                {"title": "Step 1", "bars": [{"label": "Claim 1", "value": 30}]},
                {"title": "Step 2", "bars": [{"label": "Claim 1", "value": 85}]},
            ],
        }
    )
    assert anim.media_type == "image/webp"
    assert anim.animated is True
    assert anim.width == 400 and anim.height == 300

    # Animation bounds enforced (<= 24 frames, <= 800x600)
    with pytest.raises(scribe_media.ScribeMediaError):
        scribe_media.render_animation({"frames": [{"title": f"F{i}"} for i in range(25)]})
    with pytest.raises(scribe_media.ScribeMediaError):
        scribe_media.render_animation({"width": 801, "height": 300, "frames": [{"title": "Too wide"}]})


@pytest.mark.asyncio
async def test_create_scribe_media_persists_to_store_and_db(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(CLAIRE_DB_PATH=str(data_dir / "claire.db"), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development")
    conn = dbm.connect(settings.db_file)
    dbm.init_db(conn)
    accounts_store.AccountStore(conn).complete_setup(dbm.ADMIN_ACCOUNT_ID, username="alice", display_name="Alice", now=100.0)
    conn.close()
    mgr = KnowledgeBaseManager(settings)
    kb = mgr.define_kb("Media KB", knowledge_type="real", account_id=dbm.ADMIN_ACCOUNT_ID, scribe_federation=True, scribe_note_visibility="public")

    conn = dbm.connect_existing(settings.db_file)
    mstore = LocalMediaStore(data_dir / "media")
    try:
        created = await scribe_media.create_scribe_media(
            conn,
            settings=settings,
            kb_id=kb.id,
            owner_account_id=dbm.ADMIN_ACCOUNT_ID,
            kind="graph",
            spec={"nodes": [{"id": "x"}, {"id": "y"}], "edges": [{"source": "x", "target": "y"}]},
            alt_text="Causal graph",
            origin="https://claire.test",
            media_store=mstore,
        )
        conn.commit()
        assert created["media_id"].startswith("sm_")
        assert created["url"] == f"https://claire.test/media/scribe/{created['media_id']}"
        assert created["markdown_embed"] == f"![Causal graph]({created['url']})"
        row = kb_cases.get_media_asset(conn, created["media_id"])
        assert row is not None and row["media_type"] == "image/png"
        stored = await mstore.get(row["storage_key"])
        assert stored is not None and len(stored.body) == row["byte_size"]
    finally:
        conn.close()


def test_graph_rejects_non_numeric_and_bool_coordinates_with_scribe_media_error() -> None:
    for bad_x, bad_y in (("bad", 0.5), (True, 0.5), (0.5, float("nan"))):
        with pytest.raises(scribe_media.ScribeMediaError) as exc_info:
            scribe_media.render_graph_png(
                {
                    "nodes": [
                        {"id": "a", "x": bad_x, "y": bad_y},
                        {"id": "b", "x": 0.8, "y": 0.5},
                    ],
                    "edges": [{"source": "a", "target": "b"}],
                }
            )
        assert exc_info.value.status == 400
        assert exc_info.value.code == "invalid_media_spec"
