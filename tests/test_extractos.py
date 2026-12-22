"""Extractos bancarios a Excel: separación de filas, tipos de datos, clasificación y resumen."""
import datetime as dt

import openpyxl
import pymupdf
import pytest

from extractos import MOVIMIENTOS, SALDO_ANTERIOR, extracto_pdf
from procesador_pdf import cli, core
from procesador_pdf.core import office, statements

GMF = "Gravamen a los Movimientos Financieros (GMF)"


def _hoja(path, nombre="Movimientos"):
    filas = list(openpyxl.load_workbook(path)[nombre].iter_rows(values_only=True))
    return [dict(zip(filas[0], f)) for f in filas[1:]]


def _pdf(path, paginas, xs, derecha=(), alto=14):
    """PDF sin líneas; ``paginas`` es una lista de listas de renglones (celdas o texto suelto)."""
    doc = pymupdf.open()
    for renglones in paginas:
        page = doc.new_page()
        for i, fila in enumerate(renglones):
            for c, v in enumerate([fila] if isinstance(fila, str) else fila):
                x = xs[c] - (pymupdf.get_text_length(v, fontsize=8) if c in derecha else 0)
                page.insert_text((x, 60 + alto * i), v, fontsize=8)
    doc.save(path)
    return path


def _leer(path, **kw):
    with pymupdf.open(path) as doc:
        return statements.read_statement(doc, list(range(doc.page_count)), path, **kw)


@pytest.mark.parametrize("cuadricula", [True, False])
@pytest.mark.parametrize("paginas,encabezados", [(1, True), (2, True), (2, False)])
def test_extracto_una_fila_por_movimiento(tmp_path, cuadricula, paginas, encabezados):
    src = extracto_pdf(tmp_path / "e.pdf", cuadricula=cuadricula, paginas=paginas, encabezado_en_todas=encabezados)
    rep = core.pdf_to_excel(src, tmp_path / "e.xlsx")
    filas = _hoja(rep.path)
    assert rep.movements == len(filas) == len(MOVIMIENTOS)
    for fila, (fecha, hora, oficina, tipo, docu, deb, cre) in zip(filas, MOVIMIENTOS):
        assert fila["Fecha"] == dt.datetime(2026, 10, int(fecha[3:]))
        assert fila["Hora"] == dt.time(int(hora[:2]), int(hora[2:]))
        assert (fila["Oficina o Cajero"], fila["Tipo transacción"], fila["Documento"]) == (oficina, tipo, docu)
        assert (fila["Egresos"] or 0, fila["Ingresos"] or 0) == (deb, cre)
    assert "Revisar" not in filas[0]
    assert "coinciden con el saldo final" in rep.message()


def test_clasificacion_por_concepto():
    esperado = {"N.D. GMF AUTOMA": GMF, "Gravamen Mov. Financiero 4x1000": GMF, "IVA COMISION PAGO": "IVA",
                "COMISIÓN PAGO P": "Comisiones bancarias", "CONSIGNACION EFECTIVO": "Consignaciones",
                "ABONOS POR A.C.": "Abonos", "CARGOS POR A.C.": "Pagos y cargos", "RETIRO CAJERO": "Retiros",
                "TRANSF PSE": "Transferencias", "RETEFUENTE": "Retenciones e impuestos",
                "PAGO TIENDA.COM": "Pagos y cargos", "AJUSTE": statements.OTHER}
    assert {k: statements.classify(k) for k in esperado} == esperado


def test_resumen_con_formulas_y_lista_de_categorias(tmp_path):
    rep = core.pdf_to_excel(extracto_pdf(tmp_path / "e.pdf"), tmp_path / "e.xlsx", mode="extracto")
    wb = openpyxl.load_workbook(rep.path)
    ws, rs = wb["Movimientos"], wb["Resumen"]
    assert list(ws.tables) == ["Movimientos_extracto"] and ws.freeze_panes == "A2"
    assert "SUMIFS" in rs["C5"].value and rs["A5"].value == GMF
    assert ws.data_validations.dataValidation[0].formula1 == "Resumen!$A$5:$A$16"
    valores = {r[0].value: r[1].value for r in rs.iter_rows(min_row=18, max_col=2)}
    assert valores["Saldo anterior"] == SALDO_ANTERIOR and valores["Saldo final del extracto"] == 2389255.75


def test_valor_con_signo_y_fecha_dia_mes_que_cruza_de_ano(tmp_path):
    src = _pdf(tmp_path / "b.pdf", [[
        "ESTADO DE CUENTA CORRIENTE  DESDE: 2026/12/15 HASTA: 2027/01/15",
        ["FECHA", "DESCRIPCIÓN", "SUCURSAL", "VALOR", "SALDO"],
        ["30/12", "COMISION TRASLADO", "CENTRO", "-1,500.00", "98,500.00"],
        ["31/12", "CONSIGNACION LOCAL", "NORTE", "20,000.00", "118,500.00"],
        ["2/01", "IMPTO GOBIERNO 4X1000", "", "-.50", "118,499.50"]]], [40, 90, 260, 400, 480], (3, 4))
    st = _leer(src, strict=True)
    assert [m.date for m in st.movements] == [dt.date(2026, 12, 30), dt.date(2026, 12, 31), dt.date(2027, 1, 2)]
    assert [(m.income, m.expense) for m in st.movements] == [(None, 1500), (20000, None), (None, .5)]
    assert st.movements[2].category == GMF and statements.balance_difference(st) == 0


def test_valor_antes_de_descripcion_con_signo_al_final(tmp_path):
    src = _pdf(tmp_path / "d.pdf", [[
        "Extracto cuenta de ahorros  Octubre 2026",
        ["Fecha", "Valor", "Doc.", "Clase de Movimiento", "Oficina"],
        ["01 10", "$ 10,000.00-", "0012", "Compra en comercio", "Centro"],
        ["15 10", "$ 45,000.00+", "0013", "Abono de nomina", "Centro"]]], [40, 150, 170, 220, 400], (1,))
    st = _leer(src, strict=True)
    assert [m.date.day for m in st.movements] == [1, 15]
    assert [(m.income, m.expense, m.document) for m in st.movements] == [(None, 10000, "0012"), (45000, None, "0013")]


def test_sin_signos_deduce_el_sentido_con_el_saldo_en_orden_descendente(tmp_path):
    src = _pdf(tmp_path / "s.pdf", [[
        ["Fecha", "Concepto", "Valor", "Saldo"],
        ["03 OCT 2026", "MOVIMIENTO C", "100,00", "1.350,00"],
        ["02 OCT 2026", "MOVIMIENTO B", "250,00", "1.250,00"],
        ["01 OCT 2026", "MOVIMIENTO A", "500,00", "1.500,00"]]], [40, 120, 330, 420], (2, 3))
    st = _leer(src)
    assert [(m.income, m.expense) for m in st.movements[:2]] == [(100, None), (None, 250)]
    assert st.movements[2].review == ["No se pudo saber si es ingreso o egreso"]
    assert st.closing == 1350


def test_descripcion_en_dos_renglones_encabezado_doble_y_linea_ilegible(tmp_path):
    src = _pdf(tmp_path / "w.pdf", [[
        "Extracto bancario octubre 2026",
        ["Fecha", "Tipo de", "Valor", "Valor", "Saldo"],
        ["", "transaccion", "debito", "credito", ""],
        ["01/10", "TRANSFERENCIA A CUENTA", "10.000,00", "", "90.000,00"],
        ["", "DE OTRO BANCO", "", "", ""],
        ["02/10", "PAGO PROVEEDOR", "5.000,0O", "", "85.000,00"],
        ["03/10", "CONSIGNACION", "", "1.000,00", "86.000,00"]]], [40, 110, 330, 420, 500], (2, 3, 4), alto=11)
    st = _leer(src)
    assert [m.description for m in st.movements] == ["TRANSFERENCIA A CUENTA DE OTRO BANCO", "CONSIGNACION"]
    assert len(st.skipped) == 1 and "PAGO PROVEEDOR" in st.skipped[0][1]
    assert st.movements[1].review == ["El saldo no coincide con el movimiento"]
    assert statements.balance_difference(st) == 5000


def test_otras_tablas_no_se_toman_como_extracto(tmp_path):
    src = _pdf(tmp_path / "f.pdf", [[
        ["Fecha", "Descripcion", "Valor"], ["01/10/2026", "Lapices", "2.000"], ["02/10/2026", "Papel", "3.000"],
        ]], [40, 150, 330])
    assert core.pdf_to_excel(src, tmp_path / "f.xlsx").movements == 0
    with pytest.raises(core.ProcesadorPdfError):
        core.pdf_to_excel(_pdf(tmp_path / "v.pdf", [["Solo texto"]], [40]), tmp_path / "v.xlsx", mode="extracto")


def test_modo_tablas_separa_filas_agrupadas(tmp_path):
    rep = core.pdf_to_excel(extracto_pdf(tmp_path / "e.pdf"), tmp_path / "e.xlsx", mode="tablas")
    ws = openpyxl.load_workbook(rep.path).worksheets[0]
    assert ws.max_row == len(MOVIMIENTOS) + 1
    assert [c.value for c in ws[2]][3] == "COMISION PAGO P"


def test_celda_con_texto_en_varios_renglones_no_se_separa(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    for r, fila in enumerate([["Item", "Detalle", "Nota"], ["1", "Texto largo\nen dos partes", "Otra nota\nlarga"]]):
        for c, val in enumerate(fila):
            page.draw_rect(pymupdf.Rect(72 + c * 120, 90 + r * 40, 192 + c * 120, 130 + r * 40), width=0.8)
            page.insert_text((76 + c * 120, 104 + r * 40), val.split("\n"), fontsize=10)
    doc.save(tmp_path / "c.pdf")
    rep = core.pdf_to_excel(tmp_path / "c.pdf", tmp_path / "c.xlsx")
    ws = openpyxl.load_workbook(rep.path).worksheets[0]
    assert ws.max_row == 2 and ws["B2"].value == "Texto largo en dos partes"


def test_texto_que_empieza_por_igual_no_es_formula(tmp_path):
    movs = [("10 01", "0611", "KENNEDY", "=1+1 COMISION", "0001", 5.0, 0)]
    rep = core.pdf_to_excel(extracto_pdf(tmp_path / "e.pdf", movimientos=movs), tmp_path / "e.xlsx")
    assert openpyxl.load_workbook(rep.path)["Movimientos"]["D2"].data_type == "s"


@pytest.mark.parametrize("texto,valor", [("$ 1,234.50", (1234.5, "")), ("1.234.567,8-", (-1234567.8, "")),
                                         ("(500)", (-500, "")), ("1.000 CR", (1000, "C")), ("0", (0, "")),
                                         ("5.000,0O", None), ("KENNEDY", None), ("5,000.00 20.00", None)])
def test_valores(texto, valor):
    assert statements.parse_amount(texto) == valor


def test_linea_de_comandos_modo_extracto(tmp_path, capsys):
    src = extracto_pdf(tmp_path / "e.pdf")
    assert cli.main(["a-excel", str(src), "-o", str(tmp_path / "e.xlsx"), "--modo", "extracto"]) == 0
    assert "Movimientos bancarios: 10" in capsys.readouterr().out
    assert office.ConversionReport(tmp_path).movements == 0
