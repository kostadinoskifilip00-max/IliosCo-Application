"""Каталог на модули (главно мени, точка 9) и почетни дозволи по улога (точка 25).

Модулите што не се изградени се прикажуваат со ознака на фазата и не
нудат функционалност — апликацијата не се претставува како готова.
"""
from __future__ import annotations

from dataclasses import dataclass

ACTIONS = ("read", "create", "edit", "approve", "archive")
ACTION_LABELS = {
    "read": "Читање",
    "create": "Внесување",
    "edit": "Измена",
    "approve": "Одобрување",
    "archive": "Архивирање",
}

GROUPS = {
    "overview": "Преглед",
    "standards": "Стандарди",
    "documents": "Документи и регистри",
    "operations": "Оперативни процеси",
    "quality": "Квалитет",
    "analysis": "Анализа и аудит",
    "admin": "Администрација",
}


@dataclass(frozen=True)
class Module:
    code: str
    name: str
    phase: str
    group: str
    available: bool = False
    endpoint: str | None = None
    description: str = ""


MODULES: tuple[Module, ...] = (
    Module("dashboard", "Контролна табла", "1 (основно), 4 (целосно)", "overview", True, "dashboard.index",
           "Преглед на состојбата: во ФАЗА 1 само реални податоци од Discovery и статус на системот."),
    Module("ifs", "IFS Food v8", "2–8", "standards", description=(
        "Документација, барања, записи и подготовка за аудит според IFS Food v8. "
        "Поврзувањето со клаузули се прави само врз проверени податоци.")),
    Module("globalgap", "GlobalG.A.P.", "9", "standards", True, "globalgap.index", description=(
        "Производствени и контролни записи според реалниот опфат на сертификацијата.")),
    Module("document_control", "Контрола на документи", "2", "documents", True, "documents.index", description=(
        "Стабилен Document ID, верзии, одобрување, датум на стапување во сила и Архива А.")),
    Module("master_mapping", "Master Mapping", "2", "documents", True, "documents.master_mapping", description=(
        "Оперативна мапа само на активните документи, поврзана со оригиналите во Google Drive.")),
    Module("registers", "Регистри", "3", "documents", True, "registers.index", description=(
        "Постојните регистри (надворешни или синхронизирани од Drive) со филтри по години и извоз.")),
    # Без група: не е во менито, само дозвола (на пр. здравствени книшки).
    Module("registers_restricted", "Регистри со ограничен пристап", "3", "restricted", description=(
        "Право да се гледаат регистрите означени со ограничен пристап.")),
    Module("calendar", "Календар и активности", "4", "operations", True, "activities.calendar_view", description=(
        "Планирани активности генерирани од постојните процедури и планови.")),
    Module("tasks", "Центар за задачи", "4", "operations", True, "activities.task_center", description=(
        "Задачи што ги отвораат соодветниот документ, формулар и регистар.")),
    Module("work", "Налози и задачи", "10", "operations", True, "work.index", description=(
        "„+ Задача“: налог за набавки, обука, интерна ревизија и задачи од мастер-планот, со итност и статус.")),
    Module("purchasing", "Набавки и прием", "5", "operations", True, "purchasing.index", description=(
        "Барање за набавка и прием, поврзани со постојните регистри.")),
    Module("suppliers", "Добавувачи", "5", "operations", True, "purchasing.suppliers", description=(
        "Одобрени добавувачи, евалуација и реевалуација според постојните документи.")),
    Module("laboratory", "Лабораторија", "6", "operations", True, "lab.index", description=(
        "Лабораториски анализи, оригинални извештаи и AI предлози со човечка потврда.")),
    Module("audits", "Интерни контроли и аудити", "7", "quality", True, "audits.index", description=(
        "Планирање, контролни листи, наоди и докази.")),
    Module("capa", "Неусогласености и CAPA", "7", "quality", True, "audits.capa", description=(
        "Неусогласености, корективни и превентивни активности и проверка на ефективност.")),
    Module("kpi", "KPI и аналитика", "8", "analysis", True, "kpi.index", description=(
        "KPI пресметани само од реални записи, со методологија и извор.")),
    Module("annual_archive", "Годишна архива", "3", "analysis", True, "registers.archive", description=(
        "Затворени години по стандард, годишно затворање со проверки и одобрение.")),
    Module("audit_pack", "Audit Pack", "8", "analysis", True, "kpi.pack", description=(
        "Организиран пакет документи и записи за интерен или екстерен аудит.")),
    Module("discovery", "Интеграција (Discovery)", "1", "admin", True, "integration.index",
           "Поврзување со Google Drive, читање на Master Mapping и интеграциски извештај."),
    Module("users", "Корисници и одговорности", "1", "admin", True, "admin.users",
           "Корисници, улоги, одговорности и дозволи."),
    Module("audit_trail", "Audit Trail", "1", "admin", True, "admin.audit_list",
           "Целосна историја на активностите, со проверка на интегритет."),
    Module("settings", "Поставки и администрација", "1", "admin", True, "admin.settings",
           "Google Drive, Master Mapping и параметри на Discovery."),
)

MODULES_BY_CODE = {m.code: m for m in MODULES}

# Состојба на изградбата. Фазата е „изградена“ откако корисникот ќе ја одобри.
PHASE_STATE = {"1": "built", "2": "built", "3": "built", "4": "built", "5": "built", "6": "built", "7": "built",
               "8": "built", "9": "built", "10": "in_progress"}

OPERATIONAL = (
    "ifs", "globalgap", "document_control", "master_mapping", "registers", "calendar", "tasks", "work",
    "purchasing", "suppliers", "laboratory", "audits", "capa", "kpi", "annual_archive", "audit_pack",
)


def default_actions(role_code: str, module_code: str) -> set[str]:
    """Почетни дозволи. Администраторот потоа ги менува во апликацијата."""
    all_actions = set(ACTIONS)
    if role_code == "administrator":
        return all_actions
    if module_code == "registers_restricted" and role_code not in ("quality_manager",):
        return set()  # ограничен пристап: по основно само администратор и Quality Manager
    if role_code == "management":
        acts = {"read"}
        if module_code in ("discovery", "annual_archive", "document_control", "capa"):
            acts.add("approve")
        if module_code == "annual_archive":
            acts.add("archive")
        return acts
    if role_code == "quality_manager":
        if module_code in OPERATIONAL:
            # Годишното затворање го одобрува само раководството (одлука од 01.12.2026).
            # Затворањето неусогласеност/наод го одобрува раководството (ревизорот, Ф7, 02.12.2026).
            return {"read", "create", "edit"} if module_code in ("annual_archive", "capa") \
                else {"read", "create", "edit", "approve"}
        if module_code == "discovery":
            return {"read", "create", "approve"}
        return {"read"}  # dashboard, users, audit_trail, settings
    if role_code == "document_controller":
        if module_code == "calendar":
            return {"read", "approve"}  # потврдува дефиниции на активности (Боби, ФАЗА 4 прашање 12)
        if module_code in ("document_control", "master_mapping"):
            return {"read", "create", "edit", "approve"}
        if module_code == "discovery":
            return {"read", "create"}
        if module_code in ("dashboard", "ifs", "globalgap", "registers", "annual_archive", "audit_trail"):
            return {"read"}
        return set()
    if role_code == "department_responsible":
        if module_code in ("registers", "calendar", "tasks", "work", "purchasing", "suppliers", "laboratory", "audits",
                           "capa"):
            return {"read", "create", "edit"}
        if module_code in ("dashboard", "ifs", "globalgap", "document_control", "master_mapping", "kpi", "annual_archive"):
            return {"read"}
        return set()
    if role_code == "operator":
        if module_code in ("tasks", "work"):
            return {"read", "create", "edit"}
        if module_code == "registers":
            return {"read", "create"}
        if module_code in ("dashboard", "document_control", "calendar"):
            return {"read"}
        return set()
    if role_code == "auditor":
        if module_code in ("users", "settings"):
            return set()
        return {"read"}
    return set()


def sync_catalog(conn) -> None:
    """Ги внесува/ажурира модулите и додава почетни дозволи САМО за парови
    (улога, модул) што уште немаат запис — промените на администраторот остануваат."""
    with conn.transaction():
        for i, m in enumerate(MODULES):
            conn.execute(
                """
                INSERT INTO app_modules (code, name, phase, sort_order, is_available)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (code) DO UPDATE
                   SET name = EXCLUDED.name, phase = EXCLUDED.phase,
                       sort_order = EXCLUDED.sort_order, is_available = EXCLUDED.is_available
                """,
                (m.code, m.name, m.phase, (i + 1) * 10, m.available),
            )
        roles = conn.execute("SELECT id, code FROM roles").fetchall()
        for role in roles:
            for m in MODULES:
                acts = default_actions(role["code"], m.code)
                conn.execute(
                    """
                    INSERT INTO role_permissions
                        (role_id, module_code, can_read, can_create, can_edit, can_approve, can_archive)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (role_id, module_code) DO NOTHING
                    """,
                    (role["id"], m.code, *[a in acts for a in ACTIONS]),
                )
