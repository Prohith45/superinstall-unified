"""Background QThread workers and Midnight-themed confirmation dialog for archive installs."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.archive_installer import (
    ArchiveError,
    DetectedApp,
    InstallConfig,
    InstalledApp,
    NoExecutableFoundError,
    SourceCodeArchiveError,
    clean_slug,
    detect_app,
    extract_archive_safely,
    get_installed_archive_app,
    install_detected_app,
)


class ArchiveInspectWorker(QThread):
    """Extracts an archive to a staging directory and inspects binaries/metadata off the UI thread."""

    progress = Signal(int, str)
    inspected = Signal(str, object)  # (temp_dir, DetectedApp)
    failed = Signal(str, str)        # (error_kind, message)

    def __init__(self, archive_path: str, parent=None):
        super().__init__(parent)
        self.archive_path = archive_path
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        temp_dir = Path(tempfile.mkdtemp(prefix="superinstall_stage_"))
        try:
            src = Path(self.archive_path)

            def _cb(fraction: float, fname: str) -> None:
                if self._cancelled:
                    raise ArchiveError("Inspection cancelled by user.")
                self.progress.emit(int(max(0, min(85, fraction * 85))), fname)

            extract_archive_safely(src, temp_dir, progress_callback=_cb)

            if self._cancelled:
                shutil.rmtree(temp_dir, ignore_errors=True)
                return

            self.progress.emit(92, "Scanning binaries and metadata...")
            detected = detect_app(temp_dir, source_archive_name=src.name)
            if not detected.candidates_exec:
                raise NoExecutableFoundError(
                    f"No compiled ELF executable or launcher script was found in '{src.name}'."
                )

            self.progress.emit(100, "Ready")
            self.inspected.emit(str(temp_dir), detected)
        except SourceCodeArchiveError as exc:
            shutil.rmtree(temp_dir, ignore_errors=True)
            if not self._cancelled:
                self.failed.emit("source_code", str(exc))
        except PermissionError as exc:
            shutil.rmtree(temp_dir, ignore_errors=True)
            if not self._cancelled:
                self.failed.emit("permission", f"Permission denied while reading archive: {exc}")
        except (ArchiveError, NoExecutableFoundError, OSError) as exc:
            shutil.rmtree(temp_dir, ignore_errors=True)
            if not self._cancelled:
                self.failed.emit("archive", str(exc))
        except Exception as exc:
            shutil.rmtree(temp_dir, ignore_errors=True)
            if not self._cancelled:
                self.failed.emit("unknown", f"Unexpected error inspecting archive: {exc}")


class ArchiveInstallWorker(QThread):
    """Installs a confirmed archive configuration in the background and cleans up staging files."""

    progress = Signal(int, str)
    finished_install = Signal(bool, str, object)  # (success, message, InstalledApp | None)

    def __init__(
        self,
        temp_dir: str,
        detected: DetectedApp,
        config: InstallConfig,
        source_archive: str,
        parent=None,
    ):
        super().__init__(parent)
        self.temp_dir = Path(temp_dir)
        self.detected = detected
        self.config = config
        self.source_archive = source_archive

    def run(self) -> None:
        try:
            def _cb(fraction: float, msg: str) -> None:
                self.progress.emit(int(max(0, min(100, fraction * 100))), msg)

            record: InstalledApp = install_detected_app(
                extracted_root=self.temp_dir,
                detected=self.detected,
                config=self.config,
                source_archive=self.source_archive,
                progress_callback=_cb,
            )
            self.finished_install.emit(True, "install_success", record)
        except PermissionError as exc:
            self.finished_install.emit(False, f"Permission error during installation: {exc}", None)
        except Exception as exc:
            self.finished_install.emit(False, str(exc), None)
        finally:
            shutil.rmtree(self.temp_dir, ignore_errors=True)


class ArchiveConfirmDialog(QDialog):
    """Compact Midnight-themed confirmation dialog for archive app name and binary selection."""

    def __init__(
        self,
        detected: DetectedApp,
        temp_dir: str,
        archive_size_text: str,
        lang: dict,
        parent=None,
    ):
        super().__init__(parent)
        self.detected = detected
        self.temp_dir = Path(temp_dir)
        self.lang = lang

        self.setWindowTitle(lang.get("confirm_archive_title", "Confirm Archive Installation"))
        self.setModal(True)
        self.setFixedWidth(470)
        self.setObjectName("archive_confirm_dialog")

        self._setup_ui(archive_size_text)
        self._apply_midnight_styles()
        self._check_duplicate_name(self.txt_name.text())

    def _setup_ui(self, archive_size_text: str) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 22)
        root.setSpacing(16)

        # Header: Icon + Title + Meta
        header = QHBoxLayout()
        header.setSpacing(14)

        self.lbl_icon = QLabel()
        self.lbl_icon.setFixedSize(64, 64)
        self.lbl_icon.setAlignment(Qt.AlignCenter)
        self.lbl_icon.setObjectName("archive_dialog_icon")
        self._load_preview_icon()
        header.addWidget(self.lbl_icon)

        meta_col = QVBoxLayout()
        meta_col.setSpacing(4)
        lbl_hdr = QLabel(self.lang.get("confirm_archive_header", "Ready to install archive"))
        lbl_hdr.setObjectName("archive_dialog_title")
        lbl_sub = QLabel(
            f"{self.lang.get('type_archive', 'Archive')} • v{self.detected.version} • {archive_size_text}"
        )
        lbl_sub.setObjectName("archive_dialog_subtitle")
        meta_col.addWidget(lbl_hdr)
        meta_col.addWidget(lbl_sub)
        header.addLayout(meta_col, 1)
        root.addLayout(header)

        # App Name (Editable)
        name_box = QVBoxLayout()
        name_box.setSpacing(6)
        lbl_name = QLabel(self.lang.get("lbl_app_name", "Application Name"))
        lbl_name.setObjectName("archive_field_label")
        self.txt_name = QLineEdit(self.detected.name)
        self.txt_name.setObjectName("archive_input")
        self.txt_name.setFixedHeight(40)
        self.txt_name.textChanged.connect(self._check_duplicate_name)
        name_box.addWidget(lbl_name)
        name_box.addWidget(self.txt_name)
        root.addLayout(name_box)

        # Candidate Executables Dropdown
        exec_box = QVBoxLayout()
        exec_box.setSpacing(6)
        lbl_exec = QLabel(self.lang.get("lbl_executable", "Main Executable"))
        lbl_exec.setObjectName("archive_field_label")
        self.cmb_exec = QComboBox()
        self.cmb_exec.setObjectName("archive_combo")
        self.cmb_exec.setFixedHeight(40)

        for cand in self.detected.candidates_exec:
            kind = "ELF" if cand.is_elf else "Script"
            display = f"{cand.rel_path}  ({kind})"
            self.cmb_exec.addItem(display, cand.rel_path)

        exec_box.addWidget(lbl_exec)
        exec_box.addWidget(self.cmb_exec)
        root.addLayout(exec_box)

        # Duplicate / Validation Warning Banner
        self.lbl_warning = QLabel()
        self.lbl_warning.setObjectName("archive_warning_label")
        self.lbl_warning.setWordWrap(True)
        self.lbl_warning.hide()
        root.addWidget(self.lbl_warning)

        # Action Buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)
        btn_row.addStretch()

        self.btn_cancel = QPushButton(self.lang.get("btn_cancel_dialog", "Cancel"))
        self.btn_cancel.setObjectName("btn_secundario_app")
        self.btn_cancel.setFixedHeight(40)
        self.btn_cancel.setMinimumWidth(105)
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_confirm = QPushButton(self.lang.get("btn_install", "Install Now"))
        self.btn_confirm.setObjectName("btn_instalar")
        self.btn_confirm.setFixedHeight(40)
        self.btn_confirm.setMinimumWidth(145)
        self.btn_confirm.setCursor(Qt.PointingHandCursor)
        self.btn_confirm.clicked.connect(self.accept)

        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_confirm)
        root.addLayout(btn_row)

    def _load_preview_icon(self) -> None:
        pixmap = QPixmap()
        if self.detected.selected_icon:
            icon_path = self.temp_dir / self.detected.selected_icon
            if icon_path.is_file():
                pixmap = QPixmap(str(icon_path))

        if not pixmap.isNull():
            self.lbl_icon.setPixmap(pixmap.scaled(52, 52, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            return

        fallback = QIcon.fromTheme("application-x-executable")
        if not fallback.isNull():
            self.lbl_icon.setPixmap(fallback.pixmap(48, 48))
        else:
            self.lbl_icon.setText("📦")
            self.lbl_icon.setStyleSheet("font-size: 32px;")

    def _check_duplicate_name(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            self.btn_confirm.setEnabled(False)
            self.lbl_warning.setText(self.lang.get("err_empty_name", "Application name cannot be empty."))
            self.lbl_warning.show()
            return

        self.btn_confirm.setEnabled(True)
        slug = clean_slug(cleaned)
        existing = get_installed_archive_app(slug)
        if existing:
            tmpl = self.lang.get(
                "duplicate_app_warning",
                "'{name}' is already installed (ID: {slug}). Installing will replace it, or rename to keep both.",
            )
            self.lbl_warning.setText(tmpl.format(name=existing.name, slug=slug))
            self.lbl_warning.show()
            self.btn_confirm.setText(self.lang.get("btn_reinstall", "Reinstall"))
        else:
            self.lbl_warning.hide()
            self.btn_confirm.setText(self.lang.get("btn_install", "Install Now"))

    def build_install_config(self) -> InstallConfig:
        chosen_name = self.txt_name.text().strip() or self.detected.name
        chosen_exec = self.cmb_exec.currentData() or self.detected.selected_exec or ""
        return InstallConfig(
            app_name=chosen_name,
            app_slug=clean_slug(chosen_name),
            version=self.detected.version,
            comment=self.detected.comment,
            categories=list(self.detected.categories) or ["Utility"],
            exec_rel_path=chosen_exec,
            icon_rel_path=self.detected.selected_icon,
            terminal=self.detected.terminal,
        )

    def _apply_midnight_styles(self) -> None:
        self.setStyleSheet(
            """
            QDialog#archive_confirm_dialog {
                background-color: #0f111a;
                border: 1px solid #2d3748;
                color: #e2e8f0;
            }
            QLabel#archive_dialog_icon {
                background-color: #161922;
                border: 1px solid #2d3748;
                border-radius: 12px;
                padding: 4px;
            }
            QLabel#archive_dialog_title {
                font-size: 17px;
                font-weight: bold;
                color: #ffffff;
            }
            QLabel#archive_dialog_subtitle {
                font-size: 13px;
                color: #888da0;
            }
            QLabel#archive_field_label {
                font-size: 12px;
                font-weight: 600;
                color: #a0aec0;
            }
            QLineEdit#archive_input, QComboBox#archive_combo {
                background-color: #1a1d26;
                border: 1px solid #34495e;
                border-radius: 8px;
                padding: 6px 12px;
                color: #ffffff;
                font-size: 14px;
            }
            QLineEdit#archive_input:focus, QComboBox#archive_combo:focus {
                border: 1px solid #3498db;
            }
            QComboBox#archive_combo QAbstractItemView {
                background-color: #161922;
                color: #e2e8f0;
                selection-background-color: #3498db;
                border: 1px solid #2d3748;
            }
            QLabel#archive_warning_label {
                background-color: rgba(243, 156, 18, 0.14);
                border: 1px solid rgba(243, 156, 18, 0.45);
                border-radius: 8px;
                color: #f6c25b;
                font-size: 12px;
                padding: 8px 10px;
            }
            QPushButton#btn_secundario_app {
                background-color: #1e2227;
                color: #e2e8f0;
                border: 1px solid #34495e;
                border-radius: 8px;
                font-weight: 600;
                padding: 8px 16px;
            }
            QPushButton#btn_secundario_app:hover {
                background-color: #252a31;
                border: 1px solid #4a5568;
            }
            QPushButton#btn_instalar {
                background-color: #3498db;
                color: #ffffff;
                border: none;
                border-radius: 8px;
                font-weight: bold;
                font-size: 14px;
                padding: 8px 18px;
            }
            QPushButton#btn_instalar:hover {
                background-color: #2ecc71;
            }
            QPushButton#btn_instalar:disabled {
                background-color: #3a4149;
                color: #7f8c8d;
            }
            """
        )
