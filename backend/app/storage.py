"""Photo storage. Loop 2+ can swap in S3/GCS by implementing PhotoStorage."""
import uuid
from pathlib import Path
from typing import Protocol

MAX_BYTES = 8 * 1024 * 1024


class PhotoStorage(Protocol):
    async def save(self, job_ref: str, data: bytes, extension: str) -> str: ...
    async def delete(self, key: str) -> None: ...


class LocalDiskStorage:
    """Files are written to disk and never served over HTTP."""

    def __init__(self, root: Path):
        self.root = root

    async def save(self, job_ref: str, data: bytes, extension: str) -> str:
        self.root.mkdir(parents=True, exist_ok=True)
        # job_ref is external input, so it never becomes part of the path.
        key = f"{uuid.uuid4().hex}.{extension}"
        (self.root / key).write_bytes(data)
        return key

    async def delete(self, key: str) -> None:
        (self.root / key).unlink(missing_ok=True)


def image_extension(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"mif1"):
        return "heic"
    return None
