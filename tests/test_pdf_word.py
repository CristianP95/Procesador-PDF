"""Pruebas de PDF a Word: estructura del documento obtenido."""
import pymupdf
import pytest

from conftest import make_pdf
from procesador_pdf import core

docx = pytest.importorskip("docx")
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
FRASE = "El presente contrato se celebra entre las partes para la prestación de servicios profesionales. "


def _convertir(doc: pymupdf.Document, tmp_path, **kw):
    doc.save(tmp_path / "e.pdf")
    rep = core.pdf_to_word(tmp_path / "e.pdf", tmp_path / "s.docx", **kw)
    return rep, docx.Document(str(rep.path))


def _textos(word) -> list[str]:
    return [p.text for p in word.paragraphs if p.text.strip()]


def _saltos(word) -> int:
    return sum(bool(p.paragraph_format.page_break_before) for p in word.paragraphs)


def _tabla(page, x, y, filas, ancho=100, alto=20):
    for r, fila in enumerate(filas):
        for c, val in enumerate(fila):
            page.draw_rect(pymupdf.Rect(x + c * ancho, y + r * alto, x + (c + 1) * ancho, y + (r + 1) * alto))
            page.insert_text((x + c * ancho + 4, y + r * alto + 14), val, fontsize=10)


def test_encabezado_y_pie_van_a_su_lugar(tmp_path):
    doc = pymupdf.open()
    for n in range(3):
        page = doc.new_page()
        page.insert_text((72, 40), "Manual interno", fontsize=9)
        page.insert_text((280, 815), f"Página {n + 5}", fontsize=9)
        page.insert_text((72, 100), f"Contenido {'abc'[n]}", fontsize=11)
    _, word = _convertir(doc, tmp_path)
    seccion = word.sections[0]
    assert seccion.header.paragraphs[0].text == "Manual interno"
    assert "PAGE" in seccion.footer._element.xml
    assert seccion._sectPr.find(W + "pgNumType").get(W + "start") == "5"
    assert _textos(word) == ["Contenido a", "Contenido b", "Contenido c"]
    assert _saltos(word) == 2


def test_lo_que_cambia_entre_paginas_no_se_toma_como_encabezado(tmp_path):
    doc = pymupdf.open()
    for total in ("150", "980", "20"):
        page = doc.new_page()
        page.insert_text((72, 40), f"Total {total}", fontsize=11)
        page.insert_text((72, 300), "Detalle", fontsize=11)
    _, word = _convertir(doc, tmp_path)
    assert [t for t in _textos(word) if t.startswith("Total")] == ["Total 150", "Total 980", "Total 20"]


def test_dos_columnas_en_orden_de_lectura(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_textbox((60, 80, 280, 400), "IZQUIERDA " + FRASE * 5, fontsize=10)
    page.insert_textbox((310, 80, 530, 400), "DERECHA " + FRASE * 5, fontsize=10)
    _, word = _convertir(doc, tmp_path)
    textos = _textos(word)
    assert len(textos) == 2 and textos[0].strip().startswith("IZQUIERDA") and "DERECHA" in textos[1]
    assert word.sections[-1]._sectPr.find(W + "cols").get(W + "num") == "2"


def test_campos_y_firmas_en_el_mismo_renglon(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    for y, a, b in ((100, "Nombre:", "Juan"), (115, "Cuenta:", "0012"), (400, "Gerente", "Cliente")):
        page.insert_text((72, y), a, fontsize=11)
        page.insert_text((300, y), b, fontsize=11)
    _, word = _convertir(doc, tmp_path)
    assert _textos(word) == ["Nombre:\tJuan", "Cuenta:\t0012", "Gerente\tCliente"]


def test_listas_y_titulos_de_word(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 80), "Informe anual", fontsize=20)
    page.insert_text((72, 120), "Texto normal del informe, con varias palabras.", fontsize=11)
    for n, y in ((3, 150), (4, 165)):
        page.insert_text((72, y), f"{n}.", fontsize=11)
        page.insert_text((90, y), f"Paso {n}", fontsize=11)
    _, word = _convertir(doc, tmp_path)
    estilos = {p.text: p.style.name for p in word.paragraphs}
    assert estilos["Informe anual"] == "Heading 1"
    assert estilos["Paso 3"] == estilos["Paso 4"] == "List Number"
    assert 'w:startOverride w:val="3"' in word.part.numbering_part.element.xml


def test_tabla_conserva_formato_y_celdas_combinadas(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.draw_rect(pymupdf.Rect(72, 100, 272, 120), fill=(0, 0, 1))
    _tabla(page, 72, 100, [["Concepto", "Valor"], ["Servicio", ""]])
    page.insert_text((272 - 4 - pymupdf.get_text_length("900", fontsize=10), 134), "900", fontsize=10)
    page.draw_rect(pymupdf.Rect(72, 140, 272, 160))
    page.insert_text((76, 154), "Observaciones generales", fontsize=10)
    rep, word = _convertir(doc, tmp_path)
    tabla = word.tables[0]
    assert rep.tables == 1 and 'w:fill="0000FF"' in tabla.cell(0, 0)._tc.xml
    assert tabla.cell(1, 1).text == "900" and tabla.cell(1, 1).paragraphs[0].alignment == 2
    assert tabla.cell(2, 0)._tc is tabla.cell(2, 1)._tc


def test_tabla_que_sigue_en_otra_pagina_se_une(tmp_path):
    doc = pymupdf.open()
    titulos = ["Fecha", "Valor"]
    _tabla(doc.new_page(), 72, 60, [titulos] + [[f"a{i}", str(i)] for i in range(35)])
    _tabla(doc.new_page(), 72, 60, [titulos] + [[f"b{i}", str(i)] for i in range(5)])
    rep, word = _convertir(doc, tmp_path)
    assert rep.tables == 1 and len(word.tables) == 1
    assert [r.cells[0].text for r in word.tables[0].rows].count("Fecha") == 1
    assert len(word.tables[0].rows) == 41


def test_tabla_con_lineas_solo_entre_columnas(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    for x in (60, 160, 360, 460):
        page.draw_line((x, 100), (x, 300))
    for y in (100, 120, 300):
        page.draw_line((60, y), (460, y))
    for x, t in ((64, "Fecha"), (164, "Descripción"), (364, "Valor")):
        page.insert_text((x, 114), t, fontsize=9)
    for i in range(6):
        for x, t in ((64, f"0{i + 1}/03/2026"), (164, f"Consignación {i}"), (364, f"{i}.500,00")):
            page.insert_text((x, 136 + i * 18), t, fontsize=9)
    _, word = _convertir(doc, tmp_path)
    filas = [[c.text for c in r.cells] for r in word.tables[0].rows]
    assert len(filas) == 7 and filas[3] == ["03/03/2026", "Consignación 2", "2.500,00"]


def test_tamano_de_cada_pagina(tmp_path):
    doc = pymupdf.open()
    doc.new_page(width=600, height=800).insert_text((72, 72), "Vertical")
    doc.new_page(width=800, height=600).insert_text((72, 72), "Horizontal")
    _, word = _convertir(doc, tmp_path)
    assert [(s.page_width.pt, s.page_height.pt) for s in word.sections] == [(600, 800), (800, 600)]


def test_pagina_girada_se_endereza(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((72, 72), "Primera línea del documento")
    page.insert_text((72, 200), "Segunda línea del documento")
    page.set_rotation(90)
    _, word = _convertir(doc, tmp_path)
    assert _textos(word) == ["Primera línea del documento", "Segunda línea del documento"]


def _escaneo(con_texto: bool) -> pymupdf.Document:
    hoja = pymupdf.open()
    hoja.new_page().insert_text((72, 100), "Texto escaneado", fontsize=12)
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(page.rect, pixmap=hoja[0].get_pixmap(dpi=72))
    if con_texto:
        page.insert_text((72, 100), "Texto escaneado", fontsize=12, render_mode=3)
    return doc


def test_pagina_reconocida_no_repite_la_imagen(tmp_path):
    rep, word = _convertir(_escaneo(True), tmp_path)
    assert rep.images == 0 and _textos(word) == ["Texto escaneado"]
    assert "reconocido" in rep.message()


def test_pagina_escaneada_ocupa_una_hoja_y_avisa(tmp_path):
    rep, word = _convertir(_escaneo(False), tmp_path)
    assert rep.images == 1 and "wp:anchor" in word.element.xml
    assert "Reconocer texto" in rep.message()


def test_imagen_transparente_conserva_la_transparencia(tmp_path):
    dibujo = pymupdf.open()
    dibujo.new_page(width=60, height=60).draw_circle((30, 30), 20, fill=(1, 0, 0))
    doc = pymupdf.open()
    doc.new_page().insert_image((72, 72, 132, 132), stream=dibujo[0].get_pixmap(alpha=True).tobytes("png"))
    _, word = _convertir(doc, tmp_path)
    parte = next(p for p in word.part.package.iter_parts() if p.partname.startswith("/word/media"))
    pix = pymupdf.Pixmap(parte.blob)
    assert pix.alpha and pix.pixel(0, 0)[-1] == 0


def test_grafico_vectorial_se_copia_como_imagen(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.draw_line((80, 300), (400, 300))
    page.draw_line((80, 120), (80, 300))
    for i, h in enumerate((60, 120, 90, 150)):
        page.draw_rect((100 + i * 70, 300 - h, 140 + i * 70, 300), fill=(0, 0, 1), color=None)
    page.insert_text((72, 360), "El gráfico muestra las ventas.")
    rep, word = _convertir(doc, tmp_path)
    assert rep.images == 1 and _textos(word) == ["El gráfico muestra las ventas."]


def test_enlaces_y_caracteres_no_validos(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Ver sitio\x02", fontsize=11)
    page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(70, 60, 130, 76),
                      "uri": "https://example.com/?a=1&b=2"})
    _, word = _convertir(doc, tmp_path)
    assert word.paragraphs[0].hyperlinks[0].address == "https://example.com/?a=1&b=2"


def test_paginas_vacias(tmp_path):
    doc = pymupdf.open()
    doc.new_page()
    doc.new_page().insert_text((72, 72), "Hola")
    doc.new_page()
    rep, word = _convertir(doc, tmp_path)
    assert rep.pages == 3 and _textos(word) == ["Hola"] and "2 página(s) sin texto" in rep.message()


def test_parrafo_que_sigue_en_otra_pagina_queda_unido(tmp_path):
    doc = pymupdf.open()
    lineas = [f"{chr(97 + i // 26)}{chr(97 + i % 26)} " + "palabra " * 11 + "fin" for i in range(51)]
    for parte in (lineas[:48], lineas[48:]):
        page = doc.new_page()
        for i, t in enumerate(parte):
            page.insert_text((72, 72 + i * 14.5), t, fontsize=10.5)
    _, word = _convertir(doc, tmp_path)
    assert _saltos(word) == 0 and len(_textos(word)) == 1
    assert _textos(word)[0].split().count("fin") == 51


def test_cancelar_no_deja_archivo(tmp_path):
    src = make_pdf(tmp_path / "d.pdf", ["Uno", "Dos"])
    with pytest.raises(core.ProcesadorPdfError):
        core.pdf_to_word(src, tmp_path / "c.docx", progress=lambda i, n: i < 2)
    assert not (tmp_path / "c.docx").exists()


def test_word_a_pdf_interno_respeta_el_tamano_de_las_imagenes(tmp_path):
    word = docx.Document()
    hoja = pymupdf.open()
    hoja.new_page(width=400, height=200).draw_rect((0, 0, 400, 200), fill=(1, 0, 0))
    (tmp_path / "i.png").write_bytes(hoja[0].get_pixmap().tobytes("png"))
    word.add_picture(str(tmp_path / "i.png"), width=docx.shared.Pt(100))
    word.save(tmp_path / "w.docx")
    core.word_to_pdf(tmp_path / "w.docx", tmp_path / "w.pdf", engine="interno")
    with pymupdf.open(tmp_path / "w.pdf") as doc:
        caja = pymupdf.Rect(doc[0].get_image_info()[0]["bbox"])
    assert abs(caja.width - 100) < 2 and abs(caja.height - 50) < 2
