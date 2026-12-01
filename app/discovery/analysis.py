"""Чисти функции за анализа: видови датотеки, кодови, називи, заглавија.

Сите резултати од овој модул се ПРЕДЛОЗИ за проверка. Ништо не се
поврзува „приближно“ без потврда од корисникот.
"""
from __future__ import annotations

import re
import unicodedata

# ------------------------------------------------------------------ видови
MIME_KIND = {
    "application/vnd.google-apps.folder": "folder",
    "application/vnd.google-apps.document": "gdoc",
    "application/vnd.google-apps.spreadsheet": "gsheet",
    "application/vnd.google-apps.form": "gform",
    "application/vnd.google-apps.presentation": "gslides",
    "application/vnd.google-apps.shortcut": "shortcut",
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "word",
    "application/msword": "word",
    "application/vnd.oasis.opendocument.text": "word",
    "application/rtf": "word",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "excel",
    "application/vnd.ms-excel": "excel",
    "application/vnd.ms-excel.sheet.macroEnabled.12": "excel",
    "application/vnd.oasis.opendocument.spreadsheet": "excel",
}
XLSX_MIMES = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel.sheet.macroEnabled.12",
}
KIND_LABELS = {
    "folder": "Фолдер",
    "gdoc": "Google Doc",
    "gsheet": "Google Sheet",
    "gform": "Google Form",
    "gslides": "Google Slides",
    "shortcut": "Кратенка",
    "pdf": "PDF",
    "word": "Word",
    "excel": "Excel",
    "image": "Слика",
    "other": "Друго",
}


def kind_of(mime: str) -> str:
    if mime in MIME_KIND:
        return MIME_KIND[mime]
    if mime.startswith("image/"):
        return "image"
    return "other"


# ------------------------------------------------------------------ текст
_EXT_RE = re.compile(r"\.(pdf|docx?|dotx|xlsx|xlsm|xls|ods|odt|pptx?|txt|csv|rtf|jpe?g|png|gif|tiff?|zip)$", re.IGNORECASE)
_QUOTES_RE = re.compile(r"[\"'„“”‘’«»`]")


def strip_extension(name: str) -> str:
    return _EXT_RE.sub("", (name or "").strip())


def normalize_text(value: str | None) -> str:
    s = unicodedata.normalize("NFKC", value or "")
    s = _QUOTES_RE.sub("", s).casefold()
    s = re.sub(r"[\s_]+", " ", s)
    return s.strip(" .-–—:;,")


def normalize_name(name: str) -> str:
    return normalize_text(strip_extension(name))


# ------------------------------------------------------------------ Drive ID-а
_URL_ID_PATTERNS = (
    re.compile(r"https?://(?:docs|drive)\.google\.com/(?:a/[^/\s]+/)?"
               r"(?:document|spreadsheets|presentation|forms|drawings|file)/(?:u/\d+/)?d/(?!e/)([A-Za-z0-9_-]{20,})"),
    re.compile(r"https?://drive\.google\.com/(?:a/[^/\s]+/)?drive/(?:u/\d+/)?(?:mobile/)?folders/([A-Za-z0-9_-]{20,})"),
    re.compile(r"https?://(?:docs|drive)\.google\.com/[^\s]*?[?&]id=([A-Za-z0-9_-]{20,})"),
)
_BARE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,120}$")
_ANY_URL_RE = re.compile(r"https?://[^\s<>\"')]+")


def extract_drive_ids(text: str | None) -> list[str]:
    found: list[str] = []
    for pat in _URL_ID_PATTERNS:
        for m in pat.finditer(text or ""):
            if m.group(1) not in found:
                found.append(m.group(1))
    return found


def parse_drive_id(value: str | None) -> str | None:
    """Прифаќа линк или „гол“ ID и го враќа ID-то (или None)."""
    v = (value or "").strip()
    if not v:
        return None
    if _BARE_ID_RE.match(v):
        return v
    ids = extract_drive_ids(v)
    return ids[0] if ids else None


def urls_in(text: str | None) -> list[str]:
    return _ANY_URL_RE.findall(text or "")


# ------------------------------------------------------------------ кодови
_UP = "A-ZАБВГДЃЕЖЗЅИЈКЛЉМНЊОПРСТЌУФХЦЧЏШ"
_LOW = "a-zабвгдѓежзѕијклљмнњопрстќуфхцчџш"
DEFAULT_CODE_PATTERN = (
    rf"(?<![{_UP}{_LOW}0-9])"
    rf"((?:[{_UP}]{{1,6}}[-_. ]?){{1,3}}\d{{1,4}}(?:[-_./]\d{{1,4}}){{0,3}})"
    rf"(?![0-9])"
)
_VERSION_LIKE = re.compile(r"^(V|VER|REV|R|В|ВЕР|РЕВ)[-_. ]?\d+([-_./]\d+)*$")
_YEAR_ONLY = re.compile(r"^[^\d]*[-_. ]?(19|20)\d\d$")


def compile_code_pattern(custom: str | None):
    if custom:
        try:
            return re.compile(custom)
        except re.error:
            pass
    return re.compile(DEFAULT_CODE_PATTERN)


def extract_code(name: str, pattern) -> str | None:
    """Прв веројатен код во името (на пр. „PR-01“, „ПР-04.2“)."""
    base = strip_extension(name or "")
    for m in pattern.finditer(base):
        code = (m.group(1) if m.groups() else m.group(0)).strip(" -_.")
        if not code or _VERSION_LIKE.match(code.upper()) or _YEAR_ONLY.match(code):
            continue
        return code
    return None


_CYR_TO_LAT = {
    "А": "A", "Б": "B", "В": "V", "Г": "G", "Д": "D", "Ѓ": "GJ", "Е": "E", "Ж": "ZH", "З": "Z",
    "Ѕ": "DZ", "И": "I", "Ј": "J", "К": "K", "Л": "L", "Љ": "LJ", "М": "M", "Н": "N", "Њ": "NJ",
    "О": "O", "П": "P", "Р": "R", "С": "S", "Т": "T", "Ќ": "KJ", "У": "U", "Ф": "F", "Х": "H",
    "Ц": "C", "Ч": "CH", "Џ": "DZH", "Ш": "SH",
}


def compact_code(code: str | None) -> str:
    """„PR - 01“ → „PR01“ (без разделници, големи букви)."""
    return re.sub(r"[\s\-_./]+", "", unicodedata.normalize("NFKC", code or "")).upper()


def translit_code(code: str | None) -> str:
    """Македонска кирилица → латиница, за да се откријат исти кодови во две писма."""
    return "".join(_CYR_TO_LAT.get(ch, ch) for ch in compact_code(code))


def code_scripts(code: str | None) -> set[str]:
    scripts = set()
    for ch in code or "":
        if not ch.isalpha():
            continue
        if "Ѐ" <= ch <= "ӿ":
            scripts.add("cyr")
        elif ch.isascii():
            scripts.add("lat")
        else:
            scripts.add("other")
    return scripts


def is_mixed_script(code: str | None) -> bool:
    return {"cyr", "lat"} <= code_scripts(code)


def code_regex(code: str | None):
    """Регуларен израз што го наоѓа кодот во име на датотека, со флексибилни
    разделници („PR-01“ = „PR 01“ = „PR_01“), но без „PR-010“ или „PR-01.1“."""
    tokens = re.findall(r"\d+|[^\W\d_]+", unicodedata.normalize("NFKC", code or ""))
    if not tokens or not any(t.isdigit() for t in tokens):
        return None
    body = r"[\s\-_./]*".join(re.escape(t) for t in tokens)
    # Не смее да е дел од подолг код: ни директно по буква/бројка, ни по „буква + разделник“
    # (така „PR-01“ не се наоѓа во „GG-PR-01“).
    return re.compile(rf"(?<![^\W_])(?<![^\W_][-_./]){body}(?![^\W_])(?![-_./]\d)", re.IGNORECASE)


def code_in_name(code: str | None, name: str) -> bool:
    rx = code_regex(code)
    return bool(rx and rx.search(strip_extension(name)))


# ------------------------------------------------------------------ верзии
_VERSION_IN_NAME = re.compile(
    r"(?<![^\W\d_])(?:v|ver|version|rev|revision|верзија|вер|ревизија|рев|издание|изд)\.?\s*[-_]?\s*"
    r"(\d{1,3}(?:[.,]\d{1,3})?)(?!\d)",
    re.IGNORECASE,
)


_STANDARD_BEFORE_VERSION = re.compile(r"(food|ifs|g\.?a\.?p\.?|globalgap|iso|brc|haccp)\s*$", re.IGNORECASE)


def version_in_name(name: str) -> str | None:
    """Верзија на документот во името („v2“, „Rev. 3“, „верзија 1.1“).
    „IFS Food v8“ е верзија на стандардот, не на документот, па се прескокнува."""
    text = strip_extension(name or "")
    for m in _VERSION_IN_NAME.finditer(text):
        if _STANDARD_BEFORE_VERSION.search(text[:m.start()]):
            continue
        return normalize_version(m.group(1))
    return None


def normalize_version(value: str | None) -> str | None:
    if value is None:
        return None
    v = str(value).strip().replace(",", ".")
    m = re.search(r"\d+(?:\.\d+)*", v)
    if not m:
        return None
    parts = [str(int(p)) for p in m.group(0).split(".")]
    while len(parts) > 1 and parts[-1] == "0":
        parts.pop()
    return ".".join(parts)


# ------------------------------------------------------------------ категории
CATEGORY_LABELS = {
    "procedure": "Процедура",
    "instruction": "Работна инструкција / упатство",
    "plan": "План / програма",
    "form": "Формулар / образец / чек-листа",
    "register": "Регистар / евиденција",
    "record": "Записник / извештај",
    "work_order": "Работен налог",
    "policy": "Политика",
    "manual": "Прирачник / деловник",
    "table": "Табела (некласифицирана)",
    "other": "Некласифицирано",
}
CONTROLLED_CATEGORIES = {"procedure", "instruction", "plan", "form", "policy", "manual", "work_order"}

_CATEGORY_RULES = (
    ("work_order", ("работен налог", "работни налози", "work order")),
    ("procedure", ("процедура", "процедури", "постапка", "procedure", "sop")),
    ("instruction", ("упатство", "упатства", "инструкција", "инструкции", "instruction")),
    ("plan", ("план", "програма", "распоред", "plan", "program", "programme", "schedule")),
    ("form", ("формулар", "образец", "обрасц", "чек-листа", "чек листа", "чеклиста", "checklist",
              "check list", "form")),
    ("register", ("регистар", "регистри", "евиденција", "евиденции", "дневник", "листа на", "register",
                  "log", "list of")),
    ("record", ("записник", "извештај", "извештаи", "report", "minutes", "резултати")),
    ("policy", ("политика", "policy")),
    ("manual", ("прирачник", "деловник", "manual", "handbook")),
)


def _kw_regex(keyword: str):
    if keyword.isascii():
        return re.compile(rf"(?<![a-z]){re.escape(keyword)}s?(?![a-z])")
    return re.compile(rf"(?<![^\W\d_]){re.escape(keyword)}")


_CATEGORY_REGEXES = tuple((cat, tuple(_kw_regex(k) for k in kws)) for cat, kws in _CATEGORY_RULES)


def classify(name: str, kind: str) -> str:
    if kind == "gform":
        return "form"
    text = normalize_name(name)
    for cat, regexes in _CATEGORY_REGEXES:
        if any(rx.search(text) for rx in regexes):
            return cat
    if kind in ("gsheet", "excel"):
        return "table"
    return "other"


_ARCHIVE_WORDS = tuple(_kw_regex(k) for k in (
    "архива", "архив", "стари", "старо", "стара", "заменет", "заменето", "невалидн", "повлечен",
    "archive", "archived", "old", "obsolete", "superseded",
))


def looks_archived(text: str) -> bool:
    t = normalize_text(text)
    return any(rx.search(t) for rx in _ARCHIVE_WORDS)


# ------------------------------------------------------------------ табели
_DATE_RE = re.compile(r"^\s*(\d{1,2})[./-](\d{1,2})[./-](\d{2}|\d{4})\.?\s*$|^\s*(\d{4})-(\d{1,2})-(\d{1,2})")
_NUM_RE = re.compile(r"^\s*[-+]?\d+(?:[.,]\d+)*\s*%?\s*$")


def looks_like_date(value: str) -> bool:
    return bool(_DATE_RE.match(value or ""))


def year_of(value: str) -> int | None:
    m = _DATE_RE.match(value or "")
    if not m:
        return None
    if m.group(4):
        return int(m.group(4))
    y = m.group(3)
    year = int(y)
    if len(y) == 2:
        year += 2000
    return year if 1990 <= year <= 2100 else None


def _is_texty(value: str) -> bool:
    return not (_NUM_RE.match(value) or looks_like_date(value))


ROLE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "code": ("код", "код на документ", "шифра", "ознака", "бр на документ", "број на документ",
             "бр. на документ", "реф", "референца", "code", "doc code", "document code", "doc id",
             "document id", "id", "ref", "kod", "sifra", "oznaka"),
    "title": ("назив", "назив на документ", "наслов", "име на документ", "име", "документ",
              "name", "title", "document", "document name", "document title", "naziv"),
    "doc_type": ("тип", "вид", "вид на документ", "тип на документ", "категорија", "type",
                 "document type", "category"),
    "standard": ("стандард", "шема", "standard", "scheme", "ifs", "globalgap", "globalg.a.p"),
    "clause": ("клаузула", "барање", "точка од стандардот", "clause", "requirement", "control point"),
    "version": ("верзија", "ревизија", "издание", "бр на ревизија", "version", "rev", "revision", "edition"),
    "link": ("линк", "врска", "url", "link", "hyperlink", "локација", "location", "патека", "path",
             "google drive", "drive"),
    "responsible": ("одговорно лице", "одговорен", "одговорна", "сопственик", "носител", "изготвил",
                    "responsible", "owner"),
    "status": ("статус", "состојба", "status"),
    "date": ("датум", "датум на издавање", "датум на одобрување", "важи од", "date", "issue date",
             "effective date"),
    "department": ("оддел", "процес", "сектор", "department", "process"),
    "periodicity": ("периодичност", "фреквенција", "зачестеност", "frequency", "periodicity"),
}
ROLE_LABELS = {
    "code": "Код",
    "title": "Назив",
    "doc_type": "Тип на документ",
    "standard": "Стандард",
    "clause": "Клаузула / барање",
    "version": "Верзија",
    "link": "Линк",
    "responsible": "Одговорно лице",
    "status": "Статус",
    "date": "Датум",
    "department": "Оддел / процес",
    "periodicity": "Периодичност",
}
_ROLE_ORDER = list(ROLE_KEYWORDS)


def _norm_header(h: str) -> str:
    return re.sub(r"\s+", " ", normalize_text(h).replace(".", " ")).strip()


def suggest_column_roles(headers: list[str]) -> dict[str, dict]:
    """{улога: {"index": i, "header": текст, "confidence": "висока"|"средна"}}"""
    scored = []
    for j, h in enumerate(headers):
        nh = _norm_header(h)
        if not nh:
            continue
        for role in _ROLE_ORDER:
            best = 0
            for kw in ROLE_KEYWORDS[role]:
                nk = _norm_header(kw)
                if nh == nk:
                    best = max(best, 3)
                elif nh.startswith(nk + " ") or nh.endswith(" " + nk):
                    best = max(best, 2)
                elif len(nk) >= 4 and nk in nh:
                    best = max(best, 1)
            if best:
                scored.append((best, -_ROLE_ORDER.index(role), -j, role, j))
    scored.sort(reverse=True)
    roles: dict[str, dict] = {}
    used_cols: set[int] = set()
    for best, _r, _j, role, j in scored:
        if role in roles or j in used_cols:
            continue
        roles[role] = {"index": j, "header": headers[j], "confidence": "висока" if best >= 2 else "средна"}
        used_cols.add(j)
    return roles


def header_keyword_hits(values: list[str]) -> int:
    hits = 0
    for v in values:
        nv = _norm_header(v)
        for kws in ROLE_KEYWORDS.values():
            if any(nv == _norm_header(k) for k in kws):
                hits += 1
                break
    return hits


def detect_header_row(rows: list[list[str]], max_scan: int = 15) -> int | None:
    best_idx, best_score = None, 0.0
    for i, row in enumerate(rows[:max_scan]):
        vals = [str(c).strip() for c in row if c is not None and str(c).strip()]
        if len(vals) < 2:
            continue
        texty = sum(1 for v in vals if _is_texty(v))
        if texty / len(vals) < 0.6:
            continue
        score = texty + 3 * header_keyword_hits(vals)
        if score > best_score:
            best_idx, best_score = i, score
    return best_idx


def column_letter(index: int) -> str:
    s, n = "", index + 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def column_index(letter: str) -> int | None:
    letter = (letter or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{1,3}", letter):
        return None
    n = 0
    for ch in letter:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def unique_headers(raw: list[str]) -> list[str]:
    out, seen = [], {}
    for j, h in enumerate(raw):
        h = (h or "").strip() or f"Колона {column_letter(j)}"
        if h in seen:
            seen[h] += 1
            h = f"{h} ({seen[h]})"
        else:
            seen[h] = 1
        out.append(h)
    return out


def profile_table(rows: list[list[str]], data_row_count: int | None = None) -> dict:
    """Профил на табела (регистар): ред со заглавија, колони, колони со датуми и години."""
    h = detect_header_row(rows)
    if h is None:
        return {"header_row": None, "headers": [], "note": "Не е препознаен ред со заглавија."}
    headers = unique_headers([str(c) for c in rows[h]])
    data = rows[h + 1:]
    date_cols = []
    for j, hdr in enumerate(headers):
        nh = _norm_header(hdr)
        by_name = any(k in nh for k in ("датум", "date", "дата"))
        sample = [r[j] for r in data[:30] if j < len(r) and str(r[j]).strip()]
        by_value = bool(sample) and sum(1 for v in sample if looks_like_date(str(v))) / len(sample) >= 0.6
        if by_name or by_value:
            date_cols.append(j)
    years = sorted({y for r in data for j in date_cols if j < len(r) for y in [year_of(str(r[j]))] if y})
    roles = suggest_column_roles(headers)
    result = {
        "header_row": h + 1,
        "headers": headers,
        "date_columns": [headers[j] for j in date_cols],
        "years_in_sample": [years[0], years[-1]] if years else [],
        "roles": {k: v["header"] for k, v in roles.items()},
    }
    if data_row_count is not None:
        result["data_rows"] = max(data_row_count - (h + 1), 0)
    return result
