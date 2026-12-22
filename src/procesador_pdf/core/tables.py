"""Lectura de tablas de una página: líneas visuales, detección y separación de filas agrupadas."""
from __future__ import annotations

import re

import pymupdf

_DATO = re.compile(r"^[(+\-]?\$?\s*-?\d[\d.,:/\- ]*\)?[+\-]?$")


def page_tables(page: pymupdf.Page) -> list:
    """Tablas de la página con la detección clásica (líneas y texto).

    ``use_layout=False``: sin el modelo de análisis de diseño de PyMuPDF, que necesita onnxruntime
    y numpy (más de 100 MB) y no se incluye en el ejecutable.
    """
    try:
        try:
            return list(page.find_tables(use_layout=False).tables)
        except TypeError:          # PyMuPDF anterior a 1.27, sin el parámetro
            return list(page.find_tables().tables)
    except Exception:
        return []


def split_vertical(page: pymupdf.Page) -> tuple[list, list[tuple[pymupdf.Rect, str]]]:
    """Palabras horizontales de la página y, aparte, los textos verticales con su recuadro.

    Un rótulo vertical junto a la tabla mezclaría renglones que no tienen relación.
    """
    vertical = [(pymupdf.Rect(line["bbox"]), "".join(s["text"] for s in line["spans"]).strip())
                for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
                for line in block.get("lines", []) if abs(line["dir"][1]) > 0.7]
    words = page.get_text("words")
    if vertical:
        words = [w for w in words
                 if not any(pymupdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) in box for box, _ in vertical)]
    return words, [(box, text) for box, text in vertical if text]


def visual_lines(words) -> list[list]:
    """Agrupa las palabras de ``get_text("words")`` en renglones, de arriba abajo y de izquierda a derecha."""
    lines: list[list] = []
    for w in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        mid = (w[1] + w[3]) / 2
        if lines and abs(lines[-1][0] - mid) < max(2.0, (w[3] - w[1]) * 0.4):
            lines[-1][1].append(w)
        else:
            lines.append([mid, [w]])
    return [sorted(ws, key=lambda w: w[0]) for _, ws in lines]


def _split_row(cells, values: list, words) -> list[list]:
    """Separa una fila detectada que en realidad contiene varias.

    Ocurre cuando la tabla solo tiene líneas entre columnas. Hay varias filas si al menos dos
    columnas tienen varios renglones y una de ellas trae un dato (fecha, hora o número) en cada uno;
    los renglones sin ese dato son texto que continúa el de la fila anterior.
    """
    boxes = [pymupdf.Rect(c) if c else None for c in cells]
    lines = []
    for ws in visual_lines(words):
        row: list[list[str]] = [[] for _ in boxes]
        for w in ws:
            point = pymupdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2)
            for c, box in enumerate(boxes):
                if box is not None and point in box:
                    row[c].append(w[4])
                    break
        if any(row):
            lines.append([" ".join(c) for c in row])
    if len(lines) < 2:
        return [values]
    filled = [sum(1 for ln in lines if ln[c]) for c in range(len(boxes))]
    if sum(1 for n in filled if n > 1) < 2:
        return [values]
    anchors = [c for c in range(len(boxes)) if filled[c] > 1 and all(_DATO.match(ln[c]) for ln in lines if ln[c])]
    if not anchors:
        return [values]
    anchor = max(anchors, key=lambda c: filled[c])
    if not lines[0][anchor]:
        return [values]
    rows: list[list] = []
    for ln in lines:
        if ln[anchor]:
            rows.append([v or None for v in ln])
        else:
            for c, v in enumerate(ln):
                if v:
                    rows[-1][c] = f"{rows[-1][c]} {v}" if rows[-1][c] else v
    return rows


def table_rows(page: pymupdf.Page, table) -> list[list]:
    """Filas de una tabla detectada; separa las que PyMuPDF entrega agrupadas en una sola celda."""
    values = table.extract()
    if len(values) != len(table.rows):
        return values
    words = page.get_text("words")
    out = []
    for row, vals in zip(table.rows, values):
        box = pymupdf.Rect(row.bbox)
        inside = [w for w in words if pymupdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) in box]
        out += _split_row(row.cells, vals, inside)
    return out
