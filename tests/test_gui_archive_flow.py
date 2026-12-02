"""PySide6 GUI integration tests for drag-and-drop archive install and uninstall."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QEvent, QMimeData, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from gui import main_window as mw_mod  # noqa: E402
from gui.archive_dialog import ArchiveConfirmDialog  # noqa: E402
from gui.main_window import InstaladorPro  # noqa: E402
from gui.widgets import WidgetAppInstalada  # noqa: E402


def _compile_test_elf(output_path: Path, message: str) -> None:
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


class GuiArchiveFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="si_gui_test_"))
        self.fake_home = self.tmp / "home"
        self.fake_home.mkdir(parents=True, exist_ok=True)
        self.orig_home = os.environ.get("HOME")
        os.environ["HOME"] = str(self.fake_home)

        self.work = self.tmp / "work"
        self.work.mkdir(parents=True, exist_ok=True)
        self.window = InstaladorPro()

    def tearDown(self) -> None:
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        if self.orig_home is not None:
            os.environ["HOME"] = self.orig_home
        else:
            os.environ.pop("HOME", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pump_until(self, predicate, timeout_ms: int = 5000) -> bool:
        elapsed = 0
        step = 25
        while elapsed < timeout_ms:
            self.app.processEvents()
            if predicate():
                return True
            QTimer.singleShot(step, self.app.quit)
            self.app.exec()
            elapsed += step
        return predicate()

    def test_drop_targz_pick_binary_install_verify_menu_and_uninstall(self) -> None:
        # Create a .tar.gz with TWO candidate binaries so we can override selection in the dialog.
        pkg = self.work / "DemoSuite"
        pkg.mkdir()
        _compile_test_elf(pkg / "demosuite", message="primary-bin")
        _compile_test_elf(pkg / "demosuite-alt", message="alt-bin")

        archive_path = self.work / "demosuite-3.1.0-linux-x86_64.tar.gz"
        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(pkg, arcname="DemoSuite")

        captured = {"dialog_items": [], "msg_boxes": []}
        orig_dialog_exec = ArchiveConfirmDialog.exec
        orig_info = QMessageBox.information
        orig_question = QMessageBox.question

        def fake_dialog_exec(dlg: ArchiveConfirmDialog) -> int:
            captured["dialog_items"] = [dlg.cmb_exec.itemData(i) for i in range(dlg.cmb_exec.count())]
            # Select the secondary binary in the dropdown to verify override works.
            alt_idx = next(
                (i for i, item in enumerate(captured["dialog_items"]) if item.endswith("demosuite-alt")),
                0,
            )
            dlg.cmb_exec.setCurrentIndex(alt_idx)
            dlg.txt_name.setText("Demo Suite Custom")
            return QDialog.Accepted

        def fake_info(_parent, title, text):
            captured["msg_boxes"].append(("info", title, text))
            return QMessageBox.Ok

        def fake_question(_parent, title, text):
            captured["msg_boxes"].append(("question", title, text))
            return QMessageBox.Yes

        ArchiveConfirmDialog.exec = fake_dialog_exec
        mw_mod.QMessageBox.information = fake_info
        mw_mod.QMessageBox.question = fake_question
        try:
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(archive_path))])
            drop_evt = QDropEvent(
                QPointF(100, 100),
                Qt.CopyAction,
                mime,
                Qt.LeftButton,
                Qt.NoModifier,
                QEvent.Drop,
            )
            self.window.dropEvent(drop_evt)

            done = self._pump_until(
                lambda: len(captured["msg_boxes"]) >= 1 and not self.window.instalando,
                timeout_ms=6000,
            )
            self.assertTrue(done, "Installation did not finish within timeout")
        finally:
            ArchiveConfirmDialog.exec = orig_dialog_exec
            mw_mod.QMessageBox.information = orig_info
            mw_mod.QMessageBox.question = orig_question

        self.assertEqual(len(captured["dialog_items"]), 2)
        self.assertEqual(captured["msg_boxes"][0][0], "info")

        # Verify Ubuntu/FreeDesktop menu entry, CLI symlink, and registry.json.
        desktop_file = self.fake_home / ".local" / "share" / "applications" / "demo-suite-custom.desktop"
        symlink_file = self.fake_home / ".local" / "bin" / "demo-suite-custom"
        registry_file = self.fake_home / ".local" / "share" / "superinstall-apps" / "registry.json"

        self.assertTrue(desktop_file.is_file(), f"Missing .desktop file: {desktop_file}")
        self.assertTrue(symlink_file.is_symlink(), f"Missing symlink: {symlink_file}")
        self.assertTrue(registry_file.is_file())

        # Optional desktop-file-validate check if present on system.
        if shutil.which("desktop-file-validate"):
            val = subprocess.run(["desktop-file-validate", str(desktop_file)], capture_output=True, text=True)
            self.assertEqual(val.returncode, 0, f"desktop-file-validate failed: {val.stdout} {val.stderr}")

        # Verify the overridden binary was actually linked.
        out = subprocess.run([str(symlink_file)], capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), "alt-bin")

        # Switch to Installed Apps Manager tab and verify single ARCHIVE card appears.
        self.window.cambiar_vista(1)
        self.app.processEvents()

        def _archive_cards() -> list[WidgetAppInstalada]:
            cards = []
            for i in range(self.window.lista_layout.count()):
                w = self.window.lista_layout.itemAt(i).widget()
                if isinstance(w, WidgetAppInstalada) and w.lbl_badge.text() == "ARCHIVE":
                    cards.append(w)
            return cards

        archive_cards = _archive_cards()
        self.assertEqual(len(archive_cards), 1)
        card = archive_cards[0]
        self.assertEqual(card.lbl_nombre.text(), "Demo Suite Custom")

        # Click the Uninstall button on the card and confirm deletion.
        mw_mod.QMessageBox.question = fake_question
        try:
            del_btn = card.findChild(QPushButton, "btn_eliminar_app")
            self.assertIsNotNone(del_btn)
            del_btn.click()
            removed = self._pump_until(
                lambda: not desktop_file.exists() and len(_archive_cards()) == 0,
                timeout_ms=3000,
            )
            self.assertTrue(removed, "App was not removed cleanly from disk and UI list")
        finally:
            mw_mod.QMessageBox.question = orig_question

        self.assertFalse(desktop_file.exists())
        self.assertFalse(symlink_file.exists())
        reg_after = json.loads(registry_file.read_text(encoding="utf-8"))
        self.assertEqual(reg_after["apps"], [])

    def test_drop_source_code_targz_shows_clear_error_and_fallback_button(self) -> None:
        src_dir = self.work / "Hidamari"
        src_dir.mkdir()
        (src_dir / "CMakeLists.txt").write_text("project(hidamari)\n", encoding="utf-8")
        (src_dir / "main.c").write_text("int main(){return 0;}\n", encoding="utf-8")

        archive_path = self.work / "Hidamari-main.tar.gz"
        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(src_dir, arcname="Hidamari")

        fallback_calls = []
        orig_fallback = self.window._show_source_code_fallback_dialog
        orig_search = self.window.vista_buscar.search_for

        def fake_fallback(text: str, cleaned_query: str) -> None:
            fallback_calls.append((text, cleaned_query))
            self.window.abrir_busqueda_con_consulta(cleaned_query)

        searched = []
        self.window._show_source_code_fallback_dialog = fake_fallback
        self.window.vista_buscar.search_for = lambda q: searched.append(q)
        try:
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(archive_path))])
            drop_evt = QDropEvent(
                QPointF(100, 100),
                Qt.CopyAction,
                mime,
                Qt.LeftButton,
                Qt.NoModifier,
                QEvent.Drop,
            )
            self.window.dropEvent(drop_evt)
            got_fallback = self._pump_until(lambda: len(fallback_calls) == 1, timeout_ms=4000)
            self.assertTrue(got_fallback)
        finally:
            self.window._show_source_code_fallback_dialog = orig_fallback
            self.window.vista_buscar.search_for = orig_search

        self.assertIn("source code", fallback_calls[0][0].lower())
        self.assertIn("CMakeLists.txt", fallback_calls[0][0])
        self.assertEqual(fallback_calls[0][1], "hidamari")
        self.assertEqual(searched, ["hidamari"])
        self.assertEqual(self.window.stack.currentIndex(), 2)

    def test_corrupt_archive_and_duplicate_name_warning(self) -> None:
        # 1. Corrupt .tar.gz dropped via QDropEvent shows critical error cleanly.
        bad_archive = self.work / "corrupt-app.tar.gz"
        bad_archive.write_bytes(b"not-a-valid-tar-gz-file")

        errors = []
        orig_crit = QMessageBox.critical

        def fake_crit(_parent, title, text):
            errors.append((title, text))
            return QMessageBox.Ok

        mw_mod.QMessageBox.critical = fake_crit
        try:
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(bad_archive))])
            drop_evt = QDropEvent(
                QPointF(100, 100),
                Qt.CopyAction,
                mime,
                Qt.LeftButton,
                Qt.NoModifier,
                QEvent.Drop,
            )
            self.window.dropEvent(drop_evt)
            self.assertTrue(self._pump_until(lambda: len(errors) == 1, timeout_ms=4000))
        finally:
            mw_mod.QMessageBox.critical = orig_crit

        # 2. Duplicate app name detection inside ArchiveConfirmDialog.
        from core.archive_installer import install_archive

        pkg = self.work / "DupApp"
        pkg.mkdir()
        _compile_test_elf(pkg / "dupapp", message="dup-ok")
        valid_tar = self.work / "dupapp-1.0.tar.gz"
        with tarfile.open(valid_tar, "w:gz") as tar:
            tar.add(pkg, arcname="DupApp")
        install_archive(valid_tar, home_dir=self.fake_home)

        from core.archive_installer import detect_app, extract_archive_safely

        stage = self.tmp / "stage_dup"
        extract_archive_safely(valid_tar, stage)
        detected = detect_app(stage, source_archive_name=valid_tar.name)
        dlg = ArchiveConfirmDialog(detected, str(stage), "10 KB", self.window.lang, parent=self.window)
        self.assertFalse(dlg.lbl_warning.isHidden())
        dlg.txt_name.setText("DupApp Two")
        self.app.processEvents()
        self.assertTrue(dlg.lbl_warning.isHidden())
        dlg.close()
        dlg.deleteLater()

    def test_cli_argument_parsing_and_uri_resolution(self) -> None:
        from main import parse_args, resolve_cli_target

        sample = self.work / "my app-1.0.tar.gz"
        sample.write_bytes(b"placeholder")
        uri = sample.as_uri()
        target_uri, qt_args = parse_args([uri, "-platform", "offscreen"])
        self.assertEqual(target_uri, str(sample.resolve()))
        self.assertEqual(qt_args, ["-platform", "offscreen"])

        target_path, qt_args2 = parse_args([str(sample)])
        self.assertEqual(target_path, str(sample.resolve()))
        self.assertEqual(qt_args2, [])
        self.assertEqual(resolve_cli_target(uri), str(sample.resolve()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
