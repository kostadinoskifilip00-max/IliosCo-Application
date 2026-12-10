"""Статичен извоз на демо верзијата: секој екран како HTML датотека, без сервер и без база.

    python export_static.py <патека до репото> <DATABASE_URL> <излезна папка>

Ги полни демо податоците (seed_demo.py), се најавува како администратор и ги обиколува сите
страници. Врските се препишуваат во релативни патеки, па сајтот работи на Render, од кој било
под-фолдер и директно од диск (file://). Формите не праќаат ништо: demo.js покажува порака.
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import shutil
import sys
from collections import Counter, deque
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

sys.argv = [sys.argv[0], sys.argv[1], sys.argv[2], sys.argv[3]]
OUT = Path(sys.argv[3]).resolve()
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
logging.disable(logging.WARNING)            # fontTools и Flask логови

import seed_demo as S  # noqa: E402

from werkzeug.exceptions import HTTPException  # noqa: E402

MAX_PAGES = 1800
CAP_DEFAULT = 40          # најмногу страници по една рута (детали)
CAPS = {
    "registers.record": 25, "registers.record_pdf": 8, "registers.record_edit": 0, "registers.record_new": 6,
    "registers.export": 12, "registers.export_pdf": 12, "registers.move_file": 0, "registers.frozen": 4,
    "registers.detail": 260, "registers.move": 4, "registers.edit": 6,
    "activities.task_detail": 30, "activities.evidence_file": 0, "activities.calendar_view": 14,
    "documents.stored": 30, "documents.detail": 60, "work.detail": 30, "work.item_pdf": 12, "work.file": 12,
    "work.new_item": 8, "work.index": 60,
    "integration.run_status": 0, "integration.files": 12, "integration.mapping_rows": 6,
    "admin.audit_list": 8, "admin.user_edit": 12,
    "lab.detail": 30, "lab.report": 6, "lab.trend": 12,
    "audits.detail": 10, "audits.finding": 10, "audits.finding_document": 4, "audits.report_pdf": 4,
    "audits.checklist": 6, "kpi.index": 12, "dashboard.index": 4,
    "purchasing.index": 6, "purchasing.suppliers": 6, "globalgap.index": 6, "activities.task_center": 20,
}
SKIP_PREFIX = ("/api/", "/healthz", "/static/", "/logout")
NICE = {"/": "kontrolna-tabla.html", "/login": "index.html"}


def canon(url: str) -> str:
    u = urlsplit(url)
    q = sorted(parse_qsl(u.query, keep_blank_values=True))
    return (u.path or "/") + ("?" + urlencode(q) if q else "")


def slug(key: str, ext: str) -> str:
    if key in NICE and ext == ".html":
        return NICE[key]
    path, _, query = key.partition("?")
    base = "-".join(p for p in re.split(r"[/.]+", path.strip("/")) if p) or "pocetna"
    base = re.sub(r"[^0-9A-Za-z_-]+", "", base) or "strana"
    if query:
        safe = re.sub(r"[^0-9A-Za-z]+", "-", query).strip("-")
        base += "--" + (safe if safe.isascii() and len(safe) <= 40 and query.isascii()
                        else hashlib.sha1(query.encode()).hexdigest()[:10])
    return base + ext


EXT = {"text/html": ".html", "application/pdf": ".pdf", "application/json": ".json", "application/zip": ".zip",
       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
       "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx", "text/csv": ".csv"}

ATTR = re.compile(r'\b(href|src|action|formaction)="([^"]*)"')


def main() -> None:
    app, client, _drive = S.main()
    client.get("/")                      # ги троши пораките што останале од полнењето
    S.say("извоз…")
    adapter = app.url_map.bind("localhost")

    def endpoint(path: str) -> str | None:
        try:
            ep, _args = adapter.match(path, method="GET")
            return ep
        except HTTPException:
            return None
        except Exception:
            return None

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    files: dict[str, str] = {}          # канонски URL → датотека
    page_key: dict[str, str] = {}       # датотека → оригинален URL
    pages: dict[str, str] = {}          # датотека → HTML (пред препишување)
    alias: dict[str, str] = {}          # пренасочување
    count = Counter()
    seen: set[str] = set()
    queue: deque[str] = deque()

    def enqueue(url: str) -> None:
        if not url.startswith("/") or url.startswith("//"):
            return
        key = canon(url.split("#")[0])
        if key in seen or key.startswith(SKIP_PREFIX):
            return
        ep = endpoint(key.split("?")[0])
        if ep is None:
            return
        params = dict(parse_qsl(urlsplit(key).query, keep_blank_values=True))
        year = params.get("year", "")
        if year.isdigit() and not (S.YEAR - 1 <= int(year) <= S.YEAR + 1):
            return
        month = params.get("month", "") or params.get("m", "")
        if re.fullmatch(r"\d{4}-\d{2}", month):
            y, m = map(int, month.split("-"))
            if abs((y * 12 + m) - (S.YEAR * 12 + S.TODAY.month)) > 4:
                return
        cap = CAPS.get(ep, CAP_DEFAULT)
        if count[ep] >= cap:
            return
        count[ep] += 1
        seen.add(key)
        queue.append(key)

    enqueue("/")
    for rule in app.url_map.iter_rules():
        if "GET" in rule.methods and not rule.arguments:
            enqueue(rule.rule)
    # Варијанти што ги праќаат филтрите (празните полиња demo.js ги испушта).
    Y = S.YEAR
    reg_ids = [r["id"] for r in S.sql(app, "SELECT id FROM registers ORDER BY id")]
    user_ids = [r["id"] for r in S.sql(app, "SELECT id FROM users WHERE is_active ORDER BY id")]
    extra = [f"/registers/{rid}?year={v}" for rid in reg_ids for v in ("current", "previous")]
    extra += [f"/laboratory/?category={c}" for c in ("water", "soil", "final_product", "microbiology", "swab", "other")]
    extra += ["/laboratory/?year=current", "/laboratory/?year=previous"]
    extra += [f"/kpi/?standard={st}&year={y}" for st in ("ifs", "globalgap") for y in (Y, Y - 1)]
    extra += [f"/work/?kind={k}&tab={t}" for k in ("purchase_order", "training", "internal_audit", "task")
              for t in ("mine", "urgent", "overdue", "open", "missing", "done")]
    extra += [f"/globalgap/?season={y}" for y in (Y, Y - 1)]
    extra += ["/tasks/?user=all"] + [f"/tasks/?user={u}" for u in user_ids]
    extra += [f"/calendar/?date={S.TODAY.isoformat()}&standard={st}&view={v}" for st in ("ifs", "globalgap")
              for v in ("month", "week")]
    for url in extra:
        enqueue(url)

    n = 0
    while queue and n < MAX_PAGES:
        key = queue.popleft()
        with client.session_transaction() as sess:   # секоја страница како при нормално отворање
            sess.pop("_flashes", None)
        r = client.get(key)
        if r.status_code in (301, 302, 303):
            target = canon(urlsplit(r.headers["Location"]).path + ("?" + urlsplit(r.headers["Location"]).query
                                                                   if urlsplit(r.headers["Location"]).query else ""))
            alias[key] = target
            enqueue(target)
            continue
        if r.status_code != 200:
            continue
        mime = (r.mimetype or "").split(";")[0]
        ext = EXT.get(mime)
        if not ext:
            continue
        name = slug(key, ext)
        if name in files.values():
            name = name[: -len(ext)] + "-" + hashlib.sha1(key.encode()).hexdigest()[:6] + ext
        files[key] = name
        page_key.setdefault(name, key)
        n += 1
        if ext == ".html":
            body = r.get_data(as_text=True)
            pages[name] = body
            for _attr, url in ATTR.findall(body):
                url = html.unescape(url)
                if url.startswith("http://localhost"):
                    url = url[len("http://localhost"):]
                enqueue(url)
        else:
            (OUT / name).write_bytes(r.data)
    for key, target in alias.items():
        if target in files:
            files[key] = files[target]
    for key in list(files):                 # „тековна/претходна“ = истата страница како 2026/2025
        for word, y in (("year=current", str(Y)), ("year=previous", str(Y - 1))):
            if word in key:
                files.setdefault(canon(key.replace(word, f"year={y}")), files[key])
    S.say(f"страници и датотеки: {len(files)} (HTML {len(pages)}); по рути: {dict(count.most_common(12))}")

    # Најава (без сесија) → index.html
    anon = app.test_client()
    login_html = anon.get("/login").get_data(as_text=True)
    pages["index.html"] = login_html
    files["/login"] = "index.html"

    def rewrite_url(url: str) -> str | None:
        raw = html.unescape(url)
        if raw.startswith("http://localhost"):
            raw = raw[len("http://localhost"):]
        if not raw.startswith("/") or raw.startswith("//"):
            return None
        path, _, frag = raw.partition("#")
        if path.startswith("/static/"):
            return path.lstrip("/") + (("#" + frag) if frag else "")
        if not path:
            return "#" + frag
        f = files.get(canon(path))
        if f:
            return f + (("#" + frag) if frag else "")
        return ""

    def fix(body: str, key: str = "") -> str:
        def repl(m):
            attr, url = m.group(1), m.group(2)
            if attr in ("action", "formaction"):
                return f'{attr}="#" data-demo-{attr}="{url}"'
            new = rewrite_url(url)
            if new is None:
                return m.group(0)
            if new == "":
                return f'{attr}="#" data-demo-missing="1"'
            return f'{attr}="{html.escape(new, quote=True)}"'
        body = ATTR.sub(repl, body)
        version = app.config["APP_VERSION"]
        body = body.replace(f"Верзија {version}", "Демо верзија").replace(version, "демо")
        path_meta = f'<meta name="demo-path" content="{html.escape(key.split("?")[0])}">\n  ' if key else ""
        head = (path_meta + '<meta name="robots" content="noindex, nofollow">\n'
                '  <link rel="stylesheet" href="static/demo/demo.css">\n</head>')
        body = body.replace("</head>", head, 1)
        if '<div class="appbar-user">' in body:
            body = body.replace('<div class="appbar-user">',
                                '<span class="demo-chip" role="note"><b>Демо<span class="demo-mid"> верзија</span></b>'
                                '<span class="demo-long">'
                                ' · примерни податоци, промените не се зачувуваат</span></span>\n'
                                '      <div class="appbar-user">', 1)
        else:
            body = re.sub(r"(<body[^>]*>)", r'\1\n<div class="demo-ribbon" role="note">Демо верзија · '
                                            r'примерни податоци</div>', body, count=1)
        body = body.replace("</body>", '<script src="static/demo/routes.js"></script>\n'
                                       '<script src="static/demo/demo.js"></script>\n</body>', 1)
        return body

    page_key["index.html"] = "/login"
    for name, body in pages.items():
        (OUT / name).write_text(fix(body, page_key.get(name, "")), encoding="utf-8")

    # Статички ресурси и демо слојот
    shutil.copytree(S.REPO / "app/static", OUT / "static")
    demo = OUT / "static/demo"
    demo.mkdir(parents=True, exist_ok=True)
    routes = {k: v for k, v in files.items() if v.endswith(".html")}
    (demo / "routes.js").write_text("window.DEMO_ROUTES = " + json.dumps(routes, ensure_ascii=False, sort_keys=True)
                                    + ";\n", encoding="utf-8")
    shutil.copy(HERE / "demo.js", demo / "demo.js")
    shutil.copy(HERE / "demo.css", demo / "demo.css")
    (OUT / "404.html").write_text(fix(NOT_FOUND), encoding="utf-8")
    size = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    S.say(f"готово: {sum(1 for _ in OUT.rglob('*') if _.is_file())} датотеки, {size / 1e6:.1f} MB во {OUT}")


NOT_FOUND = """<!DOCTYPE html><html lang="mk"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>ILIOS стандарди — демо</title>
<link rel="stylesheet" href="/static/css/app.css"></head><body class="auth">
<main class="auth-main"><div class="card" style="max-width:520px;margin:80px auto;padding:32px">
<h1>Страницата ја нема во демото</h1>
<p>Во демо верзијата е прикажан само дел од записите.</p>
<p><a class="btn" href="/">Назад на контролната табла</a></p></div></main></body></html>"""


if __name__ == "__main__":
    main()
