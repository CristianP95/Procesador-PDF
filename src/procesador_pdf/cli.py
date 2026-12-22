"""Línea de comandos de Procesador PDF: todas las funciones de la aplicación sin interfaz gráfica.

Uso::

    procesador-pdf <comando> [opciones]
    procesador-pdf ayuda                 lista de comandos
    procesador-pdf <comando> --help      opciones de un comando

En el ejecutable de Windows: ``ProcesadorPDF-cli.exe <comando> ...``. Desde el código fuente:
``python -m procesador_pdf <comando> ...``.

Códigos de salida: 0 correcto, 1 error al procesar, 2 uso incorrecto. Con ``--json`` el
resultado se escribe como JSON (útil para otros programas).
"""
from __future__ import annotations

import argparse
import dataclasses
import getpass
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import __version__, core
from .automatizacion import PASOS, Flujo
from .core import ProcesadorPdfError

ENV_PASSWORD = "PROCESADOR_PDF_CONTRASENA"
ENV_P12_PASSWORD = "PROCESADOR_PDF_CLAVE_CERTIFICADO"


# ------------------------------------------------------------------ utilidades
def _rect(text: str) -> tuple[float, float, float, float]:
    try:
        vals = tuple(float(v) for v in text.replace(";", ",").split(","))
    except ValueError:
        vals = ()
    if len(vals) != 4:
        raise argparse.ArgumentTypeError("use cuatro números: x0,y0,x1,y1 (en puntos)")
    return vals


def _area(text: str) -> tuple[int, tuple]:
    """``PAG:x0,y0,x1,y1`` con página base 1."""
    page, _, rect = text.partition(":")
    if not page.isdigit() or not rect:
        raise argparse.ArgumentTypeError("use PÁGINA:x0,y0,x1,y1, por ejemplo 1:50,50,200,80")
    return int(page) - 1, _rect(rect)


def _keyval(text: str) -> tuple[str, str]:
    key, sep, value = text.partition("=")
    if not sep or not key:
        raise argparse.ArgumentTypeError("use campo=valor")
    return key, value


def _jsonable(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "x0") and hasattr(value, "y1"):          # pymupdf.Rect
        return [round(value.x0, 2), round(value.y0, 2), round(value.x1, 2), round(value.y1, 2)]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _password(args, attr: str = "contrasena") -> str | None:
    return getattr(args, attr, None) or os.environ.get(ENV_PASSWORD) or None


def _p12_password(args) -> str:
    pw = args.clave_certificado or os.environ.get(ENV_P12_PASSWORD)
    if pw:
        return pw
    if sys.stdin is not None and sys.stdin.isatty():
        return getpass.getpass("Contraseña del certificado: ")
    raise ProcesadorPdfError(f"Falta la contraseña del certificado (--clave-certificado o variable {ENV_P12_PASSWORD})")


# ------------------------------------------------------------------ comandos
def c_info(a):
    path = Path(a.entrada)
    pw = _password(a)
    info = {"archivo": str(path), "tamano_bytes": path.stat().st_size, "paginas": core.page_count(path, pw),
            "protegido": core.is_encrypted(path)}
    info["permisos"] = core.permissions(path, pw)
    info["firmas"] = len(core.verify_signatures(path))
    try:
        info["campos_formulario"] = len(core.list_fields(path, pw))
    except ProcesadorPdfError:
        info["campos_formulario"] = None
    text = "\n".join([f"{path.name}", f"  Páginas: {info['paginas']}", f"  Tamaño: {info['tamano_bytes']:,} bytes",
                      f"  Protegido: {'sí' if info['protegido'] else 'no'}",
                      "  Permisos: " + ", ".join(f"{k} {'sí' if v else 'no'}" for k, v in info["permisos"].items()),
                      f"  Firmas digitales: {info['firmas']}",
                      f"  Campos de formulario: {info['campos_formulario']}"])
    return info, text


def c_unir(a):
    out = core.merge(a.entradas, a.salida, page_ranges=a.paginas, passwords=None)
    return out, f"Unido: {out}"


def c_dividir(a):
    files = core.split(a.entrada, a.carpeta, every=a.cada, ranges=a.rangos, prefix=a.prefijo, password=_password(a))
    return files, f"{len(files)} archivos en {a.carpeta}"


def c_extraer(a):
    out = core.extract_pages(a.entrada, a.salida, a.paginas, password=_password(a))
    return out, f"Páginas extraídas: {out}"


def c_ordenar(a):
    pw = _password(a)
    order = [int(x) - 1 for x in a.orden.replace(" ", "").split(",") if x]
    out = core.reorder(a.entrada, a.salida, order, password=pw)
    return out, f"Reordenado: {out}"


def c_girar(a):
    pw = _password(a)
    pages = core.parse_page_ranges(a.paginas, core.page_count(a.entrada, pw)) if a.paginas else None
    out = core.rotate_pages(a.entrada, a.salida, pages, a.grados, password=pw)
    return out, f"Girado: {out}"


def c_eliminar(a):
    pw = _password(a)
    pages = core.parse_page_ranges(a.paginas, core.page_count(a.entrada, pw))
    out = core.delete_pages(a.entrada, a.salida, pages, password=pw)
    return out, f"Páginas eliminadas: {out}"


def c_comprimir(a):
    rep = core.compress(a.entrada, a.salida, a.nivel, gray=a.gris, dpi=a.dpi, quality=a.calidad,
                        strip=a.quitar_extras, password=_password(a))
    return rep, rep.message()


def c_estimar(a):
    est = core.estimate_compression(a.entrada, password=_password(a))
    return est, "\n".join(f"  {k}: {v:,} bytes" for k, v in est.items())


def c_analizar(a):
    res = core.analyze(a.entrada, _password(a))
    return res, res.message()


def c_reparar(a):
    rep = core.repair(a.entrada, a.salida, password=_password(a))
    return rep, rep.message()


def c_ocr(a):
    rep = core.ocr(a.entrada, a.salida, language=a.idioma, dpi=a.dpi, only_without_text=not a.todas,
                   keep_original=not a.solo_texto, password=_password(a))
    return rep, rep.message()


def c_a_word(a):
    rep = core.pdf_to_word(a.entrada, a.salida, pages=a.paginas, password=_password(a))
    return rep, rep.message()


def c_a_excel(a):
    rep = core.pdf_to_excel(a.entrada, a.salida, pages=a.paginas, mode=a.modo, one_sheet=a.una_hoja,
                            numbers=not a.sin_numeros, password=_password(a))
    return rep, rep.message()


def c_a_pdf(a):
    rep = core.office_to_pdf(a.entrada, a.salida, engine=a.motor)
    return rep, rep.message()


def c_motores(a):
    eng = {"word": core.available_engines("word"), "excel": core.available_engines("excel")}
    return eng, f"Word a PDF: {', '.join(eng['word'])}\nExcel a PDF: {', '.join(eng['excel'])}"


def c_imagenes(a):
    out = core.images_to_pdf(a.imagenes, a.salida, page_size=a.tamano, margin=a.margen)
    return out, f"PDF creado: {out}"


def c_marca(a):
    if not a.texto and not a.imagen:
        raise ProcesadorPdfError("Indique --texto o --imagen")
    out, n = core.watermark(a.entrada, a.salida, a.texto, image=a.imagen, pages=a.paginas, opacity=a.opacidad,
                            rotation=a.rotacion, fontsize=a.tamano_letra, color=a.color, position=a.posicion,
                            behind=a.detras, scale=a.escala, password=_password(a))
    return {"salida": out, "paginas": n}, f"Marca de agua en {n} página(s): {out}"


def c_campos(a):
    fields = core.list_fields(a.entrada, _password(a))
    lines = [f"  {f.name} ({f.kind}) = {f.value!r}" + (f" opciones: {', '.join(f.options)}" if f.options else "")
             for f in fields]
    return fields, "\n".join(lines) or "El documento no tiene campos de formulario."


def c_llenar(a):
    values: dict[str, Any] = {}
    if a.json_valores:
        values.update(json.loads(Path(a.json_valores).read_text(encoding="utf-8-sig")))
    values.update(dict(a.valor or []))
    if not values:
        raise ProcesadorPdfError("Indique valores con --valor campo=valor o --json-valores archivo.json")
    out, n = core.fill_form(a.entrada, a.salida, values, flatten=a.aplanar, password=_password(a))
    return {"salida": out, "campos": n}, f"{n} campo(s) diligenciado(s): {out}"


def c_csv(a):
    files = core.fill_from_csv(a.plantilla, a.csv, a.carpeta, name_column=a.columna_nombre, flatten=a.aplanar,
                               password=_password(a))
    return files, f"{len(files)} documento(s) en {a.carpeta}"


def c_insertar(a):
    out = core.insert_images(a.entrada, a.salida, [(a.pagina - 1, a.zona, a.imagen)], password=_password(a))
    return out, f"Imagen insertada: {out}"


def c_corregir(a):
    pages = core.parse_page_ranges(a.paginas, core.page_count(a.entrada, _password(a))) if a.paginas else None
    rep = core.replace_text(a.entrada, a.salida, a.cambio, pages=pages, password=_password(a))
    return {"salida": rep.path, "cambios": len(rep.applied), "avisos": rep.warnings}, f"{rep.message()}\n{rep.path}"


def c_buscar(a):
    hits = core.find_text(a.entrada, a.terminos, regex=a.regex, password=_password(a))
    total = sum(len(v) for v in hits.values())
    text = f"{total} coincidencia(s)" + "".join(f"\n  Página {p + 1}: {len(r)}" for p, r in sorted(hits.items()))
    return {str(p + 1): r for p, r in hits.items()}, text


def c_censurar(a):
    areas: dict[int, list] = {}
    for page, rect in a.zona or []:
        areas.setdefault(page, []).append(rect)
    if not a.texto and not areas:
        raise ProcesadorPdfError("Indique al menos un --texto o una --zona")
    out, n = core.redact(a.entrada, a.salida, a.texto or [], regex=a.regex, areas=areas,
                         remove_metadata=not a.conservar_metadatos, password=_password(a))
    return {"salida": out, "zonas": n}, f"{n} zona(s) censurada(s): {out}"


def c_proteger(a):
    owner = a.contrasena_permisos
    generated = False
    restrict = a.no_imprimir or a.no_copiar or a.no_modificar or a.no_comentar
    if restrict and not owner:
        owner, generated = core.generate_password(), True
    out = core.protect(a.entrada, a.salida, a.contrasena_apertura, owner,
                       allow_print=False if a.no_imprimir else None, allow_copy=False if a.no_copiar else None,
                       allow_modify=False if a.no_modificar else None,
                       allow_annotate=False if a.no_comentar else None, password=_password(a))
    res = {"salida": out, "contrasena_permisos_generada": owner if generated else None}
    text = f"Protegido: {out}" + (f"\nContraseña de permisos generada (guárdela): {owner}" if generated else "")
    return res, text


def c_desbloquear(a):
    pw = _password(a)
    if not pw:
        raise ProcesadorPdfError(f"Indique la contraseña de permisos con --contrasena o {ENV_PASSWORD}")
    out = core.unlock(a.entrada, a.salida, pw)
    return out, f"Desbloqueado: {out}"


def c_permisos(a):
    p = core.permissions(a.entrada, _password(a))
    return p, "\n".join(f"  {k}: {'sí' if v else 'no'}" for k, v in p.items())


def c_comparar(a):
    res = core.compare(a.a, a.b, visual=a.visual)
    return {"iguales": res.identical, "paginas_a": res.pages_a, "paginas_b": res.pages_b,
            "diferencias": [p for p in res.pages if p.changed]}, res.summary()


def c_firmar(a):
    tsa = (core.DEFAULT_TSA if a.sello_tiempo == "" else a.sello_tiempo) if a.sello_tiempo is not None else None
    out = core.sign(a.entrada, a.salida, a.certificado, _p12_password(a), reason=a.razon, location=a.lugar,
                    page=a.pagina - 1 if a.pagina else None, rect=a.zona, signature_image=a.imagen,
                    timestamp_url=tsa, lock=not a.permitir_cambios, new_page=a.hoja_adicional)
    return out, f"Firmado: {out}"


def c_verificar_firmas(a):
    st = core.verify_signatures(a.entrada)
    text = "\n\n".join(s.summary for s in st) or "El documento no tiene firmas digitales."
    return st, text


def c_crear_cert(a):
    out = core.create_certificate(a.salida, a.nombre, _p12_password(a), email=a.correo, organization=a.organizacion)
    return out, f"Certificado creado: {out}"


def c_certificar(a):
    out = core.certify(a.entrada, author=a.autor, note=a.nota)
    return out, f"Huella guardada en: {out}"


def c_verificar_huella(a):
    res = core.verify(a.entrada, a.certificado, expected_hash=a.huella)
    return res, res.message()


def c_lote(a):
    flujo, opts = Flujo.desde_json(a.flujo)
    entrada = a.entrada or opts.get("entrada")
    salida = a.salida or opts.get("salida")
    if not entrada or not salida:
        raise ProcesadorPdfError("Falta la entrada o la salida (en el archivo del flujo o con --entrada/--salida)")

    def avance(i, total, f):
        if not a.json:
            print(f"[{i + 1}/{total}] {f.name}", file=sys.stderr)

    results = flujo.ejecutar(entrada, salida, sufijo=a.sufijo if a.sufijo is not None else opts.get("sufijo", ""),
                             unir=a.unir or bool(opts.get("unir")), contrasena=_password(a) or opts.get("contrasena"),
                             sobrescribir=a.sobrescribir or bool(opts.get("sobrescribir")), al_avanzar=avance)
    ok = sum(r.ok for r in results)
    lines = [f"  {'OK ' if r.ok else 'ERROR'} {r.entrada.name} -> {r.salida or r.error}" for r in results]
    text = "\n".join(lines + [f"{ok} de {len(results)} archivo(s) procesados correctamente."])
    a._exit_code = 0 if ok == len(results) else 1
    return results, text


def c_ayuda(a):
    lines = ["Comandos disponibles (use «procesador-pdf <comando> --help» para ver sus opciones):", ""]
    for group, names in GRUPOS:
        lines.append(f"{group}:")
        for n in names:
            lines.append(f"  {n:<18} {AYUDA[n]}")
        lines.append("")
    lines.append("Acciones para flujos por lotes (procesador-pdf lote):")
    lines += [f"  {k:<18} {v.descripcion}" for k, v in PASOS.items()]
    return None, "\n".join(lines)


AYUDA: dict[str, str] = {}
GRUPOS = [
    ("Información", ["info", "ayuda", "motores"]),
    ("Ordenar", ["unir", "dividir", "extraer", "ordenar", "girar", "eliminar"]),
    ("Optimizar", ["comprimir", "estimar", "analizar", "reparar", "reconocer-texto"]),
    ("Convertir", ["a-word", "a-excel", "a-pdf", "imagenes-a-pdf"]),
    ("Editar", ["corregir-texto", "marca-agua", "campos", "llenar", "llenar-csv", "insertar-imagen"]),
    ("Seguridad", ["buscar", "censurar", "proteger", "desbloquear", "permisos", "comparar"]),
    ("Firma e integridad", ["firmar", "verificar-firmas", "crear-certificado", "certificar", "verificar-huella"]),
    ("Automatización", ["lote"]),
]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="procesador-pdf", description="Procesador PDF desde la línea de comandos.",
        epilog="Ejemplo: procesador-pdf comprimir informe.pdf -o informe_liviano.pdf --nivel alta")
    parser.add_argument("--version", action="version", version=f"Procesador PDF {__version__}")
    sub = parser.add_subparsers(dest="comando", metavar="comando")

    def cmd(name, fn, help_, *, aliases=(), pdf_in=True, out=True):
        AYUDA[name] = help_
        p = sub.add_parser(name, help=help_, description=help_, aliases=list(aliases))
        p.set_defaults(func=fn)
        p.add_argument("--json", action="store_true", help="escribir el resultado como JSON")
        if pdf_in:
            p.add_argument("entrada", help="PDF de entrada")
            p.add_argument("--contrasena", help=f"contraseña del PDF de entrada (o variable {ENV_PASSWORD})")
        if out:
            p.add_argument("-o", "--salida", required=True, help="archivo de salida")
        return p

    cmd("ayuda", c_ayuda, "lista de comandos y acciones", pdf_in=False, out=False)
    cmd("info", c_info, "páginas, protección, permisos, firmas y campos", out=False)
    cmd("motores", c_motores, "motores disponibles para convertir Word y Excel a PDF", pdf_in=False, out=False)

    p = cmd("unir", c_unir, "une varios PDF en uno", pdf_in=False)
    p.add_argument("entradas", nargs="+", help="PDF a unir, en orden")
    p.add_argument("--paginas", nargs="+", help="páginas de cada archivo, en el mismo orden (\"1-3\"; \"-\" = todas)")
    p = cmd("dividir", c_dividir, "divide en varios archivos", out=False)
    p.add_argument("-d", "--carpeta", required=True, help="carpeta de salida")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--cada", type=int, help="partes de N páginas")
    g.add_argument("--rangos", help="grupos de páginas: \"1-3; 4-10; 11-\"")
    p.add_argument("--prefijo", help="nombre base de los archivos")
    p = cmd("extraer", c_extraer, "copia páginas a un PDF nuevo")
    p.add_argument("paginas", help="páginas, p. ej. \"1-3,7\"")
    p = cmd("ordenar", c_ordenar, "reordena las páginas")
    p.add_argument("orden", help="nuevo orden, p. ej. \"3,1,2\"")
    p = cmd("girar", c_girar, "gira páginas")
    p.add_argument("--grados", type=int, default=90, choices=[90, 180, 270, -90])
    p.add_argument("--paginas", help="páginas a girar (por defecto todas)")
    p = cmd("eliminar", c_eliminar, "elimina páginas")
    p.add_argument("paginas", help="páginas, p. ej. \"2,4-5\"")

    p = cmd("comprimir", c_comprimir, "reduce el tamaño del PDF")
    p.add_argument("--nivel", default="media", choices=list(core.COMPRESS_LEVELS))
    p.add_argument("--dpi", type=int, help="resolución máxima de las imágenes")
    p.add_argument("--calidad", type=int, help="calidad JPEG (1-100)")
    p.add_argument("--gris", action="store_true", help="convertir imágenes a escala de grises")
    p.add_argument("--quitar-extras", action="store_true", help="quitar miniaturas, adjuntos y metadatos")
    cmd("estimar", c_estimar, "tamaño que daría cada nivel de compresión", out=False)
    cmd("analizar", c_analizar, "qué ocupa espacio en el PDF", out=False)
    cmd("reparar", c_reparar, "reconstruye un PDF dañado")
    p = cmd("reconocer-texto", c_ocr, "reconoce el texto de páginas escaneadas (OCR)", aliases=["ocr"])
    p.add_argument("--idioma", default="spa+eng", help="idiomas de Tesseract (spa, eng, spa+eng)")
    p.add_argument("--dpi", type=int, default=300)
    p.add_argument("--todas", action="store_true", help="procesar también páginas que ya tienen texto")
    p.add_argument("--solo-texto", action="store_true", help="no conservar la imagen original de la página")

    p = cmd("a-word", c_a_word, "convierte el PDF a Word (.docx)")
    p.add_argument("--paginas", help="páginas a convertir (por defecto todas)")
    p = cmd("a-excel", c_a_excel, "copia las tablas o los movimientos de un extracto bancario a Excel (.xlsx)")
    p.add_argument("--paginas", help="páginas a convertir (por defecto todas)")
    p.add_argument("--modo", default="auto", choices=["auto", "extracto", "tablas", "texto"],
                   help="extracto: movimientos bancarios clasificados y con resumen por categoría")
    p.add_argument("--una-hoja", action="store_true", help="todas las tablas en una sola hoja")
    p.add_argument("--sin-numeros", action="store_true", help="no convertir cifras a números")
    p = cmd("a-pdf", c_a_pdf, "convierte Word o Excel a PDF", aliases=["word-a-pdf", "excel-a-pdf"])
    p.add_argument("--motor", default="auto", choices=list(core.office.ENGINES))
    p = cmd("imagenes-a-pdf", c_imagenes, "crea un PDF con una imagen por página", pdf_in=False)
    p.add_argument("imagenes", nargs="+")
    p.add_argument("--tamano", choices=["A4", "letter"], help="tamaño de hoja (por defecto el de la imagen)")
    p.add_argument("--margen", type=float, default=0)

    p = cmd("marca-agua", c_marca, "agrega una marca de agua de texto o imagen")
    p.add_argument("--texto")
    p.add_argument("--imagen")
    p.add_argument("--paginas")
    p.add_argument("--opacidad", type=float, default=0.25)
    p.add_argument("--rotacion", type=float, default=45)
    p.add_argument("--tamano-letra", type=float)
    p.add_argument("--color", default="#808080")
    p.add_argument("--posicion", default="centro", choices=list(core.WATERMARK_POSITIONS))
    p.add_argument("--detras", action="store_true", help="debajo del contenido")
    p.add_argument("--escala", type=float, default=0.5, help="tamaño de la imagen respecto a la página")
    cmd("campos", c_campos, "lista los campos de formulario", out=False)
    p = cmd("llenar", c_llenar, "diligencia un formulario")
    p.add_argument("--valor", type=_keyval, action="append", help="campo=valor (se puede repetir)")
    p.add_argument("--json-valores", help="archivo JSON con {campo: valor}")
    p.add_argument("--aplanar", action="store_true", help="dejar los datos fijos (no editables)")
    p = cmd("llenar-csv", c_csv, "un PDF diligenciado por cada fila de un CSV", pdf_in=False, out=False)
    p.add_argument("plantilla")
    p.add_argument("csv")
    p.add_argument("-d", "--carpeta", required=True)
    p.add_argument("--columna-nombre", help="columna con el nombre de cada archivo")
    p.add_argument("--aplanar", action="store_true")
    p.add_argument("--contrasena")
    p = cmd("insertar-imagen", c_insertar, "inserta una imagen (p. ej. una firma) en una página")
    p.add_argument("--imagen", required=True)
    p.add_argument("--pagina", type=int, default=1)
    p.add_argument("--zona", type=_rect, required=True, help="x0,y0,x1,y1 en puntos")

    p = cmd("corregir-texto", c_corregir, "cambia textos del PDF (no aplica a páginas escaneadas)")
    p.add_argument("--cambio", type=_keyval, action="append", required=True,
                   help='"texto actual=texto nuevo" (se puede repetir; distingue mayúsculas)')
    p.add_argument("--paginas", help="p. ej. 1-3,5 (por defecto, todas)")

    p = cmd("buscar", c_buscar, "busca textos y muestra dónde aparecen", out=False)
    p.add_argument("terminos", nargs="+")
    p.add_argument("--regex", action="store_true", help="los términos son expresiones regulares")
    p = cmd("censurar", c_censurar, "censura definitivamente textos o zonas")
    p.add_argument("--texto", action="append", help="texto a censurar (se puede repetir)")
    p.add_argument("--regex", action="store_true", help="los textos son expresiones regulares")
    p.add_argument("--zona", type=_area, action="append", help="PÁGINA:x0,y0,x1,y1 (se puede repetir)")
    p.add_argument("--conservar-metadatos", action="store_true")
    p = cmd("proteger", c_proteger, "protege con contraseña y permisos (AES-256)")
    p.add_argument("--contrasena-apertura", help="contraseña para abrir (vacía: se abre sin contraseña)")
    p.add_argument("--contrasena-permisos", help="contraseña de propietario (se genera si hay restricciones)")
    for flag in ("imprimir", "copiar", "modificar", "comentar"):
        p.add_argument(f"--no-{flag}", action="store_true")
    cmd("desbloquear", c_desbloquear, "quita la protección (con la contraseña de permisos)")
    cmd("permisos", c_permisos, "permisos efectivos del documento", out=False)
    p = cmd("comparar", c_comparar, "diferencias entre dos PDF", pdf_in=False, out=False)
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("--visual", action="store_true", help="comparar también la imagen de cada página")

    p = cmd("firmar", c_firmar, "firma digital PAdES con un certificado .p12")
    p.add_argument("--certificado", required=True, help="archivo .p12 o .pfx")
    p.add_argument("--clave-certificado", help=f"contraseña del certificado (o variable {ENV_P12_PASSWORD})")
    p.add_argument("--razon", default="")
    p.add_argument("--lugar", default="")
    p.add_argument("--pagina", type=int, help="página de la firma visible (sin esto, firma invisible)")
    p.add_argument("--hoja-adicional", action="store_true",
                   help="firmar en una hoja nueva al final, sin tocar las demás páginas")
    p.add_argument("--zona", type=_rect, 
                   help="recuadro de la firma visible: x0,y0,x1,y1 (sin esto se busca un espacio libre)")
    p.add_argument("--imagen", help="imagen de firma manuscrita para la firma visible")
    p.add_argument("--sello-tiempo", nargs="?", const="", help="agregar sello de tiempo (opcional: URL del servidor)")
    p.add_argument("--permitir-cambios", action="store_true", help="no bloquear el documento tras firmar")
    cmd("verificar-firmas", c_verificar_firmas, "estado de las firmas digitales", out=False)
    p = cmd("crear-certificado", c_crear_cert, "crea un certificado personal .p12", pdf_in=False)
    p.add_argument("--nombre", required=True)
    p.add_argument("--correo")
    p.add_argument("--organizacion")
    p.add_argument("--clave-certificado", help=f"contraseña del certificado (o variable {ENV_P12_PASSWORD})")
    p = cmd("certificar", c_certificar, "crea la huella de integridad SHA-256", out=False)
    p.add_argument("--autor")
    p.add_argument("--nota")
    p = cmd("verificar-huella", c_verificar_huella, "comprueba la huella de integridad", out=False)
    p.add_argument("--certificado", help="archivo .sha256.json (por defecto, junto al PDF)")
    p.add_argument("--huella", help="huella SHA-256 esperada")

    p = cmd("lote", c_lote, "aplica un flujo de pasos (JSON) a muchos archivos", pdf_in=False, out=False)
    p.add_argument("flujo", help="archivo JSON con los pasos")
    p.add_argument("--entrada", nargs="+", help="archivos, carpetas o patrones (reemplaza los del flujo)")
    p.add_argument("--salida", help="carpeta de salida (reemplaza la del flujo)")
    p.add_argument("--sufijo", help="se agrega al nombre de cada resultado, p. ej. _final")
    p.add_argument("--unir", action="store_true", help="unir todas las entradas antes de aplicar los pasos")
    p.add_argument("--sobrescribir", action="store_true")
    p.add_argument("--contrasena")
    return parser


COMMANDS: set[str] = set()


def is_command(word: str) -> bool:
    if not COMMANDS:
        parser = build_parser()
        for action in parser._subparsers._group_actions:
            COMMANDS.update(action.choices)
    return word in COMMANDS or word in ("-h", "--help", "--version")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace")
            except (ValueError, OSError):
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    if hasattr(args, "paginas") and args.comando == "unir" and args.paginas:
        args.paginas = [None if p in ("-", "") else p for p in args.paginas]
    try:
        result, text = args.func(args)
    except (ProcesadorPdfError, OSError, ValueError) as exc:
        if isinstance(exc, FileNotFoundError) and exc.filename:
            exc = ProcesadorPdfError(f"No existe el archivo '{exc.filename}'")
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1
    code = getattr(args, "_exit_code", 0)
    if getattr(args, "json", False):
        print(json.dumps({"ok": code == 0, "resultado": _jsonable(result)}, ensure_ascii=False, indent=2))
    elif text:
        print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
