<div align="center">

# 📦 SuperInstall Unified

**The all-in-one Ubuntu & Debian desktop installer for `.deb`, `.AppImage`, `.tar.gz`, `.tar.xz`, `.tgz`, `.zip`, `.flatpak`, and `.snap` apps.**

[![Platform](https://img.shields.io/badge/Platform-Ubuntu%20%7C%20Debian-E95420?style=for-the-badge&logo=ubuntu&logoColor=white)](https://ubuntu.com/)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/UI-PySide6%20Midnight-41CD52?style=for-the-badge&logo=qt&logoColor=white)](https://doc.qt.io/qtforpython-6/)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg?style=for-the-badge)](LICENSE)

<br />

![SuperInstall Demo](assets/demo.gif)

</div>

---

## ✨ Supported Formats & Automation

| Format | What SuperInstall Automates |
|---|---|
| **`.tar.gz`, `.tgz`, `.tar.xz`, `.txz`, `.zip`** | Extracts to staging first with **Zip-Slip / path-traversal protection**, **rejects uncompiled source archives** (`Makefile`, `CMakeLists.txt`, `meson.build`, `setup.py`, `Cargo.toml`, `package.json`, `pyproject.toml`, `go.mod`, `pubspec.yaml`, `pom.xml`, `build.gradle`), ranks ELF/shebang executables while filtering `crashpad`/`chrome-sandbox`/helpers, extracts `.svg`/`.png` or generates a fallback SVG icon, writes `.desktop` with `Path=` working directory & Electron AppArmor `--no-sandbox` support, creates a `~/.local/bin/` CLI symlink, tracks installs in `~/.local/share/superinstall-apps/registry.json`, and supports **1-click uninstall**. |
| **`.AppImage`** | Copies executable to `~/Applications/`, resolves symlinked `.DirIcon` targets (never leaving dangling symlinks), installs icon to `~/.local/share/icons/superinstall/`, writes `.desktop`, refreshes desktop/icon caches, and cleanly removes everything on uninstall. |
| **`.deb`** | Reads package metadata & architecture compatibility, extracts preview icon, installs with dependency resolution via `pkexec apt-get install`, and uninstalls cleanly. |
| **`.flatpak` / `.flatpakref`** | Checks system Flatpak runtime (offering 1-click activation if missing), installs via `pkexec flatpak`, lists installed apps, and uninstalls from the Manage tab. |
| **`.snap`** | Checks `snapd` availability, installs local `.snap` packages, lists user snaps with icons, and uninstalls cleanly. |

---

## 🧭 Architecture

![SuperInstall Architecture](assets/architecture.png)

> Interactive source diagram: [`docs/architecture.html`](docs/architecture.html)

---

## 🚀 Step-by-Step Installation

### Option 1: Fastest — Pre-built `.deb` (Recommended)

1. Download **`superinstall-unified_all.deb`** from the [GitHub Releases](https://github.com/Prohith45/superinstall-unified/releases) page.
2. Install it via `apt` (creates an isolated runtime environment under `/usr/share/superinstall/venv` with no global Python conflicts):

```bash
sudo apt install ./superinstall-unified_all.deb
```

3. Launch **SuperInstall** from the Ubuntu Applications menu or run `superinstall` in your terminal.

---

### Option 2: From GitHub Source (Clone → Build `.deb` or Run Dev)

#### Build & Install Native `.deb`

```bash
git clone https://github.com/Prohith45/superinstall-unified.git
cd superinstall-unified
./build_deb.sh
sudo apt install ./superinstall-unified_all.deb
```

#### Run Directly in a Virtual Environment (Development)

```bash
git clone https://github.com/Prohith45/superinstall-unified.git
cd superinstall-unified
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

Run the test suite:

```bash
./.venv/bin/python -m unittest discover -s tests -v
```

---

## 🖥️ Usage

* **Drag & Drop / File Picker:** Launch SuperInstall and drop any supported installer or archive onto the dropzone (or click **Select File**).
* **Archive Confirmation Dialog:** When dropping `.tar.gz`, `.tar.xz`, `.tgz`, or `.zip`, background `QThread` inspection opens a Midnight confirmation dialog where you can customize the **Application Name** and pick from ranked **ELF / script executables**.
* **Right-Click "Open With" in Ubuntu Files:** SuperInstall registers optional `MimeType` associations for `.deb`, `.AppImage`, `.tar.gz`, `.tar.xz`, and `.zip` without hijacking your default archive manager for normal extraction.
* **CLI Launch:** Open any file directly from your terminal or scripts:
  ```bash
  superinstall /path/to/app.tar.gz
  ```
* **Search Flatpak & Snap:** Switch to the **Search** tab to search Flathub and Snapcraft concurrently (`All`, `Flatpak`, `Snap`), see verified & `--classic` confinement indicators, and install directly with live progress. If you drop an uncompiled source archive (e.g. `hidamari-main.zip`), click **Search Flatpak & Snap** in the warning dialog to jump straight to official packages.
* **Manage & 1-Click Uninstall:** Switch to the **Manage** tab to search installed apps (`.desktop`, `ARCHIVE`, `APPIMAGE`, `FLATPAK`, `SNAP`) and remove them—including app files, symlinks, icons, `.desktop` shortcuts, and `registry.json` entries—in one click.

---

## 🙏 Credits & License

This project builds on and combines ideas from two open-source projects:

* **[gonzaroman/superinstall](https://github.com/gonzaroman/superinstall)** — Original PySide6 Midnight UI, `.deb` / `AppImage` / `Flatpak` / `Snap` managers, and Debian packaging foundation.
* **[moalmatry/tar-app-installer](https://github.com/moalmatry/tar-app-installer)** — Reference logic for safe archive extraction, ELF/shebang executable ranking, icon discovery, `.desktop` generation, and JSON registry tracking.

Licensed under the **GNU General Public License v3.0 (GPL-3.0)**. See [LICENSE](LICENSE) for full terms.
