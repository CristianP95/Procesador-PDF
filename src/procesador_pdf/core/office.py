"""Convertir entre PDF y documentos de Office (Word y Excel).

PDF a Word y PDF a Excel usan solo PyMuPDF, python-docx y openpyxl: no necesitan programas
externos. El resultado es editable: conserva textos, tamaños y estilos de letra, tablas e imágenes,
pero no reproduce la posición exacta de cada elemento (los dibujos vectoriales no se copian).

Word a PDF y Excel a PDF tienen tres motores:

- ``"office"``: Microsoft Word o Excel instalados (solo Windows). Es el resultado más fiel.
- ``"libreoffice"``: LibreOffice instalado. Muy fiel; gratuito.
- ``"interno"``: sin programas externos (mammoth/openpyxl + PyMuPDF). Conserva texto, estilos
  básicos, listas, tablas e imágenes, pero no encabezados, pies de página ni diseño complejo.

Con ``engine="auto"`` se usa el primero disponible en ese orden.
"""
from __future__ import annotations

import base64
import html
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pymupdf

from ._io import PathLike, open_pdf
from .errors import ProcesadorPdfError
from .pages import parse_page_ranges
from .statements import balance_difference, read_statement, statement_workbook
from .tables import page_tables as _table_rects, table_rows, visual_lines

Progress = Callable[[int, int], "bool | None"]

if hasattr(pymupdf, "no_recommend_layout"):
    pymupdf.no_recommend_layout()      # sin el aviso de pymupdf_layout (no se usa) en la consola

WORD_EXTENSIONS = (".docx", ".doc", ".odt", ".rtf")
EXCEL_EXTENSIONS = (".xlsx", ".xlsm", ".xls", ".ods", ".csv")
ENGINES = ("auto", "office", "libreoffice", "interno")
_TIMEOUT = 300


@dataclass
class ConversionReport:
    path: Path
    pages: int = 0
    tables: int = 0
    images: int = 0
    movements: int = 0
    engine: str = "interno"
    notes: list[str] = field(default_factory=list)

    def message(self) -> str:
        parts = [f"Archivo creado: {self.path.name}"]
        if self.pages:
            parts.append(f"Páginas procesadas: {self.pages}")
        if self.movements:
            parts.append(f"Movimientos bancarios: {self.movements}")
        if self.tables:
            parts.append(f"Tablas: {self.tables}")
        if self.images:
            parts.append(f"Imágenes: {self.images}")
        parts.append(f"Motor: {ENGINE_NAMES.get(self.engine, self.engine)}")
        return "\n".join(parts + self.notes)


ENGINE_NAMES = {"office": "Microsoft Office", "libreoffice": "LibreOffice", "interno": "integrado (sin programas externos)"}


def _check_progress(progress: Progress | None, i: int, total: int):
    if progress is not None and progress(i, total) is False:
        raise ProcesadorPdfError("Conversión cancelada")


def _pages(doc: pymupdf.Document, pages: str | None) -> list[int]:
    return parse_page_ranges(pages, doc.page_count) if pages else list(range(doc.page_count))


def _atomic(output: PathLike, write: Callable[[Path], None]) -> Path:
    out = Path(output)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    try:
        write(tmp)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return out


# ============================================================== PDF a Word
def _color_hex(c: int) -> str:
    return f"{c:06X}"


def _inside(bbox, rect) -> bool:
    r = pymupdf.Rect(bbox)
    inter = r & pymupdf.Rect(rect)
    return not inter.is_empty and inter.get_area() >= 0.6 * max(r.get_area(), 1)


def _body_size(blocks) -> float:
    sizes: dict[float, int] = {}
    for b in blocks:
        for line in b.get("lines", []):
            for s in line["spans"]:
                if s["text"].strip():
                    k = round(s["size"], 1)
                    sizes[k] = sizes.get(k, 0) + len(s["text"])
    return max(sizes, key=sizes.get) if sizes else 11.0


_BULLETS = str.maketrans({"\uf0b7": "•", "\uf0a7": "▪", "\uf076": "•", "\uf0d8": "➢", "\uf0fc": "✓",
                          "\uf02d": "-", "\uf0a8": "□"})


_BULLET_CHARS = ("•", "▪", "➢", "✓", "□", "–")


def _line_text(line) -> str:
    return "".join(s["text"] for s in line["spans"]).translate(_BULLETS)


def pdf_to_word(input: PathLike, output: PathLike, *, pages: str | None = None, password: str | None = None,
                progress: Progress | None = None) -> ConversionReport:
    """Convierte un PDF en un documento de Word (.docx) editable.

    ``pages``: páginas a convertir (``"1-3,5"``); por defecto todas. Las páginas escaneadas solo
    tienen imágenes: use antes ``recognize_text`` para obtener texto editable.
    """
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
    from docx.shared import Pt, RGBColor

    report = ConversionReport(Path(output))
    with open_pdf(input, password, for_edit=False) as doc:
        selected = _pages(doc, pages)
        if not selected:
            raise ProcesadorPdfError("No hay páginas para convertir")
        word = Document()
        normal = word.styles["Normal"]
        normal.paragraph_format.space_before = Pt(0)
        normal.paragraph_format.space_after = Pt(4)
        first = doc[selected[0]].rect
        sec = word.sections[0]
        sec.page_width, sec.page_height = Pt(first.width), Pt(first.height)
        sec.orientation = WD_ORIENT.LANDSCAPE if first.width > first.height else WD_ORIENT.PORTRAIT
        margins_set = False
        empty_pages = 0

        for n, pno in enumerate(selected):
            _check_progress(progress, n, len(selected))
            page = doc[pno]
            data = page.get_text("dict", sort=True, flags=pymupdf.TEXTFLAGS_DICT | pymupdf.TEXT_PRESERVE_IMAGES)
            tables = _table_rects(page)
            tboxes = [t.bbox for t in tables]
            items = []
            text_blocks = []
            for b in data["blocks"]:
                if any(_inside(b["bbox"], tb) for tb in tboxes):
                    continue
                if b["type"] == 0 and any(_line_text(l).strip() for l in b["lines"]):
                    items.append((b["bbox"][1], b["bbox"][0], "text", b))
                    text_blocks.append(b)
                elif b["type"] == 1 and b.get("image"):
                    items.append((b["bbox"][1], b["bbox"][0], "image", b))
            for t in tables:
                items.append((t.bbox[1], t.bbox[0], "table", t))
            items.sort(key=lambda x: (round(x[0], 0), x[1]))
            if not items:
                empty_pages += 1

            content = [pymupdf.Rect(x[3]["bbox"] if x[2] != "table" else x[3].bbox) for x in items]
            left = min((r.x0 for r in content), default=72)
            if not margins_set and content:
                top = min(r.y0 for r in content)
                right = page.rect.width - max(r.x1 for r in content)
                bottom = page.rect.height - max(r.y1 for r in content)
                sec.left_margin = Pt(max(18, min(left, 90)))
                sec.right_margin = Pt(max(18, min(right, 90)))
                sec.top_margin = Pt(max(18, min(top, 90)))
                sec.bottom_margin = Pt(max(18, min(bottom, 90)))
                margins_set = True
            usable = page.rect.width - (sec.left_margin.pt + sec.right_margin.pt)
            body = _body_size(text_blocks)
            prev_bottom = None

            for y0, x0, kind, obj in items:
                if kind == "text":
                    b = obj
                    bbox = pymupdf.Rect(b["bbox"])
                    p = word.add_paragraph()
                    fmt = p.paragraph_format
                    indent = bbox.x0 - left
                    if indent > 4:
                        fmt.left_indent = Pt(min(indent, usable * 0.6))
                    if prev_bottom is not None and y0 - prev_bottom > body * 1.2:
                        fmt.space_before = Pt(min(y0 - prev_bottom - body * 0.5, 36))
                    center = (bbox.x0 + bbox.x1) / 2
                    if bbox.width < usable * 0.7 and abs(center - page.rect.width / 2) < 12 and bbox.x0 - left > 20:
                        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        fmt.left_indent = None
                    elif bbox.x0 - left > usable * 0.45 and abs(bbox.x1 - (page.rect.width - sec.right_margin.pt)) < 15:
                        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                        fmt.left_indent = None
                    lines = b["lines"]
                    width = bbox.width or 1
                    for i, line in enumerate(lines):
                        if i > 0:
                            prev = _line_text(lines[i - 1])
                            prev_w = lines[i - 1]["bbox"][2] - lines[i - 1]["bbox"][0]
                            wrapped = prev_w > 0.75 * width and not prev.rstrip().endswith((".", ":", ";"))
                            starts_item = _line_text(line).lstrip()[:1] in _BULLET_CHARS
                            if prev.strip() in _BULLET_CHARS:
                                p.add_run(" ")
                            elif starts_item:
                                p.add_run().add_break(WD_BREAK.LINE)
                            elif wrapped and not prev.endswith("-"):
                                p.add_run(" ")
                            elif not wrapped:
                                p.add_run().add_break(WD_BREAK.LINE)
                        for j, s in enumerate(line["spans"]):
                            t = s["text"].translate(_BULLETS)
                            if i < len(lines) - 1 and j == len(line["spans"]) - 1 and t.endswith("-"):
                                nxt_w = line["bbox"][2] - line["bbox"][0]
                                if nxt_w > 0.75 * width:
                                    t = t[:-1]
                            if not t:
                                continue
                            run = p.add_run(t)
                            run.font.size = Pt(round(s["size"] * 2) / 2)
                            fnt = s["font"].split("+")[-1]
                            base = re.split(r"[-,]", fnt)[0]
                            if base:
                                run.font.name = base
                            run.bold = bool(s["flags"] & 16) or "bold" in fnt.lower()
                            run.italic = bool(s["flags"] & 2) or "italic" in fnt.lower() or "oblique" in fnt.lower()
                            if s["flags"] & 1:
                                run.font.superscript = True
                            if s.get("color"):
                                run.font.color.rgb = RGBColor.from_string(_color_hex(s["color"]))
                    prev_bottom = bbox.y1
                elif kind == "image":
                    b = obj
                    bbox = pymupdf.Rect(b["bbox"])
                    if bbox.width < 4 or bbox.height < 4:
                        continue
                    stream = io.BytesIO(b["image"])
                    try:
                        w = min(bbox.width, usable)
                        p = word.add_paragraph()
                        indent = bbox.x0 - left
                        if indent > 4 and indent + w <= usable:
                            p.paragraph_format.left_indent = Pt(indent)
                        p.add_run().add_picture(stream, width=Pt(w))
                        report.images += 1
                    except Exception:
                        # Formatos que Word no admite (JPX, JBIG2...): se convierten a PNG
                        try:
                            pix = pymupdf.Pixmap(b["image"])
                            if pix.alpha or pix.colorspace not in (pymupdf.csRGB, pymupdf.csGRAY):
                                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                            p.add_run().add_picture(io.BytesIO(pix.tobytes("png")), width=Pt(min(bbox.width, usable)))
                            report.images += 1
                        except Exception:
                            pass
                    prev_bottom = bbox.y1
                else:
                    t = obj
                    rows = t.extract()
                    if not rows:
                        continue
                    ncols = max(len(r) for r in rows)
                    table = word.add_table(rows=len(rows), cols=ncols)
                    table.style = "Table Grid"
                    table.alignment = WD_TABLE_ALIGNMENT.CENTER
                    for r, row in enumerate(rows):
                        for c, val in enumerate(row):
                            if val is not None:
                                cell = table.cell(r, c)
                                cell.text = str(val)
                                for par in cell.paragraphs:
                                    for run in par.runs:
                                        run.font.size = Pt(max(7, min(body, 11)))
                                        if r == 0 and t.header and t.header.external is False:
                                            run.bold = True
                    report.tables += 1
                    word.add_paragraph()
                    prev_bottom = t.bbox[3]

            if n < len(selected) - 1:
                word.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        report.pages = len(selected)
        _check_progress(progress, len(selected), len(selected))
        if empty_pages:
            report.notes.append(f"{empty_pages} página(s) sin texto ni imágenes reconocibles.")
        _atomic(output, lambda tmp: word.save(str(tmp)))
    return report


# ============================================================== PDF a Excel
_NUM = re.compile(r"^-?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?$|^-?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?$")


def _to_number(value: str):
    """Convierte números escritos como texto (``1.234,56`` o ``1,234.56``) sin tocar códigos con ceros."""
    v = value.strip().replace("\u00a0", "").replace(" ", "")
    if not v or not _NUM.match(v):
        return value
    digits = v.lstrip("-")
    if len(digits) > 1 and digits[0] == "0" and digits[1].isdigit():
        return value          # cédulas, códigos postales, cuentas: se conservan como texto
    if len(re.sub(r"\D", "", digits)) > 15:
        return value
    dec = None
    if "," in v and "." in v:
        dec = "," if v.rfind(",") > v.rfind(".") else "."
    else:
        for sep in (",", "."):
            parts = v.split(sep)
            if len(parts) == 2 and len(parts[1]) != 3:
                dec = sep        # 12,5 o 3.14; con tres cifras (1.234) se toma como miles
    if dec is None:
        return int(v.replace(",", "").replace(".", ""))
    other = "." if dec == "," else ","
    number = float(v.replace(other, "").replace(dec, "."))
    return int(number) if number.is_integer() else number


def _text_rows(page: pymupdf.Page) -> list[list[str]]:
    """Filas de texto de una página sin tablas detectadas.

    Las columnas se deducen de toda la página: una franja vertical sin texto en ninguna línea,
    con palabras a ambos lados en varias líneas, separa dos columnas. Así un encabezado con poco
    espacio entre títulos queda alineado con los datos de abajo.
    """
    words = page.get_text("words", sort=True)
    if not words:
        return []
    rows_words = visual_lines(words)

    segments: list[list[float]] = []
    for x0, x1 in sorted((w[0], w[2]) for w in words):
        if segments and x0 <= segments[-1][1] + 0.5:
            segments[-1][1] = max(segments[-1][1], x1)
        else:
            segments.append([x0, x1])
    multi = [ws for ws in rows_words if len(ws) > 1]
    cuts = []
    for a, b in zip(segments, segments[1:]):
        g0, g1 = a[1], b[0]
        support = sum(1 for ws in multi if any(g0 - 60 <= w[2] <= g0 + 0.5 for w in ws)
                      and any(g1 - 0.5 <= w[0] <= g1 + 60 for w in ws))
        if support >= max(2, 0.3 * len(multi)):
            cuts.append((g0 + g1) / 2)

    rows = []
    for ws in rows_words:
        if not cuts:
            # Sin columnas comunes (p. ej. una sola línea): se separa por espacios grandes
            cells, cur = [], [ws[0]]
            for prev, w in zip(ws, ws[1:]):
                char = (prev[2] - prev[0]) / max(len(prev[4]), 1)
                if w[0] - prev[2] > max(char * 2.5, 8):
                    cells.append(cur)
                    cur = [w]
                else:
                    cur.append(w)
            cells.append(cur)
            rows.append([" ".join(x[4] for x in c) for c in cells])
            continue
        cells: list[list[str]] = [[] for _ in range(len(cuts) + 1)]
        for w in ws:
            centre = (w[0] + w[2]) / 2
            col = sum(1 for c in cuts if centre > c)
            cells[col].append(w[4])
        row = [" ".join(c) for c in cells]
        while row and not row[-1]:
            row.pop()
        rows.append([c or None for c in row])
    return rows


def _save_statement(st, report: ConversionReport, pages: int, progress: Progress | None) -> ConversionReport:
    report.pages, report.movements = pages, len(st.movements)
    wb = statement_workbook(st)
    _check_progress(progress, pages, pages)
    diff = balance_difference(st)
    if diff == 0:
        report.notes.append("Los movimientos coinciden con el saldo final del extracto.")
    elif diff is not None:
        report.notes.append(f"Atención: hay una diferencia de {diff:,.2f} con el saldo final del extracto. "
                            "Compare el resultado con el PDF.")
    review = sum(1 for m in st.movements if m.review)
    if review:
        report.notes.append(f"{review} movimiento(s) por revisar: vea la columna «Revisar».")
    if st.skipped:
        report.notes.append(f"{len(st.skipped)} línea(s) no se pudieron leer: vea la hoja «Líneas por revisar».")
    report.notes += st.notes
    _atomic(report.path, lambda tmp: wb.save(str(tmp)))
    return report


def pdf_to_excel(input: PathLike, output: PathLike, *, pages: str | None = None, password: str | None = None,
                 mode: str = "auto", one_sheet: bool = False, numbers: bool = True,
                 progress: Progress | None = None) -> ConversionReport:
    """Extrae las tablas de un PDF a un libro de Excel (.xlsx).

    ``mode``: ``"extracto"`` (movimientos de un extracto bancario, clasificados y con resumen por
    categoría), ``"tablas"`` (solo tablas detectadas), ``"texto"`` (todo el texto, separado en
    columnas por los espacios) o ``"auto"`` (extracto si el documento lo parece; si no, tablas, y
    las páginas sin tablas como texto). Con ``one_sheet`` o sin ``numbers``, ``"auto"`` no busca extractos.
    ``one_sheet``: todas las tablas en una sola hoja, una debajo de otra.
    ``numbers``: convierte a número las celdas con cifras (``1.234,56``).
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, Side
    from openpyxl.utils import get_column_letter

    if mode not in ("auto", "extracto", "tablas", "texto"):
        raise ProcesadorPdfError("Modo no válido: use 'auto', 'extracto', 'tablas' o 'texto'")
    report = ConversionReport(Path(output))
    thin = Side(style="thin", color="999999")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wb = Workbook()
    wb.remove(wb.active)
    combined = None
    next_row = 1

    def sheet(title: str):
        nonlocal combined, next_row
        if one_sheet:
            if combined is None:
                combined = wb.create_sheet("Datos")
            ws = combined
            ws.cell(row=next_row, column=1, value=title).font = Font(bold=True, italic=True, color="555555")
            next_row += 1
            return ws, next_row
        return wb.create_sheet(title[:31]), 1

    def write(ws, start: int, rows: list[list], grid: bool, header: bool):
        nonlocal next_row
        for r, row in enumerate(rows):
            for c, val in enumerate(row):
                if val is None:
                    continue
                text = str(val).replace("\n", " ").strip() if grid else str(val)
                cell = ws.cell(row=start + r, column=c + 1, value=_to_number(text) if numbers else text)
                if grid:
                    cell.border = border
                    cell.alignment = Alignment(vertical="top", wrap_text=len(text) > 40)
                    if header and r == 0:
                        cell.font = Font(bold=True)
        next_row = start + len(rows) + 1

    with open_pdf(input, password, for_edit=False) as doc:
        selected = _pages(doc, pages)
        if mode == "extracto" or (mode == "auto" and numbers and not one_sheet):
            st = read_statement(doc, selected, Path(input), strict=mode == "auto",
                                progress=lambda n: _check_progress(progress, n, len(selected)))
            if st:
                return _save_statement(st, report, len(selected), progress)
            if mode == "extracto":
                raise ProcesadorPdfError("No se encontraron movimientos bancarios: se busca una tabla con fecha, "
                                         "descripción y valor. Pruebe la opción de copiar las tablas; si es un "
                                         "documento escaneado, use antes «Reconocer texto».")
        for n, pno in enumerate(selected):
            _check_progress(progress, n, len(selected))
            page = doc[pno]
            tables = _table_rects(page) if mode != "texto" else []
            for k, t in enumerate(tables, 1):
                rows = table_rows(page, t)
                if not rows or not any(any(c for c in r) for r in rows):
                    continue
                ws, start = sheet(f"Pág {pno + 1} tabla {k}" if len(tables) > 1 else f"Pág {pno + 1}")
                write(ws, start, rows, True, True)
                report.tables += 1
            if not tables and mode != "tablas":
                rows = _text_rows(page)
                if rows:
                    ws, start = sheet(f"Pág {pno + 1} texto")
                    write(ws, start, rows, False, False)
        report.pages = len(selected)
        _check_progress(progress, len(selected), len(selected))

    if not wb.worksheets:
        raise ProcesadorPdfError("No se encontraron tablas en el documento. Pruebe el modo «texto»; "
                                 "si es un documento escaneado, use antes «Reconocer texto».")
    for ws in wb.worksheets:
        widths: dict[int, int] = {}
        for row in ws.iter_rows():
            for cell in row:
                if cell.value is not None:
                    widths[cell.column] = max(widths.get(cell.column, 0), min(len(str(cell.value)), 60))
        for col, w in widths.items():
            ws.column_dimensions[get_column_letter(col)].width = max(8, w + 2)
    if report.tables == 0:
        report.notes.append("No se detectaron tablas: se copió el texto separado en columnas.")
    _atomic(output, lambda tmp: wb.save(str(tmp)))
    return report


# ============================================================== motores externos
def _hidden_startupinfo():
    if sys.platform != "win32":
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return si


def _creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _office_app_installed(prog_id: str) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id + r"\CLSID"):
            return True
    except OSError:
        return False


def find_libreoffice() -> Path | None:
    """Ruta de LibreOffice (``soffice``) si está instalado."""
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return Path(found)
    if sys.platform == "win32":
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
            if base:
                p = Path(base) / "LibreOffice" / "program" / "soffice.exe"
                if p.exists():
                    return p
    elif sys.platform == "darwin":
        p = Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
        if p.exists():
            return p
    return None


def available_engines(kind: str = "word") -> list[str]:
    """Motores disponibles en este equipo para ``kind`` = ``"word"`` o ``"excel"``, del más fiel al más simple."""
    out = []
    if _office_app_installed("Word.Application" if kind == "word" else "Excel.Application"):
        out.append("office")
    if find_libreoffice():
        out.append("libreoffice")
    out.append("interno")
    return out


_PS_WORD = r"""
$ErrorActionPreference = 'Stop'
$app = New-Object -ComObject Word.Application
$app.Visible = $false
$app.DisplayAlerts = 0
try {
    $doc = $app.Documents.Open($env:PP_ENTRADA, $false, $true, $false)
    try { $doc.ExportAsFixedFormat($env:PP_SALIDA, 17) } finally { $doc.Close(0) }
} finally { $app.Quit() }
"""

_PS_EXCEL = r"""
$ErrorActionPreference = 'Stop'
$app = New-Object -ComObject Excel.Application
$app.Visible = $false
$app.DisplayAlerts = $false
try {
    $wb = $app.Workbooks.Open($env:PP_ENTRADA, 0, $true)
    try { $wb.ExportAsFixedFormat(0, $env:PP_SALIDA) } finally { $wb.Close($false) }
} finally { $app.Quit() }
"""


def _convert_office(src: Path, out: Path, kind: str):
    """Exporta con Word o Excel mediante PowerShell. Las rutas van en variables de entorno, no en el
    texto del script, para que un nombre de archivo no pueda inyectar órdenes."""
    script = _PS_WORD if kind == "word" else _PS_EXCEL
    env = dict(os.environ, PP_ENTRADA=str(src.resolve()), PP_SALIDA=str(out.resolve()))
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-Command", script], env=env, capture_output=True, text=True, timeout=_TIMEOUT,
                           startupinfo=_hidden_startupinfo(), creationflags=_creationflags())
    except subprocess.TimeoutExpired as exc:
        raise ProcesadorPdfError("Microsoft Office tardó demasiado en convertir el archivo") from exc
    except OSError as exc:
        raise ProcesadorPdfError(f"No se pudo iniciar Microsoft Office: {exc}") from exc
    if r.returncode != 0 or not out.exists():
        detail = (r.stderr or r.stdout).strip().splitlines()
        raise ProcesadorPdfError("Microsoft Office no pudo convertir el archivo"
                                 + (f": {detail[0]}" if detail else ""))


def _convert_libreoffice(src: Path, out: Path):
    soffice = find_libreoffice()
    if soffice is None:
        raise ProcesadorPdfError("LibreOffice no está instalado")
    with tempfile.TemporaryDirectory(prefix="procesador_pdf_lo_") as tmp:
        tmp = Path(tmp)
        profile = (tmp / "perfil").resolve().as_uri()
        try:
            r = subprocess.run([str(soffice), f"-env:UserInstallation={profile}", "--headless", "--norestore",
                                "--convert-to", "pdf", "--outdir", str(tmp), str(src.resolve())],
                               capture_output=True, text=True, timeout=_TIMEOUT,
                               startupinfo=_hidden_startupinfo(), creationflags=_creationflags())
        except subprocess.TimeoutExpired as exc:
            raise ProcesadorPdfError("LibreOffice tardó demasiado en convertir el archivo") from exc
        except OSError as exc:
            raise ProcesadorPdfError(f"No se pudo iniciar LibreOffice: {exc}") from exc
        produced = tmp / (src.stem + ".pdf")
        if not produced.exists():
            detail = (r.stderr or r.stdout).strip().splitlines()
            raise ProcesadorPdfError("LibreOffice no pudo convertir el archivo"
                                     + (f": {detail[-1]}" if detail else ""))
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(produced), str(out))


# ============================================================== motor interno (HTML + PyMuPDF Story)
_CSS = """
body { font-family: sans-serif; font-size: %(size)spt; line-height: 1.25; }
p { margin: 0 0 6pt 0; }
h1 { font-size: 1.8em; margin: 10pt 0 6pt 0; } h2 { font-size: 1.5em; margin: 9pt 0 5pt 0; }
h3 { font-size: 1.25em; margin: 8pt 0 4pt 0; } h4, h5, h6 { font-size: 1.1em; margin: 6pt 0 3pt 0; }
table { border-collapse: collapse; margin: 4pt 0 8pt 0; }
td, th { border: 0.5pt solid #888; padding: 2pt 4pt; vertical-align: top; }
th { background-color: #eeeeee; font-weight: bold; }
td p, th p { margin: 0; }
h1.titulo { font-size: 2.2em; }
ul, ol { margin: 0 0 6pt 18pt; }
img { max-width: 100%%; }
.hoja { font-size: 1.2em; font-weight: bold; margin: 0 0 6pt 0; }
"""


def _story_to_pdf(body: str, out: Path, page: pymupdf.Rect, margins: tuple[float, float, float, float],
                  size: float = 11) -> int:
    """Compone HTML en páginas PDF. ``margins``: (izquierda, arriba, derecha, abajo) en puntos."""
    story = pymupdf.Story(html=body, user_css=_CSS % {"size": size})
    where = pymupdf.Rect(page.x0 + margins[0], page.y0 + margins[1], page.x1 - margins[2], page.y1 - margins[3])
    count = 0

    def write(tmp: Path):
        nonlocal count
        writer = pymupdf.DocumentWriter(str(tmp))
        more = 1
        while more:
            dev = writer.begin_page(page)
            more, _ = story.place(where)
            story.draw(dev)
            writer.end_page()
            count += 1
            if count > 5000:
                break
        writer.close()

    _atomic(out, write)
    return count


def _docx_page(src: Path) -> tuple[pymupdf.Rect, tuple[float, float, float, float]]:
    try:
        from docx import Document
        sec = Document(str(src)).sections[0]
        w, h = sec.page_width.pt, sec.page_height.pt
        m = (sec.left_margin.pt, sec.top_margin.pt, sec.right_margin.pt, sec.bottom_margin.pt)
        if w > 0 and h > 0:
            return pymupdf.Rect(0, 0, w, h), tuple(max(18, min(v, 144)) for v in m)
    except Exception:
        pass
    return pymupdf.paper_rect("a4"), (72, 72, 72, 72)


_STYLE_MAP = """
p[style-name='Title'] => h1.titulo:fresh
p[style-name='Título'] => h1.titulo:fresh
p[style-name='Subtitle'] => h2:fresh
p[style-name='Subtítulo'] => h2:fresh
"""


def _word_internal(src: Path, out: Path) -> int:
    if src.suffix.lower() != ".docx":
        raise ProcesadorPdfError(f"El motor integrado solo lee archivos .docx. Para «{src.suffix}» instale "
                                 "Microsoft Word o LibreOffice, o guarde el archivo como .docx.")
    import mammoth

    def image(img):
        with img.open() as f:
            data = base64.b64encode(f.read()).decode("ascii")
        return {"src": f"data:{img.content_type};base64,{data}"}

    with open(src, "rb") as f:
        result = mammoth.convert_to_html(f, convert_image=mammoth.images.img_element(image), style_map=_STYLE_MAP)
    page, margins = _docx_page(src)
    return _story_to_pdf(f"<body>{result.value}</body>", out, page, margins)


def _cell_html(cell, number_format: str) -> str:
    v = cell.value
    if v is None:
        return ""
    if isinstance(v, float):
        if number_format.endswith("%"):
            text = f"{v * 100:.{max(0, number_format.count('0') - 1)}f}%"
        else:
            text = f"{v:,.2f}" if not v.is_integer() else f"{int(v):,}"
    elif hasattr(v, "strftime"):
        text = v.strftime("%d/%m/%Y %H:%M") if getattr(v, "hour", 0) or getattr(v, "minute", 0) else v.strftime("%d/%m/%Y")
    else:
        text = str(v)
    return html.escape(text).replace("\n", "<br/>")


def _sheet_html(ws) -> tuple[str, int]:
    if ws.max_row == 1 and ws.max_column == 1 and ws.cell(1, 1).value is None:
        return "", 0
    merged = {}
    skip = set()
    for rng in ws.merged_cells.ranges:
        merged[(rng.min_row, rng.min_col)] = (rng.max_row - rng.min_row + 1, rng.max_col - rng.min_col + 1)
        for r in range(rng.min_row, rng.max_row + 1):
            for c in range(rng.min_col, rng.max_col + 1):
                if (r, c) != (rng.min_row, rng.min_col):
                    skip.add((r, c))
    # Se recorta a la zona con datos (ws.max_row/max_column pueden incluir celdas vacías con formato)
    last_row = last_col = 0
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is not None:
                last_row, last_col = max(last_row, cell.row), max(last_col, cell.column)
    if not last_row:
        return "", 0
    rows = []
    for r in range(1, last_row + 1):
        cells = []
        for c in range(1, last_col + 1):
            if (r, c) in skip:
                continue
            cell = ws.cell(r, c)
            style = []
            if cell.font is not None and cell.font.b:
                style.append("font-weight:bold")
            if cell.font is not None and cell.font.i:
                style.append("font-style:italic")
            align = cell.alignment.horizontal if cell.alignment is not None else None
            if align in ("center", "right", "left"):
                style.append(f"text-align:{align}")
            elif isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
                style.append("text-align:right")
            fill = cell.fill
            if fill is not None and fill.fill_type == "solid" and isinstance(fill.fgColor.rgb, str) \
                    and len(fill.fgColor.rgb) == 8 and fill.fgColor.rgb not in ("00000000", "FFFFFFFF"):
                style.append(f"background-color:#{fill.fgColor.rgb[2:]}")
            span = merged.get((r, c))
            attrs = ""
            if span:
                attrs = (f' rowspan="{span[0]}"' if span[0] > 1 else "") + (f' colspan="{span[1]}"' if span[1] > 1 else "")
            st = f' style="{";".join(style)}"' if style else ""
            cells.append(f"<td{attrs}{st}>{_cell_html(cell, cell.number_format or '')}</td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    return "<table>" + "".join(rows) + "</table>", last_col


def _excel_internal(src: Path, out: Path, sheets: list[str] | None) -> int:
    ext = src.suffix.lower()
    if ext == ".csv":
        import csv
        raw = src.read_bytes()
        text = raw.decode("utf-8-sig", errors="replace")
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.reader(text.splitlines(), dialect))
        ncols = max((len(r) for r in rows), default=0)
        body = "<table>" + "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>"
                                   for r in rows) + "</table>"
        parts = [(src.stem, body, ncols)]
    elif ext in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        wb = load_workbook(str(src), data_only=True)
        names = sheets or wb.sheetnames
        missing = [n for n in names if n not in wb.sheetnames]
        if missing:
            raise ProcesadorPdfError(f"Hojas inexistentes: {', '.join(missing)}")
        parts = []
        for name in names:
            body, ncols = _sheet_html(wb[name])
            if body:
                parts.append((name, body, ncols))
        wb.close()
    else:
        raise ProcesadorPdfError(f"El motor integrado lee .xlsx, .xlsm y .csv. Para «{ext}» instale Microsoft "
                                 "Excel o LibreOffice, o guarde el archivo como .xlsx.")
    if not parts:
        raise ProcesadorPdfError("El libro no tiene datos")
    widest = max(p[2] for p in parts)
    landscape = widest > 7
    page = pymupdf.paper_rect("a4-l" if landscape else "a4")
    size = 10 if widest <= 7 else (8 if widest <= 12 else 6.5)
    body = "".join(
        (f'<div class="hoja">{html.escape(name)}</div>' if len(parts) > 1 else "") + table
        + ('<p style="page-break-after:always"></p>' if i < len(parts) - 1 else "")
        for i, (name, table, _) in enumerate(parts))
    return _story_to_pdf(f"<body>{body}</body>", out, page, (36, 36, 36, 36), size)


def _office_to_pdf(input: PathLike, output: PathLike, kind: str, engine: str, sheets=None) -> ConversionReport:
    src = Path(input)
    if not src.is_file():
        raise ProcesadorPdfError(f"No existe el archivo '{src}'")
    if engine not in ENGINES:
        raise ProcesadorPdfError(f"Motor no válido: {engine}. Opciones: {', '.join(ENGINES)}")
    out = Path(output)
    candidates = available_engines(kind) if engine == "auto" else [engine]
    if engine == "auto" and sheets and kind == "excel":
        candidates = ["interno"]        # elegir hojas solo es posible con el motor integrado
    errors = []
    for eng in candidates:
        try:
            if eng == "office":
                if not _office_app_installed("Word.Application" if kind == "word" else "Excel.Application"):
                    raise ProcesadorPdfError("Microsoft Office no está instalado")
                _convert_office(src, out, kind)
            elif eng == "libreoffice":
                _convert_libreoffice(src, out)
            elif kind == "word":
                _word_internal(src, out)
            else:
                _excel_internal(src, out, sheets)
            with pymupdf.open(out) as d:
                pages = d.page_count
            rep = ConversionReport(out, pages=pages, engine=eng)
            if errors:
                rep.notes.append("Otros motores fallaron: " + "; ".join(errors))
            if eng == "interno" and kind == "word":
                rep.notes.append("El motor integrado no incluye encabezados, pies de página ni diseño complejo.")
            return rep
        except ProcesadorPdfError as exc:
            if engine != "auto":
                raise
            errors.append(f"{ENGINE_NAMES[eng]}: {exc}")
    raise ProcesadorPdfError("No se pudo convertir el archivo.\n" + "\n".join(errors))


def word_to_pdf(input: PathLike, output: PathLike, *, engine: str = "auto") -> ConversionReport:
    """Convierte un documento de Word (.docx; .doc/.odt/.rtf con Office o LibreOffice) a PDF.

    ``engine``: ``"auto"``, ``"office"``, ``"libreoffice"`` o ``"interno"`` (ver el módulo).
    """
    return _office_to_pdf(input, output, "word", engine)


def excel_to_pdf(input: PathLike, output: PathLike, *, engine: str = "auto",
                 sheets: list[str] | None = None) -> ConversionReport:
    """Convierte un libro de Excel (.xlsx, .xlsm, .csv; .xls/.ods con Office o LibreOffice) a PDF.

    ``sheets``: nombres de las hojas a incluir (solo con el motor integrado); por defecto todas.
    """
    return _office_to_pdf(input, output, "excel", engine, sheets)


def office_to_pdf(input: PathLike, output: PathLike, *, engine: str = "auto") -> ConversionReport:
    """Word o Excel a PDF según la extensión del archivo."""
    ext = Path(input).suffix.lower()
    if ext in WORD_EXTENSIONS:
        return word_to_pdf(input, output, engine=engine)
    if ext in EXCEL_EXTENSIONS:
        return excel_to_pdf(input, output, engine=engine)
    raise ProcesadorPdfError(f"Formato no admitido: «{ext}»")
