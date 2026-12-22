"""Extractos bancarios: lectura de movimientos, clasificación por concepto y libro de Excel.

No depende del formato de un banco: busca el encabezado de la tabla de movimientos (fecha,
descripción y valores), deduce las columnas y toma como movimiento cada renglón con fecha y valor.
Lo que no se puede interpretar con seguridad se marca en la columna «Revisar».
"""
from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from .tables import page_tables, split_vertical, visual_lines


def _plain(text: str) -> str:
    t = unicodedata.normalize("NFD", text)
    return " ".join("".join(c for c in t if unicodedata.category(c) != "Mn").lower().split())


# ============================================================== categorías
# Se usa la primera regla que coincide: el orden importa («IVA COMISION» es IVA, no comisión).
CATEGORIES: list[tuple[str, str]] = [
    ("Gravamen a los Movimientos Financieros (GMF)", r"\bgmf\b|gravamen|4\s*(x|por)\s*(1000|1\.000|mil)|\bmov\w* financ"),
    ("Devoluciones y reversiones", r"\brevers|\bdevol|\banulac"),
    ("IVA", r"\biva\b|impuesto a las ventas"),
    ("Retenciones e impuestos", r"\brete|\bica\b|impuesto|\bimpto"),
    ("Comisiones bancarias", r"\bcomis|\bcuota (de )?manejo|\bfees?\b|\bcharges?\b"),
    ("Intereses y rendimientos", r"\binteres|\bintrest|\brendim|\bint\b"),
    ("Consignaciones", r"\bconsig|\bdeposito"),
    ("Retiros", r"\bretiro|\bavance|\bcajero|\bwithdraw|\batm\b"),
    ("Transferencias", r"\btransf|\btraslado|\bach\b|\bpse\b|\btrf\b"),
    ("Abonos", r"\babono|\brecaudo|\bpayment from\b|\bn\.? ?c\.?(\s|$)|nota credito"),
    ("Pagos y cargos", r"\bpago|\bcargo|\bcompra|\bpurchase|\bpayment|\bprepaid|\bcheque|\bn\.? ?d\.?(\s|$)|nota debito|\bdebito"),
]
OTHER = "Otros conceptos"
_RULES = [(name, re.compile(rx)) for name, rx in CATEGORIES]
_OUT = re.compile(r"\bn\.? ?d\.?(\s|$)|nota debito|\bdebito|\bcargo|\bpago|\bcompra|\bretiro|\bcomis|\bgmf\b|gravamen"
                  r"|\biva\b|\brete|cuota (de )?manejo")
_IN = re.compile(r"\bn\.? ?c\.?(\s|$)|nota credito|\babono|\bconsig|\bdeposito|\brendim|\brecaudo|recibid")


_BANK_FEES = re.compile(r"\bcobros?\b|\bcomision|\bcargos? (del )?banco")


def classify(description: str, section: str = "") -> str:
    """Categoría según la descripción y, si no basta, el grupo del extracto en que aparece
    (por ejemplo, «Compras» o «Cobros del banco»)."""
    t, group = _plain(description), _plain(section)
    name = next((name for name, rx in _RULES if rx.search(t)), OTHER)
    if group and _BANK_FEES.search(group):
        return "Comisiones bancarias" if name in (OTHER, "Transferencias") else name
    if group and name == OTHER:
        return next((n for n, rx in _RULES if rx.search(group)), OTHER)
    return name


def _direction(description: str, section: str = "") -> int | None:
    """1 si el texto indica un ingreso, -1 si indica un egreso, ``None`` si no es claro."""
    t, group = _plain(description), _plain(section)
    if group and not re.search(r"\brendim", t):
        if _BANK_FEES.search(group):
            return -1
        t = group if bool(_OUT.search(group)) != bool(_IN.search(group)) else t
    out, into = bool(_OUT.search(t)), bool(_IN.search(t))
    return None if out == into else -1 if out else 1


# ============================================================== datos
_MONTHS = {m: i for i, m in enumerate(
    ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"), 1)}
_MONTHS |= {"jan": 1, "apr": 4, "aug": 8, "set": 9, "dec": 12}
_MES = (r"(ene(?:ro)?|jan(?:uary)?|feb(?:rero|ruary)?|mar(?:zo|ch)?|abr(?:il)?|apr(?:il)?|may(?:o)?|jun(?:io|e)?|"
        r"jul(?:io|y)?|ago(?:sto)?|aug(?:ust)?|sep(?:tiembre|tember|t)?|set(?:iembre)?|oct(?:ubre|ober)?|"
        r"nov(?:iembre|ember)?|dic(?:iembre)?|dec(?:ember)?)")
_SEP = r"\s*[-/. ]\s*"
_DATE_YMD = re.compile(rf"^((?:19|20)\d\d){_SEP}(\d{{1,2}}){_SEP}(\d{{1,2}})$|^(20\d\d)(\d\d)(\d\d)$")
_DATE_NUM = re.compile(rf"^(\d{{1,2}}){_SEP}(\d{{1,2}})(?:{_SEP}(\d{{4}}|\d\d))?$")
_DATE_DMON = re.compile(rf"^(\d{{1,2}})[-/. ]*(?:de )?{_MES}\.?(?:[-/. ]*(?:del? )?(\d{{4}}|\d\d))?$")
_DATE_MOND = re.compile(rf"^{_MES}\.?[-/. ]*(\d{{1,2}})(?:,? (\d{{4}}))?$")
_TIME = re.compile(r"^(\d{1,2}):?(\d\d)(?::?(\d\d))?\s*([ap])?\.?\s?m?\.?$")
_AMOUNT = re.compile(r"^(\()?([+-])?\$?([+-])?((?:\d{1,3}(?:([.,'])\d{3})(?:\5\d{3})*|\d+)(?:[.,]\d{1,2})?|[.,]\d{1,2})"
                     r"(\))?([+-])?(cr|db|dr|c|d)?$")


@dataclass
class _Date:
    """Fecha leída; ``a`` y ``b`` son día y mes sin saber aún en qué orden vienen."""
    year: int | None = None
    month: int | None = None
    day: int | None = None
    a: int | None = None
    b: int | None = None


def _year(text: str | None) -> int | None:
    return None if not text else int(text) if len(text) == 4 else 2000 + int(text)


def _parse_date(text: str) -> _Date | None:
    t = _plain(text)
    if m := _DATE_YMD.match(t):
        y, mo, d = (int(x) for x in m.groups() if x)
        return _Date(y, mo, d) if 1 <= mo <= 12 and 1 <= d <= 31 else None
    if m := _DATE_NUM.match(t):
        a, b = int(m[1]), int(m[2])
        if 1 <= a <= 31 and 1 <= b <= 31 and min(a, b) <= 12:
            return _Date(_year(m[3]), a=a, b=b)
        return None
    if m := _DATE_DMON.match(t):
        d = _Date(_year(m[3]), _MONTHS[m[2][:3]], int(m[1]))
    elif m := _DATE_MOND.match(t):
        d = _Date(_year(m[3]), _MONTHS[m[1][:3]], int(m[2]))
    else:
        return None
    return d if 1 <= d.day <= 31 else None


def _parse_time(text: str) -> dt.time | None:
    m = _TIME.match(_plain(text))
    if not m:
        return None
    h, mi, s = int(m[1]), int(m[2]), int(m[3] or 0)
    if m[4] == "p" and h < 12:
        h += 12
    elif m[4] == "a" and h == 12:
        h = 0
    return dt.time(h, mi, s) if h < 24 and mi < 60 and s < 60 else None


def parse_amount(text: str) -> tuple[float, str] | None:
    """``(valor, naturaleza)``; el valor es negativo si trae signo menos o paréntesis y la
    naturaleza es ``"D"``, ``"C"`` o vacía. ``None`` si no es una cifra."""
    m = _AMOUNT.match(_plain(text).replace(" ", "").replace("\u2212", "-"))
    if not m:
        return None
    digits = m[4]
    dec = re.search(r"[.,](\d{1,2})$", digits)
    whole = re.sub(r"\D", "", digits[:dec.start()] if dec else digits)
    value = float(f"{whole or 0}.{dec[1] if dec else 0}")
    negative = bool(m[1] and m[6]) or "-" in (m[2], m[3], m[7])
    return -value if negative else value, {"c": "C", "d": "D"}.get((m[8] or "")[:1], "")


# ============================================================== encabezado y columnas
_ROLES = [(role, re.compile(rx)) for role, rx in (
    ("saldo", r"\bsaldo|\bbalance"),
    ("valor", r"(debito|cargo|retiro)s?\W+(y |o )?(credito|abono|deposito)"),
    ("debito", r"\bdebito|\bcargos?\b|\bretiros?\b|\begreso|\bsalidas?\b|\bdebit|\bwithdraw|^payments?\b|\bpaid out"),
    ("credito", r"\bcredit|\babono|\bconsignaciones|\bdeposit|\bingreso|\bentradas?\b|^receipts?\b|\bpaid in"),
    ("hora", r"^hora"),
    ("fecha", r"\bfecha|^dia$|\bdate"),
    ("oficina", r"\boficina|\bsucursal|\bcajero|\bcanal|\bciudad|\blugar"),
    ("signo", r"^(d ?/ ?c|c ?/ ?d|naturaleza|signo)$"),
    ("descripcion", r"\bdescripcion|\bconcepto|\bdetalle|\btransaccion|\bmovimiento|\boperacion|\bdescription|\bparticulars|\bdetails|\btransaction"),
    ("documento", r"\bdocumento|\bdcto|\bdoc\b|\bref|\bcheque|\bcomprobante|\bnumero|^no\b|^nro"),
    ("valor", r"\bvalor|\bmonto|\bimporte|\bamount"),
)]
_AMOUNT_ROLES = ("valor", "debito", "credito")


@dataclass
class _Column:
    text: str
    x0: float
    x1: float
    role: str = ""


@dataclass
class _Header:
    columns: list[_Column]
    bottom: float
    edges: list[float] | None = None        # límites entre columnas, si la tabla tiene líneas

    @property
    def key(self):
        return tuple((c.text, round(c.x0 / 4)) for c in self.columns)

    def index(self, role: str) -> int | None:
        return next((i for i, c in enumerate(self.columns) if c.role == role), None)


def _assign_roles(columns: list[_Column]) -> bool:
    used = set()
    for col in columns:
        t = _plain(col.text)
        if len(t) > 40 or any(ch.isdigit() for ch in t):
            return False
        col.role = next((r for r, rx in _ROLES if r not in used and rx.search(t)), "")
        used.add(col.role)
    return {"fecha", "descripcion"} <= used and bool(used & set(_AMOUNT_ROLES))


def _height(line) -> float:
    return max(w[3] - w[1] for w in line)


def _top(line) -> float:
    return min(w[1] for w in line)


def _bottom(line) -> float:
    return max(w[3] for w in line)


def _segments(line) -> list[_Column]:
    gap = 0.5 * _height(line)
    out: list[_Column] = []
    for w in line:
        if out and w[0] - out[-1].x1 <= gap:
            out[-1].text += " " + w[4]
            out[-1].x1 = w[2]
        else:
            out.append(_Column(w[4], w[0], w[2]))
    return out


def _text_header(lines, i) -> _Header | None:
    """Encabezado sin cuadrícula en el renglón ``i``, que puede seguir en el renglón siguiente."""
    first = _segments(lines[i])
    if len(first) < 2:
        return None
    if i + 1 < len(lines) and _top(lines[i + 1]) - _bottom(lines[i]) < 0.6 * _height(lines[i]):
        merged = [_Column(c.text, c.x0, c.x1) for c in first]
        for seg in _segments(lines[i + 1]):
            hit = next((c for c in merged if seg.x0 < c.x1 and seg.x1 > c.x0), None)
            if hit is None:
                merged.append(seg)
            else:
                hit.text += " " + seg.text
                hit.x0, hit.x1 = min(hit.x0, seg.x0), max(hit.x1, seg.x1)
        merged.sort(key=lambda c: c.x0)
        if _assign_roles(merged):
            return _Header(merged, _bottom(lines[i + 1]))
    return _Header(first, _bottom(lines[i])) if _assign_roles(first) else None


def _table_headers(tables) -> list[_Header]:
    out = []
    for t in tables:
        candidates = list(zip(t.rows, t.extract()))
        if t.header and t.header.external:
            candidates.insert(0, (t.header, t.header.names))
        for row, values in candidates:
            cells = [(c, v) for c, v in zip(row.cells, values) if c]
            columns = [_Column(" ".join((v or "").split()), c[0], c[2]) for c, v in cells]
            if len(columns) >= 3 and _assign_roles(columns):
                out.append(_Header(columns, max(c[3] for c, _ in cells),
                                   [(a.x1 + b.x0) / 2 for a, b in zip(columns, columns[1:])]))
    return out


def _starts_with_date(line, header: _Header) -> bool:
    col = header.columns[header.index("fecha")]
    words = [w[4] for w in line if w[2] > col.x0 - 12][:4]
    return any(_parse_date(" ".join(words[:n])) for n in range(1, len(words) + 1))


def _text_edges(header: _Header, lines) -> list[float]:
    """Límite entre cada par de títulos: la franja vertical que cruza menos palabras y, entre
    iguales, la más ancha."""
    edges = []
    for a, b in zip(header.columns, header.columns[1:]):
        lo, hi = (a.x0 + a.x1) / 2, (b.x0 + b.x1) / 2
        spans = [(w[0], w[2]) for ln in lines for w in ln if w[2] > lo and w[0] < hi]
        cuts = sorted({lo, hi} | {x for s in spans for x in s if lo < x < hi})
        best = max(((-sum(1 for s in spans if s[0] < (x0 + x1) / 2 < s[1]), x1 - x0, (x0 + x1) / 2)
                    for x0, x1 in zip(cuts, cuts[1:])), default=(0, 0, (lo + hi) / 2))
        edges.append(best[2])
    return edges


# ============================================================== lectura
@dataclass
class Movement:
    page: int
    description: str
    date: dt.date | None = None
    date_text: str = ""
    time: dt.time | str | None = None
    office: str = ""
    document: str = ""
    extras: dict[str, str] = field(default_factory=dict)
    income: float | None = None
    expense: float | None = None
    balance: float | None = None
    category: str = OTHER
    review: list[str] = field(default_factory=list)


@dataclass
class Statement:
    movements: list[Movement]
    labels: dict[str, str]                  # títulos originales de las columnas de texto
    extras: list[str]
    opening: float | None = None
    closing: float | None = None
    skipped: list[tuple[int, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class _Raw:
    page: int
    cells: dict[str, str]
    top: float
    bottom: float
    date: _Date
    amounts: dict[str, tuple[float, str]] = field(default_factory=dict)
    section: str = ""


_SUMMARY = re.compile(r"\bsaldo|\bbalance|\btotal|\bsubtotal|\bvienen\b|\bvan\b|\bpagina")
_BANK = re.compile(r"\bextracto|\bbanco|\bcuenta (de )?(ahorro|corriente)|\bsaldo (anterior|inicial)|\bgmf\b|\bbank\b|\bstatement")


def _cells(line, header: _Header, edges: list[float]) -> dict[str, str]:
    row: list[list[str]] = [[] for _ in header.columns]
    for w in line:
        centre = (w[0] + w[2]) / 2
        row[sum(1 for e in edges if centre > e)].append(w[4])
    return {c.role or f"*{c.text}": " ".join(v) for c, v in zip(header.columns, row)}


def _sections(page, vertical) -> list[tuple[float, float, str]]:
    """Grupos de movimientos con un rótulo vertical al lado: ``(arriba, abajo, rótulo)``.

    El grupo es el recuadro de color a cuya altura está centrado el rótulo.
    """
    if not vertical:
        return []
    fills = [d["rect"] for d in page.get_drawings() if d.get("fill") and d["rect"].width > 0.4 * page.rect.width]
    groups: dict[tuple[float, float], list[str]] = {}
    for box, text in sorted(vertical, key=lambda v: v[0].x0):
        mid = (box.y0 + box.y1) / 2
        around = [r for r in fills if r.y0 < mid < r.y1 and r.height < 0.8 * page.rect.height]
        if around:
            r = min(around, key=lambda r: r.height)
            groups.setdefault((r.y0, r.y1), []).append(text)
    return [(y0, y1, " ".join(texts)) for (y0, y1), texts in groups.items()]


def _regions(doc, selected, progress):
    """Renglones de cada tramo bajo un encabezado. Una página sin encabezado continúa la anterior."""
    regions, outside, current = [], [], None
    for n, pno in enumerate(selected):
        progress(n)
        page = doc[pno]
        words, vertical = split_vertical(page)
        lines = visual_lines(words)
        sections = _sections(page, vertical)
        tables = page_tables(page)
        ruled = _table_headers(tables)
        boxes = [pymupdf.Rect(r.bbox) for t in tables for r in t.rows]
        body = None if current is None else []
        if body is not None:
            regions.append((pno, current, body, boxes, sections))
        i = 0
        while i < len(lines):
            ln = lines[i]
            mid = (_top(ln) + _bottom(ln)) / 2
            header = next((h for h in ruled if h.bottom - 60 < mid < h.bottom
                           and _segments(ln)[0].text.split()[0] in " ".join(c.text for c in h.columns)), None)
            header = header or _text_header(lines, i)
            if header:
                current, body = header, []
                regions.append((pno, header, body, boxes, sections))
                while i < len(lines) and (_top(lines[i]) + _bottom(lines[i])) / 2 < header.bottom:
                    i += 1
                continue
            if body is None:
                outside.append(ln)
            else:
                body.append(ln)
            i += 1
    return regions, outside


def _read_rows(regions):
    raws: list[_Raw] = []
    skipped: list[tuple[int, str]] = []
    others = []
    edges_by_key: dict = {}
    for _, header, *_ in regions:
        if header.key not in edges_by_key:
            rows = [ln for _, h, body, *_ in regions if h.key == header.key
                    for ln in body if _starts_with_date(ln, h)]
            edges_by_key[header.key] = header.edges or _text_edges(header, rows)
    inherited = 0
    for pno, header, body, boxes, sections in regions:
        edges = edges_by_key[header.key]
        found: list[_Raw] = []
        pending = []
        closed = False                  # ya pasó el total o saldo final: lo que sigue no son movimientos
        for ln in body:
            cells = _cells(ln, header, edges)
            text = " ".join(w[4] for w in ln)
            amounts = {r: parse_amount(cells[r]) for r in (*_AMOUNT_ROLES, "saldo") if cells.get(r)}
            has_amount = any(amounts.get(r) for r in _AMOUNT_ROLES)
            stamp = cells["fecha"]
            date = _parse_date(stamp)
            if date is None and " " in stamp and _parse_time(stamp.split(" ", 1)[1]):
                stamp, hour = stamp.split(" ", 1)
                date = _parse_date(stamp)
                cells.setdefault("hora", hour)
            summary = bool(_SUMMARY.search(_plain(text)))
            described = bool(cells["descripcion"])
            if date is not None:
                closed = False
            elif summary and any(amounts.values()):
                closed = True
            if date is None and has_amount and described and not (stamp or summary or closed) and raws + found:
                date = (found or raws)[-1].date
                inherited += 1
            if date is not None and has_amount and (described or not summary):
                cells["fecha"] = stamp
                found.append(_Raw(pno, cells, _top(ln), _bottom(ln), date,
                                  {r: v for r, v in amounts.items() if v},
                                  next((t for y0, y1, t in sections if y0 < (_top(ln) + _bottom(ln)) / 2 < y1), "")))
                for r, v in amounts.items():
                    if v is None:
                        cells[f"!{r}"] = cells[r]
                continue
            others.append(ln)
            if any(amounts.values()) or date is not None:
                if not (summary or closed):
                    skipped.append((pno, text))
            elif not any(cells.get(r) for r in ("fecha", *_AMOUNT_ROLES, "saldo")):
                pending.append((ln, cells))
        for ln, cells in pending:
            mid = (_top(ln) + _bottom(ln)) / 2
            box = next((b for b in boxes if b.y0 < mid < b.y1), None)
            same = [r for r in found if box and _in_box(box, r)]
            if len(same) == 1:
                target = same[0]
            else:
                target = max((r for r in found if r.top < _top(ln)), key=lambda r: r.top, default=None)
                if target is None or _top(ln) - target.bottom > 0.7 * _height(ln):
                    continue
            before = _top(ln) < target.top
            for role, value in cells.items():
                if value:
                    old = target.cells.get(role, "")
                    target.cells[role] = " ".join(x for x in ((value, old) if before else (old, value)) if x)
            target.bottom = max(target.bottom, _bottom(ln))
        raws += found
    return raws, skipped, others, inherited


def _in_box(box, raw: _Raw) -> bool:
    return box.y0 < (raw.top + raw.bottom) / 2 < box.y1


def _periods(text: str) -> list[tuple[int, int]]:
    """Pares (año, mes) mencionados en el texto, por ejemplo en «Periodo: octubre de 2026»."""
    t = _plain(text)
    out = [(int(m[2]), _MONTHS[m[1][:3]]) for m in re.finditer(rf"\b{_MES}\b\.?[-/. ]*(?:del? )?(20\d\d)\b", t)]
    out += [(int(m[1]), int(m[2])) for m in re.finditer(r"\b(20\d\d)[-/. ](\d\d)\b", t)]
    out += [(int(m[2]), int(m[1])) for m in re.finditer(r"\b(?:\d\d[-/.])?(\d\d)[-/.](20\d\d)\b", t)]
    return [(y, mo) for y, mo in out if 1 <= mo <= 12]


def _resolve_dates(raws: list[_Raw], text: str, doc, source: Path, notes: list[str]) -> list[dt.date | None]:
    periods = _periods(text)
    months = {mo for _, mo in periods}
    pairs = [(r.date.a, r.date.b) for r in raws if r.date.a is not None]
    if pairs:
        month_first_ok = all(a <= 12 for a, _ in pairs)
        day_first_ok = all(b <= 12 for _, b in pairs)
        month_first = month_first_ok and not day_first_ok
        if month_first_ok and day_first_ok:
            as_a, as_b = (sum(p[k] in months for p in pairs) for k in (0, 1))
            month_first = as_a > as_b if as_a != as_b else len({a for a, _ in pairs}) < len({b for _, b in pairs})
        for r in raws:
            d = r.date
            if d.a is not None:
                d.month, d.day = (d.a, d.b) if month_first else (d.b, d.a)
    years = Counter(y for y, _ in periods) or Counter(int(y) for y in re.findall(r"\b(20\d\d)\b", text))
    years = years or Counter(r.date.year for r in raws if r.date.year)
    if not years and any(r.date.year is None for r in raws):
        guess = re.search(r"(20\d\d)", source.stem) or re.match(r"D:(20\d\d)", doc.metadata.get("creationDate") or "")
        if guess:
            years[int(guess[1])] = 1
            notes.append(f"El extracto no indica el año: se usó {guess[1]}. Revise las fechas.")
    out = []
    for r in raws:
        d = r.date
        year = d.year
        if year is None and years:
            same = [y for y, mo in periods if mo == d.month]
            year = max(same) if same else years.most_common(1)[0][0]
            if not same and d.month == 12 and months and max(months) < 12 and 1 in months:
                year -= 1
        try:
            out.append(dt.date(year, d.month, d.day) if year else None)
        except ValueError:
            out.append(None)
    return out


def _labelled(lines, rx: str) -> float | None:
    """Valor de un rótulo como «Saldo anterior»: el que sigue en el renglón o, si no hay, el que lo precede."""
    for ln in lines:
        text = " ".join(w[4] for w in ln)
        m = re.search(rx, _plain(text))
        if m:
            plain = _plain(text).replace("$", " ")
            for token in plain[m.end():].split() + plain[:m.start()].split()[-1:]:
                value = parse_amount(token)
                if value and re.search(r"[.,]\d|^0$|\d{4}", token):
                    return value[0]
    return None


def _set_values(raws: list[_Raw], movements: list[Movement], opening: float | None, notes: list[str]):
    """Reparte los valores en ingresos y egresos y comprueba la cadena de saldos."""
    for role in ("debito", "credito"):
        values = [r.amounts[role][0] for r in raws if r.amounts.get(role)]
        flip = -1 if sum(v < 0 for v in values) > len(values) / 2 else 1
        for r, m in zip(raws, movements):
            if r.amounts.get(role) and (v := r.amounts[role][0] * flip):
                setattr(m, "expense" if role == "debito" else "income", v)

    single = [(r, m, r.amounts["valor"]) for r, m in zip(raws, movements)
              if r.amounts.get("valor") and m.income is None and m.expense is None]
    signed = any(v < 0 for _, _, (v, _) in single)
    marks = {nature for _, _, (_, nature) in single} - {""}
    # Si solo se marcan los abonos («Cr»), lo que no tiene marca es un cargo, y al contrario
    unmarked = {"C": "D", "D": "C"}[marks.pop()] if len(marks) == 1 and not signed else ""
    unresolved = {}
    for r, m, (v, nature) in single:
        mark = nature or _plain(r.cells.get("signo", ""))[:1].upper() or unmarked
        if mark == "D" or (mark != "C" and signed and v < 0):
            m.expense = abs(v)
        elif mark == "C" or signed or v == 0:
            m.income = abs(v)
        else:
            unresolved[id(m)] = v

    def chain(sequence, start):
        """Recorre los saldos; devuelve (aciertos, movimientos que no cuadran, sentidos deducidos)."""
        balance, delta, hits, wrong, signs = start, 0.0, 0, [], {}
        for m in sequence:
            v = unresolved.get(id(m))
            if v is not None and balance is not None and m.balance is not None:
                for sign in (1, -1):
                    if abs(balance + delta + sign * v - m.balance) < 0.011:
                        signs[id(m)] = sign
                        v = None
                        delta += sign * unresolved[id(m)]
                        break
            else:
                delta += (m.income or 0) - (m.expense or 0)
            if m.balance is None:
                if v is not None:
                    balance = None
                continue
            if balance is not None:
                if abs(balance + delta - m.balance) < 0.011:
                    hits += 1
                else:
                    wrong.append(m)
            balance, delta = m.balance, 0.0
        return hits, wrong, signs

    # Algunos extractos listan primero los movimientos más recientes
    forward, backward = chain(movements, opening), chain(movements[::-1], opening)
    reverse = backward[0] > forward[0]
    _, wrong, signs = backward if reverse else forward
    guessed = 0
    for r, m, _ in single:
        v = unresolved.get(id(m))
        if v is None:
            continue
        sign = signs.get(id(m))
        if sign is None:
            sign = _direction(m.description, r.section)
            guessed += sign is not None
        if sign is None:
            m.income = v
            m.review.append("No se pudo saber si es ingreso o egreso")
        elif sign > 0:
            m.income = v
        else:
            m.expense = v
    for m in wrong:
        if id(m) not in unresolved:
            m.review.append("El saldo no coincide con el movimiento")
    if guessed:
        notes.append(f"{guessed} movimiento(s) sin signo ni saldo: se tomaron como ingreso o egreso según su "
                     "descripción o el grupo en que aparecen.")
    ordered = movements[::-1] if reverse else movements
    if opening is None and ordered[0].balance is not None:
        first = ordered[0]
        opening = round(first.balance - (first.income or 0) + (first.expense or 0), 2)
    return opening, next((m.balance for m in reversed(ordered) if m.balance is not None), None)


def read_statement(doc: pymupdf.Document, selected: list[int], source: Path, *, strict: bool = False,
                   progress=lambda n: None) -> Statement | None:
    """Movimientos del extracto o ``None`` si el documento no parece uno.

    ``strict``: exige además señales de extracto bancario (columna de saldo o palabras como
    «extracto» o «cuenta corriente»), para no confundirlo con otras tablas con fecha y valor.
    """
    regions, outside = _regions(doc, selected, progress)
    if not regions:
        return None
    raws, skipped, others, inherited = _read_rows(regions)
    if not raws:
        return None
    text = "\n".join(" ".join(w[4] for w in ln) for ln in outside + others)
    if strict and not (any("saldo" in r.amounts for r in raws) or _BANK.search(_plain(text))):
        return None

    notes: list[str] = []
    dates = _resolve_dates(raws, text, doc, source, notes)
    labels, extras = {}, []
    for _, header, *_ in regions:
        for c in header.columns:
            if c.role:
                labels.setdefault(c.role, c.text)
            elif c.text and c.text not in extras:
                extras.append(c.text)
    natures = {r.amounts["saldo"][1] for r in raws if "saldo" in r.amounts}
    overdrawn = "D" if "D" in natures else "" if "C" in natures else None      # marca de un saldo en contra
    movements = []
    for r, date in zip(raws, dates):
        c = r.cells
        hour = c.get("hora", "")
        m = Movement(r.page + 1, c.get("descripcion", ""), date, c["fecha"], _parse_time(hour) or hour or None,
                     c.get("oficina", ""), c.get("documento", ""), {x: c.get(f"*{x}", "") for x in extras})
        m.balance = r.amounts["saldo"][0] if "saldo" in r.amounts else None
        if "saldo" in r.amounts and r.amounts["saldo"][1] == overdrawn:
            m.balance = -abs(m.balance)
        m.category = classify(m.description, r.section)
        if date is None:
            m.review.append("Fecha incompleta")
        bad = [v for k, v in c.items() if k.startswith("!")]
        if bad:
            m.review.append(f"Valor no reconocido: {', '.join(bad)}")
        movements.append(m)
    if any("hora" in r.cells for r in raws):
        labels.setdefault("hora", "Hora")
    everything = outside + others
    opening, closing = _set_values(raws, movements, _labelled(everything, r"\bsaldo (anterior|inicial)|\bopening balance"), notes)
    if closing is None:
        closing = _labelled(everything, r"\bsaldo final|\bnuevo saldo|\bsaldo actual|\bclosing balance")
    if inherited:
        notes.append(f"{inherited} movimiento(s) sin fecha propia: se usó la del movimiento anterior.")
    return Statement(movements, labels, extras, opening, closing, skipped, notes)


# ============================================================== libro de Excel
_MONEY = '#,##0.00;[Red]-#,##0.00'
_TABLE = "Movimientos_extracto"


def statement_workbook(st: Statement):
    """Libro con las hojas «Movimientos» (tabla filtrable) y «Resumen» (sumas por categoría).

    El resumen usa fórmulas: si se corrige la categoría de un movimiento, los totales cambian.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation
    from openpyxl.worksheet.properties import PageSetupProperties
    from openpyxl.worksheet.table import Table, TableStyleInfo

    movs = st.movements
    columns = [("Fecha", lambda m: m.date or m.date_text, "dd/mm/yyyy", 12)]
    if any(m.time for m in movs):
        columns.append((st.labels["hora"], lambda m: m.time, "hh:mm", 9))
    if any(m.office for m in movs):
        columns.append((st.labels["oficina"], lambda m: m.office, None, 24))
    columns.append((st.labels["descripcion"], lambda m: m.description, None, 40))
    if any(m.document for m in movs):
        columns.append((st.labels["documento"], lambda m: m.document, None, 16))
    for name in st.extras:
        if any(m.extras[name] for m in movs):
            columns.append((name, lambda m, name=name: _extra(m.extras[name]), None, 18))
    columns += [("Categoría", lambda m: m.category, None, 42), ("Ingresos", lambda m: m.income, _MONEY, 18),
                ("Egresos", lambda m: m.expense, _MONEY, 18)]
    if any(m.balance is not None for m in movs):
        columns.append(("Saldo", lambda m: m.balance, _MONEY, 18))
    columns.append(("Página", lambda m: m.page, None, 9))
    if any(m.review for m in movs):
        columns.append(("Revisar", lambda m: "; ".join(m.review), None, 44))

    wb = Workbook()
    ws = wb.active
    ws.title = "Movimientos"
    names: list[str] = []
    fixed = {"Fecha", "Categoría", "Ingresos", "Egresos", "Saldo", "Página", "Revisar"}
    for c, (name, get, fmt, width) in enumerate(columns, 1):
        title, k = name, 2
        while title.lower() in (n.lower() for n in names) or (title in fixed and get.__code__.co_argcount > 1):
            title, k = f"{name} {k}", k + 1
        names.append(title)
        _put(ws, 1, c, title)
        for r, m in enumerate(movs, 2):
            cell = _put(ws, r, c, get(m))
            if fmt:
                cell.number_format = fmt
        ws.column_dimensions[get_column_letter(c)].width = width
    last = get_column_letter(len(columns))
    table = Table(displayName=_TABLE, ref=f"A1:{last}{len(movs) + 1}")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
    ws.add_table(table)
    ws.freeze_panes = "A2"

    rs = wb.create_sheet("Resumen")
    bold, fill = Font(name="Calibri", bold=True), PatternFill("solid", fgColor="DDEBF7")
    _put(rs, 1, 1, "Resumen por categoría").font = Font(name="Calibri", bold=True, size=14)
    days = [m.date for m in movs if m.date]
    if days:
        _put(rs, 2, 1, f"Movimientos del {min(days):%d/%m/%Y} al {max(days):%d/%m/%Y}")
    for c, name in enumerate(("Categoría", "Movimientos", "Ingresos", "Egresos", "Neto"), 1):
        cell = _put(rs, 4, c, name)
        cell.font, cell.fill = bold, fill
        cell.alignment = Alignment(horizontal="left" if c == 1 else "right")
    categories = [name for name, _ in CATEGORIES] + [OTHER]
    first, end = 5, 4 + len(categories)
    for r, name in enumerate(categories, first):
        _put(rs, r, 1, name)
        rs.cell(r, 2, f"=COUNTIF({_TABLE}[Categoría],A{r})")
        rs.cell(r, 3, f"=SUMIFS({_TABLE}[Ingresos],{_TABLE}[Categoría],A{r})")
        rs.cell(r, 4, f"=SUMIFS({_TABLE}[Egresos],{_TABLE}[Categoría],A{r})")
        rs.cell(r, 5, f"=C{r}-D{r}")
    total = end + 1
    _put(rs, total, 1, "Total")
    for c in "BCDE":
        rs[f"{c}{total}"] = f"=SUM({c}{first}:{c}{end})"
    for c in range(1, 6):
        rs.cell(total, c).font, rs.cell(total, c).fill = bold, fill
    for row in rs.iter_rows(min_row=first, max_row=total, min_col=3, max_col=5):
        for cell in row:
            cell.number_format = _MONEY
    row = total + 2
    if st.opening is not None and st.closing is not None:
        _put(rs, row, 1, "Comprobación con el saldo del extracto").font = bold
        for k, (label, value) in enumerate((
                ("Saldo anterior", st.opening), ("Más ingresos", f"=C{total}"), ("Menos egresos", f"=D{total}"),
                ("Saldo calculado", f"=B{row + 1}+B{row + 2}-B{row + 3}"), ("Saldo final del extracto", st.closing),
                ("Diferencia", f"=ROUND(B{row + 4}-B{row + 5},2)")), row + 1):
            _put(rs, k, 1, label)
            rs.cell(k, 2, value).number_format = _MONEY
        rs.cell(row + 6, 1).font = rs.cell(row + 6, 2).font = bold
        row += 8
    _put(rs, row, 1, "Para mover un movimiento a otra categoría, cámbiela en la hoja Movimientos: los totales "
                     "se actualizan.").font = Font(name="Calibri", italic=True, color="555555")
    for col, width in zip("ABCDE", (46, 18, 18, 18, 18)):
        rs.column_dimensions[col].width = width

    choice = DataValidation(type="list", formula1=f"Resumen!$A${first}:$A${end}", allow_blank=True)
    letter = get_column_letter(names.index("Categoría") + 1)
    choice.add(f"{letter}2:{letter}{len(movs) + 1}")
    ws.add_data_validation(choice)

    for sheet in (ws, rs):
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.fitToHeight = 0
        sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)

    if st.skipped:
        sk = wb.create_sheet("Líneas por revisar")
        for c, name in enumerate(("Página", "Texto del extracto que no se pudo leer como movimiento"), 1):
            _put(sk, 1, c, name).font = bold
        for r, (pno, line) in enumerate(st.skipped, 2):
            _put(sk, r, 1, pno + 1)
            _put(sk, r, 2, line)
        sk.column_dimensions["B"].width = 100
    return wb


def _extra(text: str):
    """Valor de una columna sin función conocida: número solo si trae decimales (no códigos)."""
    amount = parse_amount(text) if re.search(r"[.,]\d\d\D*$", text) else None
    return amount[0] if amount else text


def _put(ws, row: int, column: int, value):
    cell = ws.cell(row, column)
    if value is None or value == "":
        return cell
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"        # un texto del PDF que empieza por «=» no es una fórmula
    return cell


def balance_difference(st: Statement) -> float | None:
    if st.opening is None or st.closing is None:
        return None
    net = sum((m.income or 0) - (m.expense or 0) for m in st.movements)
    return round(st.opening + net - st.closing, 2)
