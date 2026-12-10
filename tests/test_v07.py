"""Pruebas de la v0.7: conversiones de Office, automatización y estabilidad con varias pestañas."""
import json
import os
import shutil
from pathlib import Path

import pymupdf
import pytest

from conftest import make_pdf
from procesador_pdf import cli, core
from procesador_pdf.automatizacion import Flujo, expand_inputs
from procesador_pdf.core import office

docx = pytest.importorskip("docx")
openpyxl = pytest.importorskip("openpyxl")


def _tabla_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 60), "Reporte de ventas", fontsize=16)
    filas = [["Producto", "Cantidad", "Precio"], ["Lapiz", "10", "1.234,50"], ["Cuaderno", "3", "0045"]]
    for r, fila in enumerate(filas):
        for c, val in enumerate(fila):
            x0, y0 = 72 + c * 120, 90 + r * 24
            page.draw_rect(pymupdf.Rect(x0, y0, x0 + 120, y0 + 24), color=(0, 0, 0), width=0.8)
            page.insert_text((x0 + 4, y0 + 16), val, fontsize=11)
    page.insert_text((72, 200), "Texto despues de la tabla.", fontsize=11)
    doc.save(path)
    return path


def _docx(path: Path) -> Path:
    d = docx.Document()
    d.add_heading("Titulo del informe", 1)
    d.add_paragraph("Primer parrafo con texto normal.")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text, t.cell(1, 0).text, t.cell(1, 1).text = "A", "B", "1", "2"
    d.save(path)
    return path


def _xlsx(path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Datos"
    ws.append(["Nombre", "Valor"])
    ws.append(["Uno", 1.5])
    ws.append(["Dos", 2])
    wb.create_sheet("Vacia")
    wb.save(path)
    return path


# ------------------------------------------------------------------ conversiones
def test_pdf_a_word_conserva_texto_y_tablas(tmp_path):
    rep = core.pdf_to_word(_tabla_pdf(tmp_path / "t.pdf"), tmp_path / "t.docx")
    assert rep.path.exists() and rep.pages == 1 and rep.tables == 1
    d = docx.Document(str(rep.path))
    textos = "\n".join(p.text for p in d.paragraphs)
    assert "Reporte de ventas" in textos and "Texto despues de la tabla." in textos
    assert d.tables[0].cell(1, 0).text == "Lapiz"


def test_pdf_a_word_paginas_y_cancelar(tmp_path):
    src = make_pdf(tmp_path / "d.pdf", ["Uno", "Dos", "Tres"])
    rep = core.pdf_to_word(src, tmp_path / "d.docx", pages="2-3")
    assert rep.pages == 2
    with pytest.raises(core.ProcesadorPdfError):
        core.pdf_to_word(src, tmp_path / "c.docx", progress=lambda i, n: False)
    assert not (tmp_path / "c.docx").exists()


def test_pdf_a_excel_tablas_y_numeros(tmp_path):
    rep = core.pdf_to_excel(_tabla_pdf(tmp_path / "t.pdf"), tmp_path / "t.xlsx")
    assert rep.tables == 1
    ws = openpyxl.load_workbook(rep.path).worksheets[0]
    filas = [[c.value for c in r] for r in ws.iter_rows()]
    assert filas[0] == ["Producto", "Cantidad", "Precio"]
    assert filas[1] == ["Lapiz", 10, 1234.5]
    assert filas[2][2] == "0045"          # los códigos con ceros a la izquierda siguen siendo texto


def test_pdf_a_excel_modo_texto_y_sin_tablas(tmp_path):
    src = make_pdf(tmp_path / "d.pdf", ["Solo texto"])
    with pytest.raises(core.ProcesadorPdfError):
        core.pdf_to_excel(src, tmp_path / "a.xlsx", mode="tablas")
    rep = core.pdf_to_excel(src, tmp_path / "b.xlsx", mode="auto")
    assert rep.tables == 0 and rep.notes


@pytest.mark.parametrize("texto,valor", [("1.234,56", 1234.56), ("1,234.56", 1234.56), ("12,5", 12.5),
                                         ("0123", "0123"), ("abc", "abc"), ("1.234", 1234), ("-7", -7)])
def test_numeros_en_texto(texto, valor):
    assert office._to_number(texto) == valor


def test_word_y_excel_a_pdf_motor_interno(tmp_path):
    rep = core.word_to_pdf(_docx(tmp_path / "w.docx"), tmp_path / "w.pdf", engine="interno")
    with pymupdf.open(rep.path) as d:
        texto = d[0].get_text()
    assert "Titulo del informe" in texto and "Primer parrafo" in texto and rep.engine == "interno"
    rep = core.excel_to_pdf(_xlsx(tmp_path / "x.xlsx"), tmp_path / "x.pdf", engine="interno")
    with pymupdf.open(rep.path) as d:
        texto = d[0].get_text()
    assert "Nombre" in texto and "1.50" in texto


def test_motor_interno_rechaza_formatos_antiguos(tmp_path):
    viejo = tmp_path / "a.doc"
    viejo.write_bytes(b"x")
    with pytest.raises(core.ProcesadorPdfError, match="docx"):
        core.word_to_pdf(viejo, tmp_path / "a.pdf", engine="interno")


def test_motores_disponibles():
    assert core.available_engines("word")[-1] == "interno"
    assert core.available_engines("excel")[-1] == "interno"


@pytest.mark.skipif(core.find_libreoffice() is None, reason="LibreOffice no está instalado")
def test_word_a_pdf_con_libreoffice(tmp_path):
    rep = core.word_to_pdf(_docx(tmp_path / "w.docx"), tmp_path / "w.pdf", engine="libreoffice")
    assert rep.engine == "libreoffice" and rep.pages >= 1


# ------------------------------------------------------------------ automatización
def test_flujo_por_lotes(tmp_path):
    entrada = tmp_path / "entrada"
    entrada.mkdir()
    for n in ("a", "b"):
        make_pdf(entrada / f"{n}.pdf", [f"Cedula 1234567890 de {n}", "Pagina dos"])
    flujo = (Flujo().agregar("censurar", terms=[r"\d{10}"], regex=True)
             .agregar("girar", degrees=90, pages="1")
             .agregar("proteger", user_password="abc"))
    res = flujo.ejecutar(entrada, tmp_path / "salida", sufijo="_listo")
    assert [r.ok for r in res] == [True, True]
    out = tmp_path / "salida" / "a_listo.pdf"
    assert core.is_encrypted(out)
    with pymupdf.open(out) as d:
        d.authenticate("abc")
        assert "1234567890" not in d[0].get_text() and d[0].rotation == 90


def test_flujo_json_y_error_por_archivo(tmp_path):
    make_pdf(tmp_path / "bueno.pdf", ["Hola"])
    (tmp_path / "malo.pdf").write_bytes(b"no es pdf")
    (tmp_path / "flujo.json").write_text(json.dumps({
        "entrada": ".", "salida": "out", "pasos": [{"accion": "marca-agua", "text": "COPIA"},
                                                   {"accion": "a-word"}]}), encoding="utf-8")
    flujo, opts = Flujo.desde_json(tmp_path / "flujo.json")
    res = flujo.ejecutar(opts["entrada"], opts["salida"])
    estado = {r.entrada.name: r.ok for r in res}
    assert estado == {"bueno.pdf": True, "malo.pdf": False}
    assert (tmp_path / "out" / "bueno.docx").exists()


def test_flujo_valida_acciones():
    with pytest.raises(core.ProcesadorPdfError):
        Flujo().agregar("volar")
    with pytest.raises(core.ProcesadorPdfError):
        Flujo().agregar("a-word").agregar("comprimir")


def test_flujo_unir(tmp_path):
    a = make_pdf(tmp_path / "a.pdf", ["A"])
    b = make_pdf(tmp_path / "b.pdf", ["B"])
    res = Flujo().agregar("comprimir", level="baja").ejecutar([a, b], tmp_path / "todo.pdf", unir=True)
    assert res[0].ok and core.page_count(tmp_path / "todo.pdf") == 2


def test_expandir_entradas(tmp_path):
    make_pdf(tmp_path / "x.pdf", ["x"])
    make_pdf(tmp_path / "y.pdf", ["y"])
    assert len(expand_inputs(tmp_path)) == 2
    assert len(expand_inputs([str(tmp_path / "*.pdf"), tmp_path / "x.pdf"])) == 2


def test_cli_cubre_las_funciones(tmp_path, capsys):
    src = make_pdf(tmp_path / "d.pdf", ["Juan Perez 1234567890", "Dos", "Tres"])
    assert cli.main(["extraer", str(src), "1-2", "-o", str(tmp_path / "e.pdf")]) == 0
    assert core.page_count(tmp_path / "e.pdf") == 2
    assert cli.main(["censurar", str(src), "-o", str(tmp_path / "c.pdf"), "--texto", "Juan Perez"]) == 0
    assert cli.main(["proteger", str(src), "-o", str(tmp_path / "p.pdf"), "--no-copiar"]) == 0
    assert "generada" in capsys.readouterr().out
    assert cli.main(["a-word", str(src), "-o", str(tmp_path / "d.docx")]) == 0
    assert cli.main(["unir", str(src), str(tmp_path / "e.pdf"), "-o", str(tmp_path / "u.pdf")]) == 0
    assert core.page_count(tmp_path / "u.pdf") == 5
    capsys.readouterr()
    assert cli.main(["info", str(src), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] and data["resultado"]["paginas"] == 3
    assert cli.main(["comprimir", str(tmp_path / "no.pdf"), "-o", str(tmp_path / "x.pdf")]) == 1
    assert "No existe" in capsys.readouterr().err


def test_cli_ayuda_lista_todos_los_comandos(capsys):
    assert cli.main(["ayuda"]) == 0
    out = capsys.readouterr().out
    for cmd in ("a-word", "a-excel", "a-pdf", "censurar", "firmar", "lote", "reconocer-texto"):
        assert cmd in out
    assert cli.is_command("unir") and not cli.is_command("documento.pdf")


def test_cli_lote(tmp_path, capsys):
    make_pdf(tmp_path / "a.pdf", ["Hola"])
    flujo = tmp_path / "f.json"
    flujo.write_text(json.dumps([{"accion": "comprimir", "level": "baja"}]), encoding="utf-8")
    assert cli.main(["lote", str(flujo), "--entrada", str(tmp_path / "a.pdf"), "--salida",
                     str(tmp_path / "out")]) == 0
    assert (tmp_path / "out" / "a.pdf").exists()


# ------------------------------------------------------------------ interfaz: varias pestañas
@pytest.fixture
def qapp():
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_panel_de_censura_en_pestana_de_fondo_se_actualiza(qapp, tmp_path):
    from procesador_pdf.gui.main_window import MainWindow
    a = make_pdf(tmp_path / "a.pdf", ["Juan Perez 1", "x"])
    b = make_pdf(tmp_path / "b.pdf", ["Otra"])
    w = MainWindow()
    w.show()
    ta = w.open_file(a)
    assert ta.show_censor_panel()
    ta.search_and_mark(["Juan Perez"], False)
    assert ta.censor.list.count() == 1
    w.open_file(b)                                   # la pestaña A queda al fondo
    assert ta.censor_open and not ta.censor.isVisible()
    ta.reload()                                      # p. ej. el archivo se volvió a abrir
    assert ta.censor.list.count() == 0               # la lista no conserva zonas que ya no existen
    w.tabs.setCurrentWidget(ta)
    w.redact()
    assert ta.censor.isVisible()
    for i in range(w.tabs.count()):
        w.tabs.widget(i).release()
    w.close()


def test_recargar_conserva_documento_si_falla(qapp, tmp_path):
    from procesador_pdf.gui.document_tab import DocumentTab
    src = make_pdf(tmp_path / "d.pdf", ["Uno", "Dos"])
    tab = DocumentTab(src)
    tab.path = tmp_path / "borrado.pdf"
    with pytest.raises(OSError):
        tab.reload()
    assert tab._doc is not None and not tab._doc.is_closed
    tab.show_preview()                                # sigue funcionando
    tab.release()


def test_no_se_inician_dos_operaciones_a_la_vez(qapp):
    from procesador_pdf.gui import worker
    resultado = []

    def interna():
        with pytest.raises(worker.BusyError):
            worker.run_busy(None, "t", "t", lambda: None)
        resultado.append(worker.busy())
        return 5

    assert worker.run_busy(None, "t", "t", interna) == 5
    assert resultado == [True] and not worker.busy()
    assert worker.run_busy(None, "t", "t", lambda: 7) == 7     # queda libre tras terminar


def test_registro_de_errores_inesperados(qapp, tmp_path, monkeypatch):
    import sys
    from procesador_pdf.gui import crashlog
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(crashlog, "_showing", True)          # sin ventana durante la prueba
    old = sys.excepthook
    try:
        path = crashlog.setup()
        try:
            raise ValueError("fallo de prueba")
        except ValueError:
            sys.excepthook(*sys.exc_info())
        for h in __import__("logging").getLogger().handlers:
            h.flush()
        assert "fallo de prueba" in path.read_text(encoding="utf-8")
    finally:
        sys.excepthook = old
        import logging
        root = logging.getLogger()
        for h in list(root.handlers):
            if getattr(h, "baseFilename", "") == str(path):
                root.removeHandler(h)
                h.close()


def test_dependencias_sin_paquetes_opcionales_de_pymupdf():
    raiz = Path(__file__).resolve().parents[1]
    lock = (raiz / "requirements.lock").read_text(encoding="utf-8")
    for sobrante in ("onnxruntime", "numpy", "pymupdf-layout", "pymupdf4llm", "networkx", "pyside6-addons"):
        assert f"\n{sobrante}==" not in lock, sobrante
    for bat in ("ejecutar.bat", "construir_exe.bat"):
        assert "--require-hashes --no-deps" in (raiz / bat).read_text(encoding="ascii")
