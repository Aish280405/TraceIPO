"""Upload validation: size, file signature, extension, type matrix, archive safety, filename.

Nothing here trusts the client. The declared Content-Type is only recorded. The file's bytes decide
its type, and that type must agree with the extension and be allowed for the document type.
Office files (xlsx, docx) are ZIP archives. We never extract them to disk. We inspect the archive
metadata for bombs, traversal names and macros, then parse them in memory with libraries.
"""

import re
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import BinaryIO

from app.core.config import Settings
from app.core.errors import DomainValidationError, PayloadTooLargeError, UnsupportedMediaTypeError
from app.models.enums import DocumentType
from app.storage.base import hash_stream

# Which file types may be uploaded for each document type.
ALLOWED_TYPES: dict[DocumentType, frozenset[str]] = {
    DocumentType.RHP: frozenset({"pdf"}),
    DocumentType.ANCHOR_LETTER: frozenset({"pdf", "xlsx", "csv"}),
    DocumentType.PRICE_BAND_AD: frozenset({"pdf", "png", "jpeg"}),
    DocumentType.EXCHANGE_SNAPSHOT: frozenset({"pdf", "csv", "xlsx", "png", "jpeg"}),
    DocumentType.RATING_RATIONALE: frozenset({"pdf"}),
    DocumentType.POLICY: frozenset({"pdf", "png", "jpeg", "docx"}),
    DocumentType.EXPOSURE_SUMMARY: frozenset({"pdf", "xlsx", "csv"}),
    DocumentType.IPO_WORKING_TEMPLATE: frozenset({"xlsx"}),
    DocumentType.IC_NOTE_TEMPLATE: frozenset({"docx"}),
}

EXTENSION_TO_TYPE = {
    ".pdf": "pdf",
    ".png": "png",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".xlsx": "xlsx",
    ".docx": "docx",
    ".csv": "csv",
}
STORAGE_EXTENSION = {"pdf": "pdf", "png": "png", "jpeg": "jpg", "xlsx": "xlsx", "docx": "docx", "csv": "csv"}

# Macro-enabled or legacy formats are refused outright, with a clear message.
REFUSED_EXTENSIONS = {".xlsm", ".xlsb", ".xls", ".doc", ".docm", ".ppt", ".pptx", ".zip", ".exe", ".js", ".html"}

_BINARY_MAGICS = (b"PK\x03\x04", b"%PDF", b"MZ", b"\x7fELF", b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"\xd0\xcf\x11\xe0")
_DANGEROUS_MEMBERS = re.compile(r"(vbaProject\.bin|\.exe$|\.dll$|\.bat$|\.cmd$|\.js$|\.vbs$|\.jar$|\.zip$)", re.I)


@dataclass(frozen=True)
class ValidatedFile:
    detected_type: str
    storage_extension: str
    size_bytes: int
    sha256: str
    original_filename: str


def sanitize_filename(raw: str | None) -> str:
    """Keep only the final path component, drop control characters, cap the length."""
    name = (raw or "").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip().strip(".")
    name = re.sub(r"\s+", " ", name)
    if len(name) > 200:
        stem, dot, ext = name.rpartition(".")
        name = (stem[: 195 - len(ext)] + dot + ext) if dot else name[:200]
    return name or "upload"


def detect_type(head: bytes) -> str | None:
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    return None


def _check_zip(fp: BinaryIO, kind: str, settings: Settings) -> None:
    try:
        zf = zipfile.ZipFile(fp)
    except zipfile.BadZipFile as exc:
        raise UnsupportedMediaTypeError(f"The file is not a valid {kind.upper()} archive") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > settings.zip_max_entries:
            raise UnsupportedMediaTypeError("Archive has too many entries")
        total = 0
        names = set()
        for info in infos:
            name = info.filename
            path = PurePosixPath(name)
            if name.startswith("/") or "\\" in name or ".." in path.parts or "\x00" in name:
                raise UnsupportedMediaTypeError("Archive contains an unsafe path")
            if info.flag_bits & 0x1:
                raise UnsupportedMediaTypeError("Encrypted archives are not accepted")
            if _DANGEROUS_MEMBERS.search(name):
                raise UnsupportedMediaTypeError("Archive contains macros, executables or nested archives")
            total += info.file_size
            if total > settings.zip_max_uncompressed_bytes:
                raise UnsupportedMediaTypeError("Archive expands to more than the allowed size")
            if info.compress_size and info.file_size > 1024 * 1024:
                if info.file_size / info.compress_size > settings.zip_max_ratio:
                    raise UnsupportedMediaTypeError("Archive compression ratio is suspicious (possible zip bomb)")
            names.add(name)
    required = "xl/workbook.xml" if kind == "xlsx" else "word/document.xml"
    if "[Content_Types].xml" not in names or required not in names:
        raise UnsupportedMediaTypeError(f"The file is not a valid {kind.upper()} document")


def _check_csv(fp: BinaryIO) -> None:
    fp.seek(0)
    sample = fp.read(65536)
    fp.seek(0)
    if sample.startswith(_BINARY_MAGICS) or b"\x00" in sample:
        raise UnsupportedMediaTypeError("The file does not look like CSV text")
    import codecs

    for enc in ("utf-8-sig", "cp1252"):
        try:
            codecs.getincrementaldecoder(enc)().decode(sample, final=False)
            return
        except UnicodeDecodeError:
            continue
    raise UnsupportedMediaTypeError("CSV text is not valid UTF-8 or Windows-1252")


def validate_upload(
    filename: str | None, fp: BinaryIO, doc_type: DocumentType, settings: Settings
) -> ValidatedFile:
    sha256, size = hash_stream(fp)  # streams in 1 MiB chunks, rewinds
    if size == 0:
        raise DomainValidationError("The file is empty")
    if size > settings.max_upload_bytes:
        raise PayloadTooLargeError(f"File is {size} bytes; the limit is {settings.max_upload_bytes}")

    safe_name = sanitize_filename(filename)
    ext = "." + safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else ""
    if ext in REFUSED_EXTENSIONS:
        raise UnsupportedMediaTypeError(f"Files of type '{ext}' are not accepted")
    claimed = EXTENSION_TO_TYPE.get(ext)
    if claimed is None:
        raise UnsupportedMediaTypeError("Accepted file types: PDF, XLSX, DOCX, CSV, PNG, JPEG")

    head = fp.read(1024)
    fp.seek(0)
    sniffed = detect_type(head)
    if claimed == "csv":
        _check_csv(fp)
        detected = "csv"
    elif claimed in ("xlsx", "docx"):
        if sniffed != "zip":
            raise UnsupportedMediaTypeError(f"The file content is not a {claimed.upper()} document")
        _check_zip(fp, claimed, settings)
        fp.seek(0)
        detected = claimed
    else:
        if sniffed != claimed:
            raise UnsupportedMediaTypeError(
                f"The file extension says {claimed.upper()} but the content is {(sniffed or 'unrecognised').upper()}"
            )
        detected = claimed

    if detected not in ALLOWED_TYPES[doc_type]:
        allowed = ", ".join(sorted(t.upper() for t in ALLOWED_TYPES[doc_type]))
        raise UnsupportedMediaTypeError(f"A '{doc_type.value}' document must be one of: {allowed}")
    fp.seek(0)
    return ValidatedFile(detected, STORAGE_EXTENSION[detected], size, sha256, safe_name)
