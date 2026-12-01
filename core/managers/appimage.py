import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from .base import BaseManager


class AppImageManager(BaseManager):
    def __init__(self, comunicador, lang):
        super().__init__(comunicador, lang)
        self.ruta_icono_extraido = ""

    @staticmethod
    def _clean_slug(name: str) -> str:
        slug = re.sub(r"[^a-zA-Z0-9-_]+", "-", name.lower()).strip("-")
        return slug or "appimage-app"

    @staticmethod
    def _get_paths(home_dir=None):
        home = Path(home_dir).expanduser().resolve() if home_dir else Path.home().resolve()
        return {
            "dest_bin": home / "Applications",
            "dest_apps": home / ".local" / "share" / "applications",
            "dest_icons": home / ".local" / "share" / "icons" / "superinstall",
            "hicolor_dir": home / ".local" / "share" / "icons" / "hicolor",
        }

    @staticmethod
    def _detect_icon_extension(file_path: str) -> str:
        ext = os.path.splitext(file_path)[1].lower()
        if ext in (".png", ".svg", ".xpm", ".ico"):
            return ext
        try:
            with open(file_path, "rb") as f:
                header = f.read(256)
            if header.startswith(b"\x89PNG\r\n\x1a\n"):
                return ".png"
            stripped = header.lstrip()
            if stripped.startswith(b"<svg") or b"<svg" in header.lower():
                return ".svg"
        except OSError:
            pass
        return ""

    @classmethod
    def _resolve_valid_icon(cls, root_extract: str, candidate_path: str) -> tuple[str, str] | None:
        """Resolves symlinks safely inside root_extract; never accepts dangling symlinks."""
        try:
            root_real = os.path.realpath(root_extract)
            resolved = os.path.realpath(candidate_path)
            if os.path.commonpath([root_real, resolved]) != root_real:
                return None
            if not os.path.isfile(resolved) or os.path.getsize(resolved) <= 0:
                return None
            ext = cls._detect_icon_extension(resolved)
            if not ext:
                return None
            return resolved, ext
        except OSError:
            return None

    @staticmethod
    def _refresh_desktop_caches(dest_apps: Path, hicolor_dir: Path) -> None:
        try:
            if shutil.which("update-desktop-database") and dest_apps.is_dir():
                subprocess.run(
                    ["update-desktop-database", str(dest_apps)],
                    check=False,
                    capture_output=True,
                )
            if shutil.which("gtk-update-icon-cache") and hicolor_dir.is_dir():
                subprocess.run(
                    ["gtk-update-icon-cache", "-q", "-t", str(hicolor_dir)],
                    check=False,
                    capture_output=True,
                )
        except Exception:
            pass

    def obtener_datos(self, ruta_archivo):
        nombre = os.path.basename(ruta_archivo).replace(".AppImage", "").split("-")[0]
        peso = self.obtener_tamano_archivo(ruta_archivo)

        txt_tipo = self.lang.get("type_appimage", "AppImage")
        txt_estado = self.lang.get("ready_to_install", "ready to install")

        return nombre.capitalize(), f"{txt_tipo} • {peso} • {txt_estado}"

    def _extract_icon_to_preview(self, ruta_appimage: str) -> str:
        """Extracts and resolves the best icon from an AppImage, handling symlinked .DirIcon."""
        ruta_temp = tempfile.mkdtemp(prefix="superinstall_appdir_")
        root_extract = os.path.join(ruta_temp, "squashfs-root")

        try:
            os.chmod(ruta_appimage, 0o755)

            # 1. Try extracting .DirIcon first; if it's a symlink, extract its target too.
            try:
                subprocess.run(
                    [ruta_appimage, "--appimage-extract", ".DirIcon"],
                    cwd=ruta_temp,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            except Exception:
                pass

            diricon = os.path.join(root_extract, ".DirIcon")
            if os.path.islink(diricon) and not os.path.exists(diricon):
                try:
                    raw_target = os.readlink(diricon)
                    rel_target = os.path.normpath(raw_target).lstrip("./")
                    if rel_target and not rel_target.startswith(".."):
                        subprocess.run(
                            [ruta_appimage, "--appimage-extract", rel_target],
                            cwd=ruta_temp,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5,
                        )
                except Exception:
                    pass

            resolved = self._buscar_mejor_icono(root_extract) if os.path.isdir(root_extract) else None

            # 2. Try targeted icon patterns if .DirIcon did not resolve cleanly.
            if not resolved:
                for pattern in ("*.png", "*.svg", "usr/share/icons/*", "usr/share/pixmaps/*"):
                    try:
                        subprocess.run(
                            [ruta_appimage, "--appimage-extract", pattern],
                            cwd=ruta_temp,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5,
                        )
                    except Exception:
                        continue
                    if os.path.isdir(root_extract):
                        resolved = self._buscar_mejor_icono(root_extract)
                        if resolved:
                            break

            # 3. Full extraction fallback when icon lives in deep theme subdirectories.
            if not resolved:
                try:
                    subprocess.run(
                        [ruta_appimage, "--appimage-extract"],
                        cwd=ruta_temp,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=15,
                    )
                except Exception:
                    return ""
                if os.path.isdir(root_extract):
                    resolved = self._buscar_mejor_icono(root_extract)

            if not resolved:
                return ""

            resolved_path, ext = resolved
            base_slug = self._clean_slug(os.path.basename(ruta_appimage).replace(".AppImage", ""))
            ruta_preview = os.path.join(tempfile.gettempdir(), f"superinstall_appimage_{base_slug}{ext}")
            shutil.copy2(resolved_path, ruta_preview)
            os.chmod(ruta_preview, 0o644)
            self.ruta_icono_extraido = ruta_preview
            return ruta_preview
        except Exception:
            return ""
        finally:
            shutil.rmtree(ruta_temp, ignore_errors=True)

    def buscar_icono(self, ruta_appimage):
        self.ruta_icono_extraido = ""
        ruta_preview = self._extract_icon_to_preview(ruta_appimage)
        if ruta_preview:
            self.comunicador.icono_listo.emit(ruta_preview)

    def _buscar_mejor_icono(self, root_extract: str) -> tuple[str, str] | None:
        """Selects the highest-quality non-dangling icon inside an extracted squashfs-root."""
        rutas_prioritarias = [
            ".DirIcon",
            "usr/share/icons/hicolor/scalable/apps",
            "usr/share/icons/hicolor/512x512/apps",
            "usr/share/icons/hicolor/256x256/apps",
            "usr/share/icons/hicolor/128x128/apps",
            "usr/share/pixmaps",
            ".",
        ]

        for ruta_rel in rutas_prioritarias:
            ruta_busqueda = os.path.join(root_extract, ruta_rel)
            if not os.path.lexists(ruta_busqueda):
                continue

            if ruta_rel == ".DirIcon":
                resolved = self._resolve_valid_icon(root_extract, ruta_busqueda)
                if resolved:
                    return resolved
                continue

            if not os.path.isdir(ruta_busqueda):
                continue

            candidates: list[tuple[int, str, str]] = []
            try:
                for fname in os.listdir(ruta_busqueda):
                    fpath = os.path.join(ruta_busqueda, fname)
                    res = self._resolve_valid_icon(root_extract, fpath)
                    if not res:
                        continue
                    real_p, ext = res
                    score = os.path.getsize(real_p) + (1_000_000 if ext == ".svg" else 0)
                    candidates.append((score, real_p, ext))
            except OSError:
                continue

            if candidates:
                candidates.sort(reverse=True)
                _, best_p, best_ext = candidates[0]
                return best_p, best_ext

        walk_candidates: list[tuple[int, str, str]] = []
        for root, dirs, files in os.walk(root_extract):
            rel = os.path.relpath(root, root_extract)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            if depth > 6:
                dirs[:] = []
                continue
            for f in files:
                fpath = os.path.join(root, f)
                res = self._resolve_valid_icon(root_extract, fpath)
                if not res:
                    continue
                real_p, ext = res
                score = os.path.getsize(real_p) + (1_000_000 if ext == ".svg" else 0)
                walk_candidates.append((score, real_p, ext))

        if walk_candidates:
            walk_candidates.sort(reverse=True)
            _, best_p, best_ext = walk_candidates[0]
            return best_p, best_ext
        return None

    def instalar(self, ruta_archivo, home_dir=None):
        """Installs AppImage, copies resolved icon into ~/.local/share/icons/superinstall/, and refreshes desktop caches."""
        paths = self._get_paths(home_dir)
        dest_bin = paths["dest_bin"]
        dest_apps = paths["dest_apps"]
        dest_icons = paths["dest_icons"]
        hicolor_dir = paths["hicolor_dir"]
        for d in (dest_bin, dest_apps, dest_icons):
            d.mkdir(parents=True, exist_ok=True)

        nombre_app = os.path.basename(ruta_archivo).replace(".AppImage", "").split("-")[0].capitalize()
        app_slug = self._clean_slug(nombre_app)
        ruta_ejecutable = dest_bin / os.path.basename(ruta_archivo)

        try:
            shutil.copy2(ruta_archivo, ruta_ejecutable)
            os.chmod(ruta_ejecutable, 0o755)

            if not self.ruta_icono_extraido or not os.path.isfile(self.ruta_icono_extraido):
                self._extract_icon_to_preview(ruta_archivo)

            ruta_icon_final = "system-run"
            if self.ruta_icono_extraido and os.path.isfile(self.ruta_icono_extraido):
                ext = self._detect_icon_extension(self.ruta_icono_extraido) or os.path.splitext(self.ruta_icono_extraido)[1] or ".png"
                icon_dest = dest_icons / f"{app_slug}{ext}"
                shutil.copy2(os.path.realpath(self.ruta_icono_extraido), icon_dest)
                os.chmod(icon_dest, 0o644)
                if icon_dest.is_file():
                    ruta_icon_final = str(icon_dest)

            desktop_path = dest_apps / f"{app_slug}.desktop"
            with open(desktop_path, "w", encoding="utf-8") as f:
                f.write(
                    "[Desktop Entry]\n"
                    "Version=1.0\n"
                    "Type=Application\n"
                    f"Name={nombre_app}\n"
                    f'Exec="{ruta_ejecutable}" %U\n'
                    f"Icon={ruta_icon_final}\n"
                    "Terminal=false\n"
                    "StartupNotify=true\n"
                    "Categories=Utility;\n"
                )
            os.chmod(desktop_path, 0o644)

            self._refresh_desktop_caches(dest_apps, hicolor_dir)
            self.comunicador.instalacion_completada.emit(True, "install_success")
        except Exception:
            self.comunicador.instalacion_completada.emit(False, "install_error")

    def desinstalar(self, ruta_desktop):
        """Removes AppImage executable, icon, and .desktop entry, then refreshes desktop caches."""
        try:
            rb, ri = "", ""
            with open(ruta_desktop, "r", encoding="utf-8", errors="ignore") as f:
                for l in f:
                    if l.startswith("Exec="):
                        val = l.split("=", 1)[1].strip()
                        if val.startswith('"') and '"' in val[1:]:
                            rb = val[1:val.index('"', 1)]
                        else:
                            rb = val.split()[0]
                    elif l.startswith("Icon="):
                        ri = l.split("=", 1)[1].strip()
            if rb and os.path.exists(rb) and "Applications" in rb:
                os.remove(rb)
            if ri and os.path.exists(ri) and ".local" in ri:
                os.remove(ri)
            if os.path.exists(ruta_desktop):
                os.remove(ruta_desktop)

            desktop_dir = Path(ruta_desktop).parent
            hicolor_dir = desktop_dir.parent / "icons" / "hicolor"
            self._refresh_desktop_caches(desktop_dir, hicolor_dir)
            return True
        except Exception:
            return False

    def esta_instalado(self, ruta_archivo):
        dest_bin = os.path.expanduser("~/Applications")
        ruta_ejecutable = os.path.join(dest_bin, os.path.basename(ruta_archivo))
        return os.path.exists(ruta_ejecutable)
