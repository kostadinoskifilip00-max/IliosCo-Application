"""PDF извоз: вистински PDF со вграден Fira Sans, истите податоци како Excel, ограничени регистри, Audit Trail."""
from __future__ import annotations

import io
import re
import zipfile

import pytest

from app import db
from app import pdf as P
from tests.conftest import post
from tests.test_audits import _checklist, _plan
from tests.test_documents import _as_user
from tests.test_kpi import data  # noqa: F401 — фикстура (регистри, вкл. ограничен, наоди, документ)


@pytest.fixture
def written(monkeypatch):
    """Текстот што оди во PDF-от (кириличниот текст во PDF е кодиран по глифови, па го фаќаме пред запис)."""
    out: list[str] = []
    for name in ("para", "heading", "record", "table"):
        orig = getattr(P.Doc, name)

        def spy(self, *a, _orig=orig, **kw):
            out.append(repr(a))
            return _orig(self, *a, **kw)
        monkeypatch.setattr(P.Doc, name, spy)
    return out


def _is_pdf(r, min_pages=1):
    assert r.status_code == 200 and r.mimetype == P.MIME, r.get_data(as_text=True)[:300]
    assert r.data.startswith(b"%PDF-") and b"FiraSans" in r.data       # фонтот за кирилица е вграден
    pages = int(re.search(rb"/Count (\d+)", r.data).group(1))
    assert pages >= min_pages
    return pages


def _audits(app, action):
    with app.app_context():
        try:
            return db.fetch_all("SELECT summary FROM audit_log WHERE action = %s ORDER BY id", (action,))
        finally:
            db.close_conn()


def test_register_pdf_same_rows_as_excel_and_restricted(admin_client, app, data, written):  # noqa: F811
    with app.app_context():
        nc, health = (db.fetch_val("SELECT id FROM registers WHERE name = %s", (n,)) for n in ("NC регистар",
                                                                                                "Здравствени книшки"))
        db.close_conn()
    _is_pdf(admin_client.get(f"/registers/{nc}/export.pdf?year=2025"))
    text = " ".join(written)
    assert "NC регистар" in text and "Затворено: 20.03.2025" in text and "записи: 2" in text
    assert _audits(app, "register.exported")[-1]["summary"].endswith("PDF, 2 редови")
    _as_user(admin_client, "revizor-pdf@ilios.mk", "auditor")
    assert admin_client.get(f"/registers/{health}/export.pdf").status_code == 403


def test_kpi_pdf_and_pack_index_pdf_exclude_restricted(admin_client, app, data, written):  # noqa: F811
    _is_pdf(admin_client.get("/kpi/export.pdf?standard=ifs&year=2025"))
    assert "Методологија" in " ".join(written)
    assert _audits(app, "kpi.exported")[-1]["summary"].startswith("Извоз на KPI во PDF")
    r = post(admin_client, "/kpi/pack", {"standard": "ifs", "year": "2025"}, page="/kpi/pack")
    z = zipfile.ZipFile(io.BytesIO(r.data))
    assert {"index.xlsx", "index.html", "index.pdf"} <= set(z.namelist()) and z.read("index.pdf").startswith(b"%PDF-")
    assert "Здравствени" in " ".join(written)
    written.clear()
    _as_user(admin_client, "revizor-pdf2@ilios.mk", "auditor")
    _is_pdf(admin_client.get("/kpi/export.pdf?standard=ifs&year=2025"))
    r = post(admin_client, "/kpi/pack", {"standard": "ifs", "year": "2025"}, page="/kpi/pack")
    assert zipfile.ZipFile(io.BytesIO(r.data)).read("index.pdf").startswith(b"%PDF-")
    text = " ".join(written)
    assert "Здравствени" not in text and "ограничен пристап не се вклучени во пакетот" in text


def test_audit_report_and_lab_pdf(admin_client, app, fake_google, written):
    google, ids = fake_google
    cid = _checklist(admin_client, google, ids)
    aid = int(_plan(admin_client, checklist=str(cid)).headers["Location"].rstrip("/").split("/")[-1])
    _is_pdf(admin_client.get(f"/audits/{aid}/report.pdf"))
    assert "Чек-листа: GG 2026" in " ".join(written) and "Нема наоди." in " ".join(written)
    assert len(_audits(app, "audit.report_exported")) == 1
    _is_pdf(admin_client.get("/laboratory/export.pdf"))
    assert _audits(app, "lab.exported")[-1]["summary"] == "Извоз во PDF: 0 анализи"


def test_long_cyrillic_table_wraps_over_pages():
    d = P.Doc("Тест", {"full_name": "Боби"}, landscape=True)
    d.table(["Шифра", "Назив"], [["PR-01", "Процедура за управување со документи " * 6]] * 120, widths=(30, 247))
    b = d.bytes()
    assert b.startswith(b"%PDF-") and d.pages_count > 1
