# -*- mode: python ; coding: utf-8 -*-
# Uso: pyinstaller --noconfirm --clean ProcesadorPDF.spec
# Genera dist\ProcesadorPDF\ con dos programas que comparten las mismas bibliotecas:
#   ProcesadorPDF.exe      interfaz gráfica (sin consola)
#   ProcesadorPDF-cli.exe  línea de comandos (con consola)
import os
import re

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

# Módulos de Python que no se usan. Los de PyMuPDF (pymupdf4llm, pymupdf_layout, onnxruntime,
# numpy, networkx) son opcionales y ocupan más de 100 MB si quedan instalados.
excluir = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtQuickWidgets",
    "PySide6.QtMultimedia", "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtNetwork",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtBluetooth", "PySide6.QtSql", "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets", "PySide6.QtSvg", "PySide6.QtSvgWidgets", "PySide6.QtXml", "PySide6.QtDBus",
    "PySide6.QtDesigner", "PySide6.QtUiTools", "PySide6.QtHelp", "PySide6.QtConcurrent", "PySide6.QtTest",
    "tkinter", "pytest", "pymupdf4llm", "pymupdf_layout", "pymupdf.layout", "onnxruntime", "numpy", "networkx",
    "IPython", "matplotlib", "PIL", "pandas", "scipy",
]

# Archivos que PyInstaller copia aunque la aplicación no los necesite:
# - Bibliotecas de Qt de módulos no usados. opengl32sw.dll (OpenGL por software, unos 20 MB)
#   solo hace falta para QML/OpenGL.
# - Dentro de PyMuPDF: el modelo de análisis de diseño (pymupdf/layout, unos 50 MB, requiere
#   onnxruntime), pymupdf4llm y los archivos de desarrollo de MuPDF (cabeceras y .lib).
_sobrantes = re.compile(
    r"(opengl32sw\.dll|d3dcompiler_\d+\.dll|(lib)?Qt6(Quick|Qml|QmlModels|QmlMeta|QmlWorkerScript|Pdf|Network|"
    r"OpenGL|OpenGLWidgets|VirtualKeyboard|Svg|Xml|Designer|Multimedia|WebEngine\w*|Charts|3D\w*|Sql|"
    r"Test|Concurrent|Positioning|SerialPort|Sensors|Bluetooth|Nfc|WebSockets|WebChannel|ShaderTools|"
    r"Wayland\w*|EglFS\w*)\w*\.(dll|so[.\d]*)$"
    r"|[\\/]plugins[\\/](platforminputcontexts|tls|networkinformation|generic|qmltooling|sqldrivers|"
    r"multimedia|position|sensors|webview|egldeviceintegrations|xcbglintegrations|wayland\w*|"
    r"iconengines)[\\/]"
    r"|[\\/]plugins[\\/]imageformats[\\/](lib)?q(pdf|svg|tga|tiff|wbmp|webp|icns)\w*\.(dll|so)$"
    r"|(^|[\\/])pymupdf[\\/](layout|mupdf-devel)[\\/]|(^|[\\/])pymupdf4llm[\\/])",
    re.IGNORECASE)


def _filtrar(toc):
    return [e for e in toc if not _sobrantes.search(e[0]) and not _sobrantes.search(e[1])]


def _filtrar_datos(toc):
    """Traducciones de Qt: solo español (las demás ocupan unos 20 MB)."""
    out = []
    for dest, src, kind in toc:
        d = dest.replace("\\", "/")
        if "/translations/" in d and d.endswith(".qm") and not re.search(r"_es\.qm$", d):
            continue
        out.append((dest, src, kind))
    return out


# Datos de OCR (Tesseract): construir_exe.bat los descarga en .\tessdata
datas = [("tessdata", "tessdata")] if os.path.isdir("tessdata") else []
datas += collect_data_files("pyhanko")
datas += collect_data_files("docx")          # plantilla de documento de Word
# Versiones de los componentes que muestra "Acerca de"
for dist in ("pymupdf", "pyhanko", "cryptography", "python-docx", "openpyxl", "mammoth"):
    try:
        datas += copy_metadata(dist)
    except Exception:
        pass
# Logo, icono e historial de versiones (ventana "Acerca de")
datas += [("src/procesador_pdf/gui/assets", "procesador_pdf/gui/assets"), ("CHANGELOG.md", "procesador_pdf/gui/assets")]

ocultos = ["regex"] + collect_submodules("pyhanko") + collect_submodules("pyhanko_certvalidator")

a = Analysis(["lanzador.py"], pathex=["src"], datas=datas, hiddenimports=ocultos, excludes=excluir,
             noarchive=False)
b = Analysis(["lanzador_cli.py"], pathex=["src"], datas=datas, hiddenimports=ocultos,
             excludes=excluir + ["PySide6", "shiboken6"], noarchive=False)

a.binaries = _filtrar(a.binaries)
a.datas = _filtrar_datos(_filtrar(a.datas))
b.binaries = _filtrar(b.binaries)
b.datas = _filtrar_datos(_filtrar(b.datas))

pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="ProcesadorPDF",
    console=False,          # sin ventana negra de CMD
    icon="src/procesador_pdf/gui/assets/app.ico",
    upx=False,              # UPX daña DLL de Qt y genera falsos positivos de antivirus
)
pyz_cli = PYZ(b.pure)
exe_cli = EXE(
    pyz_cli, b.scripts, [],
    exclude_binaries=True,
    name="ProcesadorPDF-cli",
    console=True,
    icon="src/procesador_pdf/gui/assets/app.ico",
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, exe_cli, b.binaries, b.datas, name="ProcesadorPDF", upx=False)
