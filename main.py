import argparse
import os
import sys
import urllib.parse
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from gui.main_window import InstaladorPro


def resolve_cli_target(raw_arg: str) -> str:
    """Resolves a local file path or file:// URI passed from a file manager or shell."""
    raw = raw_arg.strip()
    if raw.startswith("file://"):
        parsed = urllib.parse.urlparse(raw)
        raw = urllib.parse.unquote(parsed.path)
    return str(Path(raw).expanduser().resolve())


def parse_args(argv: list[str]) -> tuple[str | None, list[str]]:
    """Parses optional file target while preserving Qt command-line flags."""
    parser = argparse.ArgumentParser(
        prog="superinstall",
        description="Universal Linux Package & Archive Installer.",
    )
    parser.add_argument(
        "file",
        nargs="?",
        help="Optional package or archive file path (.deb, .AppImage, .flatpak, .snap, .tar.gz, .tar.xz, .tgz, .zip)",
    )
    args, qt_args = parser.parse_known_args(argv)
    target = resolve_cli_target(args.file) if args.file else None
    return target, qt_args


def main():
    """Punto de entrada principal de la aplicación."""
    target_file, qt_args = parse_args(sys.argv[1:])

    # 1. Crear la instancia de la aplicación
    app = QApplication([sys.argv[0], *qt_args])

    # 2. Configurar el nombre de la organización y la app (útil para el sistema)
    app.setApplicationName("SuperInstall")
    app.setOrganizationName("GonzaRoman")
    app.setDesktopFileName("superinstall")

    # 3. Crear y mostrar la ventana principal
    window = InstaladorPro()
    window.show()

    # 4. Si se recibió un archivo por CLI / "Open With", iniciar el flujo automáticamente
    if target_file:
        def _open_cli_target():
            if os.path.isfile(target_file):
                window.preparar_archivo(target_file)
            else:
                QMessageBox.warning(
                    window,
                    window.lang.get("window_title", "SuperInstall"),
                    f"File not found:\n{target_file}",
                )

        QTimer.singleShot(0, _open_cli_target)

    # 5. Ejecutar el bucle de eventos
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
