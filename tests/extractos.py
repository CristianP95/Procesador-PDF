"""Extractos bancarios ficticios para las pruebas: ningún dato corresponde a una cuenta real."""
from pathlib import Path

import pymupdf

COLUMNAS = [("Fecha", 40, 75), ("Hora", 80, 110), ("Oficina o Cajero", 115, 200), ("Tipo transacción", 205, 330),
            ("Documento", 335, 390), ("Débito", 395, 455), ("Crédito", 460, 520), ("Saldo", 525, 590)]

SALDO_ANTERIOR = 1_000_000.00
# (fecha mes-día, hora, oficina, tipo, documento, débito, crédito)
MOVIMIENTOS = [
    ("10 01", "0611", "KENNEDY", "COMISION PAGO P", "0001", 5000.00, 0),
    ("10 01", "0611", "KENNEDY", "N.D. GMF AUTOMA", "0001", 20.00, 0),
    ("10 01", "0611", "KENNEDY", "IVA N.D. COMISION", "0001", 950.00, 0),
    ("10 02", "1214", "GCIA DE SOP Y S", "ABONOS POR A.C.", "0452", 0, 2500000.50),
    ("10 02", "1214", "KENNEDY", "CONSIGNACION EFECTIVO", "0453", 0, 300000.00),
    ("10 07", "0737", "GCIA DE SOP Y S", "CARGOS POR A.C.", "0454", 1200000.00, 0),
    ("10 07", "0737", "KENNEDY", "N.D. GMF AUTOMA", "0454", 4800.00, 0),
    ("10 08", "1430", "KENNEDY", "RETIRO CAJERO", "0455", 200000.00, 0),
    ("10 09", "0732", "KENNEDY", "RENDIMIENTOS FINANCIEROS", "0456", 0, 35.25),
    ("10 09", "1415", "GCIA DE SOP Y S", "AJUSTE", "0457", 10.00, 0),
]


def pesos(v: float) -> str:
    return f"{v:,.2f}"


def _celda(page, x0, x1, y, texto, derecha=False):
    x = x1 - 2 - pymupdf.get_text_length(texto, fontsize=7) if derecha else x0 + 2
    page.insert_text((x, y), texto, fontsize=7)


def extracto_pdf(path: Path, *, cuadricula=True, paginas=1, movimientos=None, periodo="Octubre de 2026",
                 encabezado_en_todas=True) -> Path:
    """Extracto con un solo recuadro por columna para todas las filas (``cuadricula``) o sin líneas."""
    movimientos = MOVIMIENTOS if movimientos is None else movimientos
    doc = pymupdf.open()
    saldo = SALDO_ANTERIOR
    por_pagina = -(-len(movimientos) // paginas)
    for n in range(paginas):
        page = doc.new_page()
        page.insert_text((40, 40), "BANCO DE PRUEBA - Extracto cuenta corriente", fontsize=11)
        page.insert_text((40, 56), f"Periodo: {periodo}", fontsize=8)
        if n == 0:
            page.insert_text((40, 70), f"Saldo anterior: $ {pesos(SALDO_ANTERIOR)}", fontsize=8)
        filas = movimientos[n * por_pagina:(n + 1) * por_pagina]
        y0, y1 = 90, 106
        fin = y1 + 12 * len(filas) + 6
        for nombre, x0, x1 in COLUMNAS:
            if n == 0 or encabezado_en_todas:
                _celda(page, x0, x1, y0 + 11, nombre, nombre in ("Débito", "Crédito", "Saldo"))
        if cuadricula:
            limites = [COLUMNAS[0][1] - 2] + [(a[2] + b[1]) / 2 for a, b in zip(COLUMNAS, COLUMNAS[1:])] + [592]
            for x in limites:
                page.draw_line((x, y0), (x, fin), width=0.6)
            for y in (y0, y1, fin):
                page.draw_line((limites[0], y), (limites[-1], y), width=0.6)
        for i, (fecha, hora, oficina, tipo, docu, deb, cre) in enumerate(filas):
            saldo = round(saldo - deb + cre, 2)
            valores = [fecha, hora, oficina, tipo, docu, pesos(deb) if deb else "", pesos(cre) if cre else "", pesos(saldo)]
            for (_, x0, x1), v, k in zip(COLUMNAS, valores, range(8)):
                if v:
                    _celda(page, x0, x1, y1 + 10 + 12 * i, v, k >= 5)
        page.insert_text((40, fin + 30), f"Pagina {n + 1} de {paginas}. Linea de servicio 01 8000 000 000", fontsize=7)
    doc.save(path)
    return path
