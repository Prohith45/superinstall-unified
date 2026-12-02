"""Unit tests for core.store_search and the Search tab UI."""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.store_search import (  # noqa: E402
    StoreResult,
    clean_query_from_filename,
    ensure_flathub_remote,
    install_flatpak,
    install_snap,
    parse_flatpak_search_output,
    parse_snap_find_output,
    search_flatpak,
    search_snap,
    search_stores,
)


SAMPLE_FLATPAK_OUTPUT = (
    "Pause Click plugin for VLC\tVLC plugin\torg.videolan.VLC.Plugin.pause_click\t2.2.0\tflathub\n"
    "VLC\tVLC media player, the open-source multimedia player\torg.videolan.VLC\t3.0.24\tflathub\n"
    "Hidamari\tVideo wallpaper for Linux\tio.github.jeffshee.Hidamari\t\tflathub\n"
)

SAMPLE_SNAP_OUTPUT = (
    "Name                Version                 Publisher       Notes    Summary\n"
    "vlc                 3.0.24-rc1              videolan**      -        The ultimate media player\n"
    "code                1.95.0                  vscode**        classic  Code editing. Redefined.\n"
    "gridplayer          0.6.0                   vzhd1701*       -        Play multiple videos side-by-side\n"
    "unofficial-tool     0.1.0                   randomdev       -        Community utility\n"
)


class StoreSearchUnitTests(unittest.TestCase):
    def test_flatpak_tab_separated_parsing_and_no_matches(self) -> None:
        results = parse_flatpak_search_output(SAMPLE_FLATPAK_OUTPUT)
        self.assertEqual(len(results), 3)
        vlc = results[1]
        self.assertEqual(vlc.source, "flatpak")
        self.assertEqual(vlc.name, "VLC")
        self.assertEqual(vlc.app_id, "org.videolan.VLC")
        self.assertEqual(vlc.version, "3.0.24")
        self.assertEqual(vlc.remote, "flathub")
        self.assertTrue(vlc.is_verified)
        self.assertFalse(vlc.is_classic)

        # Empty version falls back cleanly.
        hidamari = results[2]
        self.assertEqual(hidamari.version, "latest")

        # "No matches found" produces empty list.
        self.assertEqual(parse_flatpak_search_output("No matches found\n"), [])

    def test_snap_find_column_parsing_classic_and_verified(self) -> None:
        results = parse_snap_find_output(SAMPLE_SNAP_OUTPUT)
        self.assertEqual(len(results), 4)

        vlc, code, grid, unverified = results
        self.assertEqual(vlc.source, "snap")
        self.assertEqual(vlc.app_id, "vlc")
        self.assertEqual(vlc.remote, "snapcraft")
        self.assertEqual(vlc.publisher, "videolan")
        self.assertTrue(vlc.is_verified)
        self.assertFalse(vlc.is_classic)

        self.assertEqual(code.name, "code")
        self.assertTrue(code.is_classic)
        self.assertTrue(code.is_verified)
        self.assertEqual(code.summary, "Code editing. Redefined.")

        self.assertTrue(grid.is_verified)
        self.assertFalse(unverified.is_verified)
        self.assertEqual(parse_snap_find_output("No matching snaps for 'xyz'\n"), [])

    def test_filename_to_query_cleanup(self) -> None:
        self.assertEqual(clean_query_from_filename("Hidamari-main.zip"), "hidamari")
        self.assertEqual(clean_query_from_filename("Filee-1.2.3.tar.gz"), "filee")
        self.assertEqual(clean_query_from_filename("obs-studio-v30.2.1-linux-x86_64.tar.xz"), "obs studio")
        self.assertEqual(clean_query_from_filename("/tmp/downloads/neovim-master.tgz"), "neovim")

    def test_search_stores_concurrent_ranking_cap_and_missing_backend(self) -> None:
        # Mock flatpak present + snap missing -> still returns flatpak results without crashing.
        def fake_which(cmd: str):
            return "/usr/bin/flatpak" if cmd == "flatpak" else None

        def fake_run(cmd, **_kwargs):
            if cmd[:2] == ["flatpak", "remotes"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="flathub\n", stderr="")
            if cmd[:2] == ["flatpak", "search"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=SAMPLE_FLATPAK_OUTPUT, stderr="")
            raise AssertionError(f"Unexpected command: {cmd}")

        with patch("core.store_search.shutil.which", side_effect=fake_which), \
             patch("core.store_search.subprocess.run", side_effect=fake_run):
            results = search_stores("vlc")
            self.assertEqual(len(results), 3)
            # Exact match "VLC" should rank ahead of "Pause Click plugin for VLC".
            self.assertEqual(results[0].app_id, "org.videolan.VLC")

    def test_search_stores_caps_to_25_and_merges_both(self) -> None:
        many_flatpaks = "\n".join(
            f"App{i}\tDesc {i}\torg.example.App{i}\t1.0\tflathub" for i in range(20)
        )
        many_snaps = "Name Version Publisher Notes Summary\n" + "\n".join(
            f"snapapp{i} 1.0 dev - Summary {i}" for i in range(20)
        )

        def fake_run(cmd, **_kwargs):
            if cmd[:2] == ["flatpak", "remotes"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="flathub\n", stderr="")
            if cmd[:2] == ["flatpak", "search"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=many_flatpaks, stderr="")
            if cmd[:2] == ["snap", "find"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=many_snaps, stderr="")
            raise AssertionError(f"Unexpected command: {cmd}")

        with patch("core.store_search.shutil.which", return_value="/usr/bin/mock"), \
             patch("core.store_search.subprocess.run", side_effect=fake_run):
            results = search_stores("app")
            self.assertEqual(len(results), 25)

    def test_ensure_flathub_remote_adds_when_empty(self) -> None:
        calls = []

        def fake_run(cmd, **_kwargs):
            calls.append(cmd)
            if cmd[:2] == ["flatpak", "remotes"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch("core.store_search.shutil.which", return_value="/usr/bin/flatpak"), \
             patch("core.store_search.subprocess.run", side_effect=fake_run):
            self.assertTrue(ensure_flathub_remote())
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1][:4], ["flatpak", "remote-add", "--user", "--if-not-exists"])

    def test_install_flatpak_and_install_snap_commands(self) -> None:
        captured_cmds = []

        def fake_popen(cmd, **_kwargs):
            captured_cmds.append(cmd)
            proc = MagicMock()
            proc.stdout = iter(["Installing... 50%\n", "Done 100%\n"])
            proc.wait.return_value = 0
            return proc

        with patch("core.store_search.shutil.which", return_value="/usr/bin/mock"), \
             patch("core.store_search.ensure_flathub_remote", return_value=True), \
             patch("core.store_search.subprocess.Popen", side_effect=fake_popen):
            pcts = []
            ok_fp, _ = install_flatpak("flathub", "org.videolan.VLC", progress_cb=lambda p, _l: pcts.append(p))
            self.assertTrue(ok_fp)
            self.assertEqual(pcts, [50, 100])

            ok_sn1, _ = install_snap("vlc", is_classic=False)
            ok_sn2, _ = install_snap("code", is_classic=True)
            self.assertTrue(ok_sn1)
            self.assertTrue(ok_sn2)

        self.assertEqual(
            captured_cmds[0],
            ["flatpak", "install", "--user", "-y", "--noninteractive", "flathub", "org.videolan.VLC"],
        )
        self.assertEqual(captured_cmds[1], ["pkexec", "snap", "install", "vlc"])
        self.assertEqual(captured_cmds[2], ["pkexec", "snap", "install", "code", "--classic"])


class StoreSearchTabGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_search_tab_renders_cards_installed_state_and_classic_warning(self) -> None:
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QMessageBox
        from gui import store_search_view as ssv
        from gui.store_search_view import StoreResultCard, StoreSearchTab

        tab = StoreSearchTab({})
        sample = [
            StoreResult(
                source="flatpak",
                name="VLC",
                app_id="org.videolan.VLC",
                version="3.0.24",
                summary="Media player",
                remote="flathub",
                is_verified=True,
            ),
            StoreResult(
                source="snap",
                name="code",
                app_id="code",
                version="1.95.0",
                summary="Code editor",
                remote="snapcraft",
                is_classic=True,
                is_verified=True,
                publisher="vscode",
            ),
        ]

        with patch("gui.store_search_view.search_stores", return_value=sample), \
             patch("gui.store_search_view.get_installed_store_ids", return_value=({"org.videolan.vlc"}, set())):
            tab.search_for("code")
            for _ in range(80):
                self.app.processEvents()
                if len(tab._cards) == 2:
                    break
                QTimer.singleShot(20, self.app.quit)
                self.app.exec()

        self.assertEqual(len(tab._cards), 2)
        vlc_card, code_card = tab._cards
        self.assertIsInstance(vlc_card, StoreResultCard)
        self.assertFalse(vlc_card.btn_install.isEnabled())
        self.assertEqual(vlc_card.btn_install.text(), "Installed")
        self.assertTrue(code_card.btn_install.isEnabled())
        self.assertEqual(code_card.lbl_classic.text(), "CLASSIC")

        # Clicking Install on a classic Snap must trigger classic confinement warning.
        warnings = []
        orig_warn = ssv.QMessageBox.warning
        ssv.QMessageBox.warning = lambda _p, t, b, *_args: (warnings.append((t, b)), QMessageBox.Cancel)[1]
        try:
            code_card.btn_install.click()
        finally:
            ssv.QMessageBox.warning = orig_warn

        self.assertEqual(len(warnings), 1)
        self.assertIn("classic", warnings[0][1].lower())
        tab.close()
        tab.deleteLater()


if __name__ == "__main__":
    unittest.main(verbosity=2)
