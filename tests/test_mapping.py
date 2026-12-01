"""Читање и поврзување на Master Mapping (без база)."""
from app.discovery import mapping as M
from tests.fakes import xlsx_bytes


def _files():
    def f(i, name, kind="pdf", path=None, code=None):
        return {"drive_file_id": i, "name": name, "kind": kind, "path": path or f"/R/{name}", "extracted_code": code}
    return [
        f("1aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "PR-01 Контрола на документи.docx", "word", code="PR-01"),
        f("1bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "PR-02 Прием.pdf", code="PR-02"),
        f("1cccccccccccccccccccccccccccccccc", "PR-02 Прием стара.pdf", path="/R/Архива/PR-02 Прием стара.pdf",
          code="PR-02"),
        f("1dddddddddddddddddddddddddddddddd", "Евиденција на прием 2025", "gsheet"),
        f("1eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee", "Документи", "folder"),
    ]


def _tabs(rows):
    return [{"title": "Мапа", "rows": [[c if isinstance(c, dict) else {"v": c, "links": []} for c in r] for r in rows]}]


def test_parse_and_match_statuses():
    rows = [
        ["Код", "Назив", "Линк"],
        ["PR-01", "Контрола на документи", {"v": "x", "links": ["https://drive.google.com/file/d/1aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/view"]}],
        ["PR-02", "Прием", ""],
        ["", "Евиденција на прием 2025", ""],
        ["PR-99", "Непостоечки", ""],
        ["PR-77", "Надвор", "https://drive.google.com/file/d/1zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz/view"],
        ["", "", {"v": "", "links": []}],
    ]
    parsed = M.parse_mapping(_tabs(rows), {})
    assert parsed["tabs"][0]["roles_source"] == "suggested"
    assert len(parsed["rows"]) == 5
    M.match_rows(parsed["rows"], _files())
    st = {r["code"] or r["title"]: r["match_status"] for r in parsed["rows"]}
    assert st["PR-01"] == "link"
    assert st["PR-02"] == "code"  # архивската верзија е изоставена
    assert st["Евиденција на прием 2025"] == "title"
    assert st["PR-99"] == "not_found"
    assert st["PR-77"] == "unknown_link"


def test_configured_columns_by_letter_and_header():
    rows = [["A", "B", "C"], ["x", "PR-01", "Контрола на документи"]]
    parsed = M.parse_mapping(_tabs(rows), {"columns": {"code": "B", "title": "C"}})
    r = parsed["rows"][0]
    assert r["code"] == "PR-01" and r["title"] == "Контрола на документи"
    assert parsed["tabs"][0]["roles_source"] == "config"


def test_configured_tab_matches_title_with_trailing_space():
    tabs = _tabs([["Код", "Назив"], ["GG-01", "Наводнување"]])
    tabs[0]["title"] = "GG регистар "
    parsed = M.parse_mapping(tabs, {"sheet_title": "GG регистар"})
    assert [r["code"] for r in parsed["rows"]] == ["GG-01"]


def test_tab_without_roles_is_skipped():
    parsed = M.parse_mapping(_tabs([["Белешка", "Друго"], ["а", "б"]]), {})
    assert parsed["rows"] == []
    assert parsed["tabs"][0]["status"] in ("no_roles", "no_header")


def test_xlsx_mapping_with_hyperlink_and_formula():
    data = xlsx_bytes(
        [["Код", "Назив", "Линк"],
         ["PR-01", "Контрола на документи", "отвори"],
         ["PR-02", "Прием", '=HYPERLINK("https://drive.google.com/file/d/1bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb/view","x")']],
        links={(2, 3): "https://drive.google.com/file/d/1aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/view"},
    )
    tabs = M.xlsx_to_tabs(data)
    parsed = M.parse_mapping(tabs, {})
    ids = [r["link_ids"] for r in parsed["rows"]]
    assert ids[0] == ["1aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]
    assert ids[1] == ["1bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"]


def test_inactive_status_words():
    assert M.is_inactive_status("Повлечен")
    assert M.is_inactive_status("Superseded")
    assert not M.is_inactive_status("Активен")
    assert not M.is_inactive_status(None)


def test_mapping_candidate_names():
    assert M.is_mapping_candidate("ILIOS Master Mapping", "gsheet")
    assert M.is_mapping_candidate("Мастер мапинг 2026.xlsx", "excel")
    assert not M.is_mapping_candidate("Master Mapping.pdf", "pdf")
