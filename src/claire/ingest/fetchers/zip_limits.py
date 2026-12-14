"""Bounded reads of ZIP members for the document extractors (DOCX, ODT): a stop for zip bombs."""

from __future__ import annotations

import zipfile

# The largest decompressed size of one XML member of a DOCX or ODT container.
MAX_ZIP_XML_MEMBER_BYTES = 25 * 1024 * 1024
# The largest decompressed size of a small marker member, such as the ODT ``mimetype`` file.
MAX_ZIP_MARKER_MEMBER_BYTES = 1024
_CHUNK_BYTES = 65536


def read_zip_member_limited(zf: zipfile.ZipFile, member_name: str, *, max_bytes: int, label: str) -> bytes:
    """Read one ZIP member and stop at ``max_bytes`` decompressed bytes, also when the member header gives a false size.

    ``label`` names the container kind in the error (for example ``DOCX`` or ``ODT``). Raise ``ValueError`` when the member is too large.
    """
    info = zf.getinfo(member_name)
    if info.file_size > max_bytes:
        raise ValueError(f"{label} entry {member_name!r} exceeds size limit ({info.file_size} > {max_bytes})")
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
            chunks.append(chunk)
    return b"".join(chunks)
