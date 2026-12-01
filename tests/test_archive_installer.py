"""Unit and integration tests for core.archive_installer."""
from __future__ import annotations

import configparser
import json
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zlib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.archive_installer import (  # noqa: E402
    ArchiveError,
    SourceCodeArchiveError,
    detect_app,
    extract_archive_safely,
    get_installed_archive_app,
    install_archive,
    list_installed_archive_apps,
    uninstall_archive_app,
)


def _make_minimal_png(path: Path, width: int = 256, height: int = 256) -> None:
    """Writes a valid minimal PNG file with the specified IHDR dimensions."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_scanline = b"\x00" + (b"\x00\x80\xff" * width)
    # Use 1-row repeated or tiny valid zlib stream? Height rows needed for strict decoders,
    # so keep a small valid image if height is huge; here we write full height rows for small icons.
    idat = zlib.compress(raw_scanline * height)
    png_bytes = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
    path.write_bytes(png_bytes)


def _compile_test_elf(output_path: Path, message: str = "hello-superinstall") -> None:
    """Compiles a tiny real Linux ELF executable using gcc."""
    src = output_path.with_suffix(".c")
    src.write_text(
        '#include <stdio.h>\n'
        'int main(void) {\n'
        f'    printf("{message}\\n");\n'
        '    return 0;\n'
        '}\n',
        encoding="utf-8",
    )
    res = subprocess.run(["gcc", str(src), "-o", str(output_path)], capture_output=True, text=True)
    src.unlink(missing_ok=True)
    if res.returncode != 0:
        raise RuntimeError(f"gcc failed: {res.stderr}")


class ArchiveInstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="si_test_suite_"))
        self.fake_home = self.tmp / "home"
        self.fake_home.mkdir(parents=True, exist_ok=True)
        self.work = self.tmp / "work"
        self.work.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _active_extract_temp_dirs(self) -> list[Path]:
        return list(Path(tempfile.gettempdir()).glob("superinstall_extract_*"))

    def test_install_and_uninstall_real_targz_with_elf_and_filtering(self) -> None:
        pkg_root = self.work / "MyCoolApp"
        (pkg_root / "lib").mkdir(parents=True)
        (pkg_root / "icons").mkdir(parents=True)

        elf_bin = pkg_root / "mycoolapp"
        _compile_test_elf(elf_bin, message="hello-from-targz")

        # Decoy files that MUST be filtered out of ranked candidates.
        (pkg_root / "lib" / "libhelper.so").write_bytes(b"\x7fELF" + b"\x00" * 32)
        (pkg_root / "lib" / "libfoo.so.1.2.3").write_bytes(b"\x7fELF" + b"\x00" * 32)
        sandbox = pkg_root / "chrome-sandbox"
        _compile_test_elf(sandbox, message="sandbox")
        crashpad = pkg_root / "chrome_crashpad_handler"
        _compile_test_elf(crashpad, message="crashpad")
        helper_sh = pkg_root / "helper.sh"
        helper_sh.write_text("#!/bin/sh\necho helper\n", encoding="utf-8")
        helper_sh.chmod(0o755)

        # Secondary legitimate launcher script (should rank below main ELF).
        cli_sh = pkg_root / "launch-cli"
        cli_sh.write_text("#!/bin/sh\necho cli\n", encoding="utf-8")
        cli_sh.chmod(0o755)

        # Icon & internal .desktop metadata.
        _make_minimal_png(pkg_root / "icons" / "mycoolapp.png", width=128, height=128)
        (pkg_root / "mycoolapp.desktop").write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=My Cool App\n"
            "Comment=Fast desktop tool\n"
            "Exec=mycoolapp %U\n"
            "Icon=mycoolapp\n"
            "Categories=Development;Utility;\n",
            encoding="utf-8",
        )

        archive_path = self.work / "mycoolapp-2.3.1-linux-x86_64.tar.gz"
        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(pkg_root, arcname="MyCoolApp")

        # Verify detection filtering & ranking before installing.
        inspect_dir = self.tmp / "inspect"
        extract_archive_safely(archive_path, inspect_dir)
        detected = detect_app(inspect_dir, source_archive_name=archive_path.name)
        cand_names = [c.name for c in detected.candidates_exec]
        self.assertIn("mycoolapp", cand_names)
        self.assertEqual(cand_names[0], "mycoolapp")
        self.assertIn("launch-cli", cand_names)
        for excluded in ("libhelper.so", "libfoo.so.1.2.3", "chrome-sandbox", "chrome_crashpad_handler", "helper.sh"):
            self.assertNotIn(excluded, cand_names)
        self.assertEqual(detected.name, "My Cool App")
        self.assertEqual(detected.comment, "Fast desktop tool")
        self.assertEqual(detected.categories, ["Development", "Utility"])

        before_temps = set(self._active_extract_temp_dirs())
        record = install_archive(archive_path, home_dir=self.fake_home)
        after_temps = set(self._active_extract_temp_dirs())
        self.assertEqual(before_temps, after_temps)

        self.assertEqual(record.id, "my-cool-app")
        self.assertEqual(record.version, "2.3.1")
        install_dir = Path(record.install_dir)
        symlink_path = Path(record.symlink_path)
        desktop_file = Path(record.desktop_file)
        icon_path = Path(record.icon_path)

        self.assertTrue(install_dir.is_dir())
        self.assertIn("superinstall-apps", str(install_dir))
        self.assertTrue(symlink_path.is_symlink())
        self.assertTrue(desktop_file.is_file())
        self.assertTrue(icon_path.is_file())

        # Execute the installed symlink and verify real ELF output.
        run_res = subprocess.run([str(symlink_path)], capture_output=True, text=True, check=True)
        self.assertEqual(run_res.stdout.strip(), "hello-from-targz")

        # Validate generated .desktop content.
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(desktop_file, encoding="utf-8")
        self.assertEqual(parser["Desktop Entry"]["Name"], "My Cool App")
        self.assertEqual(parser["Desktop Entry"]["Comment"], "Fast desktop tool")
        self.assertEqual(parser["Desktop Entry"]["Categories"], "Development;Utility;")
        self.assertIn(str(symlink_path), parser["Desktop Entry"]["Exec"])

        # Validate registry.json persistence.
        reg_file = self.fake_home / ".local" / "share" / "superinstall-apps" / "registry.json"
        self.assertTrue(reg_file.is_file())
        reg_data = json.loads(reg_file.read_text(encoding="utf-8"))
        self.assertEqual(len(reg_data["apps"]), 1)
        self.assertEqual(reg_data["apps"][0]["id"], "my-cool-app")
        self.assertIsNotNone(get_installed_archive_app("my-cool-app", home_dir=self.fake_home))

        # Clean uninstall.
        ok, msg = uninstall_archive_app("my-cool-app", home_dir=self.fake_home)
        self.assertTrue(ok, msg)
        self.assertFalse(install_dir.exists())
        self.assertFalse(symlink_path.exists())
        self.assertFalse(desktop_file.exists())
        self.assertFalse(icon_path.exists())
        self.assertEqual(list_installed_archive_apps(home_dir=self.fake_home), [])

    def test_source_code_targz_rejected_and_temp_cleaned(self) -> None:
        markers = (
            "Makefile",
            "CMakeLists.txt",
            "meson.build",
            "setup.py",
            "Cargo.toml",
            "package.json",
            "pyproject.toml",
            "go.mod",
            "pubspec.yaml",
            "pom.xml",
            "build.gradle",
        )
        for marker in markers:
            with self.subTest(marker=marker):
                src_dir = self.work / f"src_{marker.replace('.', '_')}"
                src_dir.mkdir(parents=True, exist_ok=True)
                (src_dir / marker).write_text("# build file\n", encoding="utf-8")
                # Even with a runnable script present, absence of ELF binary must trigger rejection.
                script = src_dir / "configure.sh"
                script.write_text("#!/bin/sh\necho build\n", encoding="utf-8")
                script.chmod(0o755)

                archive_path = self.work / f"project-{marker}.tar.gz"
                with tarfile.open(archive_path, "w:gz") as tar:
                    tar.add(src_dir, arcname=src_dir.name)

                before_temps = set(self._active_extract_temp_dirs())
                with self.assertRaises(SourceCodeArchiveError) as ctx:
                    install_archive(archive_path, home_dir=self.fake_home)
                after_temps = set(self._active_extract_temp_dirs())

                self.assertIn(marker, str(ctx.exception))
                self.assertEqual(before_temps, after_temps)
                self.assertEqual(list_installed_archive_apps(home_dir=self.fake_home), [])

    def test_makefile_with_compiled_elf_is_allowed(self) -> None:
        pkg = self.work / "HybridApp"
        pkg.mkdir()
        (pkg / "Makefile").write_text("all:\n\techo built\n", encoding="utf-8")
        _compile_test_elf(pkg / "hybridapp", message="hybrid-ok")

        archive_path = self.work / "hybridapp-1.0.0.tar.gz"
        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(pkg, arcname="HybridApp")

        record = install_archive(archive_path, home_dir=self.fake_home)
        self.assertEqual(record.id, "hybridapp")
        ok, _ = uninstall_archive_app("hybridapp", home_dir=self.fake_home)
        self.assertTrue(ok)

    def test_tarxz_fallback_svg_and_zip_script(self) -> None:
        # 1. .tar.xz with compiled ELF and NO icon -> fallback SVG icon generated.
        xz_dir = self.work / "XzTool"
        xz_dir.mkdir()
        _compile_test_elf(xz_dir / "xztool", message="hello-xz")
        xz_archive = self.work / "xztool-0.9.0.tar.xz"
        with tarfile.open(xz_archive, "w:xz") as tar:
            tar.add(xz_dir, arcname="XzTool")

        rec_xz = install_archive(xz_archive, home_dir=self.fake_home)
        self.assertTrue(rec_xz.icon_path and rec_xz.icon_path.endswith(".svg"))
        svg_text = Path(rec_xz.icon_path).read_text(encoding="utf-8")
        self.assertIn("<svg", svg_text)
        res = subprocess.run([rec_xz.symlink_path], capture_output=True, text=True, check=True)
        self.assertEqual(res.stdout.strip(), "hello-xz")
        ok, _ = uninstall_archive_app(rec_xz.id, home_dir=self.fake_home)
        self.assertTrue(ok)

        # 2. .zip with shebang launcher script.
        import zipfile

        zip_archive = self.work / "ziptool-1.2.0.zip"
        with zipfile.ZipFile(zip_archive, "w") as zf:
            info = zipfile.ZipInfo("ziptool/ziptool")
            info.external_attr = (0o100755 & 0xFFFF) << 16
            zf.writestr(info, "#!/bin/sh\necho hello-zip\n")

        rec_zip = install_archive(zip_archive, home_dir=self.fake_home)
        res_zip = subprocess.run([rec_zip.symlink_path], capture_output=True, text=True, check=True)
        self.assertEqual(res_zip.stdout.strip(), "hello-zip")
        ok_zip, _ = uninstall_archive_app(rec_zip.id, home_dir=self.fake_home)
        self.assertTrue(ok_zip)

    def test_zip_slip_path_traversal_blocked(self) -> None:
        import io
        import zipfile

        # Malicious tar.gz with .. traversal.
        bad_tar = self.work / "evil-traversal.tar.gz"
        with tarfile.open(bad_tar, "w:gz") as tar:
            payload = b"pwned"
            info = tarfile.TarInfo(name="../../evil.txt")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))

        with self.assertRaises(ArchiveError):
            extract_archive_safely(bad_tar, self.tmp / "out_tar")
        self.assertFalse((self.tmp / "evil.txt").exists())

        # Malicious tar.gz with escaping symlink.
        bad_sym = self.work / "evil-symlink.tar.gz"
        with tarfile.open(bad_sym, "w:gz") as tar:
            sinfo = tarfile.TarInfo(name="escape")
            sinfo.type = tarfile.SYMTYPE
            sinfo.linkname = "../../etc/passwd"
            tar.addfile(sinfo)

        with self.assertRaises(ArchiveError):
            extract_archive_safely(bad_sym, self.tmp / "out_sym")

        # Malicious zip with .. traversal.
        bad_zip = self.work / "evil.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("../../evil_zip.txt", "pwned")

        with self.assertRaises(ArchiveError):
            extract_archive_safely(bad_zip, self.tmp / "out_zip")
        self.assertFalse((self.tmp / "evil_zip.txt").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
