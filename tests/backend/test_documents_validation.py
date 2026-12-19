import io
import zipfile

import pytest
import synthetic as S

from app.core.config import get_settings


def _zip(members: dict[str, bytes], kind: str = "docx") -> bytes:
    base = {"[Content_Types].xml": b"<Types/>", ("word/document.xml" if kind == "docx" else "xl/workbook.xml"): b"<x/>"}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in {**base, **members}.items():
            zf.writestr(name, body)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("data", "filename", "doc_type", "fragment"),
    [
        (b"MZ\x90\x00 pretend executable" * 50, "report.pdf", "rhp", "extension says PDF"),
        (S.make_text_pdf(), "scan.png", "price_band_ad", "extension says PNG"),
        (S.make_png(), "ad.pdf", "price_band_ad", "extension says PDF"),
        (b"plain text", "notes.txt", "rhp", "Accepted file types"),
        (S.make_text_pdf(), "macro.xlsm", "exposure_summary", "not accepted"),
        (S.make_text_pdf(), "legacy.doc", "ic_note_template", "not accepted"),
        (S.make_csv(), "anchor.csv", "rhp", "must be one of"),  # CSV is not a valid RHP format
        (S.make_xlsx(), "policy.xlsx", "policy", "must be one of"),
        (S.make_docx(), "ic.docx", "exposure_summary", "must be one of"),
        (b"not a zip at all", "book.xlsx", "ipo_working_template", "not a XLSX"),
        (b"\x00\x01binary,data\n", "data.csv", "exposure_summary", "CSV"),
        (b"%PDF-1.7 fake pdf in csv clothing", "data.csv", "exposure_summary", "CSV"),
        (_zip({}, "docx").replace(b"word/document.xml", b"word/other.xml"), "x.docx", "ic_note_template", "valid DOCX"),
    ],
)
def test_rejects_bad_files(upload, data, filename, doc_type, fragment):
    r = upload(data, filename, doc_type)
    assert r.status_code == 415, r.text
    assert fragment in r.json()["error"]["message"]


def test_rejects_empty_file(upload):
    r = upload(b"", "empty.pdf")
    assert r.status_code == 422 and "empty" in r.json()["error"]["message"]


def test_size_limit(client, upload):
    from app.api.deps import get_settings
    from app.main import app

    app.dependency_overrides[get_settings] = lambda: get_settings_copy(max_upload_bytes=1000)
    try:
        r = upload(S.make_text_pdf(), "big.pdf")
    finally:
        app.dependency_overrides.pop(get_settings, None)
    assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"


def get_settings_copy(**kw):
    return get_settings().model_copy(update=kw)


def test_content_length_guard_rejects_before_reading_body(client, case_ctx):
    from app.main import app  # noqa: F401  (middleware limit is max_upload_bytes + 1 MiB)

    limit = get_settings().max_upload_bytes + 1024 * 1024
    r = client.post(
        f"/api/v1/cases/{case_ctx['case_id']}/documents",
        headers={**case_ctx["headers"], "Content-Length": str(limit + 1), "Content-Type": "multipart/form-data; boundary=x"},
        content=b"",
    )
    assert r.status_code == 413


@pytest.mark.parametrize("name", ["../../etc/passwd.pdf", "..\\..\\windows\\evil.pdf", "/abs/path/report.pdf", "a\x00b.pdf"])
def test_path_traversal_in_filename_is_neutralised(client, upload, case_ctx, db, name):
    from app.models import DocumentVersion

    r = upload(S.make_text_pdf(("1",)), name)
    assert r.status_code == 201, r.text
    v = r.json()
    assert "/" not in v["original_filename"] and "\\" not in v["original_filename"] and ".." not in v["original_filename"]
    key = db.get(DocumentVersion, v["id"]).storage_key
    assert key.endswith("/original.pdf") and ".." not in key and "passwd" not in key and "evil" not in key


def test_zip_bomb_rejected(upload):
    from app.api.deps import get_settings as dep
    from app.main import app

    bomb = _zip({"word/media/huge.bin": b"\x00" * (6 * 1024 * 1024)})
    app.dependency_overrides[dep] = lambda: get_settings_copy(zip_max_ratio=20)
    try:
        r = upload(bomb, "bomb.docx", "ic_note_template")
    finally:
        app.dependency_overrides.pop(dep, None)
    assert r.status_code == 415 and "zip bomb" in r.json()["error"]["message"]


def test_archive_member_limits(upload):
    from app.api.deps import get_settings as dep
    from app.main import app

    many = _zip({f"word/m{i}.xml": b"x" for i in range(20)})
    app.dependency_overrides[dep] = lambda: get_settings_copy(zip_max_entries=10)
    try:
        assert upload(many, "many.docx", "ic_note_template").status_code == 415
    finally:
        app.dependency_overrides.pop(dep, None)
    big = _zip({"word/data.bin": b"A" * 2_000_000})
    app.dependency_overrides[dep] = lambda: get_settings_copy(zip_max_uncompressed_bytes=1_000_000)
    try:
        r = upload(big, "big.docx", "ic_note_template")
    finally:
        app.dependency_overrides.pop(dep, None)
    assert r.status_code == 415 and "expands" in r.json()["error"]["message"]


@pytest.mark.parametrize(
    "member", ["../evil.txt", "/etc/passwd", "word/../../evil.xml", "xl\\..\\evil", "xl/vbaProject.bin", "xl/embedded.zip", "xl/run.exe"]
)
def test_unsafe_archive_members_rejected(upload, member):
    r = upload(_zip({member: b"x"}, "xlsx"), "book.xlsx", "ipo_working_template")
    assert r.status_code == 415, member


def test_valid_office_files_are_accepted(upload):
    assert upload(S.make_xlsx(), "wb.xlsx", "ipo_working_template").status_code == 201
    assert upload(S.make_docx(), "note.docx", "ic_note_template").status_code == 201
