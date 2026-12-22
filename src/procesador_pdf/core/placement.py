"""Buscar en una página un espacio libre donde poner el sello de la firma sin tapar contenido."""
from __future__ import annotations

from itertools import accumulate
from operator import add

import pymupdf

from ._io import PathLike, open_pdf
from .errors import ProcesadorPdfError

Rect = tuple[float, float, float, float]

STAMP_SIZE = (220, 70)              # ancho y alto del sello, en puntos
STAMP_SIZE_WITH_IMAGE = (220, 130)  # con la imagen de la firma manuscrita encima del texto
MARGIN = 30                         # distancia mínima al borde de la página
CLEARANCE = 4                       # separación mínima entre el sello y el contenido
_CONTRAST = 40                      # diferencia de gris con el fondo que cuenta como contenido
_MAX_SIDE = 850                     # píxeles del lado mayor al analizar la página


class PageSpace:
    """Zonas ocupadas de una página, vistas como se muestra en pantalla (con su rotación).

    Se analiza la imagen de la página y no solo su texto: así cuentan también las tablas, los
    dibujos, los sellos anteriores y los documentos escaneados.
    """

    def __init__(self, page: pymupdf.Page):
        self.width, self.height = page.rect.width, page.rect.height
        self._z = min(1.0, _MAX_SIDE / max(self.width, self.height))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(self._z, self._z), colorspace=pymupdf.csGRAY, alpha=False)
        self._w, self._h = pix.width, pix.height
        data = pix.samples
        background = max(range(256), key=lambda v: data.count(v))
        mask = bytearray(data.translate(bytes(int(abs(v - background) > _CONTRAST) for v in range(256))))
        # Los campos de formulario vacíos pueden no verse, pero no se deben tapar.
        for field in page.widgets():
            x0, y0, x1, y1 = self._pixels(field.rect * page.rotation_matrix)
            for y in range(y0, y1):
                mask[y * pix.stride + x0:y * pix.stride + x1] = b"\1" * (x1 - x0)
        # Sumas acumuladas: saber cuánto contenido hay en un recuadro cuesta cuatro lecturas.
        row = [0] * (self._w + 1)
        self._sums = [row]
        for y in range(self._h):
            line = mask[y * pix.stride:y * pix.stride + self._w]
            row = list(map(add, row, accumulate(line, initial=0)))
            self._sums.append(row)

    def _pixels(self, rect) -> tuple[int, int, int, int]:
        x0, y0, x1, y1 = (v * self._z for v in rect)
        return (min(max(int(x0), 0), self._w), min(max(int(y0), 0), self._h),
                min(max(int(x1 + 0.999), 0), self._w), min(max(int(y1 + 0.999), 0), self._h))

    def is_free(self, rect: Rect, clearance: float = 0) -> bool:
        """``True`` si el recuadro no tapa contenido de la página."""
        x0, y0, x1, y1 = rect
        a, b, c, d = self._pixels((x0 - clearance, y0 - clearance, x1 + clearance, y1 + clearance))
        s = self._sums
        return s[d][c] - s[b][c] - s[d][a] + s[b][a] == 0

    def find(self, width: float, height: float) -> Rect | None:
        """Recuadro libre de ese tamaño, lo más abajo y a la derecha posible; ``None`` si no hay."""
        step = 6
        y = self.height - MARGIN - height
        while y >= MARGIN:
            x = self.width - MARGIN - width
            while x >= MARGIN:
                rect = (x, y, x + width, y + height)
                if self.is_free(rect, CLEARANCE):
                    return rect
                x -= step
            y -= step
        return None

    def find_stamp(self, size: tuple[float, float] = STAMP_SIZE) -> Rect | None:
        """Como :meth:`find`; si el sello no cabe, prueba con tamaños algo menores que aún se leen."""
        for scale in (1, 0.85, 0.7):
            rect = self.find(size[0] * scale, size[1] * scale)
            if rect:
                return rect
        return None


def find_signature_area(input: PathLike, page: int, size: tuple[float, float] = STAMP_SIZE,
                        *, password: str | None = None) -> Rect | None:
    """Recuadro libre para el sello de la firma en ``page`` (base 0), o ``None`` si no hay espacio.

    Las coordenadas sirven como ``rect`` de :func:`sign`.
    """
    with open_pdf(input, password, for_edit=False) as doc:
        if not 0 <= page < doc.page_count:
            raise ProcesadorPdfError(f"La página {page + 1} no existe")
        rect = PageSpace(doc[page]).find_stamp(size)
        return tuple(pymupdf.Rect(rect) * doc[page].derotation_matrix) if rect else None
