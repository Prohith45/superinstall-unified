"""Manager adapter connecting core.archive_installer to SuperInstall's BaseManager interface."""
from __future__ import annotations

import os
from pathlib import Path

from core.archive_installer import (
    SUPPORTED_ARCHIVE_EXTENSIONS,
    get_installed_archive_app,
    install_archive,
    list_installed_archive_apps,
    uninstall_archive_app,
)
from .base import BaseManager


class ArchiveManager(BaseManager):
    """Handles .tar.gz, .tar.xz, .tgz, .zip, and other supported app archives."""

    def __init__(self, comunicador, lang):
        super().__init__(comunicador, lang)
        self.last_error: str = ""

    @staticmethod
    def is_supported_path(ruta_archivo: str) -> bool:
        lower = ruta_archivo.lower()
        return any(lower.endswith(ext) for ext in SUPPORTED_ARCHIVE_EXTENSIONS)

    def obtener_datos(self, ruta_archivo):
        nombre = os.path.basename(ruta_archivo)
        peso = self.obtener_tamano_archivo(ruta_archivo)
        txt_tipo = self.lang.get("type_archive", "Archive")
        txt_estado = self.lang.get("ready_to_install", "ready to install")
        return nombre, f"{txt_tipo} • {peso} • {txt_estado}"

    def buscar_icono(self, ruta_archivo):
        self.comunicador.icono_listo.emit("")

    def instalar(self, ruta_archivo):
        self.last_error = ""
        try:
            def _on_progress(fraction: float, _msg: str) -> None:
                self.comunicador.progreso_actualizado.emit(int(max(0, min(100, fraction * 100))))

            install_archive(ruta_archivo, progress_callback=_on_progress)
            self.comunicador.instalacion_completada.emit(True, "install_success")
        except Exception as exc:
            self.last_error = str(exc)
            self.comunicador.instalacion_completada.emit(False, str(exc))

    def desinstalar(self, app_id):
        ok, msg = uninstall_archive_app(app_id)
        if not ok:
            self.last_error = msg
        return ok

    def esta_instalado(self, ruta_archivo):
        stem = os.path.basename(ruta_archivo).split(".")[0]
        return get_installed_archive_app(stem) is not None

    def listar_instalados(self):
        apps = []
        for record in list_installed_archive_apps():
            apps.append(
                {
                    "nombre": record.name,
                    "id": record.id,
                    "icono": record.icon_path or "application-x-executable",
                    "desktop_file": str(Path(record.desktop_file).resolve()) if record.desktop_file else "",
                    "version": record.version,
                }
            )
        return apps
