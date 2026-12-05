"""Audit Trail (точка 26): кој, што, кога, пред/потоа, од каде.

Записите се само за додавање; синџирот на хашеви го гради базата
(тригер во 0001_core.sql), па кодот не може да го заобиколи.
"""
from __future__ import annotations

from . import db

ACTION_LABELS = {
    "auth.login": "Најава",
    "auth.logout": "Одјава",
    "auth.login_failed": "Неуспешна најава",
    "auth.locked": "Привремено заклучена сметка",
    "auth.password_changed": "Променета лозинка",
    "user.created": "Нов корисник",
    "user.updated": "Изменет корисник",
    "user.deactivated": "Деактивиран корисник",
    "user.reactivated": "Повторно активиран корисник",
    "user.password_reset": "Ресетирана лозинка",
    "user.roles_changed": "Променети улоги",
    "responsibility.added": "Додадена одговорност",
    "responsibility.ended": "Завршена одговорност",
    "role.permissions_changed": "Променети дозволи",
    "settings.changed": "Променети поставки",
    "google.connection_tested": "Тест на конекција со Google",
    "discovery.started": "Започнат Discovery",
    "discovery.completed": "Завршен Discovery",
    "discovery.failed": "Неуспешен Discovery",
    "discovery.interrupted": "Прекинат Discovery",
    "discovery.approved": "Потврдена интеграција",
    "document.imported": "Документ преземен од Master Mapping",
    "document.created": "Нов документ",
    "document.version_created": "Нова верзија (нацрт)",
    "document.version_submitted": "Верзија поднесена на одобрување",
    "document.version_returned": "Верзија вратена со коментар",
    "document.version_cancelled": "Нацрт откажан",
    "document.version_activated": "Верзија одобрена и во сила",
    "document.withdrawn": "Документ повлечен",
    "document.frozen": "Замрзната копија зачувана",
    "master_mapping.exported": "Извоз на Master Mapping",
    "reconcile.completed": "Проверка на документите во сила со Drive",
    "reconcile.notice_opened": "Известување: документ во сила е сменет во Drive",
    "reconcile.notice_closed": "Затворено известување за промена во Drive",
    "reconcile.interrupted": "Прекината проверка на документите во сила",
    "register.created": "Нов регистар",
    "register.updated": "Изменет регистар",
    "register.source_added": "Додаден извор на регистар",
    "register.exported": "Извоз на регистар",
    "register.notice_opened": "Известување: промена на ред од затворен период",
    "register.notice_closed": "Затворено известување за регистар",
    "register.moved": "Регистар префрлен во апликацијата",
    "register.column_added": "Нова колона во регистар",
    "register.record_added": "Нов запис во регистар",
    "register.record_edited": "Изменет запис во регистар",
    "register.record_voided": "Поништен запис во регистар",
    "register.record_exported": "Запис од регистар извезен во PDF",
    "registers.synced": "Синхронизација на регистрите",
    "supplier_alias.added": "Додаден алијас на добавувач",
    "supplier_alias.removed": "Отстранет алијас на добавувач",
    "form_card.saved": "Картичка на формулар",
    "period.closed": "Годишно затворање (Архива Б)",
    "discovery.exported": "Извезен интеграциски извештај",
    "audit.verified": "Проверка на интегритет на Audit Trail",
    "system.bootstrap_admin": "Создаден почетен администратор",
    "system.migrated": "Применети миграции",
    "activity.proposed": "Предлози за активности од Master Mapping",
    "activity.confirmed": "Потврдена активност",
    "activity.deactivated": "Деактивирана активност",
    "activity.planned": "Создадени задачи од активностите",
    "task.opened": "Отворена задача на настан",
    "task.done": "Затворена задача со доказ",
    "lab.criterion_created": "Лабораторија: нов критериум (нацрт)",
    "lab.criterion_approved": "Лабораторија: одобрен критериум",
    "lab.criterion_retired": "Лабораторија: повлечен критериум",
    "lab.analysis_created": "Лабораторија: нова анализа",
    "lab.result_added": "Лабораторија: внесен резултат",
    "lab.result_deleted": "Лабораторија: избришан резултат пред потврдата",
    "lab.analysis_confirmed": "Лабораторија: потврдени резултати",
    "lab.exported": "Лабораторија: извоз во Excel",
    "audit.checklist_created": "Внесена чек-листа за интерна проверка",
    "audit.checklist_approved": "Одобрена чек-листа за интерна проверка",
    "audit.planned": "Планирана интерна проверка",
    "audit.answers_saved": "Одговори во интерна проверка",
    "audit.finding_opened": "Отворен наод од интерна проверка",
    "audit.finding_updated": "Изменет наод од интерна проверка",
    "audit.finding_closed": "Затворен наод по проверка на ефективност",
    "audit.finding_close_submitted": "Поднесено затворање на наод со финален документ",
    "audit.finding_close_returned": "Вратено затворање на наод",
    "mail.sent": "Испратена е-пошта",
    "mail.failed": "Неуспешно праќање е-пошта",
    "audit.completed": "Завршена интерна проверка",
    "audit.report_exported": "Извештај од интерна проверка во PDF",
    "audit.capa_registers_changed": "Променети регистри во прегледот на CAPA",
    "gg.plot_added": "Додадена парцела (GlobalG.A.P.)",
    "gg.plot_toggled": "Активирана/деактивирана парцела (GlobalG.A.P.)",
    "kpi.target_set": "Поставена цел за KPI",
    "kpi.method_confirmed": "Потврдена методологија за KPI",
    "kpi.exported": "Извоз на KPI",
    "audit_pack.built": "Подготвен Audit Pack",
}


def _request_meta():
    try:
        from flask import g, has_request_context, request

        if not has_request_context():
            return None, None, None, None
        user = getattr(g, "user", None)
        # remote_addr е веќе коригиран со ProxyFix (Render е пред апликацијата).
        ip = request.remote_addr or None
        ua = (request.user_agent.string or "")[:300] or None
        return user, ip, ua, getattr(g, "request_id", None)
    # Записот во Audit Trail не смее да падне поради метаподатоците за барањето.
    except Exception:  # noqa: BLE001  # pragma: no cover
        return None, None, None, None


def log(action: str, *, entity_type: str | None = None, entity_id=None, summary: str | None = None,
        before=None, after=None, actor: dict | None = None, actor_label: str | None = None, conn=None) -> None:
    """Запишува настан. Повикувачот треба да е во иста трансакција со промената."""
    req_user, ip, ua, request_id = _request_meta()
    user = actor if actor is not None else req_user
    actor_id = user["id"] if user else None
    label = actor_label or (user["email"] if user else "систем")
    db.execute(
        """
        INSERT INTO audit_log (actor_user_id, actor_label, action, entity_type, entity_id, summary,
                               before_data, after_data, ip, user_agent, request_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            actor_id,
            label[:200],
            action,
            entity_type,
            None if entity_id is None else str(entity_id),
            summary,
            None if before is None else db.jsonb(before),
            None if after is None else db.jsonb(after),
            ip,
            ua,
            request_id,
        ),
        conn=conn,
    )


def verify(conn=None) -> dict:
    return db.fetch_one("SELECT * FROM audit_log_verify()", conn=conn)


def diff(before: dict, after: dict) -> tuple[dict, dict]:
    """Ги враќа само полињата што се промениле (за прегледен Audit Trail)."""
    keys = sorted(set(before) | set(after))
    b = {k: before.get(k) for k in keys if before.get(k) != after.get(k)}
    a = {k: after.get(k) for k in keys if before.get(k) != after.get(k)}
    return b, a
