"""Elegir dónde va el sello de la firma digital: se arrastra sobre la página antes de firmar."""
from __future__ import annotations

from pathlib import Path

import pymupdf
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from procesador_pdf import core

MIN_W, MIN_H = 110, 35      # tamaño mínimo del sello, en puntos
HANDLE = 12                 # lado del tirador para cambiar el tamaño, en píxeles


class StampView(QWidget):
    """La página ajustada al espacio disponible, con el sello encima."""

    changed = Signal()

    def __init__(self, signer: str, image: str | None, parent=None):
        super().__init__(parent)
        self.setMinimumSize(420, 460)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.signer = signer
        self.image = QPixmap(image) if image else QPixmap()
        self.has_image = bool(image)
        self.overlaps = False
        self.stamp = QRectF()             # en puntos de la página, como se ve
        self._page = QPixmap()
        self._size = (1.0, 1.0)
        self._grab: QPointF | None = None
        self._resizing = False

    def set_page(self, page: pymupdf.Page):
        self._size = (page.rect.width, page.rect.height)
        z = min(3.0, 1600 / max(self._size))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False)
        self._page = QPixmap.fromImage(
            QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy())
        self.update()

    def set_stamp(self, rect: QRectF):
        """Coloca el sello sin dejar que se salga de la página."""
        pw, ph = self._size
        w, h = min(max(rect.width(), MIN_W), pw), min(max(rect.height(), MIN_H), ph)
        self.stamp = QRectF(min(max(rect.x(), 0), pw - w), min(max(rect.y(), 0), ph - h), w, h)
        self.changed.emit()
        self.update()

    # -- coordenadas
    def _frame(self) -> tuple[float, float, float]:
        """Escala y esquina de la página dentro del widget."""
        pw, ph = self._size
        s = min((self.width() - 16) / pw, (self.height() - 16) / ph)
        return s, (self.width() - pw * s) / 2, (self.height() - ph * s) / 2

    def stamp_on_screen(self) -> QRectF:
        s, ox, oy = self._frame()
        r = self.stamp
        return QRectF(ox + r.x() * s, oy + r.y() * s, r.width() * s, r.height() * s)

    def _to_page(self, pos: QPointF) -> QPointF:
        s, ox, oy = self._frame()
        return QPointF((pos.x() - ox) / s, (pos.y() - oy) / s)

    def _handle(self) -> QRectF:
        c = self.stamp_on_screen().bottomRight()
        return QRectF(c.x() - HANDLE / 2, c.y() - HANDLE / 2, HANDLE, HANDLE)

    # -- dibujo
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(120, 124, 130))
        s, ox, oy = self._frame()
        page = QRectF(ox, oy, self._size[0] * s, self._size[1] * s)
        p.fillRect(page, Qt.white)
        p.drawPixmap(page, self._page, QRectF(self._page.rect()))
        r = self.stamp_on_screen()
        color = QColor(200, 40, 40) if self.overlaps else QColor(30, 110, 230)
        fill = QColor(color)
        fill.setAlpha(45)
        p.fillRect(r, fill)
        text_box = QRectF(r)
        if self.has_image:
            text_box.setTop(r.center().y())
            if not self.image.isNull():
                area = QRectF(r.x(), r.y(), r.width(), r.height() / 2)
                size = self.image.size().scaled(area.size().toSize(), Qt.KeepAspectRatio)
                at = area.center() - QPointF(size.width() / 2, size.height() / 2)
                p.drawPixmap(QRectF(at.x(), at.y(), size.width(), size.height()), self.image,
                             QRectF(self.image.rect()))
        lines = ["Firmado digitalmente por:", self.signer, "fecha y hora"]
        font = p.font()
        font.setPixelSize(20)
        p.setFont(font)
        widest = max(p.fontMetrics().horizontalAdvance(t) for t in lines)
        font.setPixelSize(max(4, int(min(20 * text_box.width() * 0.85 / max(widest, 1),
                                         text_box.height() * 0.85 / 3.9))))
        p.setFont(font)
        p.setPen(QColor(20, 20, 20))
        p.drawText(text_box, Qt.AlignCenter, "\n".join(lines))
        p.setPen(QPen(color, 2))
        p.setBrush(Qt.NoBrush)
        p.drawRect(r)
        p.setBrush(color)
        p.drawRect(self._handle())

    # -- ratón y teclado
    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        pos, at = e.position(), self._to_page(e.position())
        self._resizing = self._handle().adjusted(-4, -4, 4, 4).contains(pos)
        if self._resizing:
            self._grab = at - self.stamp.bottomRight()
            return
        if not self.stamp.contains(at):       # clic en otro lugar: el sello va allí
            r = QRectF(self.stamp)
            r.moveCenter(at)
            self.set_stamp(r)
        self._grab = at - self.stamp.topLeft()

    def mouseMoveEvent(self, e):
        at = self._to_page(e.position())
        if self._grab is None:
            over_handle = self._handle().adjusted(-4, -4, 4, 4).contains(e.position())
            self.setCursor(Qt.SizeFDiagCursor if over_handle else
                           Qt.SizeAllCursor if self.stamp.contains(at) else Qt.PointingHandCursor)
        elif self._resizing:
            corner, r = at - self._grab, self.stamp
            self.set_stamp(QRectF(r.x(), r.y(), min(corner.x(), self._size[0]) - r.x(),
                                  min(corner.y(), self._size[1]) - r.y()))
        else:
            self.set_stamp(QRectF(at - self._grab, self.stamp.size()))

    def mouseReleaseEvent(self, _):
        self._grab, self._resizing = None, False

    def keyPressEvent(self, e):
        step = 10 if e.modifiers() & Qt.ShiftModifier else 2
        delta = {Qt.Key_Left: (-step, 0), Qt.Key_Right: (step, 0),
                 Qt.Key_Up: (0, -step), Qt.Key_Down: (0, step)}.get(e.key())
        if delta is None:
            return super().keyPressEvent(e)
        self.set_stamp(self.stamp.translated(*delta))


class PlacementDialog(QDialog):
    """Vista de la página con el sello, que empieza en un espacio libre si lo hay.

    Al aceptar, ``placement()`` da la página y el recuadro, o ``new_page`` indica que se eligió
    firmar en una hoja adicional.
    """

    def __init__(self, path: Path, page: int, signer: str, image: str | None = None, *,
                 allow_new_page: bool = True, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Elegir el lugar de la firma")
        self.resize(760, 820)
        self.new_page = False
        self._doc = pymupdf.open(stream=Path(path).read_bytes(), filetype="pdf")
        self._size = core.STAMP_SIZE_WITH_IMAGE if image else core.STAMP_SIZE
        self._space: core.PageSpace | None = None
        self.view = StampView(signer, image)
        self.view.changed.connect(self._check)
        self.page = QSpinBox(minimum=1, maximum=self._doc.page_count)
        self.page.setValue(page + 1)
        self.page.valueChanged.connect(self._show_page)
        find = QPushButton("Buscar espacio libre")
        find.setAutoDefault(False)
        find.clicked.connect(self.find_space)
        self.btn_new = QPushButton("Firmar en una hoja adicional")
        self.btn_new.setAutoDefault(False)
        self.btn_new.setEnabled(allow_new_page)
        self.btn_new.clicked.connect(self._use_new_page)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setMinimumHeight(36)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Página:"))
        bar.addWidget(self.page)
        bar.addWidget(QLabel(f"de {self._doc.page_count}"))
        bar.addStretch()
        bar.addWidget(find)
        bar.addWidget(self.btn_new)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.button(QDialogButtonBox.Ok).setText("Firmar aquí")
        box.button(QDialogButtonBox.Cancel).setText("Cancelar")
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Arrastre la firma al lugar que prefiera. Con el cuadro de su esquina cambia el tamaño."))
        lay.addLayout(bar)
        lay.addWidget(self.view, 1)
        lay.addWidget(self.message)
        lay.addWidget(box)
        self._show_page()

    def _show_page(self, *_):
        page = self._doc[self.page.value() - 1]
        self._space = core.PageSpace(page)
        self.view.set_page(page)
        self.find_space()

    def find_space(self):
        free = self._space.find_stamp(self._size)
        if free is None:
            w, h = self._size
            free = (self._space.width - w - 30, self._space.height - h - 30,
                    self._space.width - 30, self._space.height - 30)
        x0, y0, x1, y1 = free
        self.view.set_stamp(QRectF(x0, y0, x1 - x0, y1 - y0))

    def _check(self):
        r = self.view.stamp
        self.view.overlaps = not self._space.is_free((r.left(), r.top(), r.right(), r.bottom()))
        if self.view.overlaps:
            hint = " o firme en una hoja adicional" if self.btn_new.isEnabled() else ""
            self.message.setText("<span style='color:#b00'><b>La firma tapa información de la página.</b> "
                                 f"Muévala, elija otra página{hint}.</span>")
        else:
            self.message.setText("<span style='color:#1a7f37'>La firma no tapa información.</span>")

    def _use_new_page(self):
        self.new_page = True
        self.accept()

    def placement(self) -> tuple[int, tuple[float, float, float, float]]:
        """``(página, recuadro)`` en base 0 y con las coordenadas que usa ``core.sign``."""
        page = self._doc[self.page.value() - 1]
        r = self.view.stamp
        rect = pymupdf.Rect(r.left(), r.top(), r.right(), r.bottom()) * page.derotation_matrix
        return page.number, tuple(rect)
