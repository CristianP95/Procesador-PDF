"""Pruebas de la ubicación de la firma digital: espacio libre, mover el sello y hoja adicional."""
import os

import pymupdf
import pytest

from conftest import make_pdf
from procesador_pdf import cli, core

CLAVE = "Clave-2026"


@pytest.fixture(scope="module")
def p12(tmp_path_factory):
    return core.create_certificate(tmp_path_factory.mktemp("cert") / "c.p12", "Ana Lidia Peña", CLAVE)


@pytest.fixture
def qapp():
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _doc(path, text_rect=None, rotation=0):
    """Página con texto dentro de ``text_rect`` (sin él, toda llena)."""
    with pymupdf.open() as d:
        page = d.new_page(width=612, height=792)
        rect = text_rect or (10, 10, 602, 785)
        for y in range(int(rect[1]) + 12, int(rect[3]), 14):
            page.insert_text((rect[0], y), "Texto del contrato. " * 5, fontsize=11)
        page.set_rotation(rotation)
        d.save(path)
    return path


def _sello(path, page):
    with pymupdf.open(path) as d:
        return [w.rect for w in d[page].widgets()]


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_firma_busca_espacio_libre(tmp_path, p12, rotation):
    src = _doc(tmp_path / "a.pdf", (40, 40, 560, 600), rotation)
    out = core.sign(src, tmp_path / "f.pdf", p12, CLAVE, page=0)
    st = core.verify_signatures(out)[0]
    assert st.intact and st.covers_all
    with pymupdf.open(src) as d, pymupdf.open(out) as f:
        sello = next(f[0].widgets()).rect
        assert not any(sello.intersects(w[:4]) for w in d[0].get_text("words"))
        visto = sello * f[0].rotation_matrix
        assert f[0].rect.contains(visto) and visto.width > visto.height      # se lee derecho


def test_pagina_llena_no_se_tapa(tmp_path, p12):
    src = _doc(tmp_path / "llena.pdf")
    assert core.find_signature_area(src, 0) is None
    with pytest.raises(core.ProcesadorPdfError, match="hoja adicional"):
        core.sign(src, tmp_path / "f.pdf", p12, CLAVE, page=0)
    assert not (tmp_path / "f.pdf").exists()


def test_campos_vacios_cuentan_como_ocupados(tmp_path):
    with pymupdf.open() as d:
        page = d.new_page(width=612, height=792)
        w = pymupdf.Widget()
        w.field_name, w.field_type, w.rect = "obs", pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.Rect(300, 600, 600, 780)
        page.add_widget(w)
        d.save(tmp_path / "form.pdf")
    rect = core.find_signature_area(tmp_path / "form.pdf", 0)
    assert rect and not pymupdf.Rect(rect).intersects((300, 600, 600, 780))


def test_hoja_adicional(tmp_path, p12, pdf3):
    out = core.sign(pdf3, tmp_path / "f.pdf", p12, CLAVE, new_page=True, reason="Aprobación",
                    location="Bogotá", document_name="Acta.pdf")
    st = core.verify_signatures(out)[0]
    assert st.intact and st.covers_all
    with pymupdf.open(pdf3) as d, pymupdf.open(out) as f:
        assert f.page_count == 4
        assert [f[i].get_text() for i in range(3)] == [d[i].get_text() for i in range(3)]
        texto = f[3].get_text()
        assert all(t in texto for t in ("Hoja de firma", "Acta.pdf", "Aprobación", "Bogotá", "3 páginas"))
    assert len(_sello(out, 3)) == 1 and not _sello(out, 0)


def test_hoja_adicional_no_invalida_firmas_previas(tmp_path, p12, pdf3):
    una = core.sign(pdf3, tmp_path / "1.pdf", p12, CLAVE, page=0, lock=False)
    with pytest.raises(core.ProcesadorPdfError, match="ya tiene firmas"):
        core.sign(una, tmp_path / "2.pdf", p12, CLAVE, new_page=True)
    with pytest.raises(core.ProcesadorPdfError, match="una sola opción"):
        core.sign(pdf3, tmp_path / "3.pdf", p12, CLAVE, new_page=True, page=0)


def test_cli_hoja_adicional(tmp_path, p12, pdf3):
    out = tmp_path / "cli.pdf"
    assert cli.main(["firmar", str(pdf3), "-o", str(out), "--certificado", str(p12), "--clave-certificado", CLAVE,
                     "--hoja-adicional"]) == 0
    assert core.page_count(out) == 4 and core.verify_signatures(out)[0].intact


def test_dialogo_mueve_la_firma(qapp, tmp_path, p12):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from procesador_pdf.gui.sign_placement import PlacementDialog
    src = _doc(tmp_path / "a.pdf", (40, 40, 560, 600), rotation=90)
    dlg = PlacementDialog(src, 0, "Ana Lidia Peña")
    dlg.show()
    v = dlg.view
    assert not v.overlaps
    inicio = v.stamp_on_screen().center().toPoint()
    destino = QPoint(v.width() // 2, v.height() // 2)
    QTest.mousePress(v, Qt.LeftButton, pos=inicio)
    QTest.mouseMove(v, destino)
    QTest.mouseRelease(v, Qt.LeftButton, pos=destino)
    assert v.overlaps and "tapa información" in dlg.message.text()
    assert (v.stamp_on_screen().center().toPoint() - destino).manhattanLength() <= 2
    ancho = v.stamp.width()
    esquina = v.stamp_on_screen().bottomRight().toPoint()
    QTest.mousePress(v, Qt.LeftButton, pos=esquina)
    QTest.mouseMove(v, esquina + QPoint(40, 10))
    QTest.mouseRelease(v, Qt.LeftButton, pos=esquina + QPoint(40, 10))
    assert v.stamp.width() > ancho
    page, rect = dlg.placement()
    out = core.sign(src, tmp_path / "f.pdf", p12, CLAVE, page=page, rect=rect)
    with pymupdf.open(out) as f:
        visto = next(f[0].widgets()).rect * f[0].rotation_matrix
    assert abs(visto.x0 - v.stamp.x()) < 2 and abs(visto.y0 - v.stamp.y()) < 2
    dlg.find_space()
    assert not v.overlaps


@pytest.mark.parametrize("modo", ["pagina", "hoja", "hoja_desde_vista", "invisible"])
def test_firmar_desde_la_ventana(qapp, tmp_path, p12, pdf3, monkeypatch, modo):
    from PySide6.QtWidgets import QMessageBox
    from procesador_pdf.gui import main_window as mw
    avisos = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: avisos.append(a[2]))
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: pytest.fail(a[2]))

    def firmar(dlg):
        dlg.cert.setText(str(p12))
        dlg.pw.setText(CLAVE)
        {"hoja": dlg.on_new_page, "invisible": dlg.invisible}.get(modo, dlg.on_page).setChecked(True)
        return 1

    def ubicar(dlg):
        assert modo in ("pagina", "hoja_desde_vista")
        if modo == "hoja_desde_vista":
            dlg.btn_new.click()
        else:
            dlg.page.setValue(2)
        return 1

    monkeypatch.setattr(mw.SignDialog, "exec", firmar)
    monkeypatch.setattr(mw.PlacementDialog, "exec", ubicar)
    out = tmp_path / "f.pdf"
    win = mw.MainWindow()
    monkeypatch.setattr(win, "_ask_output", lambda *a: str(out))
    win.open_file(pdf3)
    win.digital_sign()
    assert core.verify_signatures(out)[0].intact
    fila = {"pagina": 1, "invisible": 0}.get(modo, 3)
    assert win.current().path == out and win.current().pages.currentRow() == fila
    assert core.page_count(out) == (4 if modo.startswith("hoja") else 3)
    if modo != "invisible":
        assert len(_sello(out, fila)) == 1 and f"página {fila + 1}" in avisos[-1]
    win.close()
