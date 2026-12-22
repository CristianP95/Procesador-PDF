"""Corregir texto existente en un PDF."""
import json
import os

import pymupdf
import pytest

from conftest import make_pdf, texts_of
from procesador_pdf import core


def _columna(path):
    """Extracto con conceptos a la izquierda y cifras alineadas a la derecha sobre un fondo de color."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.draw_rect(pymupdf.Rect(200, 80, 305, 140), fill=(0.8, 0.9, 1), color=(0, 0, 0))
    font = pymupdf.Font("helv")
    for i, (concepto, valor) in enumerate([("Consignacion", "14.310.000"), ("Comision", "1.250"), ("GMF", "98.765")]):
        y = 95 + i * 13
        page.insert_text((72, y), concepto, fontsize=11)
        page.insert_text((300 - font.text_length(valor, 11), y), valor, fontsize=11, color=(0.1, 0.2, 0.6))
    doc.save(path)
    doc.close()
    return path


def _seg(path, text, password=None):
    return next(s for s in core.list_text(path, password=password) if s.text == text)


def test_corrige_cifra_y_conserva_estilo_alineacion_y_vecinos(tmp_path):
    src, out = _columna(tmp_path / "a.pdf"), tmp_path / "b.pdf"
    viejo = _seg(src, "14.310.000")
    rep = core.edit_text(src, out, [core.TextEdit(0, viejo.rect, "14.310.000", "310.000")])
    assert rep.warnings == []
    nuevo = _seg(out, "310.000")
    assert (nuevo.font, nuevo.size, nuevo.color) == (viejo.font, viejo.size, viejo.color)
    assert nuevo.rect[2] == pytest.approx(viejo.rect[2], abs=0.2)
    assert nuevo.rect[1] == pytest.approx(viejo.rect[1], abs=0.2)
    assert "14.310" not in texts_of(out)[0]
    assert sorted(s.text for s in core.list_text(out)) == sorted(
        ["Consignacion", "310.000", "Comision", "1.250", "GMF", "98.765"])
    # Fuera de la cifra la página se ve idéntica (fondo y líneas incluidos).
    fuera = pymupdf.IRect(0, 100, 595, 842)
    with pymupdf.open(src) as a, pymupdf.open(out) as b:
        assert a[0].get_pixmap(clip=fuera).samples == b[0].get_pixmap(clip=fuera).samples


def test_varios_cambios_y_volver_a_corregir(tmp_path):
    src, out = _columna(tmp_path / "a.pdf"), tmp_path / "b.pdf"
    core.replace_text(src, out, [("14.310.000", "310.000"), ("GMF", "Impuesto año")])
    core.replace_text(out, out, [("Impuesto año", "GMF 4x1000"), ("310.000", "")])
    textos = {s.text for s in core.list_text(out)}
    assert textos == {"Consignacion", "Comision", "1.250", "GMF 4x1000", "98.765"}


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_pagina_girada_y_texto_vertical(tmp_path, rotation):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((100, 100), "Valor 100")
    page.insert_text((100, 300), "Lateral 100", rotate=90)
    page.set_rotation(rotation)
    doc.save(tmp_path / "a.pdf")
    core.replace_text(tmp_path / "a.pdf", tmp_path / "b.pdf", [("100", "2.500")])
    assert {s.text for s in core.list_text(tmp_path / "b.pdf")} == {"Valor 2.500", "Lateral 2.500"}
    with pymupdf.open(tmp_path / "b.pdf") as b:
        assert b[0].rotation == rotation


def test_letra_incompleta_usa_reemplazo_legible(tmp_path):
    """Un PDF con solo los dibujos de sus propias letras: las que faltan salen de otra letra."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_font(fontname="F0", fontbuffer=pymupdf.Font("cjk").buffer)
    page.insert_text((72, 72), "Total 12", fontname="F0")
    doc.subset_fonts()
    doc.save(tmp_path / "a.pdf")
    core.replace_text(tmp_path / "a.pdf", tmp_path / "b.pdf", [("12", "21")])
    assert _seg(tmp_path / "b.pdf", "Total 21")
    rep = core.replace_text(tmp_path / "a.pdf", tmp_path / "c.pdf", [("12", "987 ñ")])
    assert _seg(tmp_path / "c.pdf", "Total 987 ñ") and rep.warnings


def test_texto_largo_se_ajusta_al_espacio(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Corto")
    page.insert_text((130, 72), "Vecino")
    doc.save(tmp_path / "a.pdf")
    rep = core.replace_text(tmp_path / "a.pdf", tmp_path / "b.pdf", [("Corto", "Bastante largo")])
    assert _seg(tmp_path / "b.pdf", "Bastante largo").rect[2] <= 130 and "tamaño" in rep.warnings[0]


def test_conserva_enlaces_campos_y_cifrado(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Total 100")
    page.insert_link({"kind": pymupdf.LINK_URI, "uri": "https://example.com", "from": pymupdf.Rect(70, 60, 200, 75)})
    w = pymupdf.Widget()
    w.field_name, w.field_type, w.field_value = "x", pymupdf.PDF_WIDGET_TYPE_TEXT, "CAMPO"
    w.rect = pymupdf.Rect(72, 100, 200, 120)
    page.add_widget(w)
    doc.save(tmp_path / "a.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
    assert [s.text for s in core.list_text(tmp_path / "a.pdf", password="o")] == ["Total 100"]
    core.replace_text(tmp_path / "a.pdf", tmp_path / "b.pdf", [("100", "250")], password="o")
    assert core.is_encrypted(tmp_path / "b.pdf")
    with pymupdf.open(tmp_path / "b.pdf") as b:
        b.authenticate("o")
        assert len(b[0].get_links()) == 1 and [x.field_value for x in b[0].widgets()] == ["CAMPO"]
        assert "Total 250" in b[0].get_text()


def test_errores_claros_y_texto_invisible(tmp_path):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Escaneado", render_mode=3)     # capa de «Reconocer texto»
    doc.save(tmp_path / "a.pdf")
    assert core.list_text(tmp_path / "a.pdf") == []
    with pytest.raises(core.ProcesadorPdfError, match="imagen"):
        core.replace_text(tmp_path / "a.pdf", tmp_path / "b.pdf", [("Escaneado", "x")])
    src = make_pdf(tmp_path / "c.pdf", ["Hola"])
    with pytest.raises(core.ProcesadorPdfError, match="tipo de letra"):
        core.replace_text(src, tmp_path / "b.pdf", [("Hola", "漢")])
    with pytest.raises(core.ProcesadorPdfError, match="No se encontró"):
        core.edit_text(src, tmp_path / "b.pdf", [core.TextEdit(0, (0, 0, 1, 1), "Hola", "x")])
    assert not (tmp_path / "b.pdf").exists()


def test_linea_de_comandos_y_flujo(tmp_path, capsys):
    from procesador_pdf.automatizacion import Flujo
    from procesador_pdf.cli import main
    src = make_pdf(tmp_path / "a.pdf", ["Valor 100", "Valor 100"])
    out = tmp_path / "b.pdf"
    assert main(["corregir-texto", str(src), "-o", str(out), "--cambio", "100=200", "--paginas", "2", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["resultado"]["cambios"] == 1
    assert texts_of(out) == ["Valor 100", "Valor 200"]
    Flujo().agregar("corregir-texto", changes={"100": "300"}).ejecutar_uno(src, out)
    assert texts_of(out) == ["Valor 300", "Valor 300"]


# ------------------------------------------------------------------ interfaz
@pytest.fixture
def ventana(tmp_path):
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from procesador_pdf.gui.main_window import MainWindow
    w = MainWindow()
    w.show()
    app.processEvents()
    yield w
    for i in range(w.tabs.count()):
        w.tabs.widget(i)._modified = False       # sin preguntar si se guarda
    w.close()


def _clic(tab, text):
    from PySide6.QtCore import QPointF
    r = next(r for s, m, r in tab._text_spots() if (m.new_text if m else s.text) == text) * tab._view_matrix()
    tab.view.text_clicked.emit(QPointF((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2))
    return tab._editor


def test_corregir_en_la_ventana(ventana, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    src = _columna(tmp_path / "a.pdf")
    tab = ventana.open_file(src)
    ventana.start_text_edit()
    assert tab.view.mode == "text" and len(tab.view._spots) == 6
    editor = _clic(tab, "14.310.000")
    assert editor.text() == "14.310.000"
    editor.setText("310.000")
    QTest.keyClick(editor, Qt.Key_Return)
    assert tab._editor is None and tab.modified and [m.new_text for m in tab.marks] == ["310.000"]
    QTest.keyClick(_clic(tab, "1.250"), Qt.Key_Escape)
    assert len(tab.marks) == 1
    ventana.undo()
    assert not tab.marks and not tab.modified
    ventana.redo()
    _clic(tab, "310.000").setText("320.000")         # sin Enter: guardar también confirma
    assert ventana.save()
    assert "320.000" in texts_of(src)[0] and "14.310" not in texts_of(src)[0]
    ventana.undo()
    assert tab.modified and [m.new_text for m in tab.marks] == ["320.000"]


def test_censura_encuentra_el_texto_corregido(ventana, tmp_path):
    src = make_pdf(tmp_path / "a.pdf", ["Cliente Ana", "Otra"])
    tab = ventana.open_file(src)
    tab.pages.move_rows([0], 2)
    tab.set_text(tab._page_texts(0)[0], "Cliente Luisa")
    assert tab.search_and_mark(["Luisa"], False)[0] == 1
    tab.save(tmp_path / "b.pdf")
    assert texts_of(tmp_path / "b.pdf")[0] == "Otra" and "Luisa" not in texts_of(tmp_path / "b.pdf")[1]


def test_pagina_sin_texto_lo_explica(ventana, tmp_path):
    doc = pymupdf.open()
    doc.new_page().draw_rect((50, 50, 100, 100))
    doc.save(tmp_path / "a.pdf")
    tab = ventana.open_file(tmp_path / "a.pdf")
    ventana.start_text_edit()
    assert not tab.notice.isHidden() and "imagen" in tab.notice.text()
