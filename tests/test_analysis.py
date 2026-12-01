"""Чисти функции за анализа (без база)."""
from app.discovery import analysis as A


def test_kind_of():
    assert A.kind_of("application/vnd.google-apps.folder") == "folder"
    assert A.kind_of("application/vnd.google-apps.spreadsheet") == "gsheet"
    assert A.kind_of("application/pdf") == "pdf"
    assert A.kind_of("image/jpeg") == "image"
    assert A.kind_of("application/zip") == "other"


def test_extract_code_examples():
    p = A.compile_code_pattern("")
    assert A.extract_code("PR-01 Контрола на документи.docx", p) == "PR-01"
    assert A.extract_code("ПР-04.2 Процедура за прием.pdf", p) == "ПР-04.2"
    assert A.extract_code("IFS-PR-4.2.1 Hazard analysis.pdf", p) == "IFS-PR-4.2.1"
    assert A.extract_code("ОБ 12 Образец.docx", p) == "ОБ 12"
    # не се кодови: стандарди, години и верзии
    assert A.extract_code("ISO 22000 прирачник.pdf", p) is None
    assert A.extract_code("IFS Food V8 checklist.xlsx", p) is None
    assert A.extract_code("ПЛАН 2025 обуки.xlsx", p) is None
    assert A.extract_code("Евиденција на чистење.xlsx", p) is None


def test_custom_code_pattern_and_invalid_fallback():
    p = A.compile_code_pattern(r"(ILS-\d{3})")
    assert A.extract_code("Документ ILS-042 нешто.pdf", p) == "ILS-042"
    p2 = A.compile_code_pattern("(невалиден[")
    assert A.extract_code("PR-01 x.pdf", p2) == "PR-01"


def test_code_in_name_flexible_but_strict():
    assert A.code_in_name("PR-01", "PR 01 Контрола.pdf")
    assert A.code_in_name("pr-01", "PR_01_Контрола.pdf")
    assert A.code_in_name("PR-01", "PR-01.docx")
    assert not A.code_in_name("PR-01", "PR-010 Друг.pdf")
    assert not A.code_in_name("PR-01", "PR-01.1 Друг.pdf")
    assert not A.code_in_name("PR-01", "XPR-01 Друг.pdf")
    assert A.code_in_name("ПР-04.2", "ПР-04.2 Процедура.pdf")
    assert not A.code_in_name("PR-01", "GG-PR-01 Заштита.pdf")  # дел од подолг код
    assert A.code_in_name("PR-01", "Процедура PR-01.pdf")


def test_scripts_and_transliteration():
    assert A.translit_code("ПР-01") == A.translit_code("PR 01") == "PR01"
    assert A.is_mixed_script("РR-09")  # кирилично Р + латинично R
    assert not A.is_mixed_script("PR-09")


def test_drive_ids_from_links():
    doc = "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz012345/edit?usp=sharing"
    folder = "https://drive.google.com/drive/u/0/folders/1FolderIdAbcdefghijklmnopqrstu?resourcekey=x"
    open_link = "https://drive.google.com/open?id=1ZyXwVuTsRqPoNmLkJiHgFeDcBa98765"
    assert A.extract_drive_ids(doc) == ["1AbCdEfGhIjKlMnOpQrStUvWxYz012345"]
    assert A.parse_drive_id(folder) == "1FolderIdAbcdefghijklmnopqrstu"
    assert A.parse_drive_id(open_link) == "1ZyXwVuTsRqPoNmLkJiHgFeDcBa98765"
    assert A.parse_drive_id("1FolderIdAbcdefghijklmnopqrstu") == "1FolderIdAbcdefghijklmnopqrstu"
    assert A.parse_drive_id("не е линк") is None
    # објавен формулар (/d/e/…) не е ID на датотека
    assert A.extract_drive_ids("https://docs.google.com/forms/d/e/1FAIpQLSdPublishedFormId00000/viewform") == []


def test_versions():
    assert A.normalize_version("02") == "2"
    assert A.normalize_version("Rev. 1.0") == "1"
    assert A.normalize_version("v2,1") == "2.1"
    assert A.version_in_name("Работна инструкција РИ-03 v2.docx") == "2"
    assert A.version_in_name("Процедура ревизија 3.pdf") == "3"
    assert A.version_in_name("IFS Food v8 checklist.xlsx") is None


def test_classify():
    assert A.classify("ПР-04 Процедура за прием.pdf", "pdf") == "procedure"
    assert A.classify("Евиденција на чистење 2025.xlsx", "excel") == "register"
    assert A.classify("Чек-листа за хигиена.xlsx", "excel") == "form"
    assert A.classify("Записник од интерна контрола.pdf", "pdf") == "record"
    assert A.classify("Табела.xlsx", "excel") == "table"
    assert A.classify("Нешто", "gform") == "form"
    assert A.classify("Catalog of items.pdf", "pdf") == "other"  # „log“ не во средина на збор


def test_header_detection_and_roles():
    rows = [["ILIOS Master Mapping"], [], ["Р.бр.", "Код", "Назив на документ", "Верзија", "Линк"],
            ["1", "PR-01", "Контрола", "02", "x"]]
    assert A.detect_header_row(rows) == 2
    roles = A.suggest_column_roles(["Р.бр.", "Код", "Назив на документ", "Вид на документ", "Стандард",
                                    "Верзија", "Линк", "Одговорно лице", "Статус"])
    assert roles["code"]["header"] == "Код"
    assert roles["title"]["header"] == "Назив на документ"
    assert roles["doc_type"]["header"] == "Вид на документ"
    assert roles["responsible"]["header"] == "Одговорно лице"
    # „Број на документ“ е код, а не назив
    r2 = A.suggest_column_roles(["Број на документ", "Документ"])
    assert r2["code"]["header"] == "Број на документ" and r2["title"]["header"] == "Документ"


def test_profile_table_years():
    prof = A.profile_table([["Евиденција"], ["Датум", "Производ", "Количина"],
                            ["01.02.2025", "Јаболка", "100"], ["15.03.2026", "Круши", "50"]], 4)
    assert prof["header_row"] == 2
    assert prof["date_columns"] == ["Датум"]
    assert prof["years_in_sample"] == [2025, 2026]
    assert prof["data_rows"] == 2


def test_looks_archived():
    assert A.looks_archived("/ILIOS/01 IFS/Архива/PR-02.pdf")
    assert A.looks_archived("PR-02 стара верзија.pdf")
    assert not A.looks_archived("/ILIOS/01 IFS/Процедури/PR-02.pdf")
