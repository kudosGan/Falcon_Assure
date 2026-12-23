"""Evidence storage behind a small interface, upload checks and text extraction."""
import io
import re
import uuid
import zipfile
from pathlib import Path

from fastapi import HTTPException

from ..config import settings

# extension -> (content type, required leading bytes)
ALLOWED = {
    ".pdf": ("application/pdf", b"%PDF"),
    ".png": ("image/png", b"\x89PNG"),
    ".jpg": ("image/jpeg", b"\xff\xd8\xff"),
    ".jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    ".docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", b"PK"),
    ".xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", b"PK"),
    ".txt": ("text/plain", None),
    ".md": ("text/markdown", None),
    ".csv": ("text/csv", None),
}


class LocalStorage:
    """Swap for an object-store class with the same three methods to move to the cloud."""

    def __init__(self, root: str):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise HTTPException(400, "Bad storage key")
        return path

    def save(self, org_id: int, data: bytes) -> str:
        key = f"{org_id}/{uuid.uuid4().hex}"
        self._path(key).parent.mkdir(parents=True, exist_ok=True)
        self._path(key).write_bytes(data)
        return key

    def load(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str):
        self._path(key).unlink(missing_ok=True)


storage = LocalStorage(settings.upload_dir)


def check_upload(filename: str, data: bytes) -> tuple[str, str]:
    name = re.sub(r"[^\w .()-]", "_", Path(filename).name)[-150:]
    kind = ALLOWED.get(Path(name).suffix.lower())
    if not kind:
        raise HTTPException(415, f"File type not allowed. Use: {', '.join(sorted(ALLOWED))}")
    if not data:
        raise HTTPException(400, "The file is empty")
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"File is larger than {settings.max_upload_mb} MB")
    content_type, magic = kind
    if magic and not data.startswith(magic) or not magic and b"\x00" in data:
        raise HTTPException(415, "File content does not match its extension")
    return name, content_type


def extract_text(name: str, data: bytes, limit: int = 100_000) -> str:
    """Best effort. Page markers let AI reviews cite where something was found."""
    suffix = Path(name).suffix.lower()
    try:
        if suffix in (".txt", ".md", ".csv"):
            text = data.decode("utf-8", "replace")
        elif suffix == ".pdf":
            from pypdf import PdfReader
            pages = PdfReader(io.BytesIO(data)).pages[:100]
            text = "\n".join(f"[page {i}]\n{p.extract_text() or ''}" for i, p in enumerate(pages, 1))
        elif suffix == ".docx":
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                info = z.getinfo("word/document.xml")
                if info.file_size > 20_000_000:  # zip-bomb guard
                    return ""
                xml = z.read(info).decode("utf-8", "replace")
            text = re.sub(r"<[^>]+>", "", xml.replace("</w:p>", "\n"))
        else:
            return ""
    except Exception:  # a damaged file is still valid evidence, just not searchable
        return ""
    return text.replace("\x00", "")[:limit]
