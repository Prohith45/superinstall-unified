"""Midnight-themed Flatpak & Snap search tab, result cards, and background workers."""
from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.store_search import (
    StoreResult,
    get_installed_store_ids,
    install_flatpak,
    install_snap,
    search_stores,
)


class StoreSearchWorker(QThread):
    """Queries Flatpak and Snap stores off the UI thread."""

    results_ready = Signal(list, object, object)  # (list[StoreResult], flatpak_ids, snap_names)
    search_failed = Signal(str)

    def __init__(self, query: str, sources: tuple[str, ...], parent=None):
        super().__init__(parent)
        self.query = query
        self.sources = sources

    def run(self) -> None:
        try:
            results = search_stores(self.query, sources=self.sources)
            installed_fp, installed_sn = get_installed_store_ids()
            self.results_ready.emit(results, installed_fp, installed_sn)
        except Exception as exc:
            self.search_failed.emit(str(exc))


class StoreInstallWorker(QThread):
    """Installs a Flatpak or Snap package off the UI thread and streams progress."""

    progress = Signal(int, str)
    finished_install = Signal(bool, str, object)  # (success, message, StoreResult)

    def __init__(self, result: StoreResult, parent=None):
        super().__init__(parent)
        self.result = result

    def run(self) -> None:
        def _cb(pct: int, line: str) -> None:
            self.progress.emit(pct, line)

        try:
            if self.result.source == "flatpak":
                ok, msg = install_flatpak(self.result.remote, self.result.app_id, progress_cb=_cb)
            else:
                ok, msg = install_snap(self.result.app_id, is_classic=self.result.is_classic, progress_cb=_cb)
            self.finished_install.emit(ok, msg, self.result)
        except Exception as exc:
            self.finished_install.emit(False, str(exc), self.result)


class StoreResultCard(QFrame):
    """Midnight-styled result card for a Flatpak or Snap application."""

    def __init__(
        self,
        result: StoreResult,
        already_installed: bool,
        on_install,
        lang: dict,
        parent=None,
    ):
        super().__init__(parent)
        self.result = result
        self.lang = lang
        self.setObjectName("widget_app")

        outer = QHBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 12)
        outer.setSpacing(14)

        # Left column: Name + Badges + Meta + Summary
        info_col = QVBoxLayout()
        info_col.setSpacing(4)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)

        verified_mark = " ✓" if result.is_verified else ""
        self.lbl_name = QLabel(f"{result.name}{verified_mark}")
        self.lbl_name.setObjectName("lbl_nombre_app")
        title_row.addWidget(self.lbl_name)

        self.lbl_badge = QLabel(result.source.upper())
        self.lbl_badge.setObjectName("badge_tipo")
        self.lbl_badge.setProperty("class", result.source.lower())
        self.lbl_badge.setFixedSize(78, 20)
        self.lbl_badge.setAlignment(Qt.AlignCenter)
        title_row.addWidget(self.lbl_badge)

        if result.is_classic:
            self.lbl_classic = QLabel("CLASSIC")
            self.lbl_classic.setObjectName("badge_classic")
            self.lbl_classic.setFixedSize(68, 20)
            self.lbl_classic.setAlignment(Qt.AlignCenter)
            title_row.addWidget(self.lbl_classic)

        title_row.addStretch()
        info_col.addLayout(title_row)

        publisher_txt = result.publisher or result.remote
        if result.source == "snap" and result.publisher and result.publisher != result.remote:
            source_meta = f"{result.publisher} ({result.remote})"
        else:
            source_meta = publisher_txt
        meta_text = f"v{result.version} • {source_meta} • {result.app_id}"
        self.lbl_meta = QLabel(meta_text)
        self.lbl_meta.setObjectName("lbl_id_app")
        info_col.addWidget(self.lbl_meta)

        self.lbl_summary = QLabel(result.summary or self.lang.get("no_description", "No description available."))
        self.lbl_summary.setObjectName("lbl_store_summary")
        self.lbl_summary.setWordWrap(True)
        info_col.addWidget(self.lbl_summary)

        outer.addLayout(info_col, 1)

        # Right column: Install / Installed Button
        self.btn_install = QPushButton()
        self.btn_install.setObjectName("btn_install_store")
        self.btn_install.setFixedSize(110, 36)
        self.btn_install.setCursor(Qt.PointingHandCursor)
        self.btn_install.clicked.connect(lambda: on_install(self))
        self.set_installed(already_installed)
        outer.addWidget(self.btn_install, alignment=Qt.AlignVCenter)

    def set_installed(self, installed: bool) -> None:
        if installed:
            self.btn_install.setText(self.lang.get("btn_installed", "Installed"))
            self.btn_install.setEnabled(False)
        else:
            self.btn_install.setText(self.lang.get("btn_store_install", "Install"))
            self.btn_install.setEnabled(True)

    def set_installing(self, installing: bool) -> None:
        if installing:
            self.btn_install.setText(self.lang.get("btn_installing", "Installing..."))
            self.btn_install.setEnabled(False)


class StoreSearchTab(QWidget):
    """Search / Store view integrating Flatpak and Snap discovery + safe installation."""

    app_installed = Signal()

    def __init__(self, lang: dict, parent=None):
        super().__init__(parent)
        self.lang = lang
        self._search_worker: StoreSearchWorker | None = None
        self._install_worker: StoreInstallWorker | None = None
        self._active_card: StoreResultCard | None = None
        self._cards: list[StoreResultCard] = []

        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(35, 30, 35, 30)
        layout.setSpacing(14)

        lbl_title = QLabel(self.lang.get("title_store_search", "Search Flatpak & Snap"))
        lbl_title.setObjectName("titulo_gestor")
        layout.addWidget(lbl_title)

        # Search Bar Row
        search_row = QHBoxLayout()
        search_row.setSpacing(10)

        self.txt_query = QLineEdit()
        self.txt_query.setObjectName("barra_busqueda")
        self.txt_query.setFixedHeight(45)
        self.txt_query.setPlaceholderText(
            self.lang.get("store_search_placeholder", "Search Flatpak & Snap apps (e.g. vlc, hidamari, obs)...")
        )
        self.txt_query.returnPressed.connect(self.run_search)
        search_row.addWidget(self.txt_query, 1)

        self.btn_search = QPushButton(self.lang.get("btn_search", "Search"))
        self.btn_search.setObjectName("btn_abrir")
        self.btn_search.setFixedSize(115, 45)
        self.btn_search.setCursor(Qt.PointingHandCursor)
        self.btn_search.clicked.connect(self.run_search)
        search_row.addWidget(self.btn_search)

        layout.addLayout(search_row)

        # Filter Toggles Row (All | Flatpak | Snap)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)

        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)

        self.btn_filter_all = self._make_filter_btn(self.lang.get("filter_all", "All"), "all", checked=True)
        self.btn_filter_flatpak = self._make_filter_btn("Flatpak", "flatpak", checked=False)
        self.btn_filter_snap = self._make_filter_btn("Snap", "snap", checked=False)

        for btn in (self.btn_filter_all, self.btn_filter_flatpak, self.btn_filter_snap):
            self._filter_group.addButton(btn)
            filter_row.addWidget(btn)

        filter_row.addStretch()

        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("lbl_store_status")
        filter_row.addWidget(self.lbl_status)

        layout.addLayout(filter_row)

        # Progress Bar (search loading + install progress)
        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("barra_progreso")
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.hide()
        layout.addWidget(self.progress_bar)

        # Results Scroll Area
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setObjectName("scroll_area")
        self.results_container = QWidget()
        self.results_layout = QVBoxLayout(self.results_container)
        self.results_layout.setAlignment(Qt.AlignTop)
        self.results_layout.setSpacing(10)
        self.scroll.setWidget(self.results_container)
        layout.addWidget(self.scroll, 1)

        self._show_empty_state(
            self.lang.get("store_initial_hint", "Type an application name and press Enter to search Flathub & Snapcraft.")
        )

    def _make_filter_btn(self, label: str, mode: str, checked: bool) -> QPushButton:
        btn = QPushButton(label)
        btn.setObjectName("btn_filter_store")
        btn.setCheckable(True)
        btn.setChecked(checked)
        btn.setProperty("active", checked)
        btn.setProperty("filter_mode", mode)
        btn.setFixedHeight(32)
        btn.setMinimumWidth(78)
        btn.setCursor(Qt.PointingHandCursor)
        btn.toggled.connect(lambda _on, b=btn: self._on_filter_toggled(b))
        return btn

    def _on_filter_toggled(self, btn: QPushButton) -> None:
        btn.setProperty("active", btn.isChecked())
        btn.style().unpolish(btn)
        btn.style().polish(btn)
        if btn.isChecked() and self.txt_query.text().strip():
            self.run_search()

    def _selected_sources(self) -> tuple[str, ...]:
        if self.btn_filter_flatpak.isChecked():
            return ("flatpak",)
        if self.btn_filter_snap.isChecked():
            return ("snap",)
        return ("flatpak", "snap")

    def _clear_results(self) -> None:
        self._cards.clear()
        while self.results_layout.count():
            item = self.results_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

    def _show_empty_state(self, message: str) -> None:
        self._clear_results()
        lbl = QLabel(message)
        lbl.setObjectName("lbl_store_empty")
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setWordWrap(True)
        self.results_layout.addWidget(lbl)

    def search_for(self, query: str) -> None:
        """Populates the search input and immediately triggers a search."""
        self.txt_query.setText(query)
        self.run_search()

    def run_search(self) -> None:
        query = self.txt_query.text().strip()
        if not query:
            self._show_empty_state(
                self.lang.get("store_initial_hint", "Type an application name and press Enter to search Flathub & Snapcraft.")
            )
            return

        if self._search_worker and self._search_worker.isRunning():
            self._search_worker.blockSignals(True)

        self.btn_search.setEnabled(False)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.show()
        self.lbl_status.setText(self.lang.get("store_searching", f"Searching for '{query}'..."))
        self._show_empty_state(self.lang.get("store_searching", f"Searching for '{query}'..."))

        worker = StoreSearchWorker(query, sources=self._selected_sources(), parent=self)
        self._search_worker = worker
        worker.results_ready.connect(self._on_search_results)
        worker.search_failed.connect(self._on_search_failed)
        worker.start()

    def _on_search_failed(self, err: str) -> None:
        self._search_worker = None
        self.btn_search.setEnabled(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.hide()
        self.lbl_status.setText("")
        self._show_empty_state(f"Search failed: {err}")

    def _on_search_results(self, results: list[StoreResult], installed_fp: set[str], installed_sn: set[str]) -> None:
        self._search_worker = None
        self.btn_search.setEnabled(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.hide()

        if not results:
            self.lbl_status.setText("0 results")
            self._show_empty_state(
                self.lang.get("store_no_results", "No matching Flatpak or Snap packages found.")
            )
            return

        self.lbl_status.setText(f"{len(results)} result(s)")
        self._clear_results()

        for res in results:
            if res.source == "flatpak":
                already = res.app_id.lower() in installed_fp
            else:
                already = res.app_id.lower() in installed_sn
            card = StoreResultCard(res, already, self._start_install, self.lang)
            self._cards.append(card)
            self.results_layout.addWidget(card)

    def _start_install(self, card: StoreResultCard) -> None:
        if self._install_worker and self._install_worker.isRunning():
            return

        res = card.result
        if res.source == "snap" and res.is_classic:
            title = self.lang.get("classic_snap_title", "Classic Confinement Warning")
            body = self.lang.get(
                "classic_snap_warning",
                f"'{res.name}' uses classic confinement, which grants full unrestricted access to your system (outside Snap's sandbox).\n\nContinue installing with --classic?",
            )
            if QMessageBox.warning(self, title, body, QMessageBox.Yes | QMessageBox.Cancel) != QMessageBox.Yes:
                return

        self._active_card = card
        card.set_installing(True)
        self.btn_search.setEnabled(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(5)
        self.progress_bar.show()
        self.lbl_status.setText(f"Installing {res.name}...")

        worker = StoreInstallWorker(res, parent=self)
        self._install_worker = worker
        worker.progress.connect(self._on_install_progress)
        worker.finished_install.connect(self._on_install_finished)
        worker.start()

    def _on_install_progress(self, pct: int, line: str) -> None:
        if pct >= 0:
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(pct)
        else:
            self.progress_bar.setRange(0, 0)
        if line:
            self.lbl_status.setText(line[:65])

    def _on_install_finished(self, ok: bool, msg: str, result: StoreResult) -> None:
        self._install_worker = None
        self.btn_search.setEnabled(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100 if ok else 0)
        self.progress_bar.hide()

        card = self._active_card
        self._active_card = None

        if ok:
            if card:
                card.set_installed(True)
            self.lbl_status.setText(f"Installed {result.name}")
            QMessageBox.information(
                self,
                self.lang.get("window_title", "SuperInstall"),
                self.lang.get("install_success", "Installation successful!"),
            )
            self.app_installed.emit()
        else:
            if card:
                card.set_installed(False)
            self.lbl_status.setText("Install failed")
            QMessageBox.critical(
                self,
                self.lang.get("window_title", "SuperInstall"),
                f"{self.lang.get('install_error', 'Installation failed')}\n\n{msg}",
            )
