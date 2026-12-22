# Procesador PDF

Aplicación de escritorio de código abierto para trabajar con documentos PDF sin enviarlos a
servicios externos: ordenar, optimizar, convertir, editar y proteger. Escrita en Python con
[PyMuPDF](https://pymupdf.readthedocs.io), [PySide6](https://doc.qt.io/qtforpython-6/) y
[pyHanko](https://pyhanko.readthedocs.io). Plataforma principal: Windows.

Todo el procesamiento ocurre en el equipo del usuario. La única conexión a internet es
opcional: el sello de tiempo de la firma digital.

## Funciones

| Grupo | Funciones |
|---|---|
| Ordenar | Unir, dividir (por rangos o en partes iguales), extraer, reordenar arrastrando, girar, eliminar |
| Optimizar | Comprimir con análisis de tamaño, reconocer texto en escaneos (español e inglés), reparar |
| Convertir | PDF a Word, PDF a Excel, Word a PDF, Excel a PDF, imágenes a PDF |
| Editar | Corregir texto directamente en el PDF, marca de agua (texto o imagen), diligenciar formularios, insertar firma manuscrita, deshacer y rehacer |
| Seguridad | Censurar por texto o por zona, proteger con contraseña y permisos, quitar protección, comparar documentos, firma digital PAdES con sello de tiempo, huella de integridad SHA-256 |

Además, todas las funciones se pueden automatizar desde la línea de comandos, con flujos por
lotes en JSON o desde Python (ver [Automatización](#automatización)).

Las conversiones no necesitan programas externos. Para Word a PDF y Excel a PDF, si Microsoft
Office o LibreOffice están instalados la aplicación ofrece usarlos, porque reproducen mejor el
diseño original.

## Instalación

### Ejecutable para Windows

Descargue el archivo `.zip` de la última versión en la sección *Releases* del repositorio,
descomprímalo y abra `ProcesadorPDF.exe`. No necesita Python. En la misma carpeta está
`ProcesadorPDF-cli.exe`, la versión de línea de comandos.

### Desde el código fuente

Requiere Python 3.12 o 3.13 (las versiones verificadas de las dependencias).

```bat
git clone https://github.com/CristianP95/Procesador-PDF.git
cd Procesador-PDF
python -m venv .venv
.venv\Scripts\python -m pip install --require-hashes --no-deps -r requirements.lock
.venv\Scripts\python -m pip install --no-deps -e .
.venv\Scripts\python -m procesador_pdf
```

En Windows también puede usar `ejecutar.bat`, que crea el entorno la primera vez.

`requirements.lock` fija la versión exacta y el hash SHA-256 de cada dependencia, de modo que pip
rechaza cualquier paquete distinto al revisado. La lista es completa y se instala con `--no-deps`
para dejar fuera los paquetes opcionales de PyMuPDF que la aplicación no usa (unos 150 MB,
listados en `requirements-excluir.txt`). `requirements-build.lock` agrega PyInstaller para
construir el ejecutable. Para actualizar las versiones, edite `requirements.in` y regenere el
archivo con el comando indicado en su encabezado.

Para reconocer texto se necesitan los datos de Tesseract: el ejecutable ya los incluye; desde el
código fuente, `construir_exe.bat` los descarga en `tessdata/`, o puede instalar
[Tesseract para Windows](https://github.com/UB-Mannheim/tesseract/wiki) con el idioma español.

## Uso

La guía de la interfaz está en [docs/USO.md](docs/USO.md).

## Automatización

Línea de comandos (en el ejecutable, `ProcesadorPDF-cli.exe`; desde el código,
`python -m procesador_pdf`):

```bat
ProcesadorPDF-cli.exe ayuda
ProcesadorPDF-cli.exe comprimir informe.pdf -o informe_liviano.pdf --nivel alta
ProcesadorPDF-cli.exe a-excel extracto.pdf -o extracto.xlsx
ProcesadorPDF-cli.exe lote ejemplos\flujo.json
```

Desde Python, con el paquete `procesador_pdf.core`, que no depende de la interfaz:

```python
from procesador_pdf import core

core.merge(["a.pdf", "b.pdf"], "unido.pdf")
core.redact("unido.pdf", "censurado.pdf", [r"\d{10}"], regex=True)
core.pdf_to_word("censurado.pdf", "censurado.docx")
core.excel_to_pdf("presupuesto.xlsx", "presupuesto.pdf")
```

Referencia completa de comandos, flujos por lotes y funciones:
[docs/AUTOMATIZACION.md](docs/AUTOMATIZACION.md). Ejemplos: [ejemplos/](ejemplos/).

## Desarrollo

```bat
.venv\Scripts\python -m pip install -e ".[gui,dev]"
.venv\Scripts\python -m pytest
```

Las pruebas de interfaz se ejecutan sin pantalla (`QT_QPA_PLATFORM=offscreen`). La prueba del
sello de tiempo usa internet y solo se ejecuta con `PROCESADOR_PDF_TEST_TSA=1`.

Crear el ejecutable: `construir_exe.bat` (genera `dist\ProcesadorPDF\` y el .zip para distribuir).

```
src/procesador_pdf/
  core/          lógica sin interfaz (compartida por la aplicación y los scripts)
  gui/           interfaz PySide6
  cli.py         línea de comandos
  automatizacion.py  flujos por lotes
  branding.py    nombre, versión, autor y logo
tests/           pruebas (pytest)
docs/            documentación
ejemplos/        scripts de automatización
```

Consulte [CONTRIBUTING.md](CONTRIBUTING.md) para proponer cambios y
[CHANGELOG.md](CHANGELOG.md) para el historial de versiones.

## Licencia

[GNU AGPL-3.0](LICENSE). PyMuPDF se distribuye bajo AGPL, por lo que el proyecto usa la misma
licencia: puede usarlo, estudiarlo, modificarlo y compartirlo; las versiones modificadas que se
distribuyan o se ofrezcan como servicio deben publicar su código con la misma licencia.

Desarrollado por Cristian Pineda.
