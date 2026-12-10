"""Демо податоци за „ILIOS стандарди“ (само за презентација на дизајнот).

Ја пушта вистинската апликација врз празна PostgreSQL база и симулиран Google Drive и ги
полни модулите преку истите форми што ги користи корисникот. Сите податоци се измислени.

    python seed_demo.py <патека до репото> <DATABASE_URL>
"""
from __future__ import annotations

import datetime as dt
import io
import os
import random
import sys
from pathlib import Path

REPO = Path(sys.argv[1]).resolve()
DB_URL = sys.argv[2]
sys.path.insert(0, str(REPO))

os.environ["DATABASE_URL"] = DB_URL
os.environ["SECRET_KEY"] = "demo-secret"
os.environ["APP_ENV"] = "test"

import psycopg  # noqa: E402
from fpdf import FPDF  # noqa: E402
from openpyxl import Workbook  # noqa: E402

from app.google.client import FOLDER_MIME  # noqa: E402
from tests.conftest import csrf_of, login, post  # noqa: E402
from tests.fakes import GSHEET, PDF, XLSX, FakeGoogle  # noqa: E402

TODAY = dt.date.today()
YEAR = TODAY.year
RND = random.Random(2026)
ADMIN_EMAIL = "marija.nikolovska@ilios.mk"
ADMIN_INITIAL = "Pocetna-Lozinka-2026"
ADMIN_PASSWORD = "Demo-Lozinka-ILIOS-1"
FONT = REPO / "app/static/fonts/FiraSans-Regular.ttf"
FONT_B = REPO / "app/static/fonts/FiraSans-Bold.ttf"


def d(days: int) -> dt.date:
    return TODAY + dt.timedelta(days=days)


def fmt(x: dt.date) -> str:
    return x.strftime("%d.%m.%Y")


# ------------------------------------------------------------------ PDF за документите во „Drive“
def pdf_bytes(code: str, title: str, version: str, kind: str) -> bytes:
    p = FPDF()
    p.add_font("Fira", "", str(FONT))
    p.add_font("Fira", "B", str(FONT_B))
    p.add_page()
    p.set_font("Fira", "B", 16)
    p.cell(0, 10, f"{code} {title}", new_x="LMARGIN", new_y="NEXT")
    p.set_font("Fira", "", 11)
    p.cell(0, 8, f"{kind} · верзија {version} · ILIOS ДООЕЛ", new_x="LMARGIN", new_y="NEXT")
    p.ln(4)
    p.multi_cell(0, 6, "ДЕМО ДОКУМЕНТ. Содржината е измислена и служи само за презентација на апликацијата "
                       "„ILIOS стандарди“. Ова не е официјален документ на ILIOS.")
    p.ln(3)
    for i, h in enumerate(("Цел", "Опсег", "Одговорности", "Постапка", "Записи"), start=1):
        p.set_font("Fira", "B", 12)
        p.cell(0, 8, f"{i}. {h}", new_x="LMARGIN", new_y="NEXT")
        p.set_font("Fira", "", 11)
        p.multi_cell(0, 6, "Пример текст за демонстрација на прегледот на документот во апликацијата.")
    return bytes(p.output())


def book(tabs: dict[str, list[list]]) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in tabs.items():
        ws = wb.create_sheet(title[:31])
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ примерни вредности
SUPPLIERS = ["Агро Плус ДООЕЛ", "Семе Ко ДОО", "Пакомак ДООЕЛ", "Хигиена Про ДОО", "Агро Лаб ДООЕЛ",
             "Фито Центар ДОО", "Еко Вода ДООЕЛ"]
PRODUCTS = ["Рукола", "Спанаќ", "Радичио", "Зелена салата", "Миксана салата", "Матовилка"]
GOODS = ["Ѓубриво NPK 15-15-15", "Семе рукола", "Кеси за пакување 150 g", "Картонски кутии", "Средство за дезинфекција",
         "Ракавици за еднократна употреба", "Етикети", "Семе спанаќ"]
STAFF = ["М.Н.", "Е.С.", "И.П.", "Д.Р.", "С.И.", "Г.Т."]
SPACES = ["Магацин", "Пакување", "Ладилник 1", "Ладилник 2", "Приемна зона", "Миење", "Гардероба"]
MACHINES = ["Машина за миење", "Центрифуга", "Вага 1", "Машина за пакување", "Транспортна лента"]
CROPS = ["рукола", "спанаќ", "радичио"]


def dates(n: int, start: dt.date, end: dt.date) -> list[dt.date]:
    span = (end - start).days
    return sorted(start + dt.timedelta(days=RND.randint(0, span)) for _ in range(n))


def value(col: str, day: dt.date):
    c = col.lower()
    if "датум" in c:
        return fmt(day)
    if "добавувач" in c or "доставувач" in c:
        return RND.choice(SUPPLIERS)
    if "култура" in c:
        return RND.choice(CROPS)
    if "производ" in c or "суровина" in c or "примерок" in c:
        return RND.choice(PRODUCTS)
    if "количина" in c:
        return str(RND.choice([50, 120, 200, 350, 500, 800, 1200]))
    if "лот" in c:
        return f"L-{day:%y}-{RND.randint(100, 999)}"
    if "сектор" in c:
        return RND.choice(["С1", "С2", "С3"])
    if "модул" in c:
        return RND.choice(["М1", "М2"])
    if "простор" in c:
        return RND.choice(SPACES)
    if "машина" in c or "опрема" in c or "сеалка" in c:
        return RND.choice(MACHINES)
    if "температура" in c:
        return f"{RND.uniform(1.5, 4.5):.1f}"
    if "статус" in c:
        return RND.choice(["Затворено", "Затворено", "Затворено", "Во тек", "Отворено"])
    if "одлука" in c:
        return RND.choice(["Прифатено", "Прифатено", "Прифатено", "Условно прифатено", "Одбиено"])
    if "состојба" in c or "резултат" in c:
        return RND.choice(["Во ред", "Во ред", "Во ред", "Во ред", "Потребна мерка"])
    if any(k in c for k in ("одговорен", "извршил", "проверил", "контролирал", "одобрил", "потпис", "присутни")):
        return RND.choice(STAFF)
    if "средство" in c:
        return RND.choice(["Хлорни таблети", "Алкохол 70%", "Пероксид 3%"])
    if "мерка" in c:
        return RND.choice(["Повторно чистење", "Обука на вработените", "Замена на дел", "Дополнителна контрола"])
    if "вид" in c:
        return RND.choice(["Неусогласеност", "Жалба", "Девијација"])
    if "тема" in c:
        return RND.choice(["HACCP тим", "Преглед од раководството", "Интерна проверка", "Подготовка за аудит"])
    return RND.choice(["Во ред", "Извршено", "Без забелешка"])


def table(header: list[str], n: int, start: dt.date, end: dt.date) -> list[list]:
    return [header] + [[value(h, day) for h in header] for day in dates(n, start, end)]


PERIOD = (dt.date(YEAR - 1, 9, 1), d(-1))


# ------------------------------------------------------------------ симулиран Drive
class Drive:
    def __init__(self):
        self.g = FakeGoogle()
        self.g.service_account_email = "ilios-discovery@ilios-standardi.iam.gserviceaccount.com"
        self.root = self.g.add("ILIOS Документација", FOLDER_MIME, None, id="1RootFolderIliosDokumentacija00001")
        self.folders = {"": self.root}
        self.ids: dict[str, str] = {}

    def folder(self, path: str) -> str:
        path = path.strip("/")
        if path in self.folders:
            return self.folders[path]
        parent, _, name = path.rpartition("/")
        fid = self.g.add(name, FOLDER_MIME, self.folder(parent))
        self.folders[path] = fid
        return fid

    def pdf(self, path: str, code: str, title: str, version: str, kind: str) -> str:
        folder, _, name = path.rpartition("/")
        fid = self.g.add(name, PDF, self.folder(folder), md5Checksum=f"{abs(hash(path)) % 10**12:012x}", size="48211")
        self.g.blobs[fid] = pdf_bytes(code, title, version, kind)
        return fid

    def xlsx(self, path: str, tabs: dict) -> str:
        folder, _, name = path.rpartition("/")
        fid = self.g.add(name, XLSX, self.folder(folder), md5Checksum=f"{abs(hash(path)) % 10**12:012x}",
                         size="24000")
        self.g.blobs[fid] = book(tabs)
        return fid

    def sheet(self, path: str, tabs: dict) -> str:
        folder, _, name = path.rpartition("/")
        fid = self.g.add(name, GSHEET, self.folder(folder))
        self.g.sheets[fid] = {"tabs": [{"title": t, "rows": rows} for t, rows in tabs.items()]}
        return fid


DOCS = [
    # код, назив, вид, стандард, верзија, папка
    ("PR-01", "Контрола на документи и записи", "Процедура", "IFS", "02"),
    ("PR-02", "Прием на суровини", "Процедура", "IFS", "01"),
    ("PR-03", "Следливост и отповикување", "Процедура", "IFS", "01"),
    ("PR-04", "Хигиена и санитација", "Процедура", "IFS", "03"),
    ("PR-05", "Управување со алергени", "Процедура", "IFS", "01"),
    ("PR-06", "Контрола на штетници", "Процедура", "IFS", "02"),
    ("PR-07", "Неусогласености и корективни мерки", "Процедура", "IFS", "01"),
    ("PR-08", "Интерни проверки", "Процедура", "IFS", "01"),
    ("PR-09", "Евалуација на добавувачи", "Процедура", "IFS", "02"),
    ("PR-10", "HACCP план", "План", "IFS", "04"),
    ("PR-11", "Калибрација и одржување", "Процедура", "IFS", "01"),
    ("F-05", "Чек-листа за хигиена", "Формулар", "IFS", "01"),
    ("F-07", "Записник за прием на роба", "Формулар", "IFS", "02"),
    ("F-12", "Листа на присутни на обука", "Формулар", "IFS", "01"),
    ("ПЛ-01", "План за интерни проверки", "План", "IFS", "01"),
    ("ПЛ-02", "План за обуки", "План", "IFS", "01"),
    ("GG-PR-01", "Заштита на растенија", "Процедура", "GLOBALG.A.P.", "01"),
    ("GG-PR-02", "Наводнување и квалитет на вода", "Процедура", "GLOBALG.A.P.", "02"),
    ("GG-PR-03", "Хигиена при берба", "Процедура", "GLOBALG.A.P.", "01"),
    ("GG-ПЛ-01", "План за ѓубрење", "План", "GLOBALG.A.P.", "01"),
]


def build_drive() -> Drive:
    dr = Drive()
    g = dr.g
    for code, title, kind, std, ver in DOCS:
        base = "IFS Food v.8/01_Основни документи" if std == "IFS" else "GLOBALG.A.P/01_ОСНОВНИ ДОКУМЕНТИ_GG/Процедури"
        sub = {"Процедура": "Процедури", "Формулар": "Формулари", "План": "Планови"}[kind] if std == "IFS" else ""
        path = "/".join(x for x in (base, sub, f"{code} {title}.pdf") if x)
        dr.ids[code] = dr.pdf(path, code, title, ver, kind)
    # стари верзии во архивата на Drive (се откриваат како можни дупликати)
    dr.pdf("IFS Food v.8/01_Основни документи/Архива/PR-04 Хигиена и санитација v02.pdf", "PR-04",
           "Хигиена и санитација", "02", "Процедура")
    # нова верзија на PR-04 и PR-09 (подготвени во Drive)
    dr.ids["PR-04 v04"] = dr.pdf("IFS Food v.8/01_Основни документи/Процедури/PR-04 Хигиена и санитација v04.pdf",
                                 "PR-04", "Хигиена и санитација", "04", "Процедура")
    dr.ids["PR-09 v03"] = dr.pdf("IFS Food v.8/01_Основни документи/Процедури/PR-09 Евалуација на добавувачи v03.pdf",
                                 "PR-09", "Евалуација на добавувачи", "03", "Процедура")

    def link(code):
        return {"v": "отвори", "links": [f"https://drive.google.com/file/d/{dr.ids[code]}/view?usp=sharing"]}

    header = ["Р.бр.", "Код", "Назив на документ", "Вид на документ", "Стандард", "Верзија", "Линк", "Статус"]
    rows = [["ILIOS — Master Mapping на активни документи"], header]
    for i, (code, title, kind, std, ver) in enumerate(DOCS, start=1):
        rows.append([str(i), code, title, kind, std, ver, link(code), "Активен"])
    rows.append([str(len(DOCS) + 1), "PR-12", "Стара процедура за отпад", "Процедура", "IFS", "01", "", "Повлечен"])

    def tab_link(code):
        return {"v": "линк", "links": [f"https://drive.google.com/file/d/{dr.ids[code]}/view"]}

    mm_tabs = [
        {"title": "Упатство", "rows": [["Оваа табела ги содржи само активните документи."], ["Ажурира: Квалитет"]]},
        {"title": "Мапа", "rows": rows},
        {"title": "дневно", "rows": [
            ["ID", "Назив", "Одговорен - според IFS", "Линк", "одговорни лица", "контрола"],
            ["F-05", "Чек-листа за хигиена", "оператор", tab_link("F-05"), "Оператор", "QM"]]},
        {"title": "по потреба", "rows": [
            ["ID", "назив", "одговорен", "линк", "одговорност за подготвка", "контрола"],
            ["PR-02", "Прием на суровини", "HACCP", tab_link("PR-02"), "Магационер", "QM"],
            ["F-07", "Записник за прием на роба", "магацин", tab_link("F-07"), "Магационер", "QM"]]},
        {"title": "распоред на обврски ", "rows": [
            [], ["", "Шифра на документ", "име на документ", "Верзија", "КОЈ ПОПОЛНУВА", "КОГА ?", "КОЈ КОНТРОЛИРА",
                 "КОГА?", "КОЈ ВЕРИФИЦИРА?", "КОГА ?", "доказ за верификација"],
            ["1", "PR-03", "Следливост и отповикување", "01", "QM", "2хмесечно", "Раководител", "квартално", "", "",
             "записник"],
            ["2", "PR-06", "Контрола на штетници", "02", "Хигиена Про", "месечно", "QM", "квартално", "", "",
             "извештај"],
            ["3", "PR-11", "Калибрација и одржување", "01", "Одржување", "квартално", "QM", "годишно", "", "",
             "записник"],
            ["4", "PR-10", "HACCP план", "04", "HACCP тим", "неделно", "QM", "месечно", "", "", "потпис"]]},
    ]
    dr.ids["mm"] = g.add("ILIOS Master Mapping", GSHEET, dr.folder("00 Master Mapping"))
    g.sheets[dr.ids["mm"]] = {"tabs": mm_tabs}
    build_registers(dr)
    return dr


# ------------------------------------------------------------------ регистри (патеките се од каталогот на ILIOS)
IFS = "IFS Food v.8/02_Имплементација/"
REC = "IFS Food v.8/01_Основни документи/IFS_SYSTEM_NEW/"
GG = "GLOBALG.A.P/01_ОСНОВНИ ДОКУМЕНТИ_GG/ГЛОБАЛ ГАП/"
GGI = "GLOBALG.A.P/02_ИМПЛЕМЕНТАЦИЈА/ЕВИДЕНЦИСКИ ЛИСТИ/"
CHECK = "GLOBALG.A.P/02_ИМПЛЕМЕНТАЦИЈА/ЗАПИСНИЦИ/Интерна_Проверка/"
G1 = "EL -GG-ODE-OPR-002 -ЕВИДЕНЦИЈА ЗА ЧИСТЕЊЕ И ДЕЗИНФЕКЦИЈА НА ОПРЕМА.xlsx"


def purchases_rows(n: int) -> list[list]:
    out = [["Датум", "Добавувач", "Производ/услуга", "Количина", "Датум на прием"]]
    for day in dates(n, *PERIOD):
        recv = "" if (TODAY - day).days < 4 or RND.random() < 0.08 else fmt(day + dt.timedelta(days=RND.randint(1, 4)))
        out.append([fmt(day), RND.choice(SUPPLIERS[:5]), RND.choice(GOODS), str(RND.choice([20, 50, 100, 250])), recv])
    return out


PCS_HEAD = ["x", "SGUID", "SSGUID", "Column2", "PIGUID", "ifna", "RelatedPQ", "PIGUID&NO", "NA Exempt",
            "Odeljak", "Opis/Princip", "Kriterijum", "Nivo", "DA", "NE"]
PCS_SECTIONS = [
    ("FV 01 ВНАТРЕШНА ДОКУМЕНТАЦИЈА", [("Процедура за контрола на документи", "Документите се контролирани и ажурни",
                                         "Minor Must"),
                                        ("Чување на записи", "Записите се чуваат најмалку 2 години", "Major Must")]),
    ("FV 02 ПОДОБРУВАЊЕ", [("План за подобрување", "Постои план со одговорни и рокови", "Minor Must")]),
    ("FV 03 ХИГИЕНА", [("Хигиенски објекти", "Работниците имаат пристап до тоалети и миење раце", "Major Must"),
                       ("Обука за хигиена", "Сите вработени се обучени за хигиена", "Major Must")]),
    ("FV 04 ЗАШТИТА НА РАСТЕНИЈА", [("Каренца", "Бербата е по истекот на каренцата", "Major Must"),
                                    ("Листа на препарати", "Се користат само регистрирани препарати", "Major Must"),
                                    ("Евиденција на третмани", "Секој третман е евидентиран", "Minor Must")]),
    ("FV 05 ВОДА", [("Анализа на вода", "Водата за наводнување е анализирана годишно", "Minor Must")]),
]


def pcs_rows() -> list[list]:
    rows, n = [PCS_HEAD], 0
    for s, (section, items) in enumerate(PCS_SECTIONS, start=1):
        rows.append([None, f"s{s}", None, "1", None, None, None, "NO", None, section, "-"])
        for j, (principle, criterion, level) in enumerate(items, start=1):
            n += 1
            rows.append([None, None, None, "0", f"p{n}", "NA", "#N/A", f"p{n}NO", "False",
                         f"FV-Smart {s:02d}.{j:02d}", principle, criterion, level])
    return rows


def build_registers(dr: Drive) -> None:
    P = PERIOD
    # I1–I3: набавки, прием, добавувачи
    dr.ids["I1"] = dr.sheet(IFS + "01_Регистри/NAB_DOB_OSLPRO/Регистар за набавки", {
        "регистар на набавки - услуги": purchases_rows(8),
        "Регистар на набавки - производство": purchases_rows(22),
        "регистар на набавки - пакување": purchases_rows(10)})
    recv = [["Датум на прием", "Доставувач", "Производ", "Количина", "Одлука за прием"]]
    recv += [[fmt(x), RND.choice(SUPPLIERS[:5]), RND.choice(GOODS), str(RND.choice([20, 50, 100, 250])),
              RND.choice(["Прифатено"] * 6 + ["Условно прифатено", "Одбиено"])] for x in dates(30, *P)]
    dr.sheet(IFS + "01_Регистри/NAB_DOB_OSLPRO/Регистар - записник за прием на роба", {"прием на роба": recv})
    ocena = [["Датум", "Добавувач", "Вкупно", "Следна оценка"]]
    for i, s in enumerate(SUPPLIERS):
        last = d(-RND.randint(30, 330))
        ocena.append([fmt(last), s, str(RND.choice([68, 74, 81, 86, 90, 93])),
                      fmt(d(-12) if i == 2 else last + dt.timedelta(days=365))])
    prof = [["Добавувач", "Статус", "Сертификати", "Рок на важност"]]
    for i, s in enumerate(SUPPLIERS):
        prof.append([s, "Условно" if i == 5 else "Одобрен", RND.choice(["GlobalG.A.P.", "IFS Food", "ISO 22000", "—"]),
                     fmt(d(20) if i == 1 else d(RND.randint(60, 500)))])
    dr.sheet(IFS + "01_Регистри/NAB_DOB_OSLPRO/Интегриран - електронски регистар на добавувачи", {
        "Suppliers_OCENA": ocena,
        "Reevaluation": table(["Датум", "Добавувач", "Оценка", "Одлука"], 6, *P),
        "Supplier_Profile": prof})
    # I4: анализи
    dr.sheet(IFS + "04_2026_Analizi/Регистар на Анализи", {
        t: table(["Датум на земање", "Примерок", "Параметар", "Резултат", "Лабораторија"], n, *P)
        for t, n in (("САЛАТИ И СУРОВИНИ", 14), ("Swab_Тестови", 10), ("Вода_Бунари", 8), ("Анализи_Хлор", 12),
                     ("Почва", 3), ("Вода_Пакување", 6))})
    dr.xlsx(IFS + "01_Регистри/NCR_Otpovikuvanje/РЕГИСТАР НА НЕУСОГЛАСЕНОСТ; ЖАЛБИ И ОТПОВИКУВАЊА.xlsx",
            {"Log": table(["Датум", "Вид", "Опис", "Одговорен", "Корективна мерка", "Статус"], 12, *P)})
    dr.sheet(IFS + "01_Регистри/РЕГ_Oдлуки за ослободувзње на производ",
             {"Sheet1": table(["Датум", "Производ", "Лот", "Одлука", "Одобрил"], 25, *P)})
    nc = REC + "06_NON_CONFORMITY_CAPA/04_Records/"
    dr.xlsx(nc + "РЕГИСТАР НА ЗАПИСНИ ЗА НЕУСОГЛАСЕНОСТ; ДЕВИЈАЦИИ; ЖАЛБИ И ООТПОВИКУВАЊЕ.xlsx",
            {"Universal_Log": table(["Датум", "Вид", "Опис", "Одговорен", "Статус"], 9, *P)})
    dr.xlsx(nc + "РЕГИСТАР НА ЗАПИСНИЦИ ЗА ДЕВИЈАЦИИ.xlsx",
            {"Deviation Record": table(["Датум", "Девијација", "Производ", "Мерка", "Одговорен"], 7, *P)})
    simple = {
        REC + "02_PRP_GMP/Hygiene/04_Records/EL- HIG-PAK-003 -Дневна евиденција за чистење на машини и работни "
              "простории.xlsx": ["Датум", "Машина", "Простор", "Извршил", "Контролирал"],
        REC + "02_PRP_GMP/Hygiene/04_Records/EL-HIG-GAR-004 -Евиденција за одржување хигиена во заеднички "
              "простории.xlsx": ["Датум", "Простор", "Состојба", "Извршил"],
        REC + "02_PRP_GMP/Hygiene/04_Records/EL-HIG-ZKN-002 - Евиденција на здравствени книшки и отстранување од "
              "работа заради здравствени причини.xlsx": ["Датум", "Вработен", "Важи до", "Проверил"],
        REC + "02_PRP_GMP/Hygiene/04_Records/EL-HIG-ZOP-001 - Евиденција за лична хигиена и користење на заштитна "
              "опрема.xlsx": ["Датум", "Смена", "Состојба", "Проверил"],
        REC + "02_PRP_GMP/Maintenance_Calibration/05_Registers/REG-I-COP-013 -РЕГИСТАР НА КОНТРОЛА НА ЧИСТЕЊЕ НА "
              "ОПРЕМА.xlsx": ["Датум", "Опрема", "Резултат", "Контролирал"],
        REC + "02_PRP_GMP/Packaging/04_Records/ЕL-PAK-SRE-008 - виденција на средства за пакување.xlsx":
            ["Датум", "Производ", "Количина", "Добавувач", "Извршил"],
        REC + "02_PRP_GMP/Storage_Transport/04_Records/EL-CON-TRD-002-ЕЛ - ТРАНСПОРТ И ДИСТРИБУЦИЈА.xlsx":
            ["Датум", "Возило", "Температура", "Состојба", "Проверил"],
        REC + "02_PRP_GMP/Storage_Transport/04_Records/EL-PAK-CCT-004 - ЕЛ - ККТ СКЛАДИРАЊЕ.xlsx":
            ["Датум", "Простор", "Температура", "Проверил"],
        REC + "02_PRP_GMP/Storage_Transport/04_Records/EL-PAK-DIS-010 - Евиденциска листа за дистрибуција.xlsx":
            ["Датум", "Купувач", "Производ", "Лот", "Количина"],
        REC + "02_PRP_GMP/Storage_Transport/04_Records/EL-PAK-SKL-009 -ЕВИДЕНЦИСКА ЛИСТА ПРИ СКЛАДИРАЊЕ "
              "(ТЕМПЕРАТУРА).xlsx": ["Датум", "Простор", "Температура", "Проверил"],
        REC + "04_PRODUCTION_CONTROL/Production_Control/04_Records/EL-KOL-002 - ЕВИДЕНЦИСКА ЛИСТА ЗА ПРОВЕРКА НА "
              "КОЛИЧИНИ.xlsx": ["Датум", "Производ", "Лот", "Количина", "Проверил"],
        REC + "04_PRODUCTION_CONTROL/Production_Control/04_Records/EL-PAK-DRR-012 - ДНЕВЕН РАСПОРЕД ЗА РАБОТА.xlsx":
            ["Датум", "Смена", "Производ", "Одговорен"],
        REC + "04_PRODUCTION_CONTROL/Production_Control/04_Records/EL-PAK-GOP-007 -Интерна испратница за готови "
              "производи.xlsx": ["Датум", "Производ", "Лот", "Количина", "Издал"],
        REC + "04_PRODUCTION_CONTROL/Production_Control/04_Records/EL-PAK-PRP-001 -ЕВИДЕНЦИСКА ЛИСТА ЗА КОНТРОЛНИ "
              "ТОЧКИ PRPOPRP.xlsx": ["Датум", "Контролна точка", "Резултат", "Контролирал"],
        REC + "04_PRODUCTION_CONTROL/Production_Control/04_Records/EL-PAK-SUR-001 -Интерна испратница на суровини - "
              "зеленчук.xlsx": ["Датум", "Суровина", "Лот", "Количина", "Издал"],
        REC + "06_NON_CONFORMITY_CAPA/04_Records/EL-PAK-DEV-006 - Евиденциска листа за отстапки, девијации и "
              "корективни мерки.xlsx": ["Датум", "Отстапка", "Корективна мерка", "Одговорен", "Статус"],
    }
    for path, header in simple.items():
        dr.xlsx(path, {"Sheet1": table(header, RND.randint(12, 30), *P)})
    pc = REC + "04_PRODUCTION_CONTROL/Production_Control/04_Records/"
    dr.xlsx(pc + "EL-I-ZAL-020 -ЕВИДЕНЦИЈА ЗА СЛЕДЕЊЕ НА ЗАЛИХИ- САЛАТИ (1).xlsx", {
        "евиденција з повлечени производ": table(["Датум", "Производ", "Лот", "Количина", "Причина"], 4, *P),
        "евиденција за следење залигхи": table(["Датум", "Производ", "Количина", "Проверил"], 20, *P)})
    dr.xlsx(REC + "08_AUDITS_MANAGEMENT/02_Internal Audit/04_Records/ФИНАЛНО - РЕГИСТАР ЗА СОСТАНОЦИ.xlsx", {
        t: table(["Датум", "Тема", "Присутни", "Заклучоци"], 5, *P) for t in ("HACCP_INPUT", "IA_INPUT", "MR_INPUT")})

    # GlobalG.A.P.
    for p in (GG + "Евиденција/", GG + "Регистри/", GGI):
        dr.xlsx(p + G1, {"ЕВИДЕНЦИЈА НА ОДРЖУВАЕЕР И ДЕЗИ": table(["Датум", "Опрема", "Средство", "Извршил"], 10, *P),
                         "CAPA _Log": table(["Датум", "Неусогласеност", "Корективна мерка", "Одговорен", "Статус"],
                                            4, *P)})
        dr.xlsx(p + "ПРЕСМЕТКИ ЗА ЗАШТИТА -PPP.xlsx", ppp_tabs())
    daily = table(["Датум", "Сектор", "Состојба", "Проверил"], 40, *P)
    for path in (GG + "Евиденција/ДНЕВНА ПРОВЕРКА НА ОРАНЖЕРИИ.xlsx",
                 GG + "Регистри/EL-GG-DNE-PRO -001 - ДНЕВНА ПРОВЕРКА НА ОРАНЖЕРИИ.xlsx",
                 GGI + "ДНЕВНА ПРОВЕРКА НА ОРАНЖЕРИИ.xlsx"):
        dr.xlsx(path, {"Дневна проверка": daily})
    maint = table(["Датум", "Опрема", "Активност", "Извршил"], 12, *P)
    for path in (GG + "Евиденција/МЕСЕЧНО ОДРЖУВАЊЕ НА ОПРЕМА.xlsx",
                 GG + "Регистри/ЕL - GG- ODR-OPR -MES-001 -МЕСЕЧНО ОДРЖУВАЊЕ НА ОПРЕМА И МЕХАНУЗАЦИЈА xlsx.xlsx",
                 GGI + "МЕСЕЧНО ОДРЖУВАЊЕ НА ОПРЕМА.xlsx"):
        dr.xlsx(path, {"Одржување опрема - детално": maint})
    dr.xlsx(GG + "Регистри/EL-GG-VRE-MKL-003 -ЕВИДЕНЦИЈА НА ВРЕМЕНСКИ УСЛОВИ .xlsx", {
        m: table(["Датум", "Температура", "Врнежи (mm)", "Ветер"], 8, *P) for m in ("Октомври", "Ноември")})
    dr.xlsx(GG + "Регистри/Odrzuvanje_Dezinfekcija_Sealki.xlsx",
            {"Одржување и дезинфекција": table(["Датум", "Сеалка", "Средство", "Извршил"], 6, *P)})
    dr.xlsx(GG + "Евиденција/ЕВИДЕНЦИСКИ ЛИСТИ - ГЛОБАЛ ГАП.xlsx", g6_tabs())
    dr.xlsx(GG + "Евиденција/Листа на препарати.xlsx", {"Sheet1": [
        ["Products", "АКТИВНА СУПСТАНВА", "РЕГИСТРИРАНО ВО МКД /ЕУ"],
        ["Препарат А", "Азоксистробин", "ДА"], ["Препарат Б", "Делтаметрин", "ДА"],
        ["Препарат В", "Бакар хидроксид", "ДА"], ["Препарат Г", "Спиносад", "ДА"]]})
    dr.ids["pcs"] = dr.xlsx(CHECK + "Интерна проверка Глобал ГАП 2026.xlsx", {"P&Cs": pcs_rows()})
    dr.xlsx(CHECK + "Интерна проверка ГРАСП 2026.xlsx", {"P&amp;Cs": pcs_rows()[:6]})


def g6_tabs() -> dict:
    """Евиденциски листи за GlobalG.A.P. (сезона од август): берба, садење, заштита, продажба..."""
    y0 = YEAR if TODAY.month >= 8 else YEAR - 1
    harvest, sales, plant, prot, irr, soil, fert = ([] for _ in range(7))
    for i, sector in enumerate(("С1", "С2", "С3")):
        crop = CROPS[i]
        start = dt.date(y0, 8, 10 + i * 3)
        plant.append([fmt(start), "М1" if i < 2 else "М2", sector, crop])
        soil.append([fmt(start - dt.timedelta(days=6)), "М1" if i < 2 else "М2", sector, crop, "Орање и фрезање"])
        fert.append([fmt(start + dt.timedelta(days=12)), "М1" if i < 2 else "М2", sector, crop, "NPK 15-15-15",
                     "25 kg"])
        t = start + dt.timedelta(days=20)
        prot.append([fmt(t), "М1" if i < 2 else "М2", sector, crop, "Препарат Б", "Делтаметрин", "7"])
        for k in range(4):
            h = start + dt.timedelta(days=30 + k * 14)
            if h >= TODAY:
                break
            lot = f"L{sector[1]}{k + 1:02d}"
            harvest.append([fmt(h), lot, "М1" if i < 2 else "М2", sector, "ДА" if (i, k) != (1, 2) else "НЕ"])
            sales.append([fmt(h + dt.timedelta(days=1)), lot, RND.choice(["Маркет Еден", "Супер Маркет 2", "Хорека"])])
        for k in range(6):
            w = start + dt.timedelta(days=5 + k * 12)
            if w < TODAY:
                irr.append([fmt(w), "М1" if i < 2 else "М2", sector, f"{RND.uniform(8, 16):.1f}".replace(".", ",")])
    H = ["Датум", "Модул", "Сектор", "Култура"]
    return {
        "ЗАПИС ЗА ОТКОС": [["Датум на берба", "Лот", "Модул", "Сектор", "Температура ≤4°C (ДА/НЕ)"]] + harvest,
        "Подготвка на почва": [H + ["Активност"]] + soil,
        "Садење": [H[:3] + ["Култура (рукола/спанаќ/радичио)"]] + plant,
        "Прихрана": [H + ["Ѓубриво", "Количина"]] + fert,
        "заштита": [H + ["Препарат", "Активна материја", "Каренца (денови)"]] + prot,
        "Наводнување": [H[:3] + ["Количина вода (m3)"]] + irr,
        "ЗАПИС - Продажба": [["Датум на испорака", "Лот", "Купувач"]] + sales,
    }


def ppp_tabs() -> dict:
    y0 = YEAR if TODAY.month >= 8 else YEAR - 1
    obs = [["Датум", "Култура", "сектор", "Достигнат праг (Да/Не)"]]
    dec = [["Датум", "Култура", "сектор", "Применет PPP (производ)", "Каренца (денови)", "Датум на апликација"]]
    for i, sector in enumerate(("С1", "С2", "С3")):
        t = dt.date(y0, 8, 10 + i * 3) + dt.timedelta(days=20)
        obs.append([fmt(t - dt.timedelta(days=2)), CROPS[i], sector, "Да"])
        dec.append([fmt(t), CROPS[i], sector, "Препарат Б", "7", fmt(t)])
    return {"Набљудување": obs, "PPP Одлука": dec}


# ------------------------------------------------------------------ полнење преку апликацијата
def say(msg: str) -> None:
    print(f"· {msg}", flush=True)


def ok(r, what: str, codes=(200, 302)):
    if r.status_code not in codes:
        body = r.get_data(as_text=True)
        raise SystemExit(f"{what}: {r.status_code}\n{body[:3000]}")
    return r


def flashes(r) -> str:
    import re
    html = r.get_data(as_text=True)
    return " | ".join(re.sub(r"<[^>]+>", "", m).strip() for m in re.findall(r'class="flash[^"]*"[^>]*>(.*?)</', html, re.S))


def reset_db() -> None:
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")


def make_app(google):
    import app.google as G

    def _status(config):
        return {"configured": True, "email": "ilios-discovery@ilios-standardi.iam.gserviceaccount.com",
                "source": "Secret File", "error": None}
    G.credentials_status.__code__ = _status.__code__
    from app import create_app
    from app.bootstrap import bootstrap
    application = create_app({
        "TESTING": True, "DISCOVERY_SYNC": True, "GOOGLE_CLIENT_FACTORY": lambda: google,
        "ADMIN_EMAIL": ADMIN_EMAIL, "ADMIN_INITIAL_PASSWORD": ADMIN_INITIAL, "ADMIN_FULL_NAME": "Марија Николовска",
        "COOKIE_SECURE": "false",
    })
    bootstrap(application.config)
    return application


def sql(app, q, *a):
    from app import db
    with app.app_context():
        try:
            return db.fetch_all(q, a)
        finally:
            db.close_conn()


def sql_exec(app, q, *a):
    from app import db
    with app.app_context():
        try:
            with db.tx():
                db.execute(q, a)
        finally:
            db.close_conn()


def id_from(r) -> int:
    return int(r.headers["Location"].rstrip("/").split("/")[-1].split("?")[0])


USERS = [
    ("Горан Трајковски", "goran.trajkovski@ilios.mk", ["management"], "Раководство", "Управител"),
    ("Елена Стојановска", "elena.stojanovska@ilios.mk", ["quality_manager"], "Квалитет", "Quality Manager"),
    ("Ивана Петрова", "ivana.petrova@ilios.mk", ["document_controller"], "Квалитет", "Контролор на документи"),
    ("Дејан Ристовски", "dejan.ristovski@ilios.mk", ["department_responsible"], "Магацин и прием",
     "Раководител на магацин"),
    ("Сашко Илиевски", "sasko.ilievski@ilios.mk", ["operator"], "Пакување", "Оператор"),
    ("Надворешен ревизор", "revizor@ilios.mk", ["auditor"], "Надворешни", "Ревизор"),
]


def main() -> None:
    reset_db()
    drive = build_drive()
    google, ids = drive.g, drive.ids
    app = make_app(google)
    c = app.test_client()

    # --- најава и лозинка
    r = login(c, ADMIN_EMAIL, ADMIN_INITIAL)
    ok(post(c, "/password", {"current_password": ADMIN_INITIAL, "new_password": ADMIN_PASSWORD,
                             "new_password_repeat": ADMIN_PASSWORD}, page="/password"), "лозинка")
    say("најава")

    # --- корисници
    uid = {"admin": sql(app, "SELECT id FROM users WHERE email = %s", ADMIN_EMAIL)[0]["id"]}
    for name, email, roles, dept, job in USERS:
        temp = "Privremena-Lozinka-2026"
        r = ok(post(c, "/admin/users/new", {"full_name": name, "email": email, "roles": roles, "department": dept,
                                            "job_title": job, "password": temp}, page="/admin/users/new"),
               f"корисник {name}")
        uid[roles[0]] = sql(app, "SELECT id FROM users WHERE email = %s", email)[0]["id"]
        if roles[0] != "auditor":                      # првата најава и нова лозинка (статус „Активен“)
            other = app.test_client()
            login(other, email, temp)
            post(other, "/password", {"current_password": temp, "new_password": "Demo-Lozinka-Korisnik-1",
                                      "new_password_repeat": "Demo-Lozinka-Korisnik-1"}, page="/password")
    for user, area, std in ((uid["quality_manager"], "Систем за квалитет и безбедност на храна", "ifs"),
                            (uid["department_responsible"], "Магацин и прием на суровини", "ifs"),
                            (uid["operator"], "Пакување", "ifs"),
                            (uid["management"], "Оранжерии", "globalgap")):
        ok(post(c, f"/admin/users/{user}/responsibilities", {"area": area, "standard": std,
                                                              "valid_from": f"{YEAR}-01-01"},
                page=f"/admin/users/{user}"), "одговорност")
    say(f"корисници: {len(uid)}")

    # --- поставки и Discovery
    ok(post(c, "/admin/settings", {
        "root_folder": f"https://drive.google.com/drive/folders/{drive.root}?usp=sharing",
        "master_mapping": ids["mm"], "sheet_title": "", "header_row": "", "code_regex": "",
        "max_items": "20000", "max_depth": "30", "register_profile_limit": "200", "max_excel_mb": "15",
    }, page="/admin/settings"), "поставки")
    r = ok(post(c, "/integration/run", page="/integration/"), "discovery")
    run_id = id_from(r)
    ok(post(c, f"/integration/runs/{run_id}/approve", {"note": "Прегледано со Quality Manager", "confirm": "yes"},
            page=f"/integration/runs/{run_id}"), "потврда discovery")
    say(f"discovery {run_id}")

    # --- документи
    import re
    page = c.get("/documents/import").get_data(as_text=True)
    keys = re.findall(r'name="row" value="([^"]+)"', page)
    r = ok(post(c, "/documents/import", {"row": keys}, page="/documents/import", follow_redirects=True), "преземање")
    say("преземање: " + flashes(r))
    r = ok(post(c, "/documents/freeze-pending", page="/documents/", follow_redirects=True), "копии")
    say("копии: " + flashes(r))
    docs = {x["original_code"]: x for x in sql(app, "SELECT * FROM documents")}

    def new_version(code, file_key, label, change, summary):
        doc = docs[code]
        r = ok(post(c, f"/documents/{doc['id']}/versions", {
            "drive": f"https://drive.google.com/file/d/{ids[file_key]}/view?usp=sharing", "version_label": label,
            "change_type": change, "summary": summary}, page=f"/documents/{doc['id']}", follow_redirects=True),
            f"верзија {code}")
        say(f"{code} {label}: " + flashes(r))
        return sql(app, "SELECT max(id) AS id FROM document_versions WHERE document_id = %s", doc["id"])[0]["id"]

    v = new_version("PR-04", "PR-04 v04", "04", "replacement", "Нов распоред на чистење по интерната проверка")
    ok(post(c, f"/documents/versions/{v}/submit", page=f"/documents/{docs['PR-04']['id']}"), "поднеси PR-04")
    r = ok(post(c, f"/documents/versions/{v}/approve", {"confirm": "yes"}, page=f"/documents/{docs['PR-04']['id']}",
                follow_redirects=True), "одобри PR-04")
    say("PR-04: " + flashes(r))
    v = new_version("PR-09", "PR-09 v03", "03", "replacement", "Нови критериуми за оценување на добавувачите")
    ok(post(c, f"/documents/versions/{v}/submit", page=f"/documents/{docs['PR-09']['id']}"), "поднеси PR-09")
    r = ok(post(c, f"/documents/{docs['PR-11']['id']}/withdraw", {"reason": "Заменета со PR-10 HACCP план",
                                                                  "confirm": "yes"},
                page=f"/documents/{docs['PR-11']['id']}", follow_redirects=True), "повлекување")
    say("PR-11: " + flashes(r))

    # --- регистри: почетен каталог од предлогот за Фаза 3 и Фаза 9
    from app import db, gg
    from app import registers as R
    with app.app_context():
        res = R.seed(None) + R.seed(None, gg.SEED)
        db.close_conn()
    say("каталог: " + ", ".join(f"{x['name'][:12]}={x['result']}" for x in res))
    # Колоната за датум ја потврдува администраторот: „Датум“ каде е нејасно (како по проверка со QM).
    regs = sql(app, """SELECT r.*, (SELECT count(*) FROM register_sources s WHERE s.register_id = r.id) AS n_src
                         FROM registers r ORDER BY id""")
    for reg in regs:
        if reg["n_src"] and (reg["mode"] == "external" or not reg["date_column"]):
            date_col = {"I1 Регистар за набавки": "Датум", "I3 Интегриран регистар на добавувачи": "Датум",
                        "G4 Пресметки за заштита - PPP": "Датум", "I30 Регистар на записници за девијации": "Датум",
                        "I12 Здравствени книшки и отстранување од работа": "Датум"}.get(reg["name"], "Датум")
            if reg["name"].startswith(("G7", "GG контролни", "GRASP")):
                date_col = ""
            data = {"name": reg["name"], "standard": reg["standard"], "mode": "sync", "date_column": date_col,
                    "status_column": reg["status_column"] or "", "responsible_column": reg["responsible_column"] or "",
                    "closed_column": reg["closed_column"] or "", "note": ""}
            if reg["restricted"]:
                data["restricted"] = "on"
            ok(post(c, f"/registers/{reg['id']}/edit", data, page=f"/registers/{reg['id']}/edit"), f"рег {reg['name']}")
    prof = sql(app, "SELECT drive_file_id FROM register_sources WHERE sheet_title = 'Suppliers_OCENA'")[0]["drive_file_id"]
    with app.app_context():
        rid = R.save_register({"name": "I3 Профил на добавувачи", "standard": "ifs", "mode": "sync",
                               "date_column": ""}, None)
        R.add_source(rid, prof, "Supplier_Profile", "1", google)
        res = R.sync(None, google, limit=None, budget_s=None)
        db.close_conn()
    say(f"синхронизација: {res}")
    sql_exec(app, "UPDATE registers SET capa_view = true WHERE name ~ '^(I5|I29|I30|I31|G1 CAPA)'")
    sql_exec(app, "UPDATE registers SET closed_column = 'Статус', status_column = 'Статус' "
                  "WHERE name ~ '^(I5|I29|I31|G1 CAPA)'")
    by_name = {r["name"]: r["id"] for r in sql(app, "SELECT id, name FROM registers")}

    # --- набавки и добавувачи
    ok(post(c, "/purchasing/registers", {"purchases": by_name["I1 Регистар за набавки"],
                                         "receipts": by_name["I2 Регистар - записник за прием на роба"],
                                         "suppliers": by_name["I3 Интегриран регистар на добавувачи"],
                                         "profiles": by_name["I3 Профил на добавувачи"]}, page="/purchasing/"),
       "набавки")
    say("набавки")

    # --- регистар префрлен во апликацијата (Фаза 10)
    reg = by_name["I11 Одржување хигиена во заеднички простории"]
    cols = ["Датум", "Простор", "Состојба", "Извршил"]
    data = {"col": cols, "note": "Договорено со QM: од денес се води во апликацијата", "confirm": "yes",
            "req_1": "on", "kind_1": "date", "kind_2": "text", "kind_3": "text", "kind_4": "text"}
    r = ok(post(c, f"/registers/{reg}/move", data, page=f"/registers/{reg}/move", follow_redirects=True), "префрлање")
    say("префрлање: " + flashes(r))
    for k in range(4):
        vals = {"c1": d(-k).isoformat(), "c2": SPACES[k], "c3": "Во ред", "c4": STAFF[k]}
        ok(post(c, f"/registers/{reg}/records/new", vals, page=f"/registers/{reg}/records/new"), "запис")

    # --- регистри во апликацијата за „+ Задача“
    def app_register(name, date_col, cols):
        r = ok(post(c, "/registers/new", {"name": name, "standard": "ifs", "mode": "app", "date_column": date_col},
                    page="/registers/new"), name)
        rid = id_from(r)
        for col in cols:
            ok(post(c, f"/registers/{rid}/columns", col, page=f"/registers/{rid}"), f"колона {col['name']}")
        return rid

    po = app_register("Налози за набавка", "Датум на налог", [
        {"name": "Датум на налог", "kind": "date", "required": "on"},
        {"name": "Добавувач", "kind": "text", "required": "on"},
        {"name": "Производ", "kind": "text"}, {"name": "Количина", "kind": "number"}])
    tr = app_register("Регистар на обуки", "Датум на обука", [
        {"name": "Датум на обука", "kind": "date", "required": "on"}, {"name": "Тема", "kind": "text", "required": "on"},
        {"name": "Предавач", "kind": "text"}, {"name": "Број на учесници", "kind": "number"}])
    ia = app_register("Интерни ревизии", "Датум", [
        {"name": "Датум", "kind": "date", "required": "on"}, {"name": "Подрачје", "kind": "text", "required": "on"},
        {"name": "Ревизор", "kind": "text"}])
    ok(post(c, "/work/settings", {"purchase_order": str(po), "training": str(tr), "internal_audit": str(ia)},
            page="/work/settings"), "поставки задачи")

    # --- календар и активности
    ok(post(c, "/calendar/propose", page="/calendar/definitions"), "предлог активности")
    defs = sql(app, "SELECT * FROM activity_definitions ORDER BY id")
    resp = [uid["admin"], uid["quality_manager"], uid["department_responsible"], uid["operator"],
            uid["document_controller"]]
    for i, df in enumerate(defs):
        if df["periodicity"] in (None, "event") and i % 2:
            continue
        ok(post(c, f"/calendar/definitions/{df['id']}/confirm", {
            "responsible_user_id": str(resp[i % len(resp)]), "anchor_date": d(-75).isoformat()},
            page="/calendar/definitions"), f"дефиниција {df['id']}")
    say(f"активности: {len(defs)}")
    tasks = sql(app, "SELECT id FROM activity_tasks WHERE status = 'open' ORDER BY due_on, id LIMIT 3")
    for t in tasks[:2]:
        ok(post(c, f"/tasks/{t['id']}", {"evidence_kind": "link",
                                         "evidence_link": "https://drive.google.com/file/d/demo/view"},
                page=f"/tasks/{t['id']}"), "задача")

    # --- „+ Задача“: налози и задачи
    def new(kind, data, files=None):
        payload = dict(data)
        if files:
            payload["files"] = [(io.BytesIO(pdf_bytes("Прилог", name, "—", "Прилог")), name) for name in files]
        r = ok(post(c, f"/work/new/{kind}", payload, page=f"/work/new/{kind}"), f"задача {kind}")
        return id_from(r)

    w1 = new("purchase_order", {"urgency": "urgent", "c1": TODAY.isoformat(), "c2": "Агро Лаб ДООЕЛ",
                                "c3": "Ѓубриво NPK 15-15-15", "c4": "25", "note": "Итно за прихрана во С2",
                                "assignee": str(uid["admin"])}, ["ponuda-agro-lab.pdf"])
    w2 = new("purchase_order", {"urgency": "regular", "due_on": d(9).isoformat(), "c1": TODAY.isoformat(),
                                "c2": "Пакомак ДООЕЛ", "c3": "Кеси за пакување 150 g", "c4": "5000",
                                "assignee": str(uid["department_responsible"])})
    w3 = new("purchase_order", {"urgency": "regular", "due_on": d(3).isoformat(), "c1": d(-6).isoformat(),
                                "c2": "Хигиена Про ДОО", "c3": "Средство за дезинфекција", "c4": "40",
                                "assignee": str(uid["admin"])})
    w4 = new("training", {"urgency": "regular", "due_on": d(6).isoformat(), "c1": d(6).isoformat(),
                          "c2": "Лична хигиена и HACCP", "c3": "Елена Стојановска", "c4": "18",
                          "assignee": str(uid["quality_manager"])})
    w5 = new("training", {"urgency": "regular", "due_on": d(1).isoformat(), "c1": d(-2).isoformat(),
                          "c2": "Управување со алергени", "c3": "Елена Стојановска", "c4": "12",
                          "assignee": str(uid["quality_manager"])}, ["lista-na-prisutni.pdf", "prezentacija.pdf"])
    w6 = new("internal_audit", {"urgency": "regular", "due_on": d(14).isoformat(), "c1": d(-1).isoformat(),
                                "c2": "Магацин и прием", "c3": "Ивана Петрова", "assignee": str(uid["document_controller"]),
                                "next_title_1": "Нова ознака на палетите во магацинот",
                                "next_user_1": str(uid["department_responsible"]), "next_due_1": d(10).isoformat(),
                                "next_title_2": "Ажурирање на F-07 Записник за прием",
                                "next_user_2": str(uid["document_controller"]), "next_due_2": d(20).isoformat()},
             ["izvestaj-ir-magacin.pdf"])
    act = sql(app, "SELECT id FROM activity_definitions WHERE is_active ORDER BY id LIMIT 1")
    w7 = new("task", {"urgency": "urgent", "definition": str(act[0]["id"]) if act else "",
                      "title": "" if act else "Проверка на ладилниците", "assignee": str(uid["admin"])})
    w8 = new("task", {"urgency": "regular", "due_on": d(2).isoformat(), "title": "Калибрација на вага 1",
                      "assignee": str(uid["department_responsible"])})
    w9 = new("task", {"urgency": "regular", "due_on": d(4).isoformat(), "title": "Подготовка на документи за IFS аудит",
                      "assignee": str(uid["admin"])})

    def status(wid, st, **extra):
        ok(post(c, f"/work/{wid}/status", {"status": st, **extra}, page=f"/work/{wid}"), f"статус {wid}")

    status(w3, "in_progress")
    status(w2, "postponed", note="Добавувачот доцни со испорака", due_on=d(12).isoformat())
    status(w5, "closed", note="Обуката е одржана, листата е прикачена")
    status(w8, "in_progress")
    # Две задачи со минат рок (за таблата „задоцнети“): рокот е поставен назад само во демо базата.
    sql_exec(app, "ALTER TABLE work_items DISABLE TRIGGER USER")
    sql_exec(app, "UPDATE work_items SET due_on = %s, created_at = created_at - interval '9 days' WHERE id = %s",
             d(-3), w8)
    sql_exec(app, "UPDATE work_items SET due_on = %s, created_at = created_at - interval '12 days' WHERE id = %s",
             d(-1), w4)
    sql_exec(app, "ALTER TABLE work_items ENABLE TRIGGER USER")
    say(f"задачи: {[w1, w2, w3, w4, w5, w6, w7, w8, w9]}")

    # --- лабораторија
    def criterion(parameter, unit, lo, hi, category, note):
        ok(post(c, "/laboratory/criteria", {"parameter": parameter, "unit": unit, "min_value": lo, "max_value": hi,
                                            "category": category, "source_note": note}, page="/laboratory/criteria"),
           f"критериум {parameter}")
        cid = sql(app, "SELECT max(id) AS id FROM lab_criteria")[0]["id"]
        ok(post(c, f"/laboratory/criteria/{cid}/approve", page="/laboratory/criteria"), "одобри критериум")

    criterion("Нитрати", "mg/l", "", "50", "water", "Правилник за безбедност на вода за пиење")
    criterion("pH", "", "6,5", "9,5", "water", "Правилник за безбедност на вода за пиење")
    criterion("E. coli", "cfu/100 ml", "", "0", "water", "Правилник за безбедност на вода за пиење")
    criterion("Нитрати", "mg/kg", "", "4500", "final_product", "Регулатива (ЕУ) 2023/915, рукола")
    criterion("Listeria monocytogenes", "cfu/g", "", "100", "microbiology", "Регулатива (ЕС) 2073/2005")
    criterion("Вкупни аеробни бактерии", "cfu/cm²", "", "100", "swab", "Интерна спецификација PR-04")

    def analysis(category, subject, sampled, lab, no, results, confirm=True):
        r = ok(post(c, "/laboratory/new", {"category": category, "subject": subject, "sampled_on": sampled.isoformat(),
                                           "analysed_on": (sampled + dt.timedelta(days=3)).isoformat(),
                                           "laboratory": lab, "report_no": no}, page="/laboratory/new"), "анализа")
        aid = id_from(r)
        for parameter, val, unit in results:
            ok(post(c, f"/laboratory/{aid}/results", {"parameter": parameter, "value_text": val, "unit": unit},
                    page=f"/laboratory/{aid}"), "резултат")
        if confirm:
            ok(post(c, f"/laboratory/{aid}/confirm", page=f"/laboratory/{aid}"), "потврди анализа")
        return aid

    nitr = [31, 28, 34, 39, 42, 47, 53, 44, 38, 35, 33]
    for m, val in enumerate(nitr, start=1):
        day = dt.date(YEAR, m, 6)
        if day >= TODAY:
            break
        analysis("water", "Бунар 1", day, "Акредитирана лабораторија А", f"ВД-{YEAR % 100}-{m:03d}",
                 [("Нитрати", str(val), "mg/l"), ("pH", f"{RND.uniform(7.0, 7.8):.1f}".replace(".", ","), ""),
                  ("E. coli", "0", "cfu/100 ml")])
    for q, day in enumerate((dt.date(YEAR, 3, 18), dt.date(YEAR, 6, 17), dt.date(YEAR, 9, 16)), start=1):
        analysis("final_product", "Рукола 150 g", day, "Акредитирана лабораторија Б", f"ФП-{YEAR % 100}-{q:03d}",
                 [("Нитрати", str(RND.choice([2900, 3400, 3800])), "mg/kg"),
                  ("Listeria monocytogenes", "<10", "cfu/g")])
        analysis("swab", "Машина за пакување", day + dt.timedelta(days=7), "Интерна лабораторија",
                 f"БР-{YEAR % 100}-{q:03d}", [("Вкупни аеробни бактерии", str(RND.choice([12, 35, 140])), "cfu/cm²")])
    analysis("soil", "Парцела С1", dt.date(YEAR, 4, 2), "Земјоделски институт", f"ПО-{YEAR % 100}-001",
             [("pH", "6,8", ""), ("Органска материја", "2,9", "%"), ("Фосфор", "18", "mg/100 g")])
    analysis("water", "Бунар 2", d(-4), "Акредитирана лабораторија А", f"ВД-{YEAR % 100}-099",
             [("Нитрати", "36", "mg/l"), ("pH", "7,4", "")], confirm=False)
    say("лабораторија")

    # --- интерни проверки и CAPA
    r = ok(post(c, "/audits/checklists", {"name": f"GlobalG.A.P. IFA v6 Smart {YEAR}", "standard": "globalgap",
                                          "source": "xlsx", "drive": ids["pcs"]}, page="/audits/checklists"),
           "чек-листа")
    cid = id_from(r)
    ok(post(c, f"/audits/checklists/{cid}/approve", page=f"/audits/checklists/{cid}"), "одобри чек-листа")
    r = ok(post(c, "/audits/checklists", {"name": f"IFS Food v8 интерна проверка {YEAR}", "standard": "ifs",
                                          "source": "manual", "drive": ids["PR-08"], "items": "\n".join([
                                              "## Документација", "Дали процедурите се во сила и одобрени?",
                                              "Дали записите се чуваат согласно PR-01?", "",
                                              "## Хигиена", "Дали чек-листата за хигиена се пополнува дневно?",
                                              "Дали вработените носат заштитна опрема?", "",
                                              "## Прием", "Дали секој прием има записник F-07?",
                                              "Дали температурата при прием се мери и евидентира?"])},
                page="/audits/checklists"), "IFS чек-листа")
    cid_ifs = id_from(r)
    ok(post(c, f"/audits/checklists/{cid_ifs}/approve", page=f"/audits/checklists/{cid_ifs}"), "одобри IFS")
    plans = [(3, "internal_audit", "globalgap", "Оранжерии", cid, uid["document_controller"]),
             (6, "internal_audit", "ifs", "Магацин и прием", cid_ifs, uid["quality_manager"]),
             (11, "internal_audit", "ifs", "Пакување", cid_ifs, uid["document_controller"]),
             (TODAY.month + 1 if TODAY.month < 12 else 12, "internal_audit", "ifs", "Хигиена", cid_ifs,
              uid["quality_manager"])]
    audit_ids = []
    for month, kind, std, area, chk, auditor in plans:
        r = ok(post(c, "/audits/plan", {"year": str(YEAR), "month": str(month), "kind": kind, "standard": std,
                                        "area": area, "auditor": str(auditor), "checklist": str(chk)},
                    page="/audits/"), "план")
        audit_ids.append(id_from(r))
    # Одговори за првите три проверки, со наоди.
    for n, aid in enumerate(audit_ids[:3]):
        chk = plans[n][4]
        items = [x["id"] for x in sql(app, "SELECT id FROM audit_checklist_items WHERE checklist_id = %s ORDER BY seq",
                                      chk)]
        data = {}
        for j, item in enumerate(items):
            if (n, j) in ((0, 5), (1, 3), (2, 1)):
                data[f"r{item}"] = "NC"
                data[f"n{item}"] = {0: "Берба на С2 два дена пред истекот на каренцата",
                                    1: "Два приеми без записник F-07 во октомври",
                                    2: "Записите од хигиена не се чуваат на едно место"}[n]
                data[f"c{item}"] = "major" if n == 0 else "minor"
            else:
                data[f"r{item}"] = "C"
        ok(post(c, f"/audits/{aid}/answers", data, page=f"/audits/{aid}"), "одговори")
        if n < 2:
            r = ok(post(c, f"/audits/{aid}/complete", {"summary": "Проверката е завршена според планот."},
                        page=f"/audits/{aid}",
                        follow_redirects=True), "заврши")
            say(f"проверка {aid}: " + flashes(r))
    findings = sql(app, "SELECT id FROM audit_findings ORDER BY id")
    say(f"наоди: {len(findings)}")
    if findings:
        f0 = findings[0]["id"]
        r = ok(post(c, f"/audits/findings/{f0}", {"responsible": "Горан Трајковски", "due_date": d(20).isoformat(),
                                                  "evidence": "Лотот е задржан; каренцата се проверува пред секоја берба",
                                                  "nc_ref": f"I5-{YEAR % 100}-014"},
                    page=f"/audits/findings/{f0}", follow_redirects=True), "наод")
        say("наод: " + flashes(r))

    # --- GlobalG.A.P. парцели
    for loc, mod, sec, sub in (("Оранжерии Север", "М1", "С1", ""), ("Оранжерии Север", "М1", "С2", ""),
                               ("Оранжерии Југ", "М2", "С3", "")):
        ok(post(c, "/globalgap/plots", {"location": loc, "module": mod, "sector": sec, "subsector": sub},
                page="/globalgap/"), "парцела")
    say("GlobalG.A.P.")

    # --- KPI: цели за годината
    for code, target in (("K1", "95"), ("K11", "90")):
        post(c, "/kpi/target", {"code": code, "standard": "ifs", "year": str(YEAR), "target": target,
                                "direction": "min", "note": "Цел од прегледот на раководството"}, page="/kpi/")
    say("готово")
    return app, c, drive


if __name__ == "__main__":
    main()
