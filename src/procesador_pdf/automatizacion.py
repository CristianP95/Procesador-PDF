"""Flujos de trabajo: encadenar operaciones y aplicarlas a muchos archivos.

Un flujo es una lista de pasos que se aplican, en orden, a cada PDF de entrada. Se puede
construir desde Python o cargar de un archivo JSON (``procesador-pdf lote flujo.json``)::

    from procesador_pdf.automatizacion import Flujo

    flujo = (Flujo()
             .agregar("censurar", terms=[r"\\d{10}"], regex=True)
             .agregar("marca-agua", text="CONFIDENCIAL", opacity=0.2)
             .agregar("proteger", user_password="clave-de-apertura"))
    resultados = flujo.ejecutar("entrada/*.pdf", "salida/")

Los parámetros de cada paso son los mismos de la función de ``procesador_pdf.core`` que usa
(ver ``PASOS``). Los pasos ``a-word`` y ``a-excel`` producen otro formato y deben ir al final.
"""
from __future__ import annotations

import glob
import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from . import core
from .core import ProcesadorPdfError
from .core.pages import parse_page_ranges


def _pages0(spec, path, password) -> list[int] | None:
    """Páginas en texto base 1 (``"1-3,5"``) o lista base 0 → lista base 0."""
    if spec is None or isinstance(spec, list):
        return spec
    return parse_page_ranges(str(spec), core.page_count(path, password))


def _order0(spec, path, password) -> list[int]:
    if isinstance(spec, list):
        return spec
    return [int(x) - 1 for x in str(spec).replace(" ", "").split(",") if x]


def _areas(areas) -> dict[int, list]:
    """Admite ``{"1": [[x0, y0, x1, y1]]}`` (página base 1, como en JSON) o ``{0: [...]}`` (base 0)."""
    if not areas:
        return {}
    out: dict[int, list] = {}
    for k, v in areas.items():
        page = int(k) - 1 if isinstance(k, str) else int(k)
        out[page] = [tuple(r) for r in v]
    return out


def _step_rotate(src, dst, pw, *, degrees=90, pages=None):
    return core.rotate_pages(src, dst, _pages0(pages, src, pw), int(degrees), password=pw)


def _step_delete(src, dst, pw, *, pages):
    return core.delete_pages(src, dst, _pages0(pages, src, pw), password=pw)


def _step_extract(src, dst, pw, *, pages):
    return core.extract_pages(src, dst, str(pages), password=pw)


def _step_reorder(src, dst, pw, *, order):
    return core.reorder(src, dst, _order0(order, src, pw), password=pw)


def _step_redact(src, dst, pw, *, terms=(), regex=False, areas=None, remove_metadata=True):
    return core.redact(src, dst, list(terms), regex=regex, areas=_areas(areas), remove_metadata=remove_metadata,
                       password=pw)


def _step_images(src, dst, pw, *, placements):
    items = [(int(p["page"]) - 1, tuple(p["rect"]), p["image"]) if isinstance(p, dict) else tuple(p)
             for p in placements]
    return core.insert_images(src, dst, items, password=pw)


def _step_replace(src, dst, pw, *, changes, pages=None):
    items = list(changes.items()) if isinstance(changes, dict) else [tuple(c) for c in changes]
    return core.replace_text(src, dst, items, pages=_pages0(pages, src, pw), password=pw)


def _step_word(src, dst, pw, **kw):
    return core.pdf_to_word(src, dst, password=pw, **kw)


def _step_excel(src, dst, pw, **kw):
    return core.pdf_to_excel(src, dst, password=pw, **kw)


def _step_certify(src, dst, pw, **kw):
    shutil.copyfile(src, dst)
    core.certify(dst, **kw)
    return dst


@dataclass(frozen=True)
class Paso:
    funcion: Callable
    descripcion: str
    extension: str = ".pdf"
    final: bool = False          # produce otro formato: debe ser el último paso
    usa_clave: bool = True       # recibe la contraseña del documento


def _std(fn):
    """Adaptador para funciones con la forma ``fn(entrada, salida, ..., password=)``."""
    return lambda src, dst, pw, **kw: fn(src, dst, password=pw, **kw)


PASOS: dict[str, Paso] = {
    "comprimir": Paso(_std(core.compress), "core.compress: level, gray, dpi, quality, strip"),
    "reparar": Paso(_std(core.repair), "core.repair"),
    "reconocer-texto": Paso(_std(core.ocr), "core.ocr: language, dpi, only_without_text, keep_original"),
    "girar": Paso(_step_rotate, "degrees (90, 180, 270), pages (\"1-3\" o todas)"),
    "eliminar": Paso(_step_delete, "pages (\"2,4-5\")"),
    "extraer": Paso(_step_extract, "pages (\"1-3\")"),
    "ordenar": Paso(_step_reorder, "order (\"3,1,2\")"),
    "marca-agua": Paso(_std(core.watermark), "core.watermark: text o image, opacity, rotation, position..."),
    "formulario": Paso(_std(core.fill_form), "core.fill_form: values, flatten"),
    "insertar-imagenes": Paso(_step_images, "placements: [{page, rect, image}] (página base 1)"),
    "corregir-texto": Paso(_step_replace, "changes ({\"texto actual\": \"texto nuevo\"}), pages"),
    "censurar": Paso(_step_redact, "terms, regex, areas ({\"1\": [[x0,y0,x1,y1]]}), remove_metadata"),
    "proteger": Paso(_std(core.protect), "core.protect: user_password, owner_password, allow_*"),
    "desbloquear": Paso(lambda src, dst, pw, **kw: core.unlock(src, dst, kw.pop("password", pw)),
                        "password (contraseña de permisos)"),
    "firmar": Paso(lambda src, dst, pw, **kw: core.sign(src, dst, **kw),
                   "core.sign: p12, p12_password, reason, location, timestamp_url..."),
    "certificar": Paso(_step_certify, "core.certify: author, note (crea el archivo .sha256.json)"),
    "a-word": Paso(_step_word, "core.pdf_to_word: pages", ".docx", final=True),
    "a-excel": Paso(_step_excel, "core.pdf_to_excel: pages, mode, one_sheet", ".xlsx", final=True),
}


def _result_path(value: Any, default: Path) -> Path:
    """Las funciones del núcleo devuelven una ruta, (ruta, n) o un informe con ``.path``."""
    if isinstance(value, Path):
        return value
    if isinstance(value, tuple) and value and isinstance(value[0], Path):
        return value[0]
    path = getattr(value, "path", None)
    return Path(path) if path else default


@dataclass
class Resultado:
    entrada: Path
    salida: Path | None = None
    error: str | None = None
    pasos: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error is None


def expand_inputs(entradas: str | Path | Iterable[str | Path]) -> list[Path]:
    """Rutas, carpetas (todos sus PDF) o patrones (``"facturas/*.pdf"``, ``"**/*.pdf"``)."""
    if isinstance(entradas, (str, Path)):
        entradas = [entradas]
    out: list[Path] = []
    for e in entradas:
        p = Path(e)
        if p.is_dir():
            out += sorted(x for x in p.glob("*.pdf") if x.is_file())
        elif any(ch in str(e) for ch in "*?["):
            out += sorted(Path(x) for x in glob.glob(str(e), recursive=True) if x.lower().endswith(".pdf"))
        else:
            out.append(p)
    seen, unique = set(), []
    for p in out:
        k = p.resolve()
        if k not in seen:
            seen.add(k)
            unique.append(p)
    return unique


class Flujo:
    """Lista de pasos que se aplica a cada documento."""

    def __init__(self, pasos: Iterable[dict] | None = None):
        self.pasos: list[tuple[str, dict]] = []
        for p in pasos or []:
            p = dict(p)
            self.agregar(p.pop("accion"), **p)

    def agregar(self, accion: str, **parametros) -> "Flujo":
        if accion not in PASOS:
            raise ProcesadorPdfError(f"Acción desconocida: «{accion}». Disponibles: {', '.join(PASOS)}")
        if self.pasos and PASOS[self.pasos[-1][0]].final:
            raise ProcesadorPdfError(f"«{self.pasos[-1][0]}» produce otro formato y debe ser el último paso")
        self.pasos.append((accion, parametros))
        return self

    @classmethod
    def desde_json(cls, path: str | Path) -> tuple["Flujo", dict]:
        """Carga un flujo de un archivo JSON. Devuelve el flujo y las opciones generales del archivo
        (``entrada``, ``salida``, ``sufijo``, ``unir``, ``contrasena``). Las rutas relativas se
        interpretan desde la carpeta del archivo."""
        path = Path(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ProcesadorPdfError(f"No se pudo leer el flujo '{path}': {exc}") from exc
        if isinstance(data, list):
            data = {"pasos": data}
        if not isinstance(data.get("pasos"), list) or not data["pasos"]:
            raise ProcesadorPdfError("El flujo debe tener una lista «pasos» con al menos una acción")
        base = path.resolve().parent
        opts = {k: v for k, v in data.items() if k != "pasos"}
        for key in ("entrada", "salida"):
            v = opts.get(key)
            if isinstance(v, str) and not Path(v).is_absolute():
                opts[key] = str(base / v)
            elif isinstance(v, list):
                opts[key] = [x if Path(x).is_absolute() else str(base / x) for x in v]
        return cls(data["pasos"]), opts

    def ejecutar_uno(self, entrada: str | Path, salida: str | Path, *, contrasena: str | None = None) -> Path:
        """Aplica los pasos a un documento y escribe el resultado en ``salida``."""
        if not self.pasos:
            raise ProcesadorPdfError("El flujo no tiene pasos")
        entrada, salida = Path(entrada), Path(salida)
        with tempfile.TemporaryDirectory(prefix="procesador_pdf_flujo_") as tmp:
            actual, clave = entrada, contrasena
            for i, (accion, params) in enumerate(self.pasos):
                paso = PASOS[accion]
                last = i == len(self.pasos) - 1
                destino = salida if last else Path(tmp) / f"{i:02d}{paso.extension}"
                res = paso.funcion(actual, destino, clave, **params)
                actual = _result_path(res, destino)
                if accion == "proteger":
                    clave = params.get("owner_password") or params.get("user_password") or None
                elif accion == "desbloquear":
                    clave = None
            if actual != salida:
                salida.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(actual, salida)
        return salida

    def extension(self) -> str:
        return PASOS[self.pasos[-1][0]].extension if self.pasos else ".pdf"

    def ejecutar(self, entradas, salida: str | Path, *, sufijo: str = "", unir: bool = False,
                 contrasena: str | None = None, sobrescribir: bool = False,
                 al_avanzar: Callable[[int, int, Path], None] | None = None) -> list[Resultado]:
        """Aplica el flujo a cada entrada y guarda los resultados en la carpeta ``salida``.

        ``unir=True`` une primero todas las entradas en un documento y aplica el flujo a ese
        documento (``salida`` puede ser entonces un archivo). Un error en un archivo no detiene
        los demás: queda registrado en su ``Resultado``.
        """
        files = expand_inputs(entradas)
        if not files:
            raise ProcesadorPdfError("No se encontraron archivos PDF de entrada")
        salida = Path(salida)
        ext = self.extension()
        results: list[Resultado] = []
        if unir:
            dest = salida if salida.suffix else salida / f"unido{sufijo}{ext}"
            r = Resultado(files[0], pasos=[a for a, _ in self.pasos])
            try:
                with tempfile.TemporaryDirectory(prefix="procesador_pdf_union_") as tmp:
                    merged = core.merge(files, Path(tmp) / "unido.pdf",
                                        passwords=[contrasena] * len(files) if contrasena else None)
                    self._check_overwrite(dest, sobrescribir)
                    r.salida = self.ejecutar_uno(merged, dest)
            except (ProcesadorPdfError, OSError, ValueError, RuntimeError) as exc:
                r.error = str(exc)
            return [r]
        if salida.suffix and len(files) == 1:
            targets = [salida]
        else:
            if salida.suffix:
                raise ProcesadorPdfError("Con varios archivos de entrada, la salida debe ser una carpeta")
            targets = [salida / f"{f.stem}{sufijo}{ext}" for f in files]
        for n, (f, dest) in enumerate(zip(files, targets)):
            if al_avanzar:
                al_avanzar(n, len(files), f)
            r = Resultado(f, pasos=[a for a, _ in self.pasos])
            try:
                if dest.resolve() == f.resolve():
                    raise ProcesadorPdfError("La salida coincide con la entrada; use otra carpeta o un sufijo")
                self._check_overwrite(dest, sobrescribir)
                r.salida = self.ejecutar_uno(f, dest, contrasena=contrasena)
            except (ProcesadorPdfError, OSError, ValueError, RuntimeError, TypeError) as exc:
                r.error = str(exc)
            results.append(r)
        return results

    @staticmethod
    def _check_overwrite(dest: Path, allowed: bool):
        if dest.exists() and not allowed:
            raise ProcesadorPdfError(f"Ya existe '{dest}' (use sobrescribir para reemplazarlo)")
