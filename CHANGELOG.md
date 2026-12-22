# Historial de versiones

El formato sigue [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/) y el proyecto usa
[versionado semántico](https://semver.org/lang/es/). Mientras la versión sea 0.x la interfaz
de programación (`procesador_pdf.core`) puede cambiar entre versiones.

## [Sin publicar]

### Agregado
- Corregir texto directamente en el PDF (Editar, Corregir texto, o Ctrl+E): clic sobre un número,
  fecha o palabra y escribir el valor nuevo. Conserva la letra, el tamaño, el color y la alineación
  de las cifras en columna. No aplica a páginas escaneadas. También desde la línea de comandos
  (`corregir-texto`), en flujos por lotes y desde Python (`core.replace_text`, `core.edit_text`).
- PDF a Excel reconoce extractos bancarios: una fila por movimiento con fecha, hora, ingresos,
  egresos y saldo como datos de Excel, y una categoría por concepto (consignaciones, comisiones,
  GMF, IVA, retiros, entre otras). El libro incluye un resumen por categoría con fórmulas y una
  comprobación contra el saldo del extracto. Lo que no se puede leer con seguridad queda marcado.
- Opción «Extracto bancario» en la ventana de PDF a Excel y modo `extracto` en la línea de
  comandos, los flujos y `core.pdf_to_excel`. El modo automático lo usa si el documento parece
  un extracto.
- Firma digital: antes de firmar se muestra la página con la firma encima para moverla, cambiarle
  el tamaño o pasar a otra página. Empieza en un espacio libre y avisa si tapa información.
- Firma digital: opción de firmar en una hoja adicional al final del documento, sin tocar las demás
  páginas. En la línea de comandos, `firmar --hoja-adicional`.
- `firmar --pagina N` sin `--zona` busca un espacio libre en esa página (antes la firma quedaba
  invisible). Desde Python, `core.find_signature_area`.

### Cambiado
- Al terminar de firmar se abre el documento en la página donde quedó la firma.
- PDF a Word produce documentos más parecidos al original y más fáciles de editar:
  - encabezados, pies y número de página quedan en su lugar de Word, no mezclados con el texto;
  - los títulos, viñetas y listas numeradas usan los estilos de Word;
  - el texto en dos o tres columnas se conserva en columnas y en orden de lectura;
  - las tablas conservan color de fondo, alineación, ancho de columnas y celdas combinadas; una
    tabla que sigue en otra página queda como una sola, con los títulos repetidos;
  - cada página conserva su tamaño y orientación;
  - se conservan párrafos justificados, subrayados y enlaces, y los gráficos se copian como imagen.

### Corregido
- Extractos bancarios: se usan los grupos con rótulo vertical («Abonos», «Compras», «Cobros del
  banco») para saber si un movimiento es ingreso o egreso y clasificarlo; se entienden los extractos
  que solo marcan los abonos («Cr»), los saldos en contra, los encabezados en inglés y los rótulos
  con el valor a la izquierda, y los totales del final ya no se cuentan como movimientos.
- PDF a Excel dejaba todas las filas en una sola celda cuando la tabla solo tenía líneas entre
  columnas.
- El sello de la firma digital quedaba de lado o fuera de lugar en páginas giradas o recortadas.
- PDF a Word agregaba hojas casi en blanco cuando el texto ocupaba un poco más que la página.
- Las páginas escaneadas con texto reconocido salían repetidas: la imagen y además el texto.
- En PDF a Word, las tablas con líneas solo entre columnas quedaban con todas las filas en una
  sola celda.
- Las páginas giradas repetían el contenido de las tablas en desorden.
- Las imágenes con transparencia podían quedar con fondo negro.
- Un carácter no válido en el PDF impedía crear el documento de Word.
- Word a PDF con el motor integrado cambiaba el tamaño de las imágenes.

## [0.7.0] - 2026-12-10

### Agregado
- Convertir PDF a Word (.docx) y PDF a Excel (.xlsx) sin programas externos: textos con sus
  estilos, tablas e imágenes; en Excel, una hoja por tabla y cifras convertidas a números.
- Convertir Word y Excel a PDF. Usa Microsoft Office o LibreOffice si están instalados (resultado
  más fiel) y, si no, un motor integrado que no necesita otros programas. Los documentos de Word
  o Excel se pueden arrastrar a la ventana.
- Línea de comandos con todas las funciones de la aplicación (`ProcesadorPDF-cli.exe` en el
  ejecutable, `python -m procesador_pdf <comando>` desde el código), con salida JSON opcional.
- Flujos por lotes: una lista de pasos en un archivo JSON que se aplica a muchos archivos
  (`procesador-pdf lote flujo.json`) o desde Python con `procesador_pdf.automatizacion.Flujo`.
- Registro de errores inesperados en `%LOCALAPPDATA%\ProcesadorPDF\errores.log`, con aviso en
  pantalla.

### Cambiado
- Proyecto más liviano: se instalan solo los módulos esenciales de Qt (PySide6-Essentials) y no
  se instalan los paquetes opcionales de PyMuPDF (análisis de diseño con onnxruntime y numpy).
  El ejecutable deja fuera bibliotecas de Qt sin uso (OpenGL por software, QML, red, traducciones
  de otros idiomas) y el modelo de diseño de PyMuPDF. Medido en Linux: entorno de construcción
  de 994 MB a 450 MB, carpeta del ejecutable de 320 MB a 241 MB y archivo .zip de 205 MB a 150 MB,
  ya con las funciones nuevas.
- `ejecutar.bat` y `construir_exe.bat` crean de nuevo el entorno cuando cambian las
  dependencias, para no conservar paquetes que ya no se usan. `construir_exe.bat` genera también
  el .zip para distribuir e informa su tamaño.

### Corregido
- Algunas funciones dejaban de responder después de procesar documentos en varias pestañas, por
  ejemplo el panel de censura: la lista de zonas de una pestaña que no estaba al frente no se
  actualizaba, un error al releer un documento dejaba la pestaña con el documento cerrado y una
  pestaña cerrada antes de terminar de mostrarse provocaba un error. En el ejecutable estos
  errores se perdían sin aviso.
- No se puede iniciar una operación en segundo plano mientras otra sigue en curso.
- Censurar un documento con restricciones explica por qué no se abre el panel.

## [0.6.1] - 2026-11-30

### Seguridad
- Las copias temporales de los documentos (versiones para deshacer y copias con cambios sin
  guardar, que pueden contener información aún sin censurar) se guardan en una carpeta por
  pestaña y se borran al cerrar la pestaña, al cerrar la aplicación y al terminar el proceso.
  Al iniciar se borran las carpetas de sesiones anteriores que no se cerraron bien.
- El sello de tiempo usa por defecto `https://timestamp.digicert.com`. La ventana de firma
  advierte si la dirección del servidor de sellado usa `http://` sin cifrar.
- La búsqueda con expresiones regulares para censurar se ejecuta en segundo plano, con límite
  de tiempo por página y opción de cancelar: un patrón con retroceso catastrófico ya no congela
  la ventana (ReDoS). Se usa el módulo `regex`, que admite tiempo límite.
- Los certificados dañados en la carpeta de confianza se registran en el log, se informan en
  la verificación de firmas y se muestran en «Certificados de confianza», donde se pueden quitar.
- `construir_exe.bat` descarga los datos de OCR de una versión fija de tessdata_fast y comprueba
  su SHA-256; si no coincide, borra el archivo y detiene la construcción.
- `ejecutar.bat` y `construir_exe.bat` activan `NoDefaultCurrentDirectoryInExePath` antes de
  buscar Python, para no ejecutar programas de la carpeta actual con ese nombre.
- Dependencias fijadas con versión exacta y hash SHA-256 en `requirements.lock` (aplicación) y
  `requirements-build.lock` (ejecutable); los scripts instalan con `pip --require-hashes`.

## [0.6.0] - 2026-11-25

### Agregado
- Ventana «Acerca de» (menú Ayuda) con logo, versión, autor, licencia, componentes usados
  e historial de versiones.
- Icono de la aplicación en la ventana, la barra de tareas y el ejecutable; logo del autor
  en «Acerca de».
- En la vista previa, la rueda del ratón pasa a la página siguiente o anterior al llegar al
  borde de la página; Re Pág / Av Pág también cambian de página.
- Documentación para publicación: guía de uso, guía de automatización y guía de contribución.

### Cambiado
- La aplicación pasa a llamarse Procesador PDF; el paquete de Python es `procesador_pdf`
  (antes `pdftaller`) y el ejecutable `ProcesadorPDF.exe`.
- LICENSE contiene el texto completo de la GNU AGPL-3.0.

## [0.5.0] - 2026-11-22

### Agregado
- Marca de agua de texto o imagen: centro, mosaico, arriba o abajo; color, tamaño, giro,
  opacidad, detrás del contenido y rango de páginas, con vista previa.
- Diligenciar formularios: texto, casillas, listas y grupos de opciones; aplanar; lote desde
  CSV (`core.fill_from_csv`).
- Pantalla de inicio con las acciones más usadas.

### Cambiado
- «OCR» pasa a llamarse «Reconocer texto» en la interfaz (`core.recognize_text` como alias).
- Menús simplificados: seis menús cortos con submenús para lo poco frecuente; la barra queda
  con Abrir, Guardar, Deshacer, Rehacer y un botón por grupo.

## [0.4.0] - 2026-11-20

### Agregado
- Panel único de censura (texto y zonas), lista de zonas marcadas y vista del resultado final.
- Deshacer y rehacer en la barra, también después de guardar.
- Firma digital: sello de tiempo RFC 3161, lista de certificados de confianza, exportar
  certificado público, imagen de firma manuscrita, autoverificación y verificación detallada.
- Análisis de tamaño, compresión personalizada y estimación de tamaño por nivel.
- Operaciones largas en segundo plano con progreso y cancelación.

### Cambiado
- El reconocimiento de texto conserva la página original y agrega texto invisible.
- Proteger permite restricciones sin contraseña de apertura; la contraseña de permisos puede
  generarse automáticamente.

### Corregido
- Arrastrar páginas hacia posiciones anteriores las enviaba al final.
- Con una sola contraseña, las restricciones de un PDF protegido no tenían efecto.

## [0.3.0] - 2026-11-20

### Agregado
- Comprimir (baja, media, alta), reparar y reconocer texto con Tesseract.
- Firma digital con certificado .p12/.pfx (PAdES) y verificación.
- Contraseña de apertura opcional y contraseña de permisos separada.
- Deshacer y rehacer cambios de páginas.
- Ejecutable para Windows con los idiomas español e inglés incluidos.

## [0.2.0] - 2026-11-20

### Agregado
- Vista previa de página con zoom y menú contextual sobre las miniaturas.
- Dividir con vista previa de los archivos que se crearán.
- Censurar por zona dibujada sobre la página.
- Certificar y verificar integridad con huella SHA-256.
- Insertar firma desde imagen e imágenes a PDF.

## [0.1.0] - 2026-11-20

### Agregado
- Primera versión: núcleo separado de la interfaz (`core`) e interfaz gráfica PySide6 con una
  pestaña por documento.
- Ordenar: unir, dividir, reordenar, rotar, eliminar y extraer páginas.
- Seguridad: proteger con AES-256, desbloquear, comparar y censurar texto.
- Scripts para ejecutar y construir el ejecutable en Windows.
