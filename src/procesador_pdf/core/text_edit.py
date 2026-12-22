"""Editar: corregir el texto que ya existe en un PDF (un número, una fecha, una palabra).

Se quita del contenido de la página solo el texto que cambia y se escribe el nuevo en el mismo
lugar, con la misma letra, tamaño y color. Si el PDF no trae todas las letras necesarias (lo normal
es que solo incluya las que usa), se busca la misma letra en el sistema o una parecida.
No aplica a páginas escaneadas: ahí el texto es parte de una imagen.
"""
from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from statistics import median

import pymupdf

from ._io import PathLike, open_pdf, save_pdf
from .errors import ProcesadorPdfError

Rect = tuple[float, float, float, float]
Point = tuple[float, float]

GAP = 1.5               # separación (en tamaños de letra) que divide una línea en dos textos
MIN_STRETCH = 0.85      # cuánto se puede estrechar la letra antes de reducir su tamaño
MIN_SIZE = 0.6          # reducción máxima del tamaño
ALIGNMENTS = ("auto", "left", "right")
_BOLD, _ITALIC, _SERIF, _MONO = 16, 2, 4, 8
_NUMERIC = re.compile(r"[\s\d.,$€%()+\-]*\d[\s\d.,$€%()+\-]*")


@dataclass(frozen=True)
class _Char:
    c: str
    origin: Point
    width: float
    added: bool = False        # espacio que no está en el PDF: se dedujo de la separación


@dataclass(frozen=True)
class TextSegment:
    """Un texto seguido de la página, con un solo estilo (una celda, una frase de una línea)."""
    page: int                  # base 0
    text: str
    rect: Rect                 # puntos PDF, sistema sin rotar
    font: str
    size: float
    color: int                 # sRGB
    flags: int = field(repr=False, default=0)
    direction: Point = field(repr=False, default=(1.0, 0.0))
    chars: tuple[_Char, ...] = field(repr=False, default=())


@dataclass(frozen=True)
class TextEdit:
    """Cambio de ``old`` (texto completo del segmento situado en ``rect``) por ``new``."""
    page: int
    rect: Rect
    old: str
    new: str
    align: str = "auto"        # "left", "right" o "auto" (las cifras en columna conservan el borde derecho)


@dataclass
class AppliedEdit:
    edit: TextEdit
    rect: Rect                 # zona que ocupa el texto nuevo
    warnings: list[str]


@dataclass
class TextEditReport:
    path: Path
    applied: list[AppliedEdit]

    @property
    def warnings(self) -> list[str]:
        return [f"Página {a.edit.page + 1}, «{a.edit.new}»: {w}" for a in self.applied for w in a.warnings]

    def message(self) -> str:
        n = len(self.applied)
        return "\n".join([f"{n} texto{'s' if n != 1 else ''} corregido{'s' if n != 1 else ''}", *self.warnings])


# ------------------------------------------------------------------ lectura
def _segments(page: pymupdf.Page) -> list[TextSegment]:
    """Textos de la página (sin rotar y sin anotaciones). Omite el texto invisible del OCR."""
    out: list[TextSegment] = []
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for block in page.get_text("rawdict", flags=flags)["blocks"]:
        for line in block.get("lines", ()):
            if line.get("wmode"):
                continue
            run: list[_Char] = []
            style = None
            for span in line["spans"]:
                key = (span["font"], round(span["size"], 2), span["color"], span["flags"])
                hidden = span.get("alpha", 255) == 0
                if key != style or hidden:
                    _close(out, page.number, run, style, line["dir"])
                    run, style = [], key
                if hidden:
                    continue
                for ch in span["chars"]:
                    b = ch["bbox"]
                    char = _Char(ch["c"], tuple(ch["origin"]), _along(b, line["dir"]),
                                 bool(ch.get("synthetic")))
                    if run and _distance(run[-1], char, line["dir"]) > GAP * span["size"]:
                        _close(out, page.number, run, style, line["dir"])
                        run = []
                    run.append(char)
                    if char.c.isspace() and len(run) >= 3 and all(x.c.isspace() for x in run[-3:]):
                        _close(out, page.number, run, style, line["dir"])
                        run = []
            _close(out, page.number, run, style, line["dir"])
    return out


def _along(bbox, d: Point) -> float:
    """Avance de una letra en la dirección del texto (su recuadro incluye también el alto)."""
    w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    if abs(d[1]) < 1e-3:
        return w
    if abs(d[0]) < 1e-3:
        return h
    # Texto inclinado: el recuadro mezcla ancho y alto (w = a·|cos| + t·|sin|; h = a·|sin| + t·|cos|)
    c, s = abs(d[0]), abs(d[1])
    det = c * c - s * s
    return max(0.0, (w * c - h * s) / det) if abs(det) > 0.05 else min(w, h) / 2


def _distance(a: _Char, b: _Char, d: Point) -> float:
    """Espacio libre entre dos letras seguidas."""
    return (b.origin[0] - a.origin[0]) * d[0] + (b.origin[1] - a.origin[1]) * d[1] - a.width


def _close(out: list, pno: int, run: list[_Char], style, d: Point):
    while run and run[-1].c.isspace():
        run = run[:-1]
    while run and run[0].c.isspace():
        run = run[1:]
    if not run:
        return
    added = sum(c.added for c in run)
    if added and added >= 0.5 * (sum(not c.c.isspace() for c in run) - 1):
        run = [c for c in run if not c.added]       # letras espaciadas (casillas), no palabras sueltas
    font, size, color, flags = style
    out.append(TextSegment(pno, "".join(c.c for c in run), _bounds(run[0].origin, d, _length(run, d), size),
                           font, size, color, flags, tuple(d), tuple(run)))


def _length(chars: Sequence[_Char], d: Point) -> float:
    a, b = chars[0], chars[-1]
    return (b.origin[0] - a.origin[0]) * d[0] + (b.origin[1] - a.origin[1]) * d[1] + b.width


def _bounds(origin: Point, d: Point, length: float, size: float) -> Rect:
    (x, y), (dx, dy) = origin, d
    up, down = 0.9 * size, 0.25 * size
    xs = [x + dx * a + dy * u for a in (0, length) for u in (up, -down)]
    ys = [y + dy * a - dx * u for a in (0, length) for u in (up, -down)]
    return min(xs), min(ys), max(xs), max(ys)


def page_text(doc: pymupdf.Document, pno: int) -> list[TextSegment]:
    """Textos editables de una página de un documento abierto. No incluye los campos de formulario
    ni las anotaciones, que no forman parte del contenido de la página."""
    with pymupdf.open() as tmp:
        tmp.insert_pdf(doc, from_page=pno, to_page=pno, links=False, annots=False, widgets=False)
        page = tmp[0]
        page.set_rotation(0)
        return [replace(s, page=pno) for s in _segments(page)]


def list_text(input: PathLike, pages: Iterable[int] | None = None, *,
              password: str | None = None) -> list[TextSegment]:
    """Textos que se pueden corregir (``pages`` en base 0; por defecto todas)."""
    with open_pdf(input, password, for_edit=False) as doc:
        numbers = range(doc.page_count) if pages is None else list(pages)
        _check_pages(doc, numbers)
        return [s for p in numbers for s in page_text(doc, p)]


def _check_pages(doc, numbers):
    for p in numbers:
        if not 0 <= p < doc.page_count:
            raise ProcesadorPdfError(f"La página {p + 1} no existe")


# ------------------------------------------------------------------ letras del PDF
@dataclass
class _Face:
    """Una letra lista para escribir: código y ancho (en milésimas) de cada carácter."""
    xref: int
    codes: dict[str, bytes]
    widths: dict[str, float]
    substitute: str = ""       # nombre, si no es la letra original


def _value(doc, xref: int, key: str) -> str:
    """Valor de una clave como texto PDF, siguiendo una referencia si la hay ('' si no existe)."""
    kind, val = doc.xref_get_key(xref, key)
    if kind == "null":
        return ""
    if kind == "xref":
        return doc.xref_object(int(val.split()[0]), compressed=True)
    return val


def _ref(doc, xref: int, key: str) -> int:
    kind, val = doc.xref_get_key(xref, key)
    return int(val.split()[0]) if kind == "xref" else 0


def _to_unicode(doc, xref: int) -> dict[int, str]:
    """Tabla código → texto que trae la letra (mapa ToUnicode)."""
    ref = _ref(doc, xref, "ToUnicode")
    if not ref or not doc.xref_is_stream(ref):
        return {}
    data = doc.xref_stream(ref).decode("latin-1")

    def text(h: str) -> str:
        h = re.sub(r"\s", "", h)
        return bytes.fromhex(h.zfill(4 * ((len(h) + 3) // 4))).decode("utf-16-be", "ignore")

    out: dict[int, str] = {}
    for body in re.findall(r"beginbfchar(.*?)endbfchar", data, re.S):
        for a, b in re.findall(r"<([0-9A-Fa-f\s]+)>\s*<([0-9A-Fa-f\s]*)>", body):
            out[int(a, 16)] = text(b)
    for body in re.findall(r"beginbfrange(.*?)endbfrange", data, re.S):
        for a, b, single, many in re.findall(
                r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:<([0-9A-Fa-f\s]*)>|\[(.*?)\])", body, re.S):
            lo, hi = int(a, 16), min(int(b, 16), int(a, 16) + 0xFFFF)
            if many:
                for i, h in enumerate(re.findall(r"<([0-9A-Fa-f\s]*)>", many)):
                    out[lo + i] = text(h)
            elif single and text(single):
                base = text(single)
                for code in range(lo, hi + 1):
                    point = ord(base[-1]) + code - lo
                    if point < 0x110000:
                        out[code] = base[:-1] + chr(point)
    return out


def _numbers(text: str) -> list[float]:
    return [float(x) for x in re.findall(r"-?\d*\.?\d+", text)]


def _array(doc, text: str) -> str:
    """Sustituye las referencias ``n 0 R`` de un arreglo por su contenido."""
    return re.sub(r"(\d+) 0 R", lambda m: doc.xref_object(int(m[1]), compressed=True), text)


def _simple_face(doc, xref: int, subset: bool, seen: set[str]) -> _Face:
    encoding = _value(doc, xref, "Encoding")
    codec = "mac_roman" if "MacRoman" in encoding else "cp1252"
    table: dict[int, str] = {}
    flags = _value(doc, xref, "FontDescriptor/Flags")
    symbolic = flags.isdigit() and int(flags) & 4
    if encoding or not symbolic:
        for code in range(32, 256):
            c = bytes([code]).decode(codec, "ignore")
            if c and (encoding or code < 127):
                table[code] = c
    m = re.search(r"/Differences\s*(\[.*?\]|\d+ 0 R)", encoding, re.S)
    if m:
        code = 0
        for num, name in re.findall(r"(\d+)|/([^\s/\[\]]+)", _array(doc, m[1])):
            if num:
                code = int(num)
                continue
            point = pymupdf.glyph_name_to_unicode(name)
            table[code] = chr(point) if point and point != 0xFFFD else ""
            code += 1
    mapped = _to_unicode(doc, xref)
    table.update(mapped)
    available = set(mapped.values()) | seen
    codes = {c: bytes([code]) for code, c in table.items()
             if len(c) == 1 and code < 256 and (not subset or c in available)}
    first = _numbers(_value(doc, xref, "FirstChar") or "0")[0]
    values = _numbers(_array(doc, _value(doc, xref, "Widths")))
    widths = {}
    base = None
    for c, code in codes.items():
        i = code[0] - int(first)
        if 0 <= i < len(values):
            widths[c] = values[i]
        elif not values:           # letras estándar, sin tabla de anchos
            base = base or pymupdf.Font(_base14(doc.xref_get_key(xref, "BaseFont")[1], 0))
            widths[c] = base.glyph_advance(ord(c)) * 1000
    return _Face(xref, {c: b for c, b in codes.items() if widths.get(c)}, widths)


def _cid_face(doc, xref: int) -> _Face | None:
    if "Identity-H" not in _value(doc, xref, "Encoding"):
        return None
    m = re.search(r"(\d+) 0 R", _value(doc, xref, "DescendantFonts"))
    if not m:
        return None
    child = int(m[1])
    default = (_numbers(_value(doc, child, "DW")) or [1000])[0]
    by_code: dict[int, float] = {}
    tokens = re.findall(r"\[|\]|-?\d*\.?\d+", _array(doc, _value(doc, child, "W")))[1:-1]
    i = 0
    while i + 1 < len(tokens):
        start = int(float(tokens[i]))
        if tokens[i + 1] == "[":
            end = tokens.index("]", i)
            for k, w in enumerate(tokens[i + 2:end]):
                by_code[start + k] = float(w)
            i = end + 1
        elif i + 2 < len(tokens):
            for code in range(start, min(int(float(tokens[i + 1])), 0xFFFF) + 1):
                by_code[code] = float(tokens[i + 2])
            i += 3
        else:
            break
    codes, widths = {}, {}
    for code, c in _to_unicode(doc, xref).items():
        if len(c) == 1 and c not in codes and 0 < code <= 0xFFFF:
            codes[c], widths[c] = code.to_bytes(2, "big"), by_code.get(code, default)
    return _Face(xref, codes, widths)


def _plain(name: str) -> str:
    name = re.sub(r"#([0-9A-Fa-f]{2})", lambda m: chr(int(m[1], 16)), name.lstrip("/"))
    return re.sub(r"[^a-z0-9]", "", re.sub(r"^[A-Z]{6}\+", "", name).lower())


def _same_font(a: str, b: str) -> bool:
    return _plain(a).removesuffix("regular") == _plain(b).removesuffix("regular")


def _native_faces(page: pymupdf.Page, seg: TextSegment, seen: set[str]) -> list[_Face]:
    """Letras de la página que corresponden al texto original."""
    doc, faces = page.parent, []
    wanted = _plain(seg.font)
    for xref, _ext, kind, _name, *_ in page.get_fonts(full=True):
        base = doc.xref_get_key(xref, "BaseFont")[1] if xref else ""
        if not wanted or kind == "Type3" or _plain(base)[:28] != wanted[:28]:
            continue
        try:
            subset = bool(re.match(r"/?[A-Z]{6}\+", base))
            face = _cid_face(doc, xref) if kind == "Type0" else _simple_face(doc, xref, subset, seen)
        except (ValueError, IndexError, RuntimeError):      # letra mal formada: se usará otra
            continue
        if face:
            faces.append(face)
    return faces


# ------------------------------------------------------------------ letras de reemplazo
# familia → archivos normal, negrita, cursiva y negrita cursiva (Windows y equivalentes libres)
_SYSTEM = {
    "arial": [("arial", "arialbd", "ariali", "arialbi"),
              tuple(f"LiberationSans-{s}" for s in ("Regular", "Bold", "Italic", "BoldItalic"))],
    "timesnewroman": [("times", "timesbd", "timesi", "timesbi"),
                      tuple(f"LiberationSerif-{s}" for s in ("Regular", "Bold", "Italic", "BoldItalic"))],
    "couriernew": [("cour", "courbd", "couri", "courbi"),
                   tuple(f"LiberationMono-{s}" for s in ("Regular", "Bold", "Italic", "BoldItalic"))],
    "calibri": [("calibri", "calibrib", "calibrii", "calibriz"),
                tuple(f"Carlito-{s}" for s in ("Regular", "Bold", "Italic", "BoldItalic"))],
    "verdana": [("verdana", "verdanab", "verdanai", "verdanaz")],
    "tahoma": [("tahoma", "tahomabd", "tahoma", "tahomabd")],
    "georgia": [("georgia", "georgiab", "georgiai", "georgiaz")],
    "segoeui": [("segoeui", "segoeuib", "segoeuii", "segoeuiz")],
    "trebuchet": [("trebuc", "trebucbd", "trebucit", "trebucbi")],
    "garamond": [("GARA", "GARABD", "GARAIT", "GARABD")],
    "dejavusans": [("DejaVuSans", "DejaVuSans-Bold", "DejaVuSans-Oblique", "DejaVuSans-BoldOblique")],
}
_ALIASES = {"helvetica": "arial", "liberationsans": "arial", "times": "timesnewroman",
            "liberationserif": "timesnewroman", "courier": "couriernew", "liberationmono": "couriernew",
            "carlito": "calibri"}


def _font_folders() -> list[Path]:
    if sys.platform == "win32":
        return [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
                Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts"]
    if sys.platform == "darwin":
        return [Path("/Library/Fonts"), Path("/System/Library/Fonts/Supplemental")]
    root = Path("/usr/share/fonts")
    return [root, *(p for p in root.glob("**/*") if p.is_dir())] if root.is_dir() else []


def _style(name: str, flags: int) -> int:
    n = name.lower()
    bold = bool(flags & _BOLD) or "bold" in n or "negrita" in n
    italic = bool(flags & _ITALIC) or "italic" in n or "oblique" in n
    return bold + 2 * italic


def _system_font(name: str, flags: int) -> Path | None:
    plain = _plain(name)
    family = next((v for k, v in _ALIASES.items() if plain.startswith(k)), None)
    family = next((k for k in _SYSTEM if plain.startswith(k)), family)
    if family is None:
        return None
    folders = _font_folders()
    for files in _SYSTEM[family]:
        for folder in folders:
            path = folder / f"{files[_style(name, flags)]}.ttf"
            if path.is_file():
                return path
    return None


def _base14(name: str, flags: int) -> str:
    n = name.lower()
    if flags & _MONO or "cour" in n or "mono" in n:
        names = ("cour", "cobo", "coit", "cobi")
    elif (flags & _SERIF and "arial" not in n and "sans" not in n) or "times" in n:
        names = ("tiro", "tibo", "tiit", "tibi")
    else:
        names = ("helv", "hebo", "heit", "hebi")
    return names[_style(name, flags)]


def _subset(path: Path, text: str) -> bytes:
    """Deja en la letra solo los dibujos que se usan (de 1 MB a unos pocos KB)."""
    with pymupdf.open() as tmp:
        page = tmp.new_page()
        page.insert_font(fontname="F0", fontfile=str(path))
        page.insert_text((20, 50), text, fontname="F0")
        tmp.subset_fonts()
        return tmp.extract_font(page.get_fonts()[0][0])[3]


def _embed(page: pymupdf.Page, path: Path, text: str) -> _Face | None:
    font = pymupdf.Font(fontfile=str(path))
    needed = sorted(set(text) | {" "})
    if not all(font.has_glyph(ord(c)) for c in needed):
        return None
    doc = page.parent
    xref = page.insert_font(fontname=f"PPn{doc.xref_length()}", fontfile=str(path))
    codes = {c: font.has_glyph(ord(c)).to_bytes(2, "big") for c in needed}
    widths = {c: font.glyph_advance(ord(c)) * 1000 for c in needed}
    child = int(re.search(r"(\d+) 0 R", _value(doc, xref, "DescendantFonts"))[1])
    descriptor = _ref(doc, child, "FontDescriptor")
    stream = _ref(doc, descriptor, "FontFile2") if descriptor else 0
    if stream:
        small = _subset(path, "".join(needed))
        if small and len(small) < len(doc.xref_stream(stream)):
            doc.update_stream(stream, small)
            doc.xref_set_key(stream, "Length1", str(len(small)))
            name = f"/PPEDIT+{_plain(font.name) or 'letra'}"
            for x, key in ((xref, "BaseFont"), (child, "BaseFont"), (descriptor, "FontName")):
                doc.xref_set_key(x, key, name)
    doc.xref_set_key(child, "W", "[" + " ".join(
        f"{int.from_bytes(codes[c], 'big')} [{widths[c]:.0f}]" for c in needed) + "]")
    rows = "\n".join(f"<{codes[c].hex()}> <{c.encode('utf-16-be').hex()}>" for c in needed)
    cmap = doc.get_new_xref()
    doc.update_object(cmap, "<<>>")
    doc.update_stream(cmap, (
        "/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n/CMapType 2 def\n"
        "/CMapName /PP def\n1 begincodespacerange\n<0000> <ffff>\nendcodespacerange\n"
        + "".join(f"{len(part)} beginbfchar\n" + "\n".join(part) + "\nendbfchar\n"
                  for part in (rows.split("\n")[i:i + 100] for i in range(0, len(needed), 100)))
        + "endcmap\nend\nend").encode("ascii"))
    doc.xref_set_key(xref, "ToUnicode", f"{cmap} 0 R")
    return _Face(xref, codes, widths, font.name)


def _substitute(page: pymupdf.Page, seg: TextSegment, text: str) -> _Face:
    path = _system_font(seg.font, seg.flags)
    face = _embed(page, path, text) if path else None
    if face:
        return face
    name = _base14(seg.font, seg.flags)
    font = pymupdf.Font(name)
    try:
        codes = {c: c.encode("cp1252") for c in set(text)}
    except UnicodeEncodeError:
        missing = "".join(sorted({c for c in text if not c.encode("cp1252", "ignore")}))
        raise ProcesadorPdfError(f"No hay un tipo de letra disponible para escribir «{missing}»") from None
    xref = page.insert_font(fontname=name)
    return _Face(xref, codes, {c: font.glyph_advance(ord(c)) * 1000 for c in codes}, font.name)


# ------------------------------------------------------------------ escritura
def _resource_name(page: pymupdf.Page, xref: int) -> str:
    """Nombre con el que la página puede usar la letra; la registra si hace falta."""
    doc, name = page.parent, f"PPf{xref}"
    owner = page.xref
    while doc.xref_get_key(owner, "Resources")[0] == "null" and _ref(doc, owner, "Parent"):
        owner = _ref(doc, owner, "Parent")
    kind, val = doc.xref_get_key(owner, "Resources")
    if kind == "xref":
        target, prefix = int(val.split()[0]), ""
    else:
        if owner != page.xref or kind == "null":
            doc.xref_set_key(page.xref, "Resources", val if kind == "dict" else "<<>>")
        target, prefix = page.xref, "Resources/"
    fonts = _ref(doc, target, prefix + "Font")
    if fonts:
        doc.xref_set_key(fonts, name, f"{xref} 0 R")
    else:
        if doc.xref_get_key(target, prefix + "Font")[0] == "null":
            doc.xref_set_key(target, prefix + "Font", "<<>>")
        doc.xref_set_key(target, f"{prefix}Font/{name}", f"{xref} 0 R")
    return name


def _append(page: pymupdf.Page, data: bytes):
    doc = page.parent
    if not page.is_wrapped:
        page.wrap_contents()
    new = doc.get_new_xref()
    doc.update_object(new, "<<>>")
    doc.update_stream(new, data)
    refs = " ".join(f"{x} 0 R" for x in [*page.get_contents(), new])
    doc.xref_set_key(page.xref, "Contents", f"[{refs}]")


@dataclass
class _Layout:
    """Cómo estaban separadas las letras originales."""
    size: float
    stretch: float = 1.0       # ancho de la letra respecto al normal
    tracking: float = 0.0      # espacio extra entre letras (puntos)
    space: float = 0.0         # espacio extra en cada espacio (texto justificado)


def _measure(seg: TextSegment, face: _Face) -> _Layout:
    ratios = [c.width / (face.widths[c.c] * seg.size / 1000) for c in seg.chars
              if c.width > 0 and face.widths.get(c.c) and not c.c.isspace()]
    pairs = list(zip(seg.chars, seg.chars[1:]))
    gaps = [_distance(a, b, seg.direction) for a, b in pairs if not a.c.isspace() and not b.c.isspace()]
    ratio = median(ratios) if ratios else 1.0
    # MuPDF da el tamaño promedio entre alto y ancho; de la proporción salen el tamaño real y el estiramiento.
    lay = _Layout(seg.size / ratio, ratio ** 2) if 0.6 < ratio < 1.6 and abs(ratio - 1) > 0.01 else _Layout(seg.size)
    tracking = median(gaps) if gaps else 0.0
    lay.tracking = tracking if abs(tracking) > 0.01 * seg.size else 0.0
    normal = face.widths.get(" ", 0) * lay.size / 1000 * lay.stretch
    spaces = []
    for i, ch in enumerate(seg.chars[1:-1], 1):
        before, after = seg.chars[i - 1], seg.chars[i + 1]
        if ch.c == " " and not before.c.isspace() and not after.c.isspace():
            spaces.append(_distance(before, after, seg.direction) - normal - 2 * lay.tracking)
    lay.space = median(spaces) if spaces else 0.0
    return lay


def _advances(text: str, face: _Face, lay: _Layout) -> list[float]:
    """Distancia del comienzo de cada letra al de la siguiente."""
    out = [face.widths[c] * lay.size / 1000 * lay.stretch + lay.tracking + (lay.space if c == " " else 0) for c in text]
    if out:
        out[-1] -= lay.tracking
    return out


def _keep_original(seg: TextSegment, new: str, advances: list[float], right: bool) -> list[float]:
    """Usa las posiciones originales en la parte del texto que no cambia (al comienzo o al final)."""
    steps = [_length(seg.chars[i:i + 1], seg.direction) + _distance(seg.chars[i], seg.chars[i + 1], seg.direction)
             for i in range(len(seg.chars) - 1)]
    if right:
        n = _common(seg.text[::-1], new[::-1])
        return advances[:-n] + [*steps, seg.chars[-1].width][-n:] if n else advances
    n = max(0, _common(seg.text, new) - 1)      # la última letra igual va seguida de una distinta
    return steps[:n] + advances[n:]


def _write(page: pymupdf.Page, seg: TextSegment, face: _Face, text: str, origin: Point, lay: _Layout,
           advances: list[float]):
    name = _resource_name(page, face.xref)
    dx, dy = seg.direction
    p = pymupdf.Point(origin) * ~page.transformation_matrix
    r, g, b = (((seg.color >> s) & 255) / 255 for s in (16, 8, 0))
    w = lay.stretch         # en la matriz y no con Tz: MuPDF descoloca los textos con Tz al reescribir la página
    parts = []
    for c, advance in zip(text, advances):
        parts.append(f"<{face.codes[c].hex()}>")
        extra = advance / (lay.size * lay.stretch) * 1000 - face.widths[c]
        if abs(extra) > 0.5:
            parts.append(f"{-extra:.2f}")
    _append(page, (f"\nq BT /{name} {lay.size:.4f} Tf {r:.4f} {g:.4f} {b:.4f} rg "
                   f"{dx * w:.6f} {-dy * w:.6f} {dy:.6f} {dx:.6f} {p.x:.4f} {p.y:.4f} Tm "
                   f"[{' '.join(parts)}] TJ ET Q\n").encode("ascii"))


# ------------------------------------------------------------------ quitar y comprobar
def _glyphs(page: pymupdf.Page) -> list[tuple[str, float, float]]:
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    return [(ch["c"], *ch["origin"]) for b in page.get_text("rawdict", flags=flags)["blocks"]
            for ln in b.get("lines", ()) for s in ln["spans"] for ch in s["chars"] if not ch["c"].isspace()]


def _difference(a: list, b: list, tolerance: float = 0.5) -> list:
    """Letras de ``a`` que no están en ``b`` (misma letra en el mismo sitio)."""
    grid: dict[tuple, list] = {}
    for g in b:
        grid.setdefault((g[0], round(g[1]), round(g[2])), []).append(g)
    out = []
    for g in a:
        for cell in ((g[0], round(g[1]) + i, round(g[2]) + j) for i in (0, -1, 1) for j in (0, -1, 1)):
            hit = next((h for h in grid.get(cell, ())
                        if abs(h[1] - g[1]) <= tolerance and abs(h[2] - g[2]) <= tolerance), None)
            if hit:
                grid[cell].remove(hit)
                break
        else:
            out.append(g)
    return out


def _erase(page: pymupdf.Page, seg: TextSegment):
    """Quita un texto del contenido de la página sin tocar imágenes, fondos, líneas ni el texto vecino."""
    chars = [c for c in seg.chars if not c.c.isspace()]
    before = _glyphs(page)
    # Franja delgada por el centro de las letras: así no alcanza las líneas de arriba y abajo.
    # En texto inclinado la franja sería un rectángulo enorme, así que se marca letra por letra.
    dx, dy = seg.direction
    inclined = min(abs(dx), abs(dy)) > 1e-3
    for part in ([[c] for c in chars] if inclined else [chars]):
        x, y = part[0].origin
        ends = (0.3 * part[0].width, _length(part, seg.direction) - 0.3 * part[-1].width)
        corners = [(x + dx * along + dy * up * seg.size, y + dy * along - dx * up * seg.size)
                   for along in ends for up in (0.15, 0.3)]
        xs, ys = zip(*corners)
        page.add_redact_annot(pymupdf.Rect(min(xs), min(ys), max(xs), max(ys)), fill=False, cross_out=False)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                          text=pymupdf.PDF_REDACT_TEXT_REMOVE)
    after = _glyphs(page)
    targets = [(c.c, *c.origin) for c in chars]
    left = [t for t in targets if _near(t, after, 0.05)]
    # El mismo texto repetido casi encima (negrita simulada) también debe desaparecer.
    lost = [g for g in _difference(before, after) if not _near(g, targets, 1.0)]
    if left or lost:
        raise ProcesadorPdfError(f"No se puede cambiar «{seg.text}»: al quitarlo se borraría o se movería otro texto "
                                 "de la página")


def _near(g, others, tolerance: float) -> bool:
    return any(o[0] == g[0] and abs(o[1] - g[1]) <= tolerance and abs(o[2] - g[2]) <= tolerance for o in others)


def _written_ok(page: pymupdf.Page, before: list, text: str, seg: TextSegment) -> bool:
    """Lo escrito se lee igual que lo pedido y todas las letras tienen dibujo."""
    dx, dy = seg.direction
    new = sorted(_difference(_glyphs(page), before), key=lambda g: g[1] * dx + g[2] * dy)
    if "".join(g[0] for g in new) != "".join(text.split()):
        return False
    points = [(g[1], g[2]) for g in new]
    return not any(ch[1] <= 0 and chr(ch[0]).strip() and
                   any(abs(ch[2][0] - x) < 0.05 and abs(ch[2][1] - y) < 0.05 for x, y in points)
                   for sp in page.get_texttrace() for ch in sp["chars"])


# ------------------------------------------------------------------ espacio disponible
def _room(page: pymupdf.Page, seg: TextSegment, segments: list[TextSegment], verticals: list[tuple]) -> Point:
    """Espacio libre a la izquierda y a la derecha del texto, hasta otro texto, una línea o el margen."""
    if abs(seg.direction[1]) > 1e-3 or seg.direction[0] < 0:
        return 0.0, float("inf")
    x0, y0, x1, y1 = seg.rect
    mid, pad = seg.chars[0].origin[1] - 0.25 * seg.size, 0.15 * seg.size
    left, right = page.rect.x0 + 6, page.rect.x1 - 6
    others = [s.rect for s in segments if s is not seg] + verticals
    for r in others:
        if not r[1] <= mid <= r[3]:
            continue
        if r[0] >= x1 - 0.1 * seg.size:
            right = min(right, r[0] - pad)
        elif r[2] <= x0 + 0.1 * seg.size:
            left = max(left, r[2] + pad)
    return max(0.0, x0 - left), max(0.0, right - x1)


def _verticals(page: pymupdf.Page) -> list[tuple]:
    """Líneas verticales y bordes de recuadros, que suelen ser los límites de una celda."""
    out = []
    for path in page.get_cdrawings():
        for item in path["items"]:
            if item[0] == "l":
                (ax, ay), (bx, by) = item[1], item[2]
                if abs(ax - bx) < 0.5 and abs(ay - by) > 3:
                    out.append((min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)))
            elif item[0] == "re":
                x0, y0, x1, y1 = item[1][:4]
                if y1 - y0 > 3:
                    out += [(x0, y0, x0, y1), (x1, y0, x1, y1)]
    return out


def _right_aligned(seg: TextSegment, segments: list[TextSegment]) -> bool:
    """Una cifra cuyo borde derecho coincide con el de otras cifras de la columna."""
    if not _NUMERIC.fullmatch(seg.text) or abs(seg.direction[1]) > 1e-3:
        return False
    same = [s for s in segments if s is not seg and _NUMERIC.fullmatch(s.text) and
            abs(s.chars[0].origin[1] - seg.chars[0].origin[1]) > 1]
    right = sum(abs(s.rect[2] - seg.rect[2]) < 1 for s in same)
    left = sum(abs(s.rect[0] - seg.rect[0]) < 1 for s in same)
    return right > left


# ------------------------------------------------------------------ aplicar
def _find(edit: TextEdit, segments: list[TextSegment]) -> TextSegment:
    same = [s for s in segments if s.text == edit.old]
    if same:
        best = min(same, key=lambda s: abs(s.rect[0] - edit.rect[0]) + abs(s.rect[1] - edit.rect[1]))
        if abs(best.rect[0] - edit.rect[0]) < 2 and abs(best.rect[1] - edit.rect[1]) < 2:
            return best
    raise ProcesadorPdfError(f"No se encontró «{edit.old}» en la página {edit.page + 1}")


def _common(a: str, b: str) -> int:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return n


def _apply_one(page: pymupdf.Page, edit: TextEdit, seg: TextSegment, segments: list[TextSegment],
               verticals: list[tuple], seen: dict[str, set[str]]) -> AppliedEdit:
    new = edit.new.strip()
    if not new:
        _erase(page, seg)
        return AppliedEdit(edit, seg.rect, [])
    right = edit.align == "right" or (edit.align == "auto" and _right_aligned(seg, segments))
    room_left, room_right = _room(page, seg, segments, verticals)
    d, length = seg.direction, _length(seg.chars, seg.direction)
    limit = length + (room_left if right else room_right)
    _erase(page, seg)
    before, clean = _glyphs(page), _contents(page)
    natives = [f for f in _native_faces(page, seg, seen.get(seg.font, set())) if all(c in f.codes for c in new)]
    for face in [*natives, None]:
        face = face or _substitute(page, seg, new)
        warnings = []
        lay = _Layout(seg.size) if face.substitute else _measure(seg, face)
        advances = _advances(new, face, lay)
        if not face.substitute:
            advances = _keep_original(seg, new, advances, right)
        if sum(advances) > limit + 0.5:
            ratio = limit / sum(advances)
            squeeze = max(ratio, MIN_STRETCH)
            shrink = max(ratio / squeeze, MIN_SIZE)
            both = squeeze * shrink
            lay = _Layout(lay.size * shrink, lay.stretch * squeeze, lay.tracking * both, lay.space * both)
            advances = _advances(new, face, lay)
            warnings.append("es más largo que el espacio disponible y queda sobre el contenido vecino"
                            if sum(advances) > limit + 1 else "se ajustó el tamaño de la letra para que cupiera")
        if face.substitute and not _same_font(face.substitute, seg.font):
            warnings.append(f"el PDF no incluye todas las letras de «{seg.font}»; se usó «{face.substitute}»")
        width = sum(advances)
        start = length - width if right else 0.0
        origin = (seg.chars[0].origin[0] + d[0] * start, seg.chars[0].origin[1] + d[1] * start)
        _write(page, seg, face, new, origin, lay, advances)
        if _written_ok(page, before, new, seg):
            return AppliedEdit(edit, _bounds(origin, d, width, seg.size), warnings)
        page.parent.xref_set_key(page.xref, "Contents", clean)
    raise ProcesadorPdfError(f"No se pudo escribir «{new}» en este documento")


def _contents(page: pymupdf.Page) -> str:
    kind, val = page.parent.xref_get_key(page.xref, "Contents")
    return val if kind != "null" else "[]"


def apply_text_edits(doc: pymupdf.Document, edits: Sequence[TextEdit]) -> list[AppliedEdit]:
    """Aplica los cambios a un documento abierto (sin guardarlo)."""
    _check_pages(doc, [e.page for e in edits])
    by_page: dict[int, list[int]] = {}
    for i, e in enumerate(edits):
        if e.align not in ALIGNMENTS:
            raise ProcesadorPdfError(f"Alineación no válida: «{e.align}»")
        if "\n" in e.new or "\r" in e.new:
            raise ProcesadorPdfError("El texto nuevo debe ir en una sola línea")
        by_page.setdefault(e.page, []).append(i)
    results: dict[int, AppliedEdit] = {}
    for pno, indexes in by_page.items():
        page = doc[pno]
        rotation = page.rotation
        # Las anotaciones se apartan mientras se edita: al quitar texto se perderían los enlaces que
        # tiene encima y se aplicarían censuras pendientes de otros programas.
        annots = doc.xref_get_key(page.xref, "Annots")
        try:
            doc.xref_set_key(page.xref, "Annots", "null")
            page = doc.reload_page(page)
            page.set_rotation(0)
            segments, verticals = _segments(page), _verticals(page)
            seen: dict[str, set[str]] = {}
            for s in segments:
                seen.setdefault(s.font, set()).update(s.text)
            targets = [_find(edits[i], segments) for i in indexes]
            if len({id(t) for t in targets}) != len(targets):
                raise ProcesadorPdfError("Hay dos cambios sobre el mismo texto")
            for i, seg in zip(indexes, targets):
                results[i] = _apply_one(page, edits[i], seg, segments, verticals, seen)
        finally:
            page.set_rotation(rotation)
            doc.xref_set_key(page.xref, "Annots", annots[1] if annots[0] != "null" else "null")
            doc.reload_page(page)
    return [results[i] for i in range(len(edits))]


def edit_text(input: PathLike, output: PathLike, edits: Sequence[TextEdit], *,
              password: str | None = None) -> TextEditReport:
    """Corrige textos concretos (ver :func:`list_text`, que da el texto y la zona de cada uno)."""
    with open_pdf(input, password) as doc:
        applied = apply_text_edits(doc, edits)
        return TextEditReport(save_pdf(doc, output), applied)


def replace_text(input: PathLike, output: PathLike, changes: Iterable[tuple[str, str]], *,
                 pages: Iterable[int] | None = None, password: str | None = None) -> TextEditReport:
    """Busca cada texto (distingue mayúsculas) y lo cambia por otro en todas las páginas indicadas."""
    changes = [(a, b) for a, b in changes if a]
    if not changes:
        raise ProcesadorPdfError("Indique al menos un texto para cambiar")
    with open_pdf(input, password) as doc:
        numbers = range(doc.page_count) if pages is None else sorted(set(pages))
        _check_pages(doc, numbers)
        edits, found = [], set()
        for seg in (s for p in numbers for s in page_text(doc, p)):
            text = seg.text
            for old, new in changes:
                if old in text:
                    text = text.replace(old, new)
                    found.add(old)
            if text != seg.text:
                edits.append(TextEdit(seg.page, seg.rect, seg.text, text))
        missing = [old for old, _ in changes if old not in found]
        if missing:
            raise ProcesadorPdfError("No se encontró en el documento: " + ", ".join(f"«{m}»" for m in missing) +
                                     ". Si es escaneado, su texto es una imagen y no se puede corregir.")
        applied = apply_text_edits(doc, edits)
        return TextEditReport(save_pdf(doc, output), applied)
