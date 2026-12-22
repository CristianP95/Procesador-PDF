# Automatización

Procesador PDF ofrece tres formas de automatizar el trabajo, todas sobre el mismo núcleo que usa la
interfaz gráfica:

1. **Línea de comandos**: cada función de la aplicación es un comando (`procesador-pdf comprimir ...`).
2. **Flujos por lotes**: una lista de pasos en un archivo JSON que se aplica a muchos archivos.
3. **Python**: el paquete `procesador_pdf.core` (funciones) y `procesador_pdf.automatizacion` (flujos).

## Línea de comandos

En el ejecutable de Windows se usa `ProcesadorPDF-cli.exe`, en la misma carpeta que
`ProcesadorPDF.exe`. Desde el código fuente: `python -m procesador_pdf <comando>`; si se instaló
con pip, `procesador-pdf <comando>`.

```bat
ProcesadorPDF-cli.exe ayuda
ProcesadorPDF-cli.exe comprimir informe.pdf -o informe_liviano.pdf --nivel alta
ProcesadorPDF-cli.exe unir enero.pdf febrero.pdf -o trimestre.pdf
ProcesadorPDF-cli.exe censurar acta.pdf -o acta_publica.pdf --texto "\d{10}" --regex
ProcesadorPDF-cli.exe a-word contrato.pdf -o contrato.docx
ProcesadorPDF-cli.exe a-excel extracto.pdf -o extracto.xlsx --modo tablas
ProcesadorPDF-cli.exe a-pdf presupuesto.xlsx -o presupuesto.pdf --motor auto
ProcesadorPDF-cli.exe proteger nomina.pdf -o nomina_protegida.pdf --contrasena-apertura 1234 --no-copiar
ProcesadorPDF-cli.exe firmar carta.pdf -o carta_firmada.pdf --certificado mi.p12 --sello-tiempo
ProcesadorPDF-cli.exe info carta_firmada.pdf --json
```

| Grupo | Comandos |
|---|---|
| Información | `info`, `ayuda`, `motores` |
| Ordenar | `unir`, `dividir`, `extraer`, `ordenar`, `girar`, `eliminar` |
| Optimizar | `comprimir`, `estimar`, `analizar`, `reparar`, `reconocer-texto` (o `ocr`) |
| Convertir | `a-word`, `a-excel`, `a-pdf` (Word o Excel a PDF), `imagenes-a-pdf` |
| Editar | `corregir-texto`, `marca-agua`, `campos`, `llenar`, `llenar-csv`, `insertar-imagen` |
| Seguridad | `buscar`, `censurar`, `proteger`, `desbloquear`, `permisos`, `comparar` |
| Firma e integridad | `firmar`, `verificar-firmas`, `crear-certificado`, `certificar`, `verificar-huella` |
| Automatización | `lote` |

`procesador-pdf <comando> --help` muestra las opciones de cada comando.

- Páginas en base 1: `"1-3,5"`. Zonas en puntos PDF: `x0,y0,x1,y1`; para censurar,
  `PÁGINA:x0,y0,x1,y1`.
- Contraseñas: `--contrasena` para el PDF de entrada, o la variable de entorno
  `PROCESADOR_PDF_CONTRASENA`, para que no quede en el historial de comandos. La contraseña del
  certificado de firma: `--clave-certificado`, la variable `PROCESADOR_PDF_CLAVE_CERTIFICADO` o se
  pregunta en la consola.
- `--json` escribe el resultado como JSON (`{"ok": true, "resultado": ...}`), para leerlo desde
  otros programas.
- Código de salida: 0 correcto, 1 error al procesar, 2 uso incorrecto.

## Flujos por lotes

Un flujo aplica varios pasos, en orden, a cada PDF de entrada. Se describe en un archivo JSON:

```json
{
  "entrada": "recibidos/*.pdf",
  "salida": "listos",
  "sufijo": "_publico",
  "pasos": [
    {"accion": "censurar", "terms": ["\\d{10}"], "regex": true},
    {"accion": "marca-agua", "text": "COPIA", "opacity": 0.2},
    {"accion": "comprimir", "level": "media"},
    {"accion": "proteger", "user_password": "", "allow_copy": false}
  ]
}
```

```bat
ProcesadorPDF-cli.exe lote flujo.json
ProcesadorPDF-cli.exe lote flujo.json --entrada otra_carpeta --salida resultados --sobrescribir
```

- `entrada`: archivos, carpetas (todos sus PDF) o patrones (`*.pdf`, `**/*.pdf`). Las rutas
  relativas se interpretan desde la carpeta del archivo JSON.
- `salida`: carpeta de resultados (cada archivo conserva su nombre más `sufijo`).
- `unir: true`: une todas las entradas en un documento antes de aplicar los pasos.
- Un error en un archivo no detiene los demás; al final se informa el estado de cada uno y el
  código de salida es 1 si alguno falló.

Acciones disponibles (los parámetros son los de la función de `core` indicada):

| Acción | Parámetros |
|---|---|
| `comprimir` | `compress`: `level`, `gray`, `dpi`, `quality`, `strip` |
| `reparar` | — |
| `reconocer-texto` | `ocr`: `language`, `dpi`, `only_without_text`, `keep_original` |
| `girar` | `degrees`, `pages` (`"1-3"`; por defecto todas) |
| `eliminar` / `extraer` | `pages` |
| `ordenar` | `order` (`"3,1,2"`) |
| `marca-agua` | `watermark`: `text` o `image`, `opacity`, `rotation`, `position`, `behind`... |
| `formulario` | `fill_form`: `values`, `flatten` |
| `insertar-imagenes` | `placements`: `[{"page": 1, "rect": [x0, y0, x1, y1], "image": "firma.png"}]` |
| `corregir-texto` | `changes` (`{"texto actual": "texto nuevo"}`), `pages` |
| `censurar` | `terms`, `regex`, `areas` (`{"1": [[x0, y0, x1, y1]]}`), `remove_metadata` |
| `proteger` | `protect`: `user_password`, `owner_password`, `allow_print`, `allow_copy`... |
| `desbloquear` | `password` |
| `firmar` | `sign`: `p12`, `p12_password`, `reason`, `location`, `page`, `new_page`, `timestamp_url`... |
| `certificar` | `certify`: `author`, `note` |
| `a-word` / `a-excel` | `pdf_to_word` / `pdf_to_excel`; producen otro formato y van al final |

Desde Python:

```python
from procesador_pdf.automatizacion import Flujo

flujo = (Flujo()
         .agregar("censurar", terms=[r"\d{10}"], regex=True)
         .agregar("proteger", user_password="clave"))
for r in flujo.ejecutar("recibidos/", "listos/", sufijo="_publico"):
    print(r.entrada.name, "OK" if r.ok else r.error)
```

## Funciones de `procesador_pdf.core`

```python
from procesador_pdf import core
```

## Convenciones

- Las rutas pueden ser `str` o `pathlib.Path`. Las funciones escriben un archivo nuevo en
  `output` y lo devuelven como `Path`; el original no se modifica (salvo que `output` sea la
  misma ruta). Se guarda primero en un archivo temporal, así un error no deja archivos a medias.
- Páginas en texto: base 1 (`"1-3, 5, 8-"`). Páginas en listas de enteros: base 0.
- Coordenadas de zonas: `(x0, y0, x1, y1)` en puntos PDF (1/72 de pulgada), origen arriba a la
  izquierda, sobre la página sin girar.
- `password`: contraseña del documento de entrada, si está protegido.
- Los errores se informan con `core.ProcesadorPdfError` (y sus subclases `PasswordError` y
  `PageRangeError`), con mensajes en español pensados para mostrarse al usuario.

## Ordenar

| Función | Descripción |
|---|---|
| `merge(inputs, output, page_ranges=None, passwords=None)` | Une varios PDF; `page_ranges` permite tomar solo algunas páginas de cada uno. |
| `split(input, output_dir, *, every=None, ranges=None, prefix=None)` | Divide en partes de `every` páginas o por grupos `"1-13; 14-31"`. |
| `extract_pages(input, output, pages)` | Copia las páginas indicadas (`"1-3,7"`) a un PDF nuevo. |
| `reorder(input, output, order)` | Reescribe con las páginas en `order` (base 0). |
| `delete_pages(input, output, pages)` | Elimina páginas (base 0). |
| `rotate_pages(input, output, pages, degrees)` | Gira páginas en múltiplos de 90 grados (`pages=None`: todas). |
| `page_count(path)` | Número de páginas. |

## Optimizar

| Función | Descripción |
|---|---|
| `analyze(input)` | Qué ocupa espacio (imágenes, fuentes, contenido); `.message()` y `.recommendation()`. |
| `compress(input, output, level="media", *, gray, dpi, quality, strip)` | Niveles `"baja"`, `"media"`, `"alta"` o ajuste propio con `dpi` y `quality`. Devuelve un informe con `.before`, `.after` y `.message()`. |
| `estimate_compression(input)` | Tamaño que daría cada nivel, sin modificar nada. |
| `recognize_text(input, output, *, language="spa+eng", dpi=300, only_without_text=True, keep_original=True, progress=None)` | Reconoce el texto de páginas escaneadas (alias de `ocr`). `progress(i, total)` puede devolver `False` para cancelar. |
| `repair(input, output)` | Reconstruye un PDF dañado. |
| `find_tessdata()`, `ocr_languages()` | Ubicación de los datos de Tesseract e idiomas disponibles. |

## Convertir

| Función | Descripción |
|---|---|
| `pdf_to_word(input, output, *, pages=None, progress=None)` | PDF a Word (.docx) editable: texto con estilos, tablas e imágenes. Devuelve un informe (`.path`, `.tables`, `.images`, `.message()`). |
| `pdf_to_excel(input, output, *, pages=None, mode="auto", one_sheet=False, numbers=True)` | Tablas a Excel (.xlsx). `mode`: `"extracto"` (movimientos bancarios clasificados y con resumen), `"tablas"`, `"texto"` (todo el texto en columnas) o `"auto"` (extracto si lo parece; si no, tablas o texto). |
| `word_to_pdf(input, output, *, engine="auto")` | Word a PDF. `engine`: `"office"` (Microsoft Word), `"libreoffice"`, `"interno"` (sin programas externos) o `"auto"` (el primero disponible). |
| `excel_to_pdf(input, output, *, engine="auto", sheets=None)` | Excel (.xlsx, .xlsm, .csv) a PDF; `sheets` elige hojas con el motor integrado. |
| `office_to_pdf(input, output, *, engine="auto")` | Word o Excel a PDF según la extensión. |
| `available_engines(kind)` | Motores disponibles en el equipo para `"word"` o `"excel"`. |
| `images_to_pdf(images, output, *, page_size=None, margin=0)` | Una imagen por página; `page_size` `"A4"`, `"letter"` o igual a la imagen. |

## Editar

| Función | Descripción |
|---|---|
| `watermark(input, output, text=None, *, image=None, pages=None, opacity=0.25, rotation=45, fontsize=None, color="#808080", position="centro", behind=False, scale=0.5)` | Marca de agua de texto o imagen. `position`: `"centro"`, `"mosaico"`, `"arriba"`, `"abajo"`. Devuelve `(ruta, páginas_marcadas)`. |
| `list_fields(input)` | Campos de formulario: nombre, tipo (`texto`, `casilla`, `opción`, `lista`), valor, opciones, página. |
| `fill_form(input, output, values, *, flatten=False, strict=True)` | Diligencia el formulario con `{campo: valor}`; `flatten` deja los datos fijos. |
| `fill_from_csv(template, csv_path, output_dir, *, name_column=None, flatten=False)` | Un PDF diligenciado por fila del CSV (separador `,` o `;` detectado automáticamente). |
| `replace_text(input, output, changes, *, pages=None)` | Cambia textos: `[("texto actual", "texto nuevo"), ...]`. No aplica a páginas escaneadas. Devuelve un informe con `applied` y `warnings`. |
| `list_text(input, pages=None)` | Textos que se pueden corregir: `text`, `page`, `rect`, `font`, `size`. |
| `edit_text(input, output, edits)` | Cambia textos concretos: `[TextEdit(page, rect, old, new), ...]`, con los datos de `list_text`. |
| `insert_images(input, output, placements)` | Inserta imágenes: `[(página_base0, rect, ruta_imagen), ...]`. |

## Seguridad

| Función | Descripción |
|---|---|
| `find_text(input, terms, *, regex=False)` | Zonas donde aparecen los textos, por página. |
| `redact(input, output, terms=(), *, regex=False, areas=None, remove_metadata=True)` | Censura definitiva: borra el contenido bajo las zonas. Devuelve `(ruta, zonas)`. |
| `protect(input, output, user_password, owner_password=None, *, allow_print, allow_copy, allow_modify, allow_annotate)` | Cifrado AES-256. Para aplicar restricciones, la contraseña de permisos debe ser distinta de la de apertura. |
| `generate_password(length=16)` | Contraseña aleatoria fuerte. |
| `permissions(path, password=None)` | Permisos efectivos con esa contraseña. |
| `unlock(input, output, password)` | Quita la protección (requiere la contraseña de permisos). |
| `compare(a, b, *, visual=False)` | Diferencias de texto (y de imagen) por página; `.summary()`. |
| `certify(path, author=None, note=None)` / `verify(path, certificate=None, expected_hash=None)` | Huella SHA-256 guardada en `documento.pdf.sha256.json` y su verificación. |

## Firma digital

| Función | Descripción |
|---|---|
| `create_certificate(output, name, password, *, email=None, organization=None)` | Certificado personal autofirmado (.p12, RSA 3072). |
| `sign(input, output, p12, p12_password, *, reason, location, page=None, rect=None, lock=True, signature_image=None, timestamp_url=None, new_page=False, document_name=None)` | Firma PAdES. Con `page` y sin `rect` busca un espacio libre en la página; `new_page=True` firma en una hoja adicional al final. `timestamp_url` agrega sello de tiempo (p. ej. `core.DEFAULT_TSA`). El resultado se verifica antes de guardarse. |
| `find_signature_area(path, page, size=(220, 70))` | Recuadro libre para el sello en esa página, o `None` si no hay espacio. |
| `verify_signatures(path)` | Estado de cada firma: integridad, cambios posteriores, confianza, huella, sello de tiempo. |
| `export_public_certificate(p12, password, output)` | Exporta el certificado público (.cer) y devuelve su huella. |
| `trust_certificate(cert)`, `untrust_certificate(huella)`, `trusted_certificates()` | Lista de certificados de confianza del equipo. |

## Ejemplo: constancias para un grupo

```python
from pathlib import Path
from procesador_pdf import core

salida = Path("constancias")
pdfs = core.fill_from_csv("plantilla.pdf", "estudiantes.csv", salida, name_column="archivo", flatten=True)
for pdf in pdfs:
    core.watermark(pdf, pdf, "ORIGINAL", position="abajo", rotation=0, opacity=0.3)
    core.sign(pdf, pdf.with_name(pdf.stem + "_firmado.pdf"), "mi_certificado.p12", "Clave-segura1",
              reason="Constancia de participación")
```
