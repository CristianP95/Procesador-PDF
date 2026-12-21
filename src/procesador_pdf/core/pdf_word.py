"""Convertir PDF a Word (.docx) con PyMuPDF y python-docx, sin programas externos.

La conversión tiene dos fases. ``_analyse`` lee cada página y la reduce a elementos sencillos
(líneas de texto, tablas, imágenes y gráficos). Con todas las páginas leídas se deducen los datos que
dependen del conjunto (letra del cuerpo, encabezados y pies repetidos, márgenes) y ``_Writer`` escribe el
documento con las herramientas propias de Word: estilos de título, listas, columnas, celdas combinadas.
"""
from __future__ import annotations

import io
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

import pymupdf

from ._io import PathLike, open_pdf
from .errors import ProcesadorPdfError
from .pages import parse_page_ranges

_TEXT_FLAGS = ((pymupdf.TEXTFLAGS_DICT | getattr(pymupdf, "TEXT_COLLECT_STYLES", 0))
               & ~pymupdf.TEXT_PRESERVE_IMAGES)
_BULLETS = str.maketrans({"\uf0b7": "•", "\uf0a7": "▪", "\uf076": "•", "\uf0d8": "➢", "\uf0fc": "✓",
                          "\uf02d": "-", "\uf0a8": "□", "\u00a0": " ", "\u00ad": "-"})
# Caracteres que un archivo .docx (XML) no admite
_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_BULLET = re.compile(r"^([•·▪●○◦■□➢✓–\-*])\s+(?=\S)")
_NUMBER = re.compile(r"^(\d{1,2})\.\s+(?=\S)")
_OTHER_MARK = re.compile(r"^(\d{1,2}(\.\d{1,2})+\.?|\d{1,2}\)|\(?[a-zA-Z]\)|[ivx]{1,4}[.)])\s+(?=\S)")
_FONTS = {"helvetica": "Arial", "arialmt": "Arial", "arial": "Arial", "times": "Times New Roman",
          "timesroman": "Times New Roman", "timesnewromanps": "Times New Roman",
          "timesnewromanpsmt": "Times New Roman", "timesnewroman": "Times New Roman",
          "courier": "Courier New", "couriernew": "Courier New", "couriernewpsmt": "Courier New",
          "couriernewps": "Courier New"}
# Alto de renglón de cada letra respecto a su tamaño; en las demás es cercano a 1,16
_LINE_HEIGHT = {"Calibri": 1.22, "Carlito": 1.22, "Verdana": 1.215, "Tahoma": 1.21, "Segoe UI": 1.33}
_DESCENT = 0.22
# Fechas, horas y cifras: en una tabla sin líneas entre filas, cada una indica una fila
_VALUE = re.compile(r"^[(+\-]?\$?\s*-?\d[\d.,:/\- ]*\)?[+\-]?$")


# ============================================================== elementos de una página
@dataclass
class Span:
    text: str
    x0: float
    x1: float
    size: float
    font: str = ""
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False
    superscript: bool = False
    color: int = 0
    link: str | None = None

    def style(self):
        return (self.size, self.font, self.bold, self.italic, self.underline, self.strike, self.superscript,
                self.color, self.link)


@dataclass
class Line:
    spans: list[Span]
    x0: float
    y0: float
    x1: float
    y1: float
    base: float
    block: int = 0

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans)

    @property
    def size(self) -> float:
        return max((s.size for s in self.spans if s.text.strip()), default=self.spans[0].size)

    @property
    def bold(self) -> bool:
        return all(s.bold for s in self.spans if s.text.strip())


@dataclass
class Cell:
    row: int
    col: int
    rowspan: int
    colspan: int
    rect: tuple
    lines: list[Line]
    fill: str | None = None


@dataclass
class Table:
    x0: float
    y0: float
    x1: float
    y1: float
    cols: list[float]
    rows: list[float]
    cells: list[Cell]

    def row_text(self, r: int) -> list[str]:
        return [" ".join(ln.text for ln in c.lines) for c in self.cells if c.row == r]


@dataclass
class Picture:
    x0: float
    y0: float
    x1: float
    y1: float
    load: Callable[[pymupdf.Document], bytes]
    key: object = None
    page: int = 0
    anchored: bool = False


@dataclass
class Rule:
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass
class PageData:
    number: int
    width: float
    height: float
    lines: list[Line] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    pictures: list[Picture] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    recognized: bool = False         # texto invisible de una página escaneada

    def items(self) -> list:
        return [*self.lines, *self.tables, *self.pictures]


@dataclass
class Band:
    """Franja horizontal de la página con una o varias columnas de elementos."""
    columns: list[list]
    bounds: list[tuple[float, float]]
    y0: float
    y1: float


# ============================================================== fase 1: lectura
def _clean(text: str) -> str:
    return _ILLEGAL.sub("", text.translate(_BULLETS))


def _font_name(raw: str) -> str:
    base = re.split(r"[-,]", raw.split("+")[-1])[0]
    key = re.sub(r"[^a-z]", "", base.lower())
    if key in _FONTS:
        return _FONTS[key]
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base).strip()


def _make_span(s: dict, text: str, x0: float, x1: float, links: list, strokes: list) -> Span:
    name, flags, extra = s["font"].lower(), s["flags"], s.get("char_flags", 0)
    y = (s["bbox"][1] + s["bbox"][3]) / 2
    link = next((uri for r, uri in links if r.y0 <= y <= r.y1
                 and min(r.x1, x1) - max(r.x0, x0) > 0.6 * max(x1 - x0, 0.1)), None)
    # MuPDF también toma por subrayado los bordes de una tabla: se exige un trazo del ancho del texto
    marked = extra & 3 and any(
        abs((t.y0 + t.y1) / 2 - y) < s["size"] and min(t.x1, x1) - max(t.x0, x0) > 0.6 * max(x1 - x0, 0.1)
        and t.x0 > s["line"][0] - 4 and t.x1 < s["line"][1] + 4 for t in strokes)
    return Span(text, x0, x1, round(s["size"] * 2) / 2 or 1, _font_name(s["font"]),
                bool(flags & 16) or "bold" in name, bool(flags & 2) or "italic" in name or "oblique" in name,
                bool(marked and extra & 2), bool(marked and extra & 1), bool(flags & 1), s.get("color") or 0, link)


def _trim(line: Line) -> Line | None:
    """Quita los espacios de los extremos, que falsean el ancho real de la línea."""
    while line.spans and not line.spans[-1].text.strip():
        line.spans.pop()
    while line.spans and not line.spans[0].text.strip():
        line.spans.pop(0)
    if not line.spans:
        return None
    first, last = line.spans[0], line.spans[-1]
    for s, new, side in ((first, first.text.lstrip(), "x0"), (last, last.text.rstrip(), "x1")):
        gap = (s.x1 - s.x0) * (len(s.text) - len(new)) / max(len(s.text), 1) * 0.6
        s.text = new
        setattr(s, side, getattr(s, side) + (gap if side == "x0" else -gap))
    line.x0, line.x1 = first.x0, last.x1
    return line


def _join(a: Line, b: Line, separator: str):
    if separator and not (separator == " " and (a.text.endswith(" ") or b.text.startswith(" "))):
        a.spans[-1].text += separator
    a.spans += b.spans
    a.x1, a.y0, a.y1 = max(a.x1, b.x1), min(a.y0, b.y0), max(a.y1, b.y1)


def _merge_fragments(lines: list[Line], limit: float | None, justified: bool = False) -> list[Line]:
    """Une los fragmentos de un mismo renglón.

    Con ``limit`` solo une los separados por menos de ``limit`` veces el tamaño de letra; sin él une todos,
    con una tabulación donde el espacio es grande.
    """
    out: list[Line] = []
    rows: list[list[Line]] = []
    for ln in sorted(lines, key=lambda v: (v.base, v.x0)):
        if rows and abs(rows[-1][0].base - ln.base) <= 0.25 * min(ln.size, rows[-1][0].size):
            rows[-1].append(ln)
        else:
            rows.append([ln])
    for row in rows:
        row.sort(key=lambda v: v.x0)
        current = row[0]
        for ln in row[1:]:
            gap, size = ln.x0 - current.x1, max(ln.size, current.size)
            if gap < -size or (limit is not None and gap > limit * size):
                out.append(current)
                current = ln
            else:
                wide = limit is None and gap > (4 if justified else 1.6) * size
                mark = _BULLET.match(current.text + " x") or re.fullmatch(r"(\d{1,2}|[a-zA-Z])[.)]", current.text)
                _join(current, ln, "\t" if wide and not mark else " " if gap > 0.15 * size else "")
        out.append(current)
    return out


def _upright(page: pymupdf.Page):
    """Deja la página sin giro y con el texto en horizontal."""
    if page.rotation:
        page.remove_rotation()
    count = Counter()
    for b in page.get_text("dict", flags=0)["blocks"]:
        for ln in b.get("lines", []):
            d = ln["dir"]
            count[(round(d[0]), round(d[1]))] += sum(len(s["text"]) for s in ln["spans"])
    if count:
        turn = {(0, 1): 270, (0, -1): 90, (-1, 0): 180}.get(count.most_common(1)[0][0])
        if turn:
            page.set_rotation(turn)
            page.remove_rotation()


def _raw_lines(page: pymupdf.Page, links: list, strokes: list, chars: bool) -> tuple[list, bool]:
    """Líneas de la página; con ``chars`` incluye la posición de cada letra (para repartirlas en celdas)."""
    out, hidden, visible = [], 0, 0
    data = page.get_text("rawdict" if chars else "dict", flags=_TEXT_FLAGS)
    for n, b in enumerate(data["blocks"]):
        for ln in b.get("lines", []):
            spans, letters = [], []
            for s in ln["spans"]:
                s["line"] = ln["bbox"][0], ln["bbox"][2]
                text = "".join(c["c"] for c in s["chars"]) if chars else s["text"]
                if s.get("alpha", 255) == 0:
                    hidden += len(text.strip())
                else:
                    visible += len(text.strip())
                clean = _clean(text)
                if clean:
                    spans.append(_make_span(s, clean, s["bbox"][0], s["bbox"][2], links, strokes))
                if chars:
                    letters += [(c["c"], c["bbox"], s) for c in s["chars"]]
            if not spans:
                continue
            x0, y0, x1, y1 = ln["bbox"]
            line = _trim(Line(spans, x0, y0, x1, y1, ln["spans"][0]["origin"][1], n))
            if line and pymupdf.Rect(x0, y0, x1, y1).intersects(page.rect):
                out.append((line, letters))
    return out, hidden > visible


def _split_by_cells(letters, cells: list[Cell], links: list, strokes: list) -> list[tuple[Cell, Line]]:
    """Reparte las letras de una línea entre las celdas: una misma línea del PDF puede cruzar varias."""
    parts: list[tuple[Cell, list]] = []
    for ch, bbox, s in letters:
        x, y = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
        cell = next((c for c in cells if c.rect[0] <= x < c.rect[2] and c.rect[1] <= y < c.rect[3]), None)
        if cell is None:
            continue
        if not parts or parts[-1][0] is not cell:
            parts.append((cell, []))
        parts[-1][1].append((ch, bbox, s))
    out = []
    for cell, chars in parts:
        spans, start = [], 0
        for i in range(1, len(chars) + 1):
            if i == len(chars) or chars[i][2] is not chars[start][2]:
                text = _clean("".join(c[0] for c in chars[start:i]))
                if text:
                    spans.append(_make_span(chars[start][2], text, chars[start][1][0], chars[i - 1][1][2],
                                            links, strokes))
                start = i
        if spans:
            line = _trim(Line(spans, spans[0].x0, min(c[1][1] for c in chars), spans[-1].x1,
                              max(c[1][3] for c in chars), chars[0][2]["origin"][1]))
            if line:
                out.append((cell, line))
    return out


def find_page_tables(page: pymupdf.Page) -> list:
    """Tablas con líneas de la página.

    ``use_layout=False``: sin el modelo de análisis de diseño de PyMuPDF, que necesita onnxruntime
    y numpy (más de 100 MB) y no se incluye en el ejecutable.
    """
    try:
        try:
            return list(page.find_tables(use_layout=False).tables)
        except TypeError:          # PyMuPDF anterior a 1.27, sin el parámetro
            return list(page.find_tables().tables)
    except Exception:
        return []


def _edges(values: list[float]) -> list[float]:
    out: list[float] = []
    for v in sorted(values):
        if not out or v - out[-1] > 2.5:
            out.append(v)
    return out


def _build_table(found, drawings: list) -> Table | None:
    rects = [c for row in found.rows for c in row.cells if c]
    if not rects:
        return None
    cols = _edges([v for r in rects for v in (r[0], r[2])])
    rows = _edges([v for r in rects for v in (r[1], r[3])])
    if len(cols) < 2 or len(rows) < 2:
        return None

    def nearest(edges, v):
        return min(range(len(edges)), key=lambda i: abs(edges[i] - v))

    cells, used = [], set()
    for r in rects:
        c0, c1, r0, r1 = nearest(cols, r[0]), nearest(cols, r[2]), nearest(rows, r[1]), nearest(rows, r[3])
        area = {(i, j) for i in range(r0, r1) for j in range(c0, c1)}
        if not area or area & used:
            continue
        used |= area
        cells.append(Cell(r0, c0, r1 - r0, c1 - c0, tuple(r), [], _fill_at(r, drawings)))
    return Table(cols[0], rows[0], cols[-1], rows[-1], cols, rows, cells)


def _split_rows(t: Table):
    """Separa las filas agrupadas en una sola, que es lo que se detecta si solo hay líneas entre columnas.

    Hay varias filas si dos columnas tienen varios renglones y una trae un dato en cada uno; los renglones
    sin ese dato continúan el texto de la fila anterior.
    """
    r = 0
    while r < len(t.rows) - 1:
        cells = [c for c in t.cells if c.row <= r < c.row + c.rowspan]
        several = [c for c in cells if len(c.lines) > 1]
        anchors = [c for c in several if all(_VALUE.match(ln.text) for ln in c.lines)]
        if len(several) < 2 or not anchors or any(c.rowspan > 1 for c in cells):
            r += 1
            continue
        anchor = max(anchors, key=lambda c: len(c.lines))
        tops = [min(ln.y0 for c in cells for ln in c.lines
                    if abs(ln.base - a.base) <= 0.4 * a.size) for a in anchor.lines]
        if min(ln.base for c in cells for ln in c.lines) < anchor.lines[0].base - 0.4 * anchor.lines[0].size:
            r += 1
            continue
        limits = [t.rows[r], *(y - 0.5 for y in tops[1:]), t.rows[r + 1]]
        extra = len(limits) - 2
        for c in t.cells:
            if c.row > r:
                c.row += extra
        for c in cells:
            t.cells.remove(c)
            for i, (a, b) in enumerate(zip(limits, limits[1:])):
                inside = [ln for ln in c.lines if (i == 0 or (ln.y0 + ln.y1) / 2 >= a)
                          and (i == extra or (ln.y0 + ln.y1) / 2 < b)]
                t.cells.append(Cell(r + i, c.col, 1, c.colspan, (c.rect[0], a, c.rect[2], b), inside, c.fill))
        t.rows[r:r + 2] = limits
        r += extra + 1


def _even_sizes(data: PageData):
    """El tamaño del texto reconocido varía de palabra a palabra: se deja uno por línea."""
    def middle(spans):
        sizes = sorted(s.size for s in spans for _ in s.text)
        return sizes[len(sizes) // 2]
    if not data.lines:
        return
    usual = round(middle([s for ln in data.lines for s in ln.spans]))
    for ln in data.lines:
        size = middle(ln.spans)
        size = usual if abs(size - usual) < 0.25 * usual else round(size)
        for s in ln.spans:
            s.size = max(size, 4)


def _fill_at(rect, drawings: list) -> str | None:
    """Color de fondo: el último relleno que cubre la celda."""
    cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
    area = (rect[2] - rect[0]) * (rect[3] - rect[1])
    color = None
    for d in drawings:
        r = d["rect"]
        if d.get("fill") and r.x0 <= cx <= r.x1 and r.y0 <= cy <= r.y1:
            inter = r & pymupdf.Rect(rect)
            if not inter.is_empty and inter.get_area() >= 0.6 * area:
                color = "".join(f"{round(max(0, min(1, c)) * 255):02X}" for c in d["fill"])
    return None if color == "FFFFFF" else color


def _image_bytes(pno: int, info: dict) -> Callable[[pymupdf.Document], bytes]:
    rect, xref, matrix = pymupdf.Rect(info["bbox"]), info.get("xref", 0), info["transform"]
    straight = abs(matrix[1]) < 0.01 and abs(matrix[2]) < 0.01 and matrix[0] > 0 and matrix[3] > 0

    def load(doc: pymupdf.Document) -> bytes:
        if xref and straight:
            data = doc.extract_image(xref)
            if data and data.get("smask"):
                try:         # transparencia: sin la máscara el fondo sale negro
                    base = pymupdf.Pixmap(data["image"])
                    if base.alpha:
                        base = pymupdf.Pixmap(base, 0)
                    if base.colorspace is None or base.colorspace.n > 3:
                        base = pymupdf.Pixmap(pymupdf.csRGB, base)
                    return pymupdf.Pixmap(base, pymupdf.Pixmap(doc.extract_image(data["smask"])["image"])
                                          ).tobytes("png")
                except Exception:
                    pass
            elif data and data["ext"] == "png" or data and data["ext"] in ("jpeg", "jpg") and data["colorspace"] < 4:
                return data["image"]
        return _render(doc[pno], rect)

    return load


def _render(page: pymupdf.Page, rect: pymupdf.Rect) -> bytes:
    clip = rect & page.rect
    dpi = min(200, 72 * 3000 / max(clip.width, clip.height, 1))
    return page.get_pixmap(clip=clip, dpi=int(dpi)).tobytes("png")


def _graphics(page: pymupdf.Page, drawings: list, data: PageData, busy: list) -> list[Picture]:
    """Gráficos hechos con líneas y figuras: se copian como imagen junto con sus rótulos."""
    loose = [d for d in drawings if not any(d["rect"] in b for b in busy)
             and d["rect"].get_area() < 0.85 * page.rect.get_area()]
    solid = [d for d in loose if min(d["rect"].width, d["rect"].height) > 2]
    if len(solid) < 3:
        return []
    out = []
    for r in page.cluster_drawings(drawings=loose, x_tolerance=14, y_tolerance=6):
        r = pymupdf.Rect(r)
        inside = [d for d in solid if d["rect"] in r + (-1, -1, 1, 1)]
        if r.width < 40 or r.height < 30 or len(inside) < 3 or any(r.intersects(b) for b in busy):
            continue
        text = [ln for ln in data.lines if _within(ln, r)]
        if sum((ln.x1 - ln.x0) * (ln.y1 - ln.y0) for ln in text) > 0.2 * r.get_area() \
                or any(len(ln.text) > 60 for ln in text):
            continue                         # recuadros con texto, no un gráfico
        for ln in data.lines:                # rótulos de los ejes, justo fuera del dibujo
            box = pymupdf.Rect(ln.x0, ln.y0, ln.x1, ln.y1)
            if len(ln.text) <= 12 and box.intersects(r + (-14, -14, 14, 14)):
                r |= box
        data.lines = [ln for ln in data.lines if not _within(ln, r)]
        clip = pymupdf.Rect(r + (-2, -2, 2, 2)) & page.rect
        out.append(Picture(clip.x0, clip.y0, clip.x1, clip.y1,
                           lambda doc, n=page.number, c=clip: _render(doc[n], c), page=page.number))
    return out


def _within(it, r) -> bool:
    return r[0] <= (it.x0 + it.x1) / 2 <= r[2] and r[1] <= (it.y0 + it.y1) / 2 <= r[3]


def _analyse(doc: pymupdf.Document, pno: int) -> PageData:
    page = doc[pno]
    _upright(page)
    page = doc[pno]
    data = PageData(pno, page.rect.width, page.rect.height)
    links = [(pymupdf.Rect(k["from"]), k["uri"]) for k in page.get_links() if k.get("uri")]
    drawings = page.get_drawings()
    strokes = [d["rect"] for d in drawings if d["rect"].height <= 2.5 and d["rect"].width > 1]

    if len(drawings) > 1 or any(len(d["items"]) > 3 for d in drawings):
        built = [t for t in (_build_table(f, drawings) for f in find_page_tables(page)) if t]
        built.sort(key=lambda t: -(t.x1 - t.x0) * (t.y1 - t.y0))
        for t in built:              # una tabla dentro de otra ya está incluida en la mayor
            if not any(_within(t, (o.x0, o.y0, o.x1, o.y1)) for o in data.tables):
                data.tables.append(t)

    raw, data.recognized = _raw_lines(page, links, strokes, bool(data.tables))
    for line, letters in raw:
        table = next((t for t in data.tables if line.y0 < t.y1 and line.y1 > t.y0
                      and line.x0 < t.x1 and line.x1 > t.x0
                      and t.y0 <= (line.y0 + line.y1) / 2 <= t.y1), None)
        parts = _split_by_cells(letters, table.cells, links, strokes) if table else []
        if parts:
            for cell, part in parts:
                cell.lines.append(part)
        else:
            data.lines.append(line)
    for t in data.tables:
        for c in t.cells:
            c.lines = _merge_fragments(c.lines, None)
        _split_rows(t)
    data.lines = _merge_fragments(data.lines, 1.2)
    if data.recognized:
        _even_sizes(data)

    boxes = [pymupdf.Rect(t.x0, t.y0, t.x1, t.y1) + (-2, -2, 2, 2) for t in data.tables]
    for info in page.get_image_info(hashes=True, xrefs=True):
        r = pymupdf.Rect(info["bbox"]) & page.rect
        if r.is_empty or r.width < 4 or r.height < 4:
            continue
        full = r.get_area() > 0.7 * page.rect.get_area()
        if full and data.recognized:
            continue                 # la imagen del escaneo repetiría el texto reconocido
        pic = Picture(r.x0, r.y0, r.x1, r.y1, _image_bytes(pno, info),
                      (info.get("digest"), *(round(v / 3) for v in r)), pno)
        beside = any(ln.y0 < r.y1 - 3 and ln.y1 > r.y0 + 3 for ln in data.lines)
        pic.anchored = full or beside or any(r.intersects(b) for b in boxes)
        data.pictures.append(pic)
    busy = boxes + [pymupdf.Rect(p.x0, p.y0, p.x1, p.y1) for p in data.pictures]
    data.pictures += _graphics(page, drawings, data, busy)
    graphic = busy + [pymupdf.Rect(p.x0, p.y0, p.x1, p.y1) for p in data.pictures]
    for d in drawings:
        r = d["rect"]
        if r.height <= 3 and r.width > 0.4 * page.rect.width and not any(r in g for g in graphic):
            data.rules.append(Rule(r.x0, r.y0, r.x1, r.y1))
    return data


# ============================================================== encabezados y pies repetidos
@dataclass
class Running:
    """Encabezado o pie de página común a todo el documento."""
    lines: list[Line] = field(default_factory=list)
    pictures: list[Picture] = field(default_factory=list)
    first_page_differs: bool = False
    offset: int = 0                  # número impreso menos posición de la página

    def __bool__(self):
        return bool(self.lines or self.pictures)


def _take_running(pages: list[PageData], top: bool) -> Running:
    """Separa del cuerpo las líneas e imágenes que se repiten en la misma posición de cada página."""
    out = Running()
    if len(pages) < 2:
        return out

    def key(p: PageData, it):
        y = it.y0 if top else p.height - it.y1
        if isinstance(it, Picture):
            return ("img", it.key) if it.key else None
        return "txt", re.sub(r"\d+", "#", it.text), round(y / 4)

    def edge(p: PageData) -> list:
        limit = 0.14 * p.height
        items = [*p.lines, *p.pictures]
        return [it for it in sorted(items, key=lambda i: i.y0 if top else -i.y1)
                if (it.y1 <= limit if top else it.y0 >= p.height - limit)]

    seen = [{key(p, it): it for it in edge(p)} for p in pages]
    common = set(seen[-1])
    for s in seen[1:-1]:
        common &= set(s)
    common.discard(None)
    if len(pages) == 2:
        common &= set(seen[0])
    elif common and not common <= set(seen[0]):
        if common & set(seen[0]):
            common &= set(seen[0])
        else:
            out.first_page_differs = True
    # Solo lo que está pegado al borde: tras la primera línea propia de una página empieza el cuerpo
    for p in pages[1 if out.first_page_differs else 0:]:
        reached = set()
        for it in edge(p):
            beside = [o for o in p.lines if isinstance(it, Line) and abs(o.base - it.base) < 2]
            if any(key(p, o) not in common for o in [it, *beside]):
                break
            reached.add(key(p, it))
        common &= reached
    # Lo que cambia de una página a otra solo puede ser el número de página
    numbers = {}
    for k in list(common):
        if k[0] != "txt" or "#" not in k[1]:
            continue
        digits = [re.findall(r"\d+", s[k].text) for s in seen if k in s]
        position = [i for i, s in enumerate(seen) if k in s]
        varying = [i for i in range(len(digits[0])) if len({d[i] for d in digits}) > 1]
        offsets = {int(d[varying[0]]) - n for d, n in zip(digits, position)} if len(varying) == 1 else set()
        if varying and (len(offsets) != 1 or min(offsets) < 0):
            common.discard(k)
        elif varying:
            numbers[k], out.offset = varying[0], offsets.pop() - 1
    if not common:
        return Running()
    limit = max(it.y1 if top else pages[-1].height - it.y0 for k, it in seen[-1].items() if k in common) + 8
    for p in pages:
        gone = {id(it) for it in edge(p) if key(p, it) in common}
        p.lines = [it for it in p.lines if id(it) not in gone]
        p.pictures = [it for it in p.pictures if id(it) not in gone]
        p.rules = [r for r in p.rules if (r.y0 > limit if top else r.y1 < p.height - limit)]
    source = seen[-1]
    for k in common:
        it = source[k]
        if k[0] == "img":
            it.anchored = True
            out.pictures.append(it)
        else:
            if k in numbers:
                _mark_number(it, numbers[k])
            out.lines.append(it)
    out.lines = _merge_fragments(out.lines, None)
    return out


_PAGE_MARK = "\ue000"


def _mark_number(line: Line, index: int):
    n = -1
    for s in line.spans:
        def swap(m):
            nonlocal n
            n += 1
            return _PAGE_MARK if n == index else m.group()
        s.text = re.sub(r"\d+", swap, s.text)


# ============================================================== columnas y párrafos
def _gutter(lines: list[Line], x0: float, x1: float, page_width: float):
    """Separación vertical entre dos columnas de texto corrido: ``(x, y inicial, y final)``."""
    best = None
    x = x0 + 0.15 * page_width
    ordered = sorted(lines, key=lambda v: v.y0)
    while x < x1 - 0.15 * page_width:
        run: list[Line] = []
        for ln in [*ordered, None]:
            if ln is not None and not (ln.x0 < x + 4 and ln.x1 > x - 4):
                run.append(ln)
                continue
            left, right = [v for v in run if v.x1 <= x], [v for v in run if v.x0 >= x]
            if len(left) >= 4 and len(right) >= 4 and (best is None or len(run) > len(best[1])):
                if all(_is_prose(side) for side in (left, right)) \
                        and min(v.x0 for v in left) < min(v.x0 for v in right) - 0.15 * page_width:
                    best = (max(v.x1 for v in left), run, min(v.x0 for v in right))
            run = []
        x += 3
    if best is None:
        return None
    a, run, b = best
    return (a + b) / 2, min(v.y0 for v in run), max(v.y1 for v in run)


def _is_prose(lines: list[Line]) -> bool:
    width = max(v.x1 for v in lines) - min(v.x0 for v in lines)
    rows = _merge_fragments([Line(list(v.spans), v.x0, v.y0, v.x1, v.y1, v.base) for v in lines], 6)
    widths = sorted(v.x1 - v.x0 for v in rows)
    return len(rows) >= 4 and widths[len(widths) // 2] >= 0.6 * width \
        and sum(len(v.text) for v in rows) / len(rows) >= 18


def _bands(p: PageData) -> list[Band]:
    """Divide la página en franjas de una o varias columnas, en orden de lectura."""
    flow = [it for it in p.items() if not (isinstance(it, Picture) and it.anchored)]
    if not flow:
        return []
    x0, x1 = min(i.x0 for i in flow), max(i.x1 for i in flow)
    found = _gutter(p.lines, x0, x1, p.width)
    if found is None:
        return [_single(flow)]
    x, top, bottom = found
    # Una tabla o imagen que cruza la separación corta la franja de columnas
    for it in flow:
        if not isinstance(it, Line) and it.x0 < x < it.x1 and it.y0 < bottom and it.y1 > top:
            if it.y0 - top >= bottom - it.y1:
                bottom = it.y0
            else:
                top = it.y1
    middle = [i for i in flow if top - 1 <= (i.y0 + i.y1) / 2 <= bottom + 1 and not i.x0 < x < i.x1]
    ids = {id(i) for i in middle}
    before = [i for i in flow if id(i) not in ids and (i.y0 + i.y1) / 2 < (top + bottom) / 2]
    after = [i for i in flow if id(i) not in ids and (i.y0 + i.y1) / 2 >= (top + bottom) / 2]
    sides = [[i for i in middle if i.x1 <= x], [i for i in middle if i.x0 >= x]]
    if not all(sides):
        return [_single(flow)]
    columns = []
    for side in sides:               # tercera columna, si la hay en toda la franja
        lines = [i for i in side if isinstance(i, Line)]
        extra = _gutter(lines, min(i.x0 for i in side), max(i.x1 for i in side), p.width)
        if extra and not any(i.x0 < extra[0] < i.x1 for i in side):
            columns += [[i for i in side if i.x1 <= extra[0]], [i for i in side if i.x0 >= extra[0]]]
        else:
            columns.append(side)
    bounds = [(min(i.x0 for i in c), max(i.x1 for i in c)) for c in columns]
    out = [_single(before)] if before else []
    out.append(Band(columns, bounds, min(i.y0 for i in middle), max(i.y1 for i in middle)))
    if after:
        out.append(_single(after))
    return out


def _single(items: list) -> Band:
    return Band([items], [(min(i.x0 for i in items), max(i.x1 for i in items))],
                min(i.y0 for i in items), max(i.y1 for i in items))


@dataclass
class Paragraph:
    lines: list[Line]
    x0: float
    y0: float
    x1: float
    y1: float
    align: str = "left"
    rule: bool = False               # línea horizontal debajo
    spacing: float = 1.0             # interlineado


def _first_word(line: Line) -> float:
    words = line.text.split()
    return (line.x1 - line.x0) * len(words[0]) / max(len(line.text), 1) if words else 0


def _marker(text: str):
    return _BULLET.match(text) or _NUMBER.match(text) or _OTHER_MARK.match(text)


def _paragraphs(lines: list[Line], left: float, right: float) -> list[Paragraph]:
    """Agrupa líneas en párrafos: un salto es del autor si la primera palabra siguiente cabía arriba."""
    blocks: dict[int, list[Line]] = {}
    for ln in lines:
        blocks.setdefault(ln.block, []).append(ln)
    limits = {}
    for n, group in blocks.items():
        long = len(group) >= 4 and sum(len(v.text) for v in group) / len(group) >= 35
        limits[n] = min(right, max(v.x1 for v in group) + group[0].size) if long else right
    out: list[list[Line]] = []
    for ln in sorted(lines, key=lambda v: (v.base, v.x0)):
        if out:
            group, prev = out[-1], out[-1][-1]
            pitch = ln.base - prev.base
            usual = group[1].base - group[0].base if len(group) > 1 else 1.55 * max(ln.size, prev.size)
            marker = _marker(group[0].text)
            fits = prev.x1 + 0.25 * prev.size + 1.1 * _first_word(ln) + 1 < limits[prev.block]
            centered = abs((ln.x0 + ln.x1) - (prev.x0 + prev.x1)) < 4 and abs(ln.x0 - prev.x0) > 6
            indented = ln.x0 > prev.x0 + 6 and not (marker and len(group) == 1) and not centered
            outdented = ln.x0 < prev.x0 - 6 and len(group) > 1 and not centered
            if not ("\t" in ln.text or "\t" in prev.text or _marker(ln.text) or fits or indented or outdented
                    or pitch > max(1.2 * usual, usual + 2) or pitch < 0.5 * ln.size
                    or abs(ln.size - prev.size) > 0.12 * prev.size or ln.bold != prev.bold):
                group.append(ln)
                continue
        out.append([ln])
    return [_measure(g, left, right) for g in out]


def _line_height(line: Line) -> float:
    return line.size * _LINE_HEIGHT.get(line.spans[0].font, 1.16)


def _measure(group: list[Line], left: float, right: float) -> Paragraph:
    p = Paragraph(group, min(v.x0 for v in group), min(v.y0 for v in group),
                  max(v.x1 for v in group), max(v.y1 for v in group))
    if len(group) > 1:
        pitch = (group[-1].base - group[0].base) / (len(group) - 1)
        p.spacing = max(0.9, min(pitch / _line_height(group[0]), 3))
    # Alto que tendrá en Word, sin depender de las medidas de la letra incluida en el PDF
    p.y0 = group[0].base + _DESCENT * group[0].size - p.spacing * _line_height(group[0])
    p.y1 = group[-1].base + _DESCENT * group[-1].size
    width = right - left
    if any("\t" in v.text for v in group):
        return p
    centers = [(v.x0 + v.x1) / 2 for v in group]
    if len(group) == 1:
        if abs(centers[0] - (left + right) / 2) < max(4, 0.02 * width) and p.x0 - left > 0.04 * width + 6:
            p.align = "center"
        elif right - p.x1 < 4 and p.x0 - left > 0.35 * width:
            p.align = "right"
        return p
    spread0 = max(v.x0 for v in group[1:]) - min(v.x0 for v in group[1:])
    ends = [v.x1 for v in group[:-1]]
    if max(ends) - min(ends) < 2.5 and spread0 < 2.5 and (len(group) > 2 or right - ends[0] < 2.5):
        p.align = "justify"
    elif max(centers) - min(centers) < 4 and max(v.x0 for v in group) - p.x0 > 6:
        p.align = "center"
    elif p.x1 - min(v.x1 for v in group) < 2.5 and max(v.x0 for v in group) - p.x0 > 12:
        p.align = "right"
    return p


# ============================================================== fase 2: escritura
def _oxml(tag: str, **attrs):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    el = OxmlElement(tag)
    for k, v in attrs.items():
        el.set(qn("w:" + k), str(v))
    return el


class _Writer:
    def __init__(self, pages: list[PageData], header: Running, footer: Running, report):
        from docx import Document
        self.pages, self.header, self.footer, self.report = pages, header, footer, report
        self.word = Document()
        self.body_size, self.body_font = self._body_style()
        self.headings = self._heading_sizes()
        self.last_paragraph = None       # último párrafo escrito y sus líneas, para continuarlo
        self.last_table = None
        self.numbering = None            # (numId, último número, sangría)
        self.count = 0
        self.jump = self.column_break = False      # saltos pendientes para el próximo párrafo
        self.gaps: dict = {}             # último espacio anterior usado con cada estilo
        self._styles()

    # ------------------------------------------------------------ estilos del documento
    def _all_lines(self):
        for p in self.pages:
            for ln in p.lines:
                yield p, ln
            for t in p.tables:
                for c in t.cells:
                    for ln in c.lines:
                        yield p, ln

    def _body_style(self) -> tuple[float, str]:
        styles: Counter = Counter()
        for p in self.pages:
            for ln in p.lines:
                for s in ln.spans:
                    styles[(s.size, s.font)] += len(s.text)
        if not styles:
            for _, ln in self._all_lines():
                for s in ln.spans:
                    styles[(s.size, s.font)] += len(s.text)
        return styles.most_common(1)[0][0] if styles else (11.0, "Calibri")

    def _heading_sizes(self) -> list[tuple[float, bool]]:
        found: Counter = Counter()
        for p in self.pages:
            if p.recognized:             # los tamaños del texto reconocido son aproximados
                continue
            for ln in p.lines:
                if self._looks_heading(ln):
                    found[(ln.size, ln.bold)] += 1
        return sorted(found, reverse=True)

    def _looks_heading(self, ln: Line) -> bool:
        text = ln.text
        return (ln.size >= 1.15 * self.body_size or ln.bold and ln.size >= 1.05 * self.body_size) \
            and len(text) < 120 and "\t" not in text and any(c.isalpha() for c in text)

    def _styles(self):
        from docx.shared import Pt, RGBColor
        normal = self.word.styles["Normal"]
        normal.font.size = Pt(self.body_size)
        if self.body_font:
            self._set_font(normal, self.body_font)
        normal.paragraph_format.space_before = normal.paragraph_format.space_after = Pt(0)
        normal.paragraph_format.line_spacing = 1.0
        for name in ("Heading 1", "Heading 2", "Heading 3", "List Bullet", "List Number"):
            style = self.word.styles[name]
            style.paragraph_format.space_before = style.paragraph_format.space_after = Pt(0)
            if name.startswith("Heading"):
                style.font.color.rgb = RGBColor(0, 0, 0)

    @staticmethod
    def _set_font(target, name: str):
        from docx.oxml.ns import qn
        target.font.name = name
        fonts = target.element.rPr.rFonts if hasattr(target, "element") else target._r.rPr.rFonts
        for theme in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fonts.attrib.pop(qn("w:" + theme), None)
        fonts.set(qn("w:cs"), name)

    # ------------------------------------------------------------ documento
    def write(self, doc: pymupdf.Document, tick: Callable[[], None]):
        from docx.enum.section import WD_SECTION
        self.doc = doc
        runs: list[list[PageData]] = []
        for p in self.pages:
            if runs and abs(runs[-1][0].width - p.width) < 2 and abs(runs[-1][0].height - p.height) < 2:
                runs[-1].append(p)
            else:
                runs.append([p])
        for n, run in enumerate(runs):
            section = self.word.add_section(WD_SECTION.NEW_PAGE) if n else self.word.sections[0]
            self._page_setup(section, run, first=n == 0)
            self._columns(section, None)
            columns, fresh, previous = None, True, None
            for p in run:
                tick()
                self.jump = not fresh and self._needs_break(previous, p)
                self.top = self.margins[1] if fresh or self.jump else None
                bands = _bands(p)
                for pic in p.pictures:
                    if pic.anchored:
                        self._anchor(self._spare_paragraph(), pic)
                for band in bands:
                    bounds = band.bounds if len(band.columns) > 1 else None
                    same = (bounds is None) == (columns is None) and (
                        bounds is None or len(bounds) == len(columns)
                        and all(abs(a[0] - b[0]) < 12 for a, b in zip(bounds, columns)))
                    if not same:
                        kind = WD_SECTION.CONTINUOUS
                        if self.jump:
                            kind, self.jump = WD_SECTION.NEW_PAGE, False
                        section = self.word.add_section(kind)
                        section.different_first_page_header_footer = False
                        for old in section._sectPr.xpath("w:pgNumType"):
                            section._sectPr.remove(old)
                        self._columns(section, bounds)
                        columns = bounds
                        self.last_paragraph = self.last_table = None
                    self._band(p, band)
                if not bands and self.jump:
                    self._spare_paragraph()
                fresh, previous = False, p
            self.last_paragraph = self.last_table = None
        self._running(self.header, self.word.sections[0].header, self.word.sections[0].first_page_header)
        self._running(self.footer, self.word.sections[0].footer, self.word.sections[0].first_page_footer)
        self._finish()

    def _page_setup(self, section, run: list[PageData], first: bool):
        from docx.enum.section import WD_ORIENT
        from docx.shared import Pt
        w, h = run[0].width, run[0].height
        section.page_width, section.page_height = Pt(w), Pt(h)
        section.orientation = WD_ORIENT.LANDSCAPE if w > h else WD_ORIENT.PORTRAIT
        flow = [i for p in run for i in p.items() if not (isinstance(i, Picture) and i.anchored)]
        x0, x1 = min((i.x0 for i in flow), default=72), max((i.x1 for i in flow), default=w - 72)
        y0, y1 = min((i.y0 for i in flow), default=72), max((i.y1 for i in flow), default=h - 72)
        left = min(max(x0, 14), 90)
        right = min(max(w - x1, 14), 90)
        if left < right < left + 40:
            right = left                 # márgenes simétricos: ninguna línea llega justo al borde
        top, bottom = min(max(y0, 14), 90), min(max(h - y1 - 12, 14), 72 if len(run) == 1 else 0.25 * h)
        if self.header.lines:
            section.header_distance = Pt(max(min(i.y0 for i in self.header.lines), 0))
        if self.footer.lines:
            section.footer_distance = Pt(max(h - max(i.y1 for i in self.footer.lines), 0))
        section.left_margin, section.right_margin = Pt(left), Pt(right)
        section.top_margin, section.bottom_margin = Pt(top), Pt(bottom)
        self.margins = (left, top, w - right, h - bottom)
        self.deepest = max(y1, 0.75 * h)
        if first:
            self.margins_first = (left, w - right)
        for old in section._sectPr.xpath("w:pgNumType"):      # copiado de la sección anterior
            section._sectPr.remove(old)
        section.different_first_page_header_footer = first and (
            self.header.first_page_differs or self.footer.first_page_differs)
        offset = self.header.offset or self.footer.offset
        if first and offset:
            section._sectPr.append(_oxml("w:pgNumType", start=offset + 1))

    def _columns(self, section, bounds):
        from docx.oxml.ns import qn
        sect = section._sectPr
        for old in sect.findall(qn("w:cols")):
            sect.remove(old)
        cols = _oxml("w:cols", space=720)
        if bounds:
            cols = _oxml("w:cols", num=len(bounds), equalWidth=0,
                         space=round((bounds[1][0] - bounds[0][1]) * 20))
            for i, (a, b) in enumerate(bounds):
                gap = bounds[i + 1][0] - b if i + 1 < len(bounds) else 0
                cols.append(_oxml("w:col", w=round((b - a) * 20), space=round(gap * 20)))
        later = [el for el in sect if el.tag in {qn("w:" + t) for t in ("titlePg", "docGrid", "textDirection")}]
        if later:
            later[0].addprevious(cols)
        else:
            sect.append(cols)
        for el in sect.findall(qn("w:pgNumType")):       # el esquema exige este orden
            cols.addprevious(el)

    def _needs_break(self, prev: PageData, page: PageData) -> bool:
        """Solo se fuerza la página nueva donde el original dejó espacio libre antes de cambiar de página."""
        def bottom(p):
            return max((i.y1 for i in p.items() if not (isinstance(i, Picture) and i.anchored)), default=0)
        if any(i.anchored for p in (prev, page) for i in p.pictures) or not page.items() or not prev.items():
            return True
        first = min((i for i in page.items()), key=lambda i: i.y0)
        room = self.deepest - bottom(prev)
        last = max((i for i in prev.items()), key=lambda i: i.y1)
        if isinstance(last, Line) and isinstance(first, Line) and first.text[:1].islower() \
                and last.text[-1:] not in (".", ":", "?", "!"):
            return False                 # el párrafo sigue en la otra página
        needed = first.y1 - first.y0 if isinstance(first, Picture) else 2.5 * self.body_size
        return room > needed

    # ------------------------------------------------------------ contenido
    def _band(self, page: PageData, band: Band):
        for n, items in enumerate(band.columns):
            multi = len(band.columns) > 1
            left, right = band.bounds[n] if multi else (self.margins[0], self.margins[2])
            if n:
                ended = max(i.y1 for i in band.columns[n - 1])
                if self.deepest - ended > 4.5 * self.body_size:
                    self.column_break = True
                    self.last_paragraph = None
                self.top = band.y0 if self.column_break else None
            lines = _merge_fragments([i for i in items if isinstance(i, Line)], None, justified=multi)
            others = [i for i in items if not isinstance(i, Line) and not (isinstance(i, Picture) and i.anchored)]
            flow = []
            # Los párrafos no cruzan tablas ni imágenes
            stops = sorted(o.y0 for o in others)
            groups: dict[int, list[Line]] = {}
            for ln in lines:
                groups.setdefault(sum(1 for y in stops if y < (ln.y0 + ln.y1) / 2), []).append(ln)
            for g in groups.values():
                flow += _paragraphs(g, left, right)
            for r in page.rules:
                above = [f for f in flow if isinstance(f, Paragraph) and -3 < r.y0 - f.y1 < 1.2 * self.body_size
                         and r.x0 < f.x1 and r.x1 > f.x0]
                if above:
                    max(above, key=lambda f: f.y1).rule = True
            flow += others
            flow.sort(key=lambda f: (f.y0, f.x0))
            for it in flow:
                gap = it.y0 - self.top if self.top is not None else None
                if isinstance(it, Paragraph):
                    self._paragraph(it, left, right, gap, page.recognized)
                elif isinstance(it, Table):
                    self._table(it, left, gap)
                else:
                    self._picture(it, left, right, gap)
                self.top = max(it.y1, self.top or 0)

    def _new_paragraph(self, style=None):
        p = self.word.add_paragraph(style=style)
        if self.jump:
            p.paragraph_format.page_break_before = True
            self.jump = False
        if self.column_break:
            from docx.enum.text import WD_BREAK
            p.add_run().add_break(WD_BREAK.COLUMN)
            self.column_break = False
        self.last_table = None
        return p

    def _spare_paragraph(self):
        """Párrafo mínimo para lo que Word exige colgar de uno: imágenes flotantes, separación de tablas."""
        from docx.shared import Pt
        p = self._new_paragraph()
        p.paragraph_format.line_spacing = Pt(1)
        p.add_run().font.size = Pt(1)
        self.last_paragraph = None
        return p

    def _space(self, paragraph, gap: float | None):
        from docx.shared import Pt
        if gap is not None and gap > 1:
            paragraph.paragraph_format.space_before = Pt(round(min(gap, 500), 1))

    def _continues(self, par: Paragraph, gap) -> bool:
        """El párrafo sigue al último de la página o columna anterior."""
        if self.last_paragraph is None or gap is not None:
            return False
        _, before, right = self.last_paragraph
        prev, first = before.lines[-1], par.lines[0]
        text = first.text.lstrip()
        return (before.align in ("justify", "left") and par.align in ("justify", "left")
                and not _marker(first.text) and "\t" not in prev.text + first.text
                and abs(prev.size - first.size) < 0.6 and prev.bold == first.bold
                and prev.text.rstrip()[-1:] not in (".", ":", "?", "!")
                and prev.x1 + 0.25 * prev.size + 1.1 * _first_word(first) >= right - 2
                and (text[:1].islower() or before.align == "justify" and len(before.lines) > 1))

    def _paragraph(self, par: Paragraph, left: float, right: float, gap, recognized: bool):
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Pt
        if self._continues(par, gap):
            p, before, _ = self.last_paragraph
            self._runs(p, par, joined=before.lines[-1])
            self.last_paragraph = (p, par, right)
            return
        first = par.lines[0]
        level = None
        if not recognized and len(par.lines) <= 3 and self._looks_heading(first):
            level = self.headings.index((first.size, first.bold)) + 1 \
                if (first.size, first.bold) in self.headings else None
        bullet = None if level else _BULLET.match(first.text)
        number = None if level or bullet else _NUMBER.match(first.text)
        other = None if level or bullet or number else _OTHER_MARK.match(first.text)
        style = f"Heading {min(level, 3)}" if level else "List Bullet" if bullet else "List Number" if number else None
        p = self._new_paragraph(style)
        fmt = p.paragraph_format
        if gap is None:                  # sigue sin salto a la página anterior: no hay distancia que medir
            gap = self.gaps.get(style, 0)
        elif self.top != self.margins[1] and gap < 40:
            self.gaps[style] = gap
        self._space(p, gap)
        fmt.alignment = {"center": WD_ALIGN_PARAGRAPH.CENTER, "right": WD_ALIGN_PARAGRAPH.RIGHT,
                         "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}.get(par.align)
        if par.align in ("left", "justify"):
            rest = min((v.x0 for v in par.lines[1:]), default=first.x0)
            if bullet or number or other:
                mark = bullet or number or other
                hang = rest if rest > first.x0 + 4 else first.x0 + 18
                if len(par.lines) == 1 and not other:
                    spans = [s for s in first.spans if s.text.strip()]
                    if len(spans) > 1 and len(spans[0].text.strip()) <= len(mark.group().strip()):
                        hang = spans[1].x0
                hang = min(hang, first.x0 + 60)
                fmt.left_indent = Pt(round(hang - left, 1))
                fmt.first_line_indent = Pt(round(first.x0 - hang, 1))
                if not other:
                    self._drop_marker(first, mark.group())
                else:
                    self._tab_after_marker(first, mark.group())
                if number:
                    self._number(p, int(number.group(1)))
            else:
                if rest - left > 3:
                    fmt.left_indent = Pt(round(rest - left, 1))
                if abs(first.x0 - rest) > 3:
                    fmt.first_line_indent = Pt(round(first.x0 - rest, 1))
        if abs(par.spacing - 1) > 0.03:
            fmt.line_spacing = round(par.spacing, 2)
        for ln in par.lines:
            for s, after in zip(ln.spans, ln.spans[1:]):
                if s.text.endswith("\t") and after.x0 > left:
                    fmt.tab_stops.add_tab_stop(Pt(round(after.x0 - left, 1)))
        if par.rule:
            borders = _oxml("w:pBdr")
            borders.append(_oxml("w:bottom", val="single", sz=6, space=1, color="auto"))
            p._p.get_or_add_pPr().insert_element_before(
                borders, "w:shd", "w:tabs", "w:suppressAutoHyphens", "w:spacing", "w:ind", "w:jc", "w:rPr")
        self._runs(p, par, heading=bool(level))
        self.last_paragraph = (p, par, right)

    @staticmethod
    def _drop_marker(line: Line, mark: str):
        left = len(mark)
        for s in line.spans:
            cut = min(left, len(s.text))
            s.text = s.text[cut:]
            left -= cut
            if not left:
                break
        line.spans = [s for s in line.spans if s.text] or line.spans

    @staticmethod
    def _tab_after_marker(line: Line, mark: str):
        _Writer._drop_marker(line, mark)
        line.spans[0].text = mark.rstrip() + "\t" + line.spans[0].text

    def _number(self, p, value: int):
        """Numeración de Word que muestra siempre el número del original."""
        numbering = self.word.part.numbering_part.element
        if self.numbering is None or self.numbering[1] + 1 != value:
            style = self.word.styles["List Number"].element
            base = style.pPr.numPr.numId.val
            abstract = numbering.num_having_numId(base).abstractNumId.val
            num = numbering.add_num(abstract)
            num.add_lvlOverride(ilvl=0).add_startOverride(value)
            self.numbering = (num.numId, value)
        else:
            self.numbering = (self.numbering[0], value)
        props = p._p.get_or_add_pPr().get_or_add_numPr()
        props.get_or_add_ilvl().val = 0
        props.get_or_add_numId().val = self.numbering[0]

    def _runs(self, p, par, joined: Line | None = None, heading: bool = False):
        spans: list[Span] = []
        prev = joined
        for ln in par.lines:
            if prev is not None:
                tail = prev.text if not spans else spans[-1].text
                start = ln.text[:1]
                if spans and re.search(r"[^\W\d_]-$", tail) and start.islower():
                    spans[-1].text = spans[-1].text[:-1]           # palabra partida al final de la línea
                elif spans:
                    spans[-1].text += " "
                else:
                    ln.spans[0].text = " " + ln.spans[0].text
            for s in ln.spans:
                if spans and spans[-1].style() == s.style():
                    spans[-1].text += s.text
                else:
                    spans.append(Span(s.text, s.x0, s.x1, *s.style()))
            prev = ln
        for s in spans:
            self._run(p, s, heading)

    def _run(self, p, s: Span, heading: bool = False):
        from docx.shared import Pt, RGBColor
        link = None
        if s.link:
            from docx.opc.constants import RELATIONSHIP_TYPE
            from docx.oxml.ns import qn
            link = _oxml("w:hyperlink")
            link.set(qn("r:id"), p.part.relate_to(s.link, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
            p._p.append(link)

        def add(content):
            run = p.add_run(content if isinstance(content, str) else "")
            if heading or s.size != self.body_size:
                run.font.size = Pt(s.size)
            if s.font and (heading or s.font != self.body_font):
                self._set_font(run, s.font)
            if s.bold or heading:
                run.bold = s.bold
            if s.italic or heading:
                run.italic = s.italic
            if s.underline:
                run.underline = True
            if s.strike:
                run.font.strike = True
            if s.superscript:
                run.font.superscript = True
            if s.color or heading:
                run.font.color.rgb = RGBColor.from_string(f"{s.color & 0xFFFFFF:06X}")
            if not isinstance(content, str):
                run._r.append(content)
            if link is not None:
                link.append(run._r)

        for part in re.split(f"({_PAGE_MARK})", s.text):
            if part == _PAGE_MARK:           # campo de Word con el número de página
                code = _oxml("w:instrText")
                code.text = "PAGE"
                for content in (_oxml("w:fldChar", fldCharType="begin"), code,
                                _oxml("w:fldChar", fldCharType="separate"), "1",
                                _oxml("w:fldChar", fldCharType="end")):
                    add(content)
            elif part:
                add(part)

    # ------------------------------------------------------------ imágenes
    def _add_picture(self, run, pic: Picture, width: float):
        from docx.shared import Pt
        try:
            data = pic.load(self.doc)
            try:
                shape = run.add_picture(io.BytesIO(data))
            except Exception:                # formato que Word no admite
                shape = run.add_picture(io.BytesIO(_render(self.doc[pic.page], pymupdf.Rect(
                    pic.x0, pic.y0, pic.x1, pic.y1))))
        except Exception:
            self.report.notes.append("Una imagen no se pudo copiar.")
            return None
        shape.width, shape.height = Pt(width), Pt(width * (pic.y1 - pic.y0) / (pic.x1 - pic.x0))
        self.report.images += 1
        return shape

    def _picture(self, pic: Picture, left: float, right: float, gap):
        from docx.shared import Pt
        p = self._new_paragraph()
        self._space(p, gap)
        width = min(pic.x1 - pic.x0, right - left)
        if pic.x0 - left > 3:
            p.paragraph_format.left_indent = Pt(round(min(pic.x0 - left, right - left - width), 1))
        self._add_picture(p.add_run(), pic, width)
        self.last_paragraph = None

    def _anchor(self, p, pic: Picture):
        """Imagen flotante detrás del texto, en la misma posición de la página que en el original."""
        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls
        shape = self._add_picture(p.add_run(), pic, pic.x1 - pic.x0)
        if shape is None:
            return
        inline = shape._inline
        self.count += 1
        anchor = parse_xml(
            f'<wp:anchor {nsdecls("wp")} distT="0" distB="0" distL="0" distR="0" simplePos="0" '
            f'relativeHeight="{self.count}" behindDoc="1" locked="0" layoutInCell="1" allowOverlap="1">'
            '<wp:simplePos x="0" y="0"/>'
            f'<wp:positionH relativeFrom="page"><wp:posOffset>{round(pic.x0 * 12700)}</wp:posOffset></wp:positionH>'
            f'<wp:positionV relativeFrom="page"><wp:posOffset>{round(pic.y0 * 12700)}</wp:posOffset></wp:positionV>'
            '</wp:anchor>')
        children = list(inline)
        anchor.append(children[0])           # wp:extent
        anchor.append(parse_xml(f'<wp:effectExtent {nsdecls("wp")} l="0" t="0" r="0" b="0"/>'))
        anchor.append(parse_xml(f'<wp:wrapNone {nsdecls("wp")}/>'))
        for el in children[1:]:
            anchor.append(el)
        inline.getparent().replace(inline, anchor)

    # ------------------------------------------------------------ tablas
    def _table(self, t: Table, left: float, gap):
        last = self.last_table
        if last is not None and gap is None and not self.jump and len(last[1].cols) == len(t.cols) \
                and all(abs(a - b) < 4 for a, b in zip(last[1].cols, t.cols)):
            # La tabla continúa en la página siguiente: se une y no se repiten los títulos
            table, first, _ = last
            skip = 1 if len(t.rows) > 2 and any(first.row_text(0)) and t.row_text(0) == first.row_text(0) else 0
            if skip:
                self._repeat_header(table)
            self._fill(table, t, len(table.rows), skip)
            self.last_table = (table, first, t)
            return
        if last is not None:
            self._spare_paragraph()          # dos tablas seguidas se unirían en Word
        if self.jump or self.column_break or gap is not None and gap > 2:
            from docx.shared import Pt
            p = self._spare_paragraph()
            p.paragraph_format.space_before = Pt(round(min(max((gap or 0) - 1, 0), 500), 1))
        table = self.word.add_table(rows=0, cols=len(t.cols) - 1)
        table.style = "Table Grid"
        table.autofit = False
        props = table._tbl.tblPr
        pads = [max(0.0, ln.x0 - c.rect[0]) for c in t.cells for ln in c.lines]
        pads += [max(0.0, c.rect[2] - ln.x1) for c in t.cells for ln in c.lines]
        pad = round(min([5.4, *pads]) * 20)
        margins = _oxml("w:tblCellMar")
        for side in ("left", "right"):
            margins.append(_oxml(f"w:{side}", w=pad, type="dxa"))
        props.insert_element_before(_oxml("w:tblInd", w=round((t.x0 - left) * 20), type="dxa"),
                                    "w:tblBorders", "w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook")
        props.insert_element_before(margins, "w:tblLook")
        from docx.shared import Pt
        for col, a, b in zip(table.columns, t.cols, t.cols[1:]):
            col.width = Pt(b - a)
        self._fill(table, t, 0, 0)
        self.report.tables += 1
        self.last_paragraph = None
        self.last_table = (table, t, t)

    @staticmethod
    def _repeat_header(table):
        props = table.rows[0]._tr.get_or_add_trPr()
        if not len(props.xpath("w:tblHeader")):
            props.append(_oxml("w:tblHeader"))

    def _fill(self, table, t: Table, start: int, skip: int):
        from docx.enum.table import WD_ALIGN_VERTICAL, WD_ROW_HEIGHT_RULE
        from docx.shared import Pt
        nrows, ncols = len(t.rows) - 1, len(t.cols) - 1
        grid = []
        for r in range(skip, nrows):
            row = table.add_row()
            grid.append(row.cells)
            for cell, a, b in zip(row.cells, t.cols, t.cols[1:]):
                cell.width = Pt(b - a)
            height = t.rows[r + 1] - t.rows[r]
            text = sum(ln.y1 - ln.y0 for c in t.cells if c.row == r and c.col == 0 for ln in c.lines)
            if height > 1.4 * max(text, self.body_size):
                row.height, row.height_rule = Pt(round(height - 1, 1)), WD_ROW_HEIGHT_RULE.AT_LEAST
        for c in t.cells:
            if c.row < skip:
                continue
            r = c.row - skip
            cell = grid[r][c.col]
            if c.rowspan > 1 or c.colspan > 1:
                cell = cell.merge(grid[min(r + c.rowspan, len(grid)) - 1][min(c.col + c.colspan, ncols) - 1])
            if c.fill:
                cell._tc.get_or_add_tcPr().append(_oxml("w:shd", val="clear", color="auto", fill=c.fill))
            if not c.lines:
                continue
            x0, y0, x1, y1 = c.rect
            above, below = min(v.y0 for v in c.lines) - y0, y1 - max(v.y1 for v in c.lines)
            if above > 5 and abs(above - below) < 0.35 * (above + below):
                cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            elif above > 8 and below < 0.4 * above:
                cell.vertical_alignment = WD_ALIGN_VERTICAL.BOTTOM
            pad = max(1.0, min(5.4, min(min(v.x0 - x0, x1 - v.x1) for v in c.lines)))
            for i, par in enumerate(_paragraphs(c.lines, x0 + pad, x1 - pad)):
                p = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
                self._cell_align(p, par, x0, x1)
                self._runs(p, par)

    @staticmethod
    def _cell_align(p, par: Paragraph, x0: float, x1: float):
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        before, after = par.x0 - x0, x1 - par.x1
        if par.align == "justify":
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        elif abs(before - after) < 3 and before > 7:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif after < 9 and before > after + 6 and par.align != "center":
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT

    # ------------------------------------------------------------ encabezado y pie
    def _running(self, running: Running, part, first_part):
        if not running:
            return
        part.is_linked_to_previous = False
        if running.first_page_differs:
            first_part.is_linked_to_previous = False
        left, right = self.margins_first
        p = part.paragraphs[0]
        p.style = self.word.styles["Normal"]
        for pic in running.pictures:
            self._anchor(p, pic)
        for i, par in enumerate(q for ln in sorted(running.lines, key=lambda v: v.base)
                                for q in [_measure([ln], left, right)]):
            if i:
                p = part.add_paragraph()
                p.style = self.word.styles["Normal"]
            from docx.enum.text import WD_ALIGN_PARAGRAPH
            from docx.shared import Pt
            p.alignment = {"center": WD_ALIGN_PARAGRAPH.CENTER, "right": WD_ALIGN_PARAGRAPH.RIGHT}.get(par.align)
            if par.align == "left" and par.x0 - left > 3:
                p.paragraph_format.left_indent = Pt(round(par.x0 - left, 1))
            for s, after in zip(par.lines[0].spans, par.lines[0].spans[1:]):
                if s.text.endswith("\t") and after.x0 > left:
                    p.paragraph_format.tab_stops.add_tab_stop(Pt(round(after.x0 - left, 1)))
            self._runs(p, par)

    def _finish(self):
        body = self.word.element.body
        content = [el for el in body if not el.tag.endswith("}sectPr")]
        if content and content[-1].tag.endswith("}tbl"):
            self.jump = False
            self._spare_paragraph()          # Word necesita un párrafo después de la última tabla


def convert(input: PathLike, output: PathLike, pages: str | None, password: str | None, progress, report,
            check_progress, atomic):
    """Implementación de ``pdf_to_word`` (ver ``office.py``)."""
    with open_pdf(input, password, for_edit=False) as doc:
        selected = parse_page_ranges(pages, doc.page_count) if pages else list(range(doc.page_count))
        if not selected:
            raise ProcesadorPdfError("No hay páginas para convertir")
        total = len(selected)
        data, damaged = [], []
        for n, pno in enumerate(selected):
            check_progress(progress, n, total)
            try:
                data.append(_analyse(doc, pno))
            except (RuntimeError, ValueError) as exc:
                if not damaged:
                    report.notes.append(f"Detalle: {exc}")
                damaged.append(pno + 1)
        if not data:
            raise ProcesadorPdfError("No se pudo leer ninguna página. Pruebe antes Optimizar, Reparar.")
        empty = sum(1 for p in data if not p.items())
        scanned = sum(1 for p in data if not p.lines and not p.tables and any(
            (i.x1 - i.x0) * (i.y1 - i.y0) > 0.5 * p.width * p.height for i in p.pictures))
        recognized = sum(1 for p in data if p.recognized)
        header, footer = _take_running(data, True), _take_running(data, False)
        writer = _Writer(data, header, footer, report)
        writer.write(doc, lambda: check_progress(progress, total, total))
        report.pages = len(data)
        if damaged:
            report.notes.append(f"Páginas dañadas que se omitieron: {', '.join(map(str, damaged))}.")
        if empty:
            report.notes.append(f"{empty} página(s) sin texto ni imágenes reconocibles.")
        if scanned:
            report.notes.append(f"{scanned} página(s) escaneadas se copiaron como imagen. Para obtener texto "
                                "editable use antes Optimizar, Reconocer texto.")
        if recognized:
            report.notes.append(f"{recognized} página(s) escaneadas se convirtieron con el texto reconocido; "
                                "revise los datos importantes, porque el reconocimiento puede tener errores.")
        atomic(output, lambda tmp: writer.word.save(str(tmp)))
    return report
