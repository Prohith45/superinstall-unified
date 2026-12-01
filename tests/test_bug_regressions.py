"""Regression tests for AppImage symlink .DirIcon extraction and archive .desktop launching."""
from __future__ import annotations

import configparser
import os
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.archive_installer import (  # noqa: E402
    detect_app,
    extract_archive_safely,
    install_archive,
    uninstall_archive_app,
)
from core.managers.appimage import AppImageManager  # noqa: E402
from utils.signals import Comunicador  # noqa: E402


def _make_png(path: Path, width: int = 128, height: int = 128) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress((b"\x00" + (b"\x20\x90\xff" * width)) * height)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b""))


def _compile_c(src_code: str, out_bin: Path) -> None:
    out_bin.parent.mkdir(parents=True, exist_ok=True)
    src = out_bin.with_suffix(".c")
    src.write_text(src_code, encoding="utf-8")
    res = subprocess.run(["gcc", str(src), "-o", str(out_bin)], capture_output=True, text=True)
    src.unlink(missing_ok=True)
    if res.returncode != 0:
        raise RuntimeError(f"gcc failed: {res.stderr}")


class BugRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="si_regressions_"))
        self.fake_home = self.tmp / "home"
        self.fake_home.mkdir(parents=True, exist_ok=True)
        self.work = self.tmp / "work"
        self.work.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_appimage_symlink_diricon_extracted_permanently(self) -> None:
        # Prepare a real PNG payload stored separately that the mock AppImage extracts on demand.
        payload_dir = self.work / "appimage_payload"
        real_icon = payload_dir / "usr" / "share" / "icons" / "hicolor" / "256x256" / "apps" / "bionic.png"
        _make_png(real_icon, width=256, height=256)

        mock_appimage = self.work / "Bionic-1.2.0-x86_64.AppImage"
        mock_appimage.write_text(
            "#!/usr/bin/env python3\n"
            "import os, shutil, sys\n"
            f"PAYLOAD = {str(payload_dir)!r}\n"
            "if len(sys.argv) >= 2 and sys.argv[1] == '--appimage-extract':\n"
            "    root = os.path.join(os.getcwd(), 'squashfs-root')\n"
            "    os.makedirs(root, exist_ok=True)\n"
            "    pattern = sys.argv[2] if len(sys.argv) >= 3 else None\n"
            "    if pattern == '.DirIcon':\n"
            "        link_path = os.path.join(root, '.DirIcon')\n"
            "        if not os.path.lexists(link_path):\n"
            "            os.symlink('usr/share/icons/hicolor/256x256/apps/bionic.png', link_path)\n"
            "    elif pattern is None or 'bionic.png' in pattern or 'usr/share/icons' in pattern:\n"
            "        dst = os.path.join(root, 'usr/share/icons/hicolor/256x256/apps/bionic.png')\n"
            "        os.makedirs(os.path.dirname(dst), exist_ok=True)\n"
            "        shutil.copy2(os.path.join(PAYLOAD, 'usr/share/icons/hicolor/256x256/apps/bionic.png'), dst)\n"
            "        link_path = os.path.join(root, '.DirIcon')\n"
            "        if not os.path.lexists(link_path):\n"
            "            os.symlink('usr/share/icons/hicolor/256x256/apps/bionic.png', link_path)\n",
            encoding="utf-8",
        )
        mock_appimage.chmod(0o755)

        comm = Comunicador()
        emitted_icons: list[str] = []
        completed: list[tuple[bool, str]] = []
        comm.icono_listo.connect(emitted_icons.append)
        comm.instalacion_completada.connect(lambda ok, msg: completed.append((ok, msg)))

        mgr = AppImageManager(comm, {})
        mgr.buscar_icono(str(mock_appimage))

        self.assertEqual(len(emitted_icons), 1)
        preview = Path(emitted_icons[0])
        self.assertTrue(preview.is_file())
        self.assertFalse(preview.is_symlink())
        self.assertEqual(preview.suffix, ".png")
        self.assertTrue(preview.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

        mgr.instalar(str(mock_appimage), home_dir=self.fake_home)
        self.assertEqual(completed, [(True, "install_success")])

        perm_icon = self.fake_home / ".local" / "share" / "icons" / "superinstall" / "bionic.png"
        desktop_file = self.fake_home / ".local" / "share" / "applications" / "bionic.desktop"
        self.assertTrue(perm_icon.is_file())
        self.assertFalse(perm_icon.is_symlink())
        self.assertTrue(perm_icon.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertTrue(desktop_file.is_file())

        parser = configparser.ConfigParser(interpolation=None)
        parser.read(desktop_file, encoding="utf-8")
        self.assertEqual(parser["Desktop Entry"]["Icon"], str(perm_icon))
        self.assertTrue(parser["Desktop Entry"]["Exec"].startswith('"'))

        # Verify uninstall cleans up permanent icon, AppImage, and .desktop entry.
        self.assertTrue(mgr.desinstalar(str(desktop_file)))
        self.assertFalse(perm_icon.exists())
        self.assertFalse(desktop_file.exists())

    def test_zip_app_desktop_path_cwd_bundled_chmod_and_helper_penalty(self) -> None:
        # Build a binary that requires BOTH CWD == its own directory (reads ./data/greeting.txt)
        # AND an executable bundled helper binary (./helper-worker) stored without +x in the zip.
        bin_dir = self.work / "zip_src" / "MyZipApp" / "bin"
        helper_bin = bin_dir / "helper-worker"
        _compile_c(
            '#include <stdio.h>\nint main(void){printf("worker-ok");return 0;}\n',
            helper_bin,
        )
        main_bin = bin_dir / "myzipapp"
        _compile_c(
            '#include <stdio.h>\n'
            '#include <stdlib.h>\n'
            'int main(void) {\n'
            '    FILE *f = fopen("data/greeting.txt", "r");\n'
            '    if (!f) { perror("fopen"); return 2; }\n'
            '    char buf[64] = {0};\n'
            '    fgets(buf, sizeof(buf), f);\n'
            '    fclose(f);\n'
            '    int rc = system("./helper-worker");\n'
            '    if (rc != 0) return 3;\n'
            '    printf(":%s", buf);\n'
            '    return 0;\n'
            '}\n',
            main_bin,
        )
        data_file = bin_dir / "data" / "greeting.txt"
        data_file.parent.mkdir(parents=True, exist_ok=True)
        data_file.write_text("cwd-ok", encoding="utf-8")

        root_dir = self.work / "zip_src" / "MyZipApp"
        for script_name in ("install.sh", "setup.sh", "uninstall.sh", "updater.sh"):
            sp = root_dir / script_name
            sp.write_text("#!/bin/sh\necho script\n", encoding="utf-8")

        # Package as a .zip WITHOUT Unix permissions (external_attr=0, like GitHub/Windows zips).
        zip_path = self.work / "myzipapp-1.0.0.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            for item in sorted(root_dir.rglob("*")):
                if item.is_file():
                    info = zipfile.ZipInfo(str(item.relative_to(root_dir.parent)))
                    info.external_attr = 0
                    zf.writestr(info, item.read_bytes())

        stage = self.tmp / "stage_zip"
        extract_archive_safely(zip_path, stage)
        detected = detect_app(stage, source_archive_name=zip_path.name)
        cand_names = [c.name for c in detected.candidates_exec]
        self.assertNotIn("uninstall.sh", cand_names)
        self.assertEqual(cand_names[0], "myzipapp")
        for penalized in ("install.sh", "setup.sh", "updater.sh"):
            if penalized in cand_names:
                self.assertGreater(
                    detected.candidates_exec[0].score,
                    next(c.score for c in detected.candidates_exec if c.name == penalized),
                )

        record = install_archive(zip_path, home_dir=self.fake_home)
        desktop_file = Path(record.desktop_file)
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(desktop_file, encoding="utf-8")
        entry = parser["Desktop Entry"]

        expected_cwd = str(Path(record.install_dir) / "bin")
        self.assertEqual(entry["Path"], expected_cwd)
        self.assertTrue(entry["Exec"].startswith(f'"{record.symlink_path}"'))
        self.assertTrue(os.access(Path(record.install_dir) / "bin" / "helper-worker", os.X_OK))

        # Launch exactly as Ubuntu's desktop menu does: using Exec command + Path working directory.
        cmd_tokens = [tok for tok in shlex.split(entry["Exec"]) if tok != "%U"]
        run_res = subprocess.run(cmd_tokens, cwd=entry["Path"], capture_output=True, text=True, check=True)
        self.assertEqual(run_res.stdout.strip(), "worker-ok:cwd-ok")

        ok, _ = uninstall_archive_app(record.id, home_dir=self.fake_home)
        self.assertTrue(ok)

    def test_electron_zip_adds_no_sandbox_and_chmods_sandbox(self) -> None:
        app_root = self.work / "electron_src" / "ElectronDemo"
        (app_root / "resources").mkdir(parents=True)
        (app_root / "resources" / "app.asar").write_bytes(b"asar-stub")
        _compile_c(
            '#include <stdio.h>\nint main(int argc, char **argv){printf("%s\\n", argc>1?argv[1]:"noarg");return 0;}\n',
            app_root / "electrondemo",
        )
        _compile_c(
            '#include <stdio.h>\nint main(void){return 0;}\n',
            app_root / "chrome-sandbox",
        )

        zip_path = self.work / "electrondemo-2.0.0.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            for item in sorted(app_root.rglob("*")):
                if item.is_file():
                    info = zipfile.ZipInfo(str(item.relative_to(app_root.parent)))
                    info.external_attr = 0
                    zf.writestr(info, item.read_bytes())

        record = install_archive(zip_path, home_dir=self.fake_home)
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(record.desktop_file, encoding="utf-8")
        exec_line = parser["Desktop Entry"]["Exec"]
        self.assertIn("--no-sandbox", exec_line)
        self.assertTrue(os.access(Path(record.install_dir) / "chrome-sandbox", os.X_OK))

        cmd_tokens = [tok for tok in shlex.split(exec_line) if tok != "%U"]
        res = subprocess.run(cmd_tokens, cwd=parser["Desktop Entry"]["Path"], capture_output=True, text=True, check=True)
        self.assertEqual(res.stdout.strip(), "--no-sandbox")

        ok, _ = uninstall_archive_app(record.id, home_dir=self.fake_home)
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main(verbosity=2)
