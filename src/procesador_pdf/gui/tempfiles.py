"""Carpetas temporales con copias de los documentos abiertos.

Las versiones guardadas para deshacer y las copias con cambios pendientes pueden contener
información aún sin censurar. Cada carpeta se registra aquí y se borra al cerrar la pestaña,
al cerrar la aplicación o, como último recurso, al terminar el proceso (``atexit``).
"""

from __future__ import annotations

import atexit
import logging
import shutil
import tempfile
import time
from pathlib import Path

PREFIX = "procesador_pdf_"
STALE_HOURS = 12

log = logging.getLogger(__name__)
_dirs: set[Path] = set()


def make_dir(kind: str = "") -> Path:
    """Crea y registra una carpeta temporal privada."""
    path = Path(tempfile.mkdtemp(prefix=f"{PREFIX}{kind}"))
    _dirs.add(path)
    return path


def remove(path: Path | None) -> bool:
    """Borra una carpeta registrada. Devuelve False si algo no se pudo borrar."""
    if path is None:
        return True
    _dirs.discard(path)
    if not path.exists():
        return True
    shutil.rmtree(path, ignore_errors=True)
    if path.exists():
        log.warning("No se pudo borrar la carpeta temporal %s", path)
        return False
    return True


def cleanup_all() -> None:
    for path in list(_dirs):
        remove(path)


def sweep_stale(max_age_hours: float = STALE_HOURS) -> int:
    """Borra carpetas de sesiones anteriores que no terminaron bien (p. ej. un corte de energía)."""
    limit = time.time() - max_age_hours * 3600
    removed = 0
    for path in Path(tempfile.gettempdir()).glob(f"{PREFIX}*"):
        try:
            if path.is_dir() and path not in _dirs and path.stat().st_mtime < limit:
                shutil.rmtree(path, ignore_errors=True)
                removed += not path.exists()
        except OSError:
            continue
    return removed


atexit.register(cleanup_all)
