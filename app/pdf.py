"""PDF извоз (fpdf2, фонт Fira Sans за кирилица): заглавие со лого, наслов, време, корисник, страници."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from urllib.parse import quote

from flask import Response
from fontTools.ttLib import TTFont
from fpdf import FPDF
from fpdf.fonts import FontFace

from . import timefmt

_STATIC = Path(__file__).parent / "static"
MIME = "application/pdf"
_HEAD = FontFace(family="Fira", emphasis="BOLD", fill_color=(232, 243, 227))
_NB = "{ilios-nb}"                 # број на страници; „{nb}“ во податоците останува текст
_CUT = " … (скратено, види HTML/Excel)"
_GLYPHS: set[int] | None = None


def _glyphs() -> set[int]:
    global _GLYPHS
    if _GLYPHS is None:
        cmaps = [set(TTFont(_STATIC / "fonts" / f).getBestCmap()) for f in ("FiraSans-Regular.ttf", "FiraSans-Bold.ttf")]
        _GLYPHS = cmaps[0] & cmaps[1]
    return _GLYPHS


class Doc(FPDF):
    def __init__(self, title: str, user: dict | None, landscape: bool = False):
        super().__init__(orientation="L" if landscape else "P", format="A4")
        self.doc_title = title
        who = (user or {}).get("full_name") or (user or {}).get("email") or "систем"
        self.meta = f"Генерирано {timefmt.fmt_datetime(dt.datetime.now(dt.UTC))} · {who}"
        self.add_font("Fira", "", _STATIC / "fonts" / "FiraSans-Regular.ttf")
        self.add_font("Fira", "B", _STATIC / "fonts" / "FiraSans-Bold.ttf")
        self.set_title(title)
        self.set_auto_page_break(True, 15)
        self.alias_nb_pages(_NB)
        self.missing_glyphs = False
        self.add_page()

    def clean(self, text) -> str:
        """Знаци што ги нема во фонтот: „?“ и напомена на крајот (наместо тивко да исчезнат)."""
        text = "" if text is None else str(text).replace(_NB, "{ilios nb}")
        ok = _glyphs()
        bad = {c for c in text if c != "\n" and ord(c) not in ok}
        if bad:
            self.missing_glyphs = True
            text = "".join("?" if c in bad else c for c in text)
        return text

    def header(self):
        self.image(_STATIC / "img" / "ilios-logo.png", x=self.l_margin, y=8, h=9)
        self.set_xy(self.l_margin + 32, 8)
        self.set_font("Fira", "B", 12)
        self.multi_cell(self.epw - 32, 5, self.clean(self.doc_title), align="L", new_x="LMARGIN", new_y="NEXT")
        self.set_x(self.l_margin + 32)
        self.set_font("Fira", "", 8)
        self.cell(0, 4, self.meta, new_x="LMARGIN", new_y="NEXT")
        self.ln(6)

    def footer(self):
        self.set_y(-12)
        self.set_font("Fira", "", 8)
        self.cell(0, 5, f"ILIOS стандарди · страница {self.page_no()}/{_NB}", align="C")

    def heading(self, text: str):
        self.set_font("Fira", "B", 11)
        self.multi_cell(0, 6, self.clean(text), align="L", new_x="LMARGIN", new_y="NEXT")
        self.ln(1)

    def para(self, text: str, size: int = 9):
        self.set_font("Fira", "", size)
        self.multi_cell(0, 4.5, self.clean(text), align="L", new_x="LMARGIN", new_y="NEXT")
        self.ln(1)

    def table(self, headers: list[str], rows: list[list], widths: tuple | None = None, size: int = 8):
        """Табела со прелом на долг текст; заглавието се повторува на секоја страница.
        Ќелија повисока од половина страница се скратува (fpdf2 не може да прелами еден ред на две страници)."""
        self.set_font("Fira", "", size)
        lh = size * 0.5
        n = len(headers)
        fr = widths or (1,) * n
        col_w = [self.epw * w / sum(fr) - 2 for w in fr]
        max_lines = int(self.eph / 2 / lh)
        with super().table(col_widths=widths, text_align="LEFT", line_height=lh,
                           headings_style=_HEAD, repeat_headings=1) as t:
            for r in [headers, *rows]:
                row = t.row()
                for i, v in enumerate(r):
                    row.cell(self._fit(self.clean(v), col_w[i % n], lh, max_lines))
        self.ln(2)

    def _fit(self, text: str, w: float, lh: float, max_lines: int) -> str:
        lines = self.multi_cell(w, lh, text, dry_run=True, output="LINES")
        if len(lines) <= max_lines:
            return text
        return "\n".join(lines[:max_lines - 1]) + _CUT

    def record(self, title: str, text: str):
        """Еден запис како блок: задебелен наслов и текст „колона: вредност“ (за регистри со многу колони)."""
        self.set_font("Fira", "B", 8)
        self.multi_cell(0, 4, self.clean(title), align="L", new_x="LMARGIN", new_y="NEXT")
        self.set_font("Fira", "", 8)
        self.multi_cell(0, 4, self.clean(text) or "—", align="L", new_x="LMARGIN", new_y="NEXT")
        self.ln(1.5)

    def bytes(self) -> bytes:
        if self.missing_glyphs:
            self.para("* Некои знаци не се прикажуваат во PDF и се заменети со „?“; видете HTML/Excel.", size=8)
        return bytes(self.output())


def response(doc: Doc, ascii_name: str, title: str) -> Response:
    return Response(doc.bytes(), mimetype=MIME,
                    headers={"Content-Disposition": f"attachment; filename={ascii_name}.pdf; "
                                                    f"filename*=UTF-8''{quote(title[:80])}.pdf"})
