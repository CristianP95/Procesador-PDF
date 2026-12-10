"""Pruebas de la v0.6.1: validaciones de seguridad."""
import logging
import os
import re
import time
from pathlib import Path

import pytest

from conftest import make_pdf
from procesador_pdf import core

RAIZ = Path(__file__).resolve().parents[1]


@pytest.fixture
def qapp():
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_temporales_se_borran_al_cerrar_pestana(qapp, tmp_path):
    from procesador_pdf.gui.document_tab import DocumentTab
    src = make_pdf(tmp_path / "d.pdf", ["Juan Perez 123", "Otra pagina"])
    tab = DocumentTab(src)
    tab.show()
    assert tab.show_censor_panel()
    tab.search_and_mark(["Juan Perez"], False)
    copia = tab.materialize()
    assert copia != src and copia.exists()
    otra = tab.materialize()
    assert not copia.exists() and otra.exists()      # solo se conserva la copia más reciente
    tab.save()
    carpeta = tab._temp_dir
    assert carpeta is not None and any((carpeta / "versiones").iterdir())
    tab.close()
    assert not carpeta.exists() and tab._file_undo == []


def test_temporales_se_borran_al_cerrar_la_aplicacion(qapp, tmp_path):
    from procesador_pdf.gui import tempfiles
    from procesador_pdf.gui.main_window import MainWindow
    win = MainWindow()
    tab = win.open_file(make_pdf(tmp_path / "d.pdf", ["Uno", "Dos"]))
    tab.save()
    carpeta = tab._temp_dir
    assert carpeta in tempfiles._dirs
    win.close()
    assert not carpeta.exists() and carpeta not in tempfiles._dirs


def test_atexit_y_limpieza_de_sesiones_anteriores(tmp_path, monkeypatch):
    import atexit
    from procesador_pdf.gui import tempfiles
    monkeypatch.setattr(tempfiles.tempfile, "tempdir", str(tmp_path))
    vieja = tmp_path / f"{tempfiles.PREFIX}vieja"
    vieja.mkdir()
    (vieja / "copia.pdf").write_bytes(b"%PDF")
    hace = time.time() - (tempfiles.STALE_HOURS + 1) * 3600
    os.utime(vieja, (hace, hace))
    reciente = tempfiles.make_dir()
    assert tempfiles.sweep_stale() == 1 and not vieja.exists() and reciente.exists()
    tempfiles.cleanup_all()
    assert not reciente.exists()
    atexit.unregister(tempfiles.cleanup_all)          # comprobar que estaba registrado
    atexit.register(tempfiles.cleanup_all)


def test_sello_de_tiempo_https_y_advertencia(qapp):
    from procesador_pdf.gui.dialogs import SignDialog
    assert core.DEFAULT_TSA == "https://timestamp.digicert.com"
    dlg = SignDialog("la página 1")
    dlg.tsa.setChecked(True)
    assert dlg.tsa_warning.isHidden()
    dlg.tsa_url.setText("http://timestamp.ejemplo.com")
    assert not dlg.tsa_warning.isHidden() and "http://" in dlg.tsa_warning.text()
    dlg.tsa.setChecked(False)
    assert dlg.tsa_warning.isHidden()


def test_regex_catastrofica_no_bloquea(tmp_path):
    src = make_pdf(tmp_path / "x.pdf", ["\n".join(["x" * 60] * 40)])
    inicio = time.monotonic()
    with pytest.raises(core.ProcesadorPdfError, match="tarda demasiado"):
        core.find_text_labeled(src, [r"^(x|xx)+\b\d"], regex=True, timeout=0.5)
    assert time.monotonic() - inicio < 10


def test_busqueda_regex_en_segundo_plano(qapp, tmp_path, monkeypatch):
    from procesador_pdf.gui import censor_panel
    from procesador_pdf.gui.document_tab import DocumentTab
    llamadas = []

    def falso_run_busy(parent, title, text, fn, *args, **kwargs):
        llamadas.append(fn.__name__)
        kwargs.pop("cancellable", None)
        kwargs.pop("progress", None)
        return fn(*args, **kwargs)

    monkeypatch.setattr(censor_panel, "run_busy", falso_run_busy)
    tab = DocumentTab(make_pdf(tmp_path / "d.pdf", ["Cedula 123456", "Cedula 987654"]))
    tab.show()
    assert tab.show_censor_panel()
    panel = tab.censor
    panel.regex.setChecked(True)
    panel.terms.setPlainText(r"\d{6}")
    panel._search()
    assert llamadas == ["find_hits"] and len(tab.marks) == 2


def test_certificado_de_confianza_danado(tmp_path, pdf3, caplog):
    p12 = core.create_certificate(tmp_path / "yo.p12", "Ana", "Clave-2026")
    signed = core.sign(pdf3, tmp_path / "s.pdf", p12, "Clave-2026")
    danado = core.trust_dir() / "roto.cer"
    danado.write_bytes(b"no es un certificado")
    assert [p.name for p, _ in core.damaged_trusted_certificates()] == ["roto.cer"]
    with caplog.at_level(logging.WARNING, logger="procesador_pdf.core.signing"):
        st = core.verify_signatures(signed)[0]
        assert not core.untrust_certificate("00" * 32)
    assert any("roto.cer" in d and "dañado" in d for d in st.details)
    assert sum("roto.cer" in r.getMessage() for r in caplog.records) == 2


def test_scripts_windows():
    for nombre in ("ejecutar.bat", "construir_exe.bat"):
        texto = (RAIZ / nombre).read_text(encoding="utf-8")
        assert texto.index('set "NoDefaultCurrentDirectoryInExePath=1"') < texto.index("where py")
        assert "--require-hashes" in texto
        assert b"\r\n" in (RAIZ / nombre).read_bytes()
    build = (RAIZ / "construir_exe.bat").read_text(encoding="utf-8")
    assert "Get-FileHash" in build
    assert re.search(r"call :ocr spa [0-9a-f]{64}", build) and re.search(r"call :ocr eng [0-9a-f]{64}", build)


def test_dependencias_fijadas_con_hash():
    lock = (RAIZ / "requirements.lock").read_text(encoding="utf-8")
    for paquete in ("pymupdf", "pyhanko", "pyhanko-certvalidator", "cryptography", "pyside6-essentials", "regex",
                    "python-docx", "openpyxl", "mammoth"):
        bloque = re.search(rf"^{paquete}==[\w.]+ \\\n(\s+--hash=sha256:[0-9a-f]{{64}}.*\n)+", lock, re.M)
        assert bloque, paquete
    build = (RAIZ / "requirements-build.lock").read_text(encoding="utf-8")
    assert "-r requirements.lock" in build and re.search(r"^pyinstaller==", build, re.M)
