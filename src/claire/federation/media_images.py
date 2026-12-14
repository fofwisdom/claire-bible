"""Image validation, EXIF-stripping re-encoding, resizing, and BlurHash encoding for Wave 3 federation media."""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from typing import Literal

import pillow_heif
from PIL import Image, ImageOps, ImageSequence

pillow_heif.register_heif_opener()

__all__ = [
    "AVATAR_MAX_BYTES",
    "AVATAR_MAX_HEIGHT",
    "AVATAR_MAX_WIDTH",
    "HEADER_MAX_BYTES",
    "HEADER_MAX_HEIGHT",
    "HEADER_MAX_WIDTH",
    "MAX_ANIMATED_FRAMES",
    "MAX_ANIMATED_INPUT_PIXELS",
    "MAX_ANIMATED_OUTPUT_PIXELS",
    "MAX_IMAGE_PIXELS",
    "NOTE_IMAGE_MAX_BYTES",
    "ImageValidationError",
    "ProcessedImage",
    "blurhash_encode",
    "blurhash_from_bytes",
    "process_uploaded_image",
]

AVATAR_MAX_BYTES = 2 * 1024 * 1024
HEADER_MAX_BYTES = 2 * 1024 * 1024
NOTE_IMAGE_MAX_BYTES = 16 * 1024 * 1024
AVATAR_MAX_WIDTH = 400
AVATAR_MAX_HEIGHT = 400
HEADER_MAX_WIDTH = 1500
HEADER_MAX_HEIGHT = 500
MAX_IMAGE_PIXELS = 25_000_000
# Animated images: the largest frame count, the largest sum of decoded canvas pixels over all frames (decode work), and the largest sum of kept output pixels over all frames (memory of the re-encoded frames).
MAX_ANIMATED_FRAMES = 500
MAX_ANIMATED_INPUT_PIXELS = 100_000_000
MAX_ANIMATED_OUTPUT_PIXELS = MAX_IMAGE_PIXELS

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
_CONVERT_INPUT_FORMATS = frozenset({"AVIF", "HEIF", "HEIC"})
_BASE83_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz#$%*+,-.:;=?@[]^_{|}~"


class ImageValidationError(ValueError):
    """Raised when uploaded image bytes fail size, format, or safety checks."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ProcessedImage:
    body: bytes
    media_type: str
    extension: str
    width: int
    height: int
    blurhash: str


def _encode_base83(value: int, length: int) -> str:
    chars = []
    for i in range(1, length + 1):
        digit = (value // (83 ** (length - i))) % 83
        chars.append(_BASE83_CHARS[digit])
    return "".join(chars)


def _srgb_to_linear(value: int) -> float:
    v = value / 255.0
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(value: float) -> int:
    v = max(0.0, min(1.0, value))
    if v <= 0.0031308:
        return max(0, min(255, int(v * 12.92 * 255 + 0.5)))
    return max(0, min(255, int((1.055 * (v ** (1.0 / 2.4)) - 0.055) * 255 + 0.5)))


def _sign_pow(value: float, exp: float) -> float:
    return math.copysign(abs(value) ** exp, value)


def blurhash_encode(img: Image.Image, *, x_comp: int = 4, y_comp: int = 3) -> str:
    """Compute a standard BlurHash string for a PIL image using a 32x32 RGB thumbnail."""
    if not (1 <= x_comp <= 9 and 1 <= y_comp <= 9):
        raise ValueError("BlurHash component counts must stay between 1 and 9")
    thumb = img.convert("RGB").resize((32, 32), Image.Resampling.BILINEAR)
    width, height = thumb.size
    raw_rgb = thumb.tobytes()
    linear_pixels = [(_srgb_to_linear(raw_rgb[i]), _srgb_to_linear(raw_rgb[i + 1]), _srgb_to_linear(raw_rgb[i + 2])) for i in range(0, len(raw_rgb), 3)]
    cos_x = [[math.cos(math.pi * i * x / width) for x in range(width)] for i in range(x_comp)]
    cos_y = [[math.cos(math.pi * j * y / height) for y in range(height)] for j in range(y_comp)]
    scale = 1.0 / (width * height)
    factors: list[tuple[float, float, float]] = []
    for j in range(y_comp):
        cy = cos_y[j]
        for i in range(x_comp):
            cx = cos_x[i]
            norm = 1.0 if (i == 0 and j == 0) else 2.0
            acc_r = 0.0
            acc_g = 0.0
            acc_b = 0.0
            for y in range(height):
                row_offset = y * width
                wy = cy[y] * norm
                for x in range(width):
                    w = wy * cx[x]
                    pr, pg, pb = linear_pixels[row_offset + x]
                    acc_r += w * pr
                    acc_g += w * pg
                    acc_b += w * pb
            factors.append((acc_r * scale, acc_g * scale, acc_b * scale))
    dc = factors[0]
    ac = factors[1:]
    out = [_encode_base83((x_comp - 1) + (y_comp - 1) * 9, 1)]
    if ac:
        max_ac = max(max(abs(c) for c in factor) for factor in ac)
        quant_max = max(0, min(82, int(max_ac * 166 - 0.5))) if max_ac > 0 else 0
        real_max = (quant_max + 1) / 166.0
        out.append(_encode_base83(quant_max, 1))
    else:
        real_max = 1.0
        out.append(_encode_base83(0, 1))
    dc_int = (_linear_to_srgb(dc[0]) << 16) + (_linear_to_srgb(dc[1]) << 8) + _linear_to_srgb(dc[2])
    out.append(_encode_base83(dc_int, 4))
    for fr, fg, fb in ac:
        qr = max(0, min(18, int(_sign_pow(fr / real_max, 0.5) * 9 + 9.5)))
        qg = max(0, min(18, int(_sign_pow(fg / real_max, 0.5) * 9 + 9.5)))
        qb = max(0, min(18, int(_sign_pow(fb / real_max, 0.5) * 9 + 9.5)))
        out.append(_encode_base83(qr * 361 + qg * 19 + qb, 2))
    return "".join(out)


def blurhash_from_bytes(raw: bytes) -> str | None:
    """Decode image bytes safely and return a standard BlurHash string, or None when invalid."""
    if not raw:
        return None
    previous_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            w, h = opened.size
            if w < 1 or h < 1 or w * h > MAX_IMAGE_PIXELS:
                return None
            opened.load()
            return blurhash_encode(ImageOps.exif_transpose(opened))
    except Exception:
        return None
    finally:
        Image.MAX_IMAGE_PIXELS = previous_limit


def _target_limits(purpose: Literal["avatar", "header", "note"]) -> tuple[int, tuple[int, int] | None]:
    if purpose == "avatar":
        return AVATAR_MAX_BYTES, (AVATAR_MAX_WIDTH, AVATAR_MAX_HEIGHT)
    if purpose == "header":
        return HEADER_MAX_BYTES, (HEADER_MAX_WIDTH, HEADER_MAX_HEIGHT)
    return NOTE_IMAGE_MAX_BYTES, None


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
        raise ImageValidationError("unsupported_media_type", f"Unsupported image format: {fmt}")
    return buf.getvalue()


def _check_animation_budget(img: Image.Image) -> None:
    """Refuse an animation before decoding its frames when its frame count or its decode work is too large."""
    n_frames = int(getattr(img, "n_frames", 1) or 1)
    if n_frames > MAX_ANIMATED_FRAMES:
        raise ImageValidationError("invalid_image", f"Animated image has too many frames ({n_frames} > {MAX_ANIMATED_FRAMES})")
    w, h = img.size
    if n_frames * w * h > MAX_ANIMATED_INPUT_PIXELS:
        raise ImageValidationError("invalid_image", f"Animated image exceeds the frame pixel limit ({n_frames} frames x {w}x{h} > {MAX_ANIMATED_INPUT_PIXELS} pixels)")


def _encode_animated(img: Image.Image, fmt: str, max_dims: tuple[int, int] | None) -> tuple[bytes, int, int, str]:
    """Re-encode an animation frame by frame: each decoded canvas becomes its output frame at once (a palette frame for GIF), so that only the output frames stay in memory."""
    _check_animation_budget(img)
    frames: list[Image.Image] = []
    durations: list[int] = []
    kept_pixels = 0
    bh = ""
    width = height = 0
    for index, frame in enumerate(ImageSequence.Iterator(img)):
        if index >= MAX_ANIMATED_FRAMES:
            raise ImageValidationError("invalid_image", f"Animated image has too many frames (> {MAX_ANIMATED_FRAMES})")
        copied = frame.convert("RGBA")
        if max_dims is not None:
            copied.thumbnail(max_dims, Image.Resampling.LANCZOS)
        kept_pixels += copied.width * copied.height
        if kept_pixels > MAX_ANIMATED_OUTPUT_PIXELS:
            raise ImageValidationError("invalid_image", f"Animated image exceeds the output pixel limit ({MAX_ANIMATED_OUTPUT_PIXELS} pixels over all frames)")
        if index == 0:
            width, height = copied.size
            bh = blurhash_encode(copied)
        frames.append(copied.convert("P", palette=Image.Palette.ADAPTIVE) if fmt == "GIF" else copied)
        durations.append(int(frame.info.get("duration", img.info.get("duration", 100))))
    if not frames:
        raise ImageValidationError("invalid_image", "Image has no frames")
    buf = io.BytesIO()
    if fmt == "GIF":
        frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=durations, loop=int(img.info.get("loop", 0)), optimize=True)
    else:
        frames[0].save(buf, format="WEBP", save_all=True, append_images=frames[1:], duration=durations, loop=int(img.info.get("loop", 0)), quality=85)
    return buf.getvalue(), width, height, bh


def process_uploaded_image(raw: bytes, *, purpose: Literal["avatar", "header", "note"]) -> ProcessedImage:
    """Validate an uploaded image, strip EXIF/metadata, apply bounds, and compute BlurHash."""
    max_bytes, max_dims = _target_limits(purpose)
    if not raw:
        raise ImageValidationError("invalid_image", "Image payload is empty")
    if len(raw) > max_bytes:
        raise ImageValidationError("file_too_large", f"Image exceeds maximum byte size {max_bytes}")
    previous_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        try:
            with Image.open(io.BytesIO(raw)) as opened:
                fmt = (opened.format or "").upper()
                if fmt not in _FORMAT_MIME and fmt not in _CONVERT_INPUT_FORMATS:
                    raise ImageValidationError("unsupported_media_type", f"Unsupported image format: {fmt or 'unknown'}")
                w, h = opened.size
                if w < 1 or h < 1 or w * h > MAX_IMAGE_PIXELS:
                    raise ImageValidationError("invalid_image", "Image dimensions exceed allowed limits")
                opened.load()
                if fmt in ("GIF", "WEBP", "AVIF") and getattr(opened, "is_animated", False) and getattr(opened, "n_frames", 1) > 1:
                    anim_fmt = "GIF" if fmt == "GIF" else "WEBP"
                    encoded, out_w, out_h, bh = _encode_animated(opened, anim_fmt, max_dims)
                    if len(encoded) > max_bytes:
                        raise ImageValidationError("file_too_large", f"Re-encoded animated image exceeds maximum byte size {max_bytes}")
                    return ProcessedImage(body=encoded, media_type=_FORMAT_MIME[anim_fmt], extension=_FORMAT_EXT[anim_fmt], width=out_w, height=out_h, blurhash=bh)
                transposed = ImageOps.exif_transpose(opened)
        except ImageValidationError:
            raise
        except Image.DecompressionBombError as exc:
            raise ImageValidationError("invalid_image", "Image exceeds decompression bomb pixel limit") from exc
        except Exception as exc:
            raise ImageValidationError("invalid_image", "Uploaded file is not a valid image") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_limit

    if max_dims is not None and (transposed.width > max_dims[0] or transposed.height > max_dims[1]):
        transposed = transposed.copy()
        transposed.thumbnail(max_dims, Image.Resampling.LANCZOS)
    out_w, out_h = transposed.size
    bh = blurhash_encode(transposed)
    has_alpha = "A" in transposed.getbands() or "transparency" in transposed.info
    target_fmt = ("PNG" if has_alpha else "JPEG") if fmt in _CONVERT_INPUT_FORMATS else fmt
    encoded = _encode_single(transposed, target_fmt)
    out_fmt = target_fmt
    if len(encoded) > max_bytes and target_fmt in ("PNG", "WEBP", "GIF"):
        encoded = _encode_single(transposed, "WEBP")
        out_fmt = "WEBP"
    if len(encoded) > max_bytes:
        raise ImageValidationError("file_too_large", f"Re-encoded image exceeds maximum byte size {max_bytes}")
    return ProcessedImage(body=encoded, media_type=_FORMAT_MIME[out_fmt], extension=_FORMAT_EXT[out_fmt], width=out_w, height=out_h, blurhash=bh)
