"""Registro de errores inesperados de la interfaz.

En el ejecutable de Windows no hay consola: sin este registro, una excepción dentro de un botón
o menú se perdía en silencio y la función simplemente «dejaba de responder». Ahora se guarda en
un archivo de registro y se muestra un aviso con la ruta del archivo.
"""
from __future__ import annotations

import logging
import os
import sys
import tempfile
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

from procesador_pdf import branding

log = logging.getLogger("procesador_pdf")
_showing = False
_path: Path | None = None


def log_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / "ProcesadorPDF"


def log_path() -> Path:
    return log_dir() / "errores.log"


def setup() -> Path | None:
    """Activa el registro en archivo y el aviso de errores inesperados. Devuelve la ruta del registro."""
    path: Path | None = log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = RotatingFileHandler(path, maxBytes=512_000, backupCount=2, encoding="utf-8")
    except OSError:
        path = Path(tempfile.gettempdir()) / "ProcesadorPDF-errores.log"
        try:
            handler = RotatingFileHandler(path, maxBytes=512_000, backupCount=1, encoding="utf-8")
        except OSError:
            path, handler = None, logging.NullHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.WARNING:
        root.setLevel(logging.WARNING)
    global _path
    _path = path
    sys.excepthook = _excepthook
    return path


def _excepthook(exc_type, exc, tb):
    global _showing
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    log.error("Error inesperado (%s %s)\n%s", branding.APP_NAME, branding.VERSION, text)
    if sys.stderr is not None:
        try:
            sys.stderr.write(text)
        except Exception:
            pass
    if _showing:
        return
    _showing = True
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        if QApplication.instance() is not None:
            box = QMessageBox(QMessageBox.Warning, branding.APP_NAME,
                              "Ocurrió un error inesperado y la acción no se completó.\n\n"
                              f"{exc_type.__name__}: {exc}\n\n"
                              f"Detalles guardados en:\n{_path or '(no se pudo crear el registro)'}\n\n"
                              "Puede seguir trabajando; si se repite, envíe ese archivo.")
            box.setDetailedText(text)
            box.exec()
    finally:
        _showing = False
