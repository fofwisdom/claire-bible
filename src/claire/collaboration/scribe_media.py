"""Deterministic zero-LLM Scribe rich media validation and rendering (images, charts, graphs, animations).

Security & format invariants:
- Raster and animated raster formats only (`PNG`, `JPEG`, `WEBP`, `GIF`). Inline `image/svg+xml` is strictly prohibited.
- Uploaded images/animations: max 8 MiB, max 2048px per side, EXIF transposed and stripped, BlurHash generated.
- Declarative animations: max 24 frames, max 800x600px, max 4 MiB, rendered as animated `GIF` or `WEBP`.
"""

from __future__ import annotations

import io
import math
import secrets
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageSequence

from ..federation.media_images import (
    MAX_ANIMATED_FRAMES,
    MAX_ANIMATED_INPUT_PIXELS,
    MAX_ANIMATED_OUTPUT_PIXELS,
    MAX_IMAGE_PIXELS,
    blurhash_encode,
)
from ..store import kb_cases
from ..store.media import MediaStore, get_media_store

__all__ = [
    "ALLOWED_UPLOAD_FORMATS",
    "SCRIBE_ANIMATION_MAX_BYTES",
    "SCRIBE_ANIMATION_MAX_FRAMES",
    "SCRIBE_ANIMATION_MAX_HEIGHT",
    "SCRIBE_ANIMATION_MAX_WIDTH",
    "SCRIBE_IMAGE_MAX_BYTES",
    "SCRIBE_IMAGE_MAX_DIM",
    "RenderedMedia",
    "ScribeMediaError",
    "create_scribe_media",
    "render_animation",
    "render_chart_png",
    "render_graph_png",
    "validate_uploaded_media",
]

SCRIBE_IMAGE_MAX_BYTES = 8 * 1024 * 1024
SCRIBE_IMAGE_MAX_DIM = 2048
SCRIBE_ANIMATION_MAX_FRAMES = 24
SCRIBE_ANIMATION_MAX_WIDTH = 800
SCRIBE_ANIMATION_MAX_HEIGHT = 600
SCRIBE_ANIMATION_MAX_BYTES = 4 * 1024 * 1024

ALLOWED_UPLOAD_FORMATS = frozenset({"PNG", "JPEG", "WEBP", "GIF"})
_FORMAT_MIME: dict[str, str] = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
    "GIF": "image/gif",
}
_FORMAT_EXT: dict[str, str] = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "WEBP": ".webp",
    "GIF": ".gif",
}

# Editorial coffeechat-inspired high-contrast palette (RGB).
_BG = (248, 246, 241)
_PANEL = (255, 254, 250)
_BORDER = (212, 206, 194)
_GRID = (232, 227, 217)
_TEXT = (30, 34, 42)
_MUTED = (102, 108, 120)
_PALETTE: tuple[tuple[int, int, int], ...] = (
    (37, 99, 235),
    (13, 148, 136),
    (217, 119, 6),
    (220, 38, 38),
    (124, 58, 237),
    (5, 150, 105),
)


class ScribeMediaError(ValueError):
    """Deterministic validation or rendering error with HTTP status and error code."""

    def __init__(self, status: int, code: str, message: str | None = None) -> None:
        super().__init__(message or code)
        self.status = status
        self.code = code
        self.message = message or code


@dataclass(frozen=True, slots=True)
class RenderedMedia:
    body: bytes
    media_type: str
    extension: str
    width: int
    height: int
    animated: bool
    blurhash: str
    kind: Literal["image", "chart", "graph", "animation"]


def _looks_like_svg(raw: bytes) -> bool:
    head = raw[:512].lstrip().lower()
    if head.startswith(b"<svg"):
        return True
    if head.startswith(b"<?xml") and b"<svg" in raw[:2048].lower():
        return True
    return False


def _encode_single(img: Image.Image, fmt: str) -> bytes:
    buf = io.BytesIO()
    if fmt == "JPEG":
        rgb = img.convert("RGB") if img.mode not in ("RGB", "L") else img
        rgb.save(buf, format="JPEG", quality=88, optimize=True)
    elif fmt == "PNG":
        clean = img.convert("RGBA") if img.mode == "P" and "transparency" in img.info else img.copy()
        clean.info = {}
        clean.save(buf, format="PNG", optimize=True)
    elif fmt == "WEBP":
        clean = img.copy()
        clean.info = {}
        clean.save(buf, format="WEBP", quality=88, method=4)
    elif fmt == "GIF":
        clean = img.copy()
        clean.info = {}
        clean.save(buf, format="GIF")
    else:
        raise ScribeMediaError(415, "unsupported_media_type", f"Unsupported image format: {fmt}")
    return buf.getvalue()


def _encode_uploaded_animation(img: Image.Image, fmt: str) -> tuple[bytes, int, int, str]:
    n_frames = int(getattr(img, "n_frames", 1) or 1)
    if n_frames > MAX_ANIMATED_FRAMES:
        raise ScribeMediaError(400, "invalid_image", f"Animated image has too many frames ({n_frames} > {MAX_ANIMATED_FRAMES})")
    w, h = img.size
    if n_frames * w * h > MAX_ANIMATED_INPUT_PIXELS:
        raise ScribeMediaError(400, "invalid_image", "Animated image exceeds input pixel limit")

    frames: list[Image.Image] = []
    durations: list[int] = []
    kept_pixels = 0
    bh = ""
    out_w = out_h = 0
    max_dims = (SCRIBE_IMAGE_MAX_DIM, SCRIBE_IMAGE_MAX_DIM)
    for idx, frame in enumerate(ImageSequence.Iterator(img)):
        if idx >= MAX_ANIMATED_FRAMES:
            raise ScribeMediaError(400, "invalid_image", "Animated image exceeds frame limit")
        copied = frame.convert("RGBA")
        if copied.width > SCRIBE_IMAGE_MAX_DIM or copied.height > SCRIBE_IMAGE_MAX_DIM:
            copied.thumbnail(max_dims, Image.Resampling.LANCZOS)
        kept_pixels += copied.width * copied.height
        if kept_pixels > MAX_ANIMATED_OUTPUT_PIXELS:
            raise ScribeMediaError(400, "invalid_image", "Animated image exceeds output pixel limit")
        if idx == 0:
            out_w, out_h = copied.size
            bh = blurhash_encode(copied)
        frames.append(copied.convert("P", palette=Image.Palette.ADAPTIVE) if fmt == "GIF" else copied)
        durations.append(max(20, int(frame.info.get("duration", img.info.get("duration", 100)) or 100)))
    if not frames:
        raise ScribeMediaError(400, "invalid_image", "Animated image has no frames")
    buf = io.BytesIO()
    if fmt == "GIF":
        frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=durations, loop=int(img.info.get("loop", 0)), optimize=True)
    else:
        frames[0].save(buf, format="WEBP", save_all=True, append_images=frames[1:], duration=durations, loop=int(img.info.get("loop", 0)), quality=85)
    return buf.getvalue(), out_w, out_h, bh


def validate_uploaded_media(raw: bytes) -> RenderedMedia:
    """Validate an uploaded raster or animated image (PNG/JPEG/WEBP/GIF, max 8 MiB, max 2048px, EXIF stripped, BlurHash)."""
    if not raw:
        raise ScribeMediaError(400, "empty_media", "Media payload is empty")
    if len(raw) > SCRIBE_IMAGE_MAX_BYTES:
        raise ScribeMediaError(413, "file_too_large", f"Media exceeds maximum byte size {SCRIBE_IMAGE_MAX_BYTES}")
    if _looks_like_svg(raw):
        raise ScribeMediaError(415, "unsupported_media_type", "Inline SVG media is prohibited")

    previous_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        try:
            with Image.open(io.BytesIO(raw)) as opened:
                fmt = (opened.format or "").upper()
                if fmt not in ALLOWED_UPLOAD_FORMATS:
                    raise ScribeMediaError(415, "unsupported_media_type", f"Unsupported media format: {fmt or 'unknown'}")
                w, h = opened.size
                if w < 1 or h < 1 or w * h > MAX_IMAGE_PIXELS:
                    raise ScribeMediaError(400, "invalid_image", "Image dimensions exceed allowed limits")
                opened.load()
                if fmt in ("GIF", "WEBP") and bool(getattr(opened, "is_animated", False)) and int(getattr(opened, "n_frames", 1) or 1) > 1:
                    encoded, out_w, out_h, bh = _encode_uploaded_animation(opened, fmt)
                    if len(encoded) > SCRIBE_IMAGE_MAX_BYTES:
                        raise ScribeMediaError(413, "file_too_large", f"Re-encoded animated media exceeds {SCRIBE_IMAGE_MAX_BYTES} bytes")
                    return RenderedMedia(
                        body=encoded,
                        media_type=_FORMAT_MIME[fmt],
                        extension=_FORMAT_EXT[fmt],
                        width=out_w,
                        height=out_h,
                        animated=True,
                        blurhash=bh,
                        kind="image",
                    )
                transposed = ImageOps.exif_transpose(opened)
        except ScribeMediaError:
            raise
        except Image.DecompressionBombError as exc:
            raise ScribeMediaError(400, "invalid_image", "Image exceeds decompression bomb pixel limit") from exc
        except Exception as exc:
            raise ScribeMediaError(400, "invalid_image", "Uploaded file is not a valid raster image") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_limit

    if transposed.width > SCRIBE_IMAGE_MAX_DIM or transposed.height > SCRIBE_IMAGE_MAX_DIM:
        transposed = transposed.copy()
        transposed.thumbnail((SCRIBE_IMAGE_MAX_DIM, SCRIBE_IMAGE_MAX_DIM), Image.Resampling.LANCZOS)
    out_w, out_h = transposed.size
    bh = blurhash_encode(transposed)
    encoded = _encode_single(transposed, fmt)
    out_fmt = fmt
    if len(encoded) > SCRIBE_IMAGE_MAX_BYTES and fmt in ("PNG", "WEBP", "GIF"):
        encoded = _encode_single(transposed, "WEBP")
        out_fmt = "WEBP"
    if len(encoded) > SCRIBE_IMAGE_MAX_BYTES:
        raise ScribeMediaError(413, "file_too_large", f"Re-encoded media exceeds {SCRIBE_IMAGE_MAX_BYTES} bytes")
    return RenderedMedia(
        body=encoded,
        media_type=_FORMAT_MIME[out_fmt],
        extension=_FORMAT_EXT[out_fmt],
        width=out_w,
        height=out_h,
        animated=False,
        blurhash=bh,
        kind="image",
    )


def _dim(value: Any, *, default: int, minimum: int, maximum: int, field_name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ScribeMediaError(400, "invalid_media_spec", f"{field_name} must be an integer")
    if not minimum <= value <= maximum:
        raise ScribeMediaError(400, "invalid_media_spec", f"{field_name} must be between {minimum} and {maximum}")
    return value


def _num(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ScribeMediaError(400, "invalid_media_spec", f"{field_name} must be numeric")
    f = float(value)
    if not math.isfinite(f):
        raise ScribeMediaError(400, "invalid_media_spec", f"{field_name} must be finite")
    return f


def _font() -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    return ImageFont.load_default()


def _draw_chart_image(spec: Mapping[str, Any], *, width: int, height: int) -> Image.Image:
    chart_type = str(spec.get("chart_type") or "").strip().lower()
    if chart_type not in ("bar", "line", "scatter"):
        raise ScribeMediaError(400, "invalid_chart_spec", "chart_type must be 'bar', 'line', or 'scatter'")

    title = str(spec.get("title") or "").strip()[:120]
    x_label = str(spec.get("x_label") or "").strip()[:60]
    y_label = str(spec.get("y_label") or "").strip()[:60]

    img = Image.new("RGB", (width, height), _BG)
    draw = ImageDraw.Draw(img)
    font = _font()

    pad_left = 68
    pad_right = 28
    pad_top = 48 if title else 24
    pad_bottom = 52 if x_label else 38
    plot_x0 = pad_left
    plot_y0 = pad_top
    plot_x1 = max(plot_x0 + 40, width - pad_right)
    plot_y1 = max(plot_y0 + 40, height - pad_bottom)

    draw.rectangle([plot_x0, plot_y0, plot_x1, plot_y1], fill=_PANEL, outline=_BORDER, width=1)
    if title:
        draw.text((plot_x0, 14), title, fill=_TEXT, font=font)
    if x_label:
        draw.text(((plot_x0 + plot_x1) // 2 - len(x_label) * 3, height - 18), x_label, fill=_MUTED, font=font)
    if y_label:
        draw.text((8, plot_y0), y_label[:16], fill=_MUTED, font=font)

    if chart_type in ("bar", "line"):
        labels, series_list = _extract_bar_or_line_series(spec)
        all_vals = [v for _, vals in series_list for v in vals]
        min_v = min(0.0, min(all_vals)) if chart_type == "bar" else min(all_vals)
        max_v = max(all_vals)
        if max_v <= min_v:
            max_v = min_v + 1.0
        span = max_v - min_v

        for step in range(5):
            frac = step / 4.0
            y = int(plot_y1 - frac * (plot_y1 - plot_y0))
            draw.line([(plot_x0, y), (plot_x1, y)], fill=_GRID, width=1)
            tick_val = min_v + frac * span
            draw.text((8, max(0, y - 6)), f"{tick_val:.2g}", fill=_MUTED, font=font)

        n_labels = len(labels)
        plot_w = plot_x1 - plot_x0
        plot_h = plot_y1 - plot_y0

        if chart_type == "bar":
            n_series = len(series_list)
            group_w = plot_w / max(1, n_labels)
            inner_w = group_w * 0.72
            bar_w = max(4.0, inner_w / max(1, n_series))
            zero_y = int(plot_y1 - ((0.0 - min_v) / span) * plot_h)
            for s_idx, (_, vals) in enumerate(series_list):
                color = _PALETTE[s_idx % len(_PALETTE)]
                for idx, val in enumerate(vals):
                    gx = plot_x0 + idx * group_w + (group_w - inner_w) / 2.0
                    bx0 = int(gx + s_idx * bar_w)
                    bx1 = max(bx0 + 2, int(bx0 + bar_w - 2))
                    vy = int(plot_y1 - ((val - min_v) / span) * plot_h)
                    top_y = min(zero_y, vy)
                    bot_y = max(zero_y, vy)
                    draw.rectangle([bx0, top_y, bx1, max(top_y + 1, bot_y)], fill=color)
            for idx, lbl in enumerate(labels):
                lx = int(plot_x0 + (idx + 0.5) * group_w)
                draw.text((max(plot_x0, lx - min(len(lbl), 10) * 3), plot_y1 + 6), lbl[:10], fill=_TEXT, font=font)
        else:
            for s_idx, (_, vals) in enumerate(series_list):
                color = _PALETTE[s_idx % len(_PALETTE)]
                coords: list[tuple[int, int]] = []
                for idx, val in enumerate(vals):
                    frac_x = 0.5 if n_labels == 1 else idx / (n_labels - 1)
                    px = int(plot_x0 + 14 + frac_x * max(1, plot_w - 28))
                    py = int(plot_y1 - ((val - min_v) / span) * plot_h)
                    coords.append((px, py))
                if len(coords) >= 2:
                    draw.line(coords, fill=color, width=3)
                for px, py in coords:
                    draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=color, outline=_PANEL)
            for idx, lbl in enumerate(labels):
                frac_x = 0.5 if n_labels == 1 else idx / (n_labels - 1)
                lx = int(plot_x0 + 14 + frac_x * max(1, plot_w - 28))
                draw.text((max(plot_x0, lx - min(len(lbl), 10) * 3), plot_y1 + 6), lbl[:10], fill=_TEXT, font=font)

        _draw_legend(draw, font, series_list, plot_x1=plot_x1, plot_y0=plot_y0)
    else:
        scatter_series = _extract_scatter_series(spec)
        all_pts = [pt for _, pts in scatter_series for pt in pts]
        xs = [p[0] for p in all_pts]
        ys = [p[1] for p in all_pts]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        if max_x <= min_x:
            max_x = min_x + 1.0
        if max_y <= min_y:
            max_y = min_y + 1.0
        span_x = max_x - min_x
        span_y = max_y - min_y
        plot_w = plot_x1 - plot_x0
        plot_h = plot_y1 - plot_y0

        for step in range(5):
            frac = step / 4.0
            y = int(plot_y1 - frac * plot_h)
            x = int(plot_x0 + frac * plot_w)
            draw.line([(plot_x0, y), (plot_x1, y)], fill=_GRID, width=1)
            draw.line([(x, plot_y0), (x, plot_y1)], fill=_GRID, width=1)
            draw.text((8, max(0, y - 6)), f"{min_y + frac * span_y:.2g}", fill=_MUTED, font=font)
            draw.text((max(plot_x0, x - 12), plot_y1 + 6), f"{min_x + frac * span_x:.2g}", fill=_MUTED, font=font)

        for s_idx, (_, pts) in enumerate(scatter_series):
            color = _PALETTE[s_idx % len(_PALETTE)]
            for xv, yv in pts:
                px = int(plot_x0 + ((xv - min_x) / span_x) * plot_w)
                py = int(plot_y1 - ((yv - min_y) / span_y) * plot_h)
                draw.ellipse([px - 5, py - 5, px + 5, py + 5], fill=color, outline=_PANEL)

        _draw_legend(draw, font, scatter_series, plot_x1=plot_x1, plot_y0=plot_y0)

    return img


def _draw_legend(
    draw: ImageDraw.ImageDraw,
    font: ImageFont.ImageFont | ImageFont.FreeTypeFont,
    series_list: Sequence[tuple[str, Any]],
    *,
    plot_x1: int,
    plot_y0: int,
) -> None:
    named = [(idx, name) for idx, (name, _) in enumerate(series_list) if name]
    if len(named) <= 1 and not named:
        return
    cursor_y = plot_y0 + 8
    for idx, name in named[:6]:
        color = _PALETTE[idx % len(_PALETTE)]
        lx = max(12, plot_x1 - 120)
        draw.rectangle([lx, cursor_y + 2, lx + 10, cursor_y + 12], fill=color)
        draw.text((lx + 14, cursor_y), name[:16], fill=_TEXT, font=font)
        cursor_y += 16


def _extract_bar_or_line_series(spec: Mapping[str, Any]) -> tuple[list[str], list[tuple[str, list[float]]]]:
    raw_labels = spec.get("labels")
    raw_values = spec.get("values")
    raw_series = spec.get("series")
    if isinstance(raw_series, list) and raw_series:
        labels = [str(x) for x in raw_labels] if isinstance(raw_labels, list) and raw_labels else []
        out_series: list[tuple[str, list[float]]] = []
        for idx, entry in enumerate(raw_series):
            if not isinstance(entry, Mapping):
                raise ScribeMediaError(400, "invalid_chart_spec", "series entries must be objects")
            sname = str(entry.get("name") or f"series {idx + 1}")[:40]
            if isinstance(entry.get("values"), list):
                vals = [_num(v, "series.values[]") for v in entry["values"]]
            elif isinstance(entry.get("data"), list):
                vals = []
                inferred_labels: list[str] = []
                for d_item in entry["data"]:
                    if not isinstance(d_item, Mapping):
                        raise ScribeMediaError(400, "invalid_chart_spec", "series.data entries must be objects")
                    inferred_labels.append(str(d_item.get("label") or len(inferred_labels) + 1))
                    vals.append(_num(d_item.get("value"), "series.data[].value"))
                if not labels:
                    labels = inferred_labels
            else:
                raise ScribeMediaError(400, "invalid_chart_spec", "each series requires values or data")
            if not vals:
                raise ScribeMediaError(400, "invalid_chart_spec", "series values cannot be empty")
            out_series.append((sname, vals))
        if not labels:
            labels = [str(i + 1) for i in range(len(out_series[0][1]))]
        expected_len = len(labels)
        if any(len(vals) != expected_len for _, vals in out_series):
            raise ScribeMediaError(400, "invalid_chart_spec", "series values length must match labels length")
        return labels, out_series

    if isinstance(raw_labels, list) and isinstance(raw_values, list) and raw_labels and len(raw_labels) == len(raw_values):
        labels = [str(x) for x in raw_labels]
        vals = [_num(v, "values[]") for v in raw_values]
        return labels, [("", vals)]

    raw_data = spec.get("data")
    if isinstance(raw_data, list) and raw_data:
        labels = []
        vals = []
        for item in raw_data:
            if not isinstance(item, Mapping):
                raise ScribeMediaError(400, "invalid_chart_spec", "data items must be objects")
            labels.append(str(item.get("label") or len(labels) + 1))
            vals.append(_num(item.get("value"), "data[].value"))
        return labels, [("", vals)]

    raise ScribeMediaError(400, "invalid_chart_spec", "chart requires labels+values, data, or series")


def _extract_scatter_series(spec: Mapping[str, Any]) -> list[tuple[str, list[tuple[float, float]]]]:
    raw_series = spec.get("series")
    if isinstance(raw_series, list) and raw_series:
        out: list[tuple[str, list[tuple[float, float]]]] = []
        for idx, entry in enumerate(raw_series):
            if not isinstance(entry, Mapping) or not isinstance(entry.get("points"), list) or not entry["points"]:
                raise ScribeMediaError(400, "invalid_chart_spec", "scatter series entries require non-empty points")
            sname = str(entry.get("name") or f"series {idx + 1}")[:40]
            pts = [_parse_point(pt) for pt in entry["points"]]
            out.append((sname, pts))
        return out
    raw_points = spec.get("points")
    if isinstance(raw_points, list) and raw_points:
        return [("", [_parse_point(pt) for pt in raw_points])]
    raise ScribeMediaError(400, "invalid_chart_spec", "scatter chart requires points or series")


def _parse_point(pt: Any) -> tuple[float, float]:
    if isinstance(pt, (list, tuple)) and len(pt) == 2:
        return (_num(pt[0], "point.x"), _num(pt[1], "point.y"))
    if isinstance(pt, Mapping) and "x" in pt and "y" in pt:
        return (_num(pt["x"], "point.x"), _num(pt["y"], "point.y"))
    raise ScribeMediaError(400, "invalid_chart_spec", "scatter point must be [x, y] or {x, y}")


def render_chart_png(spec: Mapping[str, Any]) -> RenderedMedia:
    """Deterministically render a bar, line, or scatter chart specification to PNG (zero LLM calls)."""
    if not isinstance(spec, Mapping):
        raise ScribeMediaError(400, "invalid_chart_spec", "chart spec must be an object")
    width = _dim(spec.get("width"), default=800, minimum=200, maximum=SCRIBE_IMAGE_MAX_DIM, field_name="width")
    height = _dim(spec.get("height"), default=480, minimum=150, maximum=SCRIBE_IMAGE_MAX_DIM, field_name="height")
    img = _draw_chart_image(spec, width=width, height=height)
    body = _encode_single(img, "PNG")
    return RenderedMedia(
        body=body,
        media_type="image/png",
        extension=".png",
        width=width,
        height=height,
        animated=False,
        blurhash=blurhash_encode(img),
        kind="chart",
    )


def _draw_graph_image(spec: Mapping[str, Any], *, width: int, height: int) -> Image.Image:
    raw_nodes = spec.get("nodes")
    raw_edges = spec.get("edges") if spec.get("edges") is not None else []
    if not isinstance(raw_nodes, list) or not (1 <= len(raw_nodes) <= 100):
        raise ScribeMediaError(400, "invalid_graph_spec", "graph requires 1..100 nodes")
    if not isinstance(raw_edges, list) or len(raw_edges) > 300:
        raise ScribeMediaError(400, "invalid_graph_spec", "graph allows at most 300 edges")

    title = str(spec.get("title") or "").strip()[:120]
    highlight_id = str(spec.get("highlight_id") or "").strip()

    nodes: list[dict[str, Any]] = []
    node_ids: set[str] = set()
    groups: list[str] = []
    for raw_node in raw_nodes:
        if not isinstance(raw_node, Mapping):
            raise ScribeMediaError(400, "invalid_graph_spec", "each node must be an object")
        nid = str(raw_node.get("id") or "").strip()
        if not nid or nid in node_ids:
            raise ScribeMediaError(400, "invalid_graph_spec", "each node requires a unique non-empty id")
        node_ids.add(nid)
        group = str(raw_node.get("group") or "default").strip()
        if group not in groups:
            groups.append(group)
        nodes.append(
            {
                "id": nid,
                "label": str(raw_node.get("label") or nid)[:36],
                "group": group,
                "x": raw_node.get("x"),
                "y": raw_node.get("y"),
            }
        )

    edges: list[dict[str, Any]] = []
    for raw_edge in raw_edges:
        if not isinstance(raw_edge, Mapping):
            raise ScribeMediaError(400, "invalid_graph_spec", "each edge must be an object")
        src = str(raw_edge.get("source") or "").strip()
        tgt = str(raw_edge.get("target") or "").strip()
        if src not in node_ids or tgt not in node_ids:
            raise ScribeMediaError(400, "invalid_graph_spec", f"edge references unknown node: {src!r} -> {tgt!r}")
        edges.append({"source": src, "target": tgt, "label": str(raw_edge.get("label") or "")[:24]})

    img = Image.new("RGB", (width, height), _BG)
    draw = ImageDraw.Draw(img)
    font = _font()
    if title:
        draw.text((24, 14), title, fill=_TEXT, font=font)

    cx = width / 2.0
    cy = (height + (24 if title else 0)) / 2.0
    rx = max(40.0, width * 0.34)
    ry = max(40.0, height * 0.32)

    positions: dict[str, tuple[float, float]] = {}
    count = len(nodes)
    for idx, node in enumerate(nodes):
        if node["x"] is not None and node["y"] is not None:
            vx = _num(node["x"], "node.x")
            vy = _num(node["y"], "node.y")
            nx = max(48.0, min(width - 48.0, vx * (width - 96.0) + 48.0 if 0.0 <= vx <= 1.0 else vx))
            ny = max(56.0, min(height - 48.0, vy * (height - 104.0) + 56.0 if 0.0 <= vy <= 1.0 else vy))
            positions[node["id"]] = (nx, ny)
        elif count == 1:
            positions[node["id"]] = (cx, cy)
        else:
            angle = (2.0 * math.pi * idx / count) - (math.pi / 2.0)
            positions[node["id"]] = (cx + rx * math.cos(angle), cy + ry * math.sin(angle))

    node_radius = 18 if count <= 16 else 12
    for edge in edges:
        x0, y0 = positions[edge["source"]]
        x1, y1 = positions[edge["target"]]
        dx, dy = x1 - x0, y1 - y0
        dist = math.hypot(dx, dy)
        if dist < 1e-3:
            continue
        ux, uy = dx / dist, dy / dist
        sx, sy = x0 + ux * node_radius, y0 + uy * node_radius
        ex, ey = x1 - ux * (node_radius + 4), y1 - uy * (node_radius + 4)
        draw.line([(sx, sy), (ex, ey)], fill=_MUTED, width=2)
        arrow_len = 8.0
        left_x = ex - arrow_len * (ux * 0.866 - uy * 0.5)
        left_y = ey - arrow_len * (uy * 0.866 + ux * 0.5)
        right_x = ex - arrow_len * (ux * 0.866 + uy * 0.5)
        right_y = ey - arrow_len * (uy * 0.866 - ux * 0.5)
        draw.polygon([(ex, ey), (left_x, left_y), (right_x, right_y)], fill=_MUTED)
        if edge["label"]:
            mx, my = (sx + ex) / 2.0, (sy + ey) / 2.0
            draw.text((int(mx) + 4, int(my) - 6), edge["label"], fill=_MUTED, font=font)

    group_color = {grp: _PALETTE[idx % len(_PALETTE)] for idx, grp in enumerate(groups)}
    for node in nodes:
        px, py = positions[node["id"]]
        color = group_color[node["group"]]
        outline = (217, 119, 6) if node["id"] == highlight_id else _PANEL
        outline_w = 3 if node["id"] == highlight_id else 2
        draw.ellipse(
            [px - node_radius, py - node_radius, px + node_radius, py + node_radius],
            fill=color,
            outline=outline,
            width=outline_w,
        )
        lbl = node["label"]
        draw.text((int(px - min(len(lbl), 18) * 3), int(py + node_radius + 4)), lbl, fill=_TEXT, font=font)

    return img


def render_graph_png(spec: Mapping[str, Any]) -> RenderedMedia:
    """Deterministically render a nodes/edges graph specification to PNG (zero LLM calls)."""
    if not isinstance(spec, Mapping):
        raise ScribeMediaError(400, "invalid_graph_spec", "graph spec must be an object")
    width = _dim(spec.get("width"), default=800, minimum=200, maximum=SCRIBE_IMAGE_MAX_DIM, field_name="width")
    height = _dim(spec.get("height"), default=540, minimum=200, maximum=SCRIBE_IMAGE_MAX_DIM, field_name="height")
    img = _draw_graph_image(spec, width=width, height=height)
    body = _encode_single(img, "PNG")
    return RenderedMedia(
        body=body,
        media_type="image/png",
        extension=".png",
        width=width,
        height=height,
        animated=False,
        blurhash=blurhash_encode(img),
        kind="graph",
    )


def _draw_card_frame(frame_spec: Mapping[str, Any], *, width: int, height: int, index: int) -> Image.Image:
    title = str(frame_spec.get("title") or f"Frame {index + 1}").strip()[:120]
    subtitle = str(frame_spec.get("subtitle") or frame_spec.get("caption") or "").strip()[:240]
    img = Image.new("RGB", (width, height), _BG)
    draw = ImageDraw.Draw(img)
    font = _font()
    draw.rectangle([20, 20, width - 20, height - 20], fill=_PANEL, outline=_BORDER, width=2)
    accent = _PALETTE[index % len(_PALETTE)]
    draw.rectangle([20, 20, 28, height - 20], fill=accent)
    draw.text((44, 36), title, fill=_TEXT, font=font)
    if subtitle:
        draw.text((44, 64), subtitle, fill=_MUTED, font=font)
    bars = frame_spec.get("bars")
    if isinstance(bars, list) and bars:
        max_val = max(max(_num(b.get("value", 0), "bars[].value") if isinstance(b, Mapping) else _num(b, "bars[]") for b in bars), 1.0)
        y = 104
        for idx, b in enumerate(bars[:8]):
            if y + 24 > height - 32:
                break
            if isinstance(b, Mapping):
                lbl = str(b.get("label") or f"Item {idx + 1}")[:24]
                val = max(0.0, _num(b.get("value", 0), "bars[].value"))
            else:
                lbl = f"Item {idx + 1}"
                val = max(0.0, _num(b, "bars[]"))
            bar_w = int(((width - 220) * val) / max_val)
            draw.text((44, y + 2), lbl, fill=_TEXT, font=font)
            draw.rectangle([168, y, 168 + max(4, bar_w), y + 16], fill=_PALETTE[idx % len(_PALETTE)])
            y += 26
    return img


def render_animation(spec: Mapping[str, Any]) -> RenderedMedia:
    """Deterministically render 1..24 keyframes into an animated GIF or WEBP (max 800x600, max 4 MiB)."""
    if not isinstance(spec, Mapping):
        raise ScribeMediaError(400, "invalid_animation_spec", "animation spec must be an object")
    fmt_raw = str(spec.get("format") or "gif").strip().upper()
    if fmt_raw not in ("GIF", "WEBP"):
        raise ScribeMediaError(400, "invalid_animation_spec", "animation format must be 'gif' or 'webp'")
    width = _dim(spec.get("width"), default=640, minimum=120, maximum=SCRIBE_ANIMATION_MAX_WIDTH, field_name="width")
    height = _dim(spec.get("height"), default=400, minimum=120, maximum=SCRIBE_ANIMATION_MAX_HEIGHT, field_name="height")
    duration_ms = _dim(spec.get("duration_ms"), default=450, minimum=50, maximum=5000, field_name="duration_ms")
    loop = _dim(spec.get("loop"), default=0, minimum=0, maximum=100, field_name="loop")

    raw_frames = spec.get("frames")
    if not isinstance(raw_frames, list) or not (1 <= len(raw_frames) <= SCRIBE_ANIMATION_MAX_FRAMES):
        raise ScribeMediaError(
            400,
            "invalid_animation_spec",
            f"animation requires 1..{SCRIBE_ANIMATION_MAX_FRAMES} frames",
        )

    rendered_frames: list[Image.Image] = []
    durations: list[int] = []
    bh = ""
    for idx, frame in enumerate(raw_frames):
        if not isinstance(frame, Mapping):
            raise ScribeMediaError(400, "invalid_animation_spec", "each animation frame must be an object")
        frame_kind = str(frame.get("kind") or "").strip().lower()
        if frame_kind == "chart" or "chart_type" in frame:
            rgb = _draw_chart_image(frame, width=width, height=height)
        elif frame_kind == "graph" or "nodes" in frame:
            rgb = _draw_graph_image(frame, width=width, height=height)
        else:
            rgb = _draw_card_frame(frame, width=width, height=height, index=idx)
        if idx == 0:
            bh = blurhash_encode(rgb)
        rendered_frames.append(rgb.convert("P", palette=Image.Palette.ADAPTIVE) if fmt_raw == "GIF" else rgb)
        frame_dur = _dim(frame.get("duration_ms"), default=duration_ms, minimum=50, maximum=5000, field_name="frame.duration_ms")
        durations.append(frame_dur)

    buf = io.BytesIO()
    if fmt_raw == "GIF":
        rendered_frames[0].save(
            buf,
            format="GIF",
            save_all=True,
            append_images=rendered_frames[1:],
            duration=durations,
            loop=loop,
            optimize=True,
        )
    else:
        rendered_frames[0].save(
            buf,
            format="WEBP",
            save_all=True,
            append_images=rendered_frames[1:],
            duration=durations,
            loop=loop,
            quality=85,
        )
    body = buf.getvalue()
    if len(body) > SCRIBE_ANIMATION_MAX_BYTES:
        raise ScribeMediaError(413, "file_too_large", f"Rendered animation exceeds {SCRIBE_ANIMATION_MAX_BYTES} bytes")
    return RenderedMedia(
        body=body,
        media_type=_FORMAT_MIME[fmt_raw],
        extension=_FORMAT_EXT[fmt_raw],
        width=width,
        height=height,
        animated=len(rendered_frames) > 1,
        blurhash=bh,
        kind="animation",
    )


async def create_scribe_media(
    conn: sqlite3.Connection,
    *,
    settings: Any,
    kb_id: int,
    case_id: int | None = None,
    owner_account_id: int | None = None,
    agent_id: int | None = None,
    kind: Literal["image", "chart", "graph", "animation"],
    raw_bytes: bytes | None = None,
    spec: Mapping[str, Any] | None = None,
    alt_text: str = "",
    origin: str | None = None,
    media_store: MediaStore | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Validate or render Scribe media, persist bytes in MediaStore, and record ``scribe_media_assets`` metadata (caller commits)."""
    render_spec: Mapping[str, Any] | None = None
    if kind == "image":
        if raw_bytes is None:
            raise ScribeMediaError(400, "empty_media", "image upload requires media bytes")
        rendered = validate_uploaded_media(raw_bytes)
    elif kind == "chart":
        if spec is None:
            raise ScribeMediaError(400, "invalid_chart_spec", "chart spec is required")
        rendered = render_chart_png(spec)
        render_spec = spec
    elif kind == "graph":
        if spec is None:
            raise ScribeMediaError(400, "invalid_graph_spec", "graph spec is required")
        rendered = render_graph_png(spec)
        render_spec = spec
    elif kind == "animation":
        if spec is not None:
            rendered = render_animation(spec)
            render_spec = spec
        elif raw_bytes is not None:
            rendered = validate_uploaded_media(raw_bytes)
            rendered = RenderedMedia(
                body=rendered.body,
                media_type=rendered.media_type,
                extension=rendered.extension,
                width=rendered.width,
                height=rendered.height,
                animated=rendered.animated,
                blurhash=rendered.blurhash,
                kind="animation",
            )
        else:
            raise ScribeMediaError(400, "invalid_animation_spec", "animation requires spec or animated GIF/WEBP bytes")
    else:
        raise ScribeMediaError(400, "invalid_media_kind", f"unsupported media kind: {kind!r}")

    public_id = f"sm_{secrets.token_hex(12)}"
    storage_key = f"scribe/{int(kb_id)}/{public_id}{rendered.extension}"
    store = media_store or get_media_store(settings)
    await store.put(storage_key, rendered.body, content_type=rendered.media_type)
    asset = kb_cases.create_media_asset(
        conn,
        public_id=public_id,
        kb_id=kb_id,
        case_id=case_id,
        owner_account_id=owner_account_id,
        agent_id=agent_id,
        kind=kind,
        media_type=rendered.media_type,
        storage_key=storage_key,
        byte_size=len(rendered.body),
        width=rendered.width,
        height=rendered.height,
        animated=rendered.animated,
        blurhash=rendered.blurhash,
        alt_text=alt_text,
        render_spec=render_spec,
        now=now,
    )
    rel_url = f"/media/scribe/{public_id}"
    full_url = f"{origin.rstrip('/')}{rel_url}" if origin else rel_url
    safe_alt = str(asset["alt_text"] or kind).replace("[", "").replace("]", "")
    return {
        **asset,
        "media_id": public_id,
        "url": full_url,
        "markdown_embed": f"![{safe_alt}]({full_url})",
    }
