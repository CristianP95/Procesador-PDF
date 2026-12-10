"""``python -m procesador_pdf``: abre la aplicación; con un comando, usa la línea de comandos.

    python -m procesador_pdf                      interfaz gráfica
    python -m procesador_pdf documento.pdf        interfaz gráfica con el documento abierto
    python -m procesador_pdf comprimir a.pdf -o b.pdf   línea de comandos (ver «ayuda»)
"""
import sys


def main() -> int:
    from procesador_pdf import cli
    if len(sys.argv) > 1 and cli.is_command(sys.argv[1]):
        return cli.main(sys.argv[1:])
    from procesador_pdf.gui.app import main as gui_main
    return gui_main()


if __name__ == "__main__":
    raise SystemExit(main())
