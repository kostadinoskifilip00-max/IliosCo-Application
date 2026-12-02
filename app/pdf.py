"""PDF извоз (fpdf2, фонт Fira Sans за кирилица): заглавие со лого, наслов, време, корисник, страници."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from urllib.parse import quote

from flask import Response
from fpdf import FPDF
from fpdf.fonts import FontFace

from . import timefmt

_STATIC = Path(__file__).parent / "static"
MIME = "application/pdf"
_HEAD = FontFace(family="Fira", emphasis="BOLD", fill_color=(232, 243, 227))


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
        self.add_page()

    def header(self):
        self.image(_STATIC / "img" / "ilios-logo.png", x=self.l_margin, y=8, h=9)
        self.set_xy(self.l_margin + 32, 8)
        self.set_font("Fira", "B", 12)
        self.cell(0, 5, self.doc_title, new_x="LMARGIN", new_y="NEXT")
        self.set_x(self.l_margin + 32)
        self.set_font("Fira", "", 8)
        self.cell(0, 4, self.meta, new_x="LMARGIN", new_y="NEXT")
        self.ln(6)

    def footer(self):
        self.set_y(-12)
        self.set_font("Fira", "", 8)
        self.cell(0, 5, f"ILIOS стандарди · страница {self.page_no()}/{{nb}}", align="C")

    def heading(self, text: str):
        self.set_font("Fira", "B", 11)
        self.multi_cell(0, 6, text, align="L", new_x="LMARGIN", new_y="NEXT")
        self.ln(1)

    def para(self, text: str, size: int = 9):
        self.set_font("Fira", "", size)
        self.multi_cell(0, 4.5, text, align="L", new_x="LMARGIN", new_y="NEXT")
        self.ln(1)

    def table(self, headers: list[str], rows: list[list], widths: tuple | None = None, size: int = 8):
        """Табела со прелом на долг текст; заглавието се повторува на секоја страница."""
        self.set_font("Fira", "", size)
        with super().table(col_widths=widths, text_align="LEFT", line_height=size * 0.5,
                           headings_style=_HEAD, repeat_headings=1) as t:
            for r in [headers, *rows]:
                row = t.row()
                for v in r:
                    row.cell("" if v is None else str(v))
        self.ln(2)

    def record(self, title: str, text: str):
        """Еден запис како блок: задебелен наслов и текст „колона: вредност“ (за регистри со многу колони)."""
        self.set_font("Fira", "B", 8)
        self.multi_cell(0, 4, title, align="L", new_x="LMARGIN", new_y="NEXT")
        self.set_font("Fira", "", 8)
        self.multi_cell(0, 4, text or "—", align="L", new_x="LMARGIN", new_y="NEXT")
        self.ln(1.5)

    def bytes(self) -> bytes:
        return bytes(self.output())


def response(doc: Doc, ascii_name: str, title: str) -> Response:
    return Response(doc.bytes(), mimetype=MIME,
                    headers={"Content-Disposition": f"attachment; filename={ascii_name}.pdf; "
                                                    f"filename*=UTF-8''{quote(title[:80])}.pdf"})
