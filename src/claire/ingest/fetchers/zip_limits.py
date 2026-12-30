"""Bounded reads of ZIP members for the document extractors (DOCX, ODT): a stop for zip bombs."""

from __future__ import annotations

import zipfile

# The largest decompressed size of one XML member of a DOCX or ODT container.
MAX_ZIP_XML_MEMBER_BYTES = 128 * 1024 * 1024
# The largest decompressed size of a small marker member, such as the ODT ``mimetype`` file.
MAX_ZIP_MARKER_MEMBER_BYTES = 1024
# Conservative compression-ratio bomb protection applied once decompressed bytes pass the check threshold.
MAX_ZIP_COMPRESSION_RATIO = 500
_ZIP_RATIO_CHECK_MIN_BYTES = 10 * 1024 * 1024
_CHUNK_BYTES = 65536


def read_zip_member_limited(zf: zipfile.ZipFile, member_name: str, *, max_bytes: int, label: str) -> bytes:
    """Read one ZIP member and stop at ``max_bytes`` decompressed bytes or an excessive compression ratio, also when the member header gives a false size.

    ``label`` names the container kind in the error (for example ``DOCX`` or ``ODT``). Raise ``ValueError`` when the member is too large or exceeds the compression ratio limit.
    """
    info = zf.getinfo(member_name)
    if info.file_size > max_bytes:
        raise ValueError(f"{label} entry {member_name!r} exceeds size limit ({info.file_size} > {max_bytes})")
    is_compressed = info.compress_type != zipfile.ZIP_STORED
    effective_compress = max(1, info.compress_size)
    chunks: list[bytes] = []
    total = 0
    with zf.open(info, "r") as stream:
        while True:
            chunk = stream.read(_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"{label} entry {member_name!r} exceeds decompressed size limit ({max_bytes} bytes)")
            if is_compressed and total > _ZIP_RATIO_CHECK_MIN_BYTES and total > effective_compress * MAX_ZIP_COMPRESSION_RATIO:
                raise ValueError(f"{label} entry {member_name!r} exceeds compression ratio limit ({total} bytes from {info.compress_size} compressed bytes, max {MAX_ZIP_COMPRESSION_RATIO}:1)")
            chunks.append(chunk)
    return b"".join(chunks)
