"""Standalone, GUI-independent installer for .tar.gz, .tar.xz, and .zip archives."""
from __future__ import annotations

import configparser
import html
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import tarfile
import tempfile
import time
import urllib.parse
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

SUPPORTED_ARCHIVE_EXTENSIONS = (
    ".tar.gz",
    ".tgz",
    ".tar.xz",
    ".txz",
    ".tar.bz2",
    ".tbz2",
    ".tar",
    ".zip",
)

SOURCE_BUILD_MARKERS = frozenset({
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
})

HELPER_BINARY_SUBSTRINGS = (
    "crashpad",
    "chrome-sandbox",
    "nacl_helper",
    "minidump_stackwalk",
    "crash_reporter",
)

HELPER_NAME_PATTERNS = (
    re.compile(r"^uninstall", re.IGNORECASE),
    re.compile(r"^(pre|post)install", re.IGNORECASE),
    re.compile(r"[-_]helper$", re.IGNORECASE),
    re.compile(r"^helper(\.[a-z0-9]+)?$", re.IGNORECASE),
    re.compile(r"^xdg-(open|email|settings)$", re.IGNORECASE),
    re.compile(r"^sandbox$", re.IGNORECASE),
)

INSTALLER_OR_UPDATER_PATTERN = re.compile(
    r"^(install|setup|updat(e|er))([-_.].*)?$",
    re.IGNORECASE,
)

IGNORED_EXEC_PATTERNS = (
    re.compile(r"\.so(\.\d+)*$", re.IGNORECASE),
    re.compile(r"\.(a|o|la|dylib|dll|exe|pyc|pyo)$", re.IGNORECASE),
    re.compile(r"\.(h|hpp|c|cc|cpp|rs|go|java|ts|tsx|jsx)$", re.IGNORECASE),
    re.compile(r"\.(txt|md|rst|json|yaml|yml|toml|xml|html|css|desktop)$", re.IGNORECASE),
    re.compile(r"\.(png|svg|jpg|jpeg|webp|ico|xpm|gif|woff2?|ttf|otf)$", re.IGNORECASE),
)

ET_EXEC = 2
ET_DYN = 3


class ArchiveInstallerError(Exception):
    """Base exception for archive installation failures."""


class ArchiveError(ArchiveInstallerError):
    """Raised when an archive is invalid, corrupted, or fails security checks."""


class SourceCodeArchiveError(ArchiveInstallerError):
    """Raised when an archive contains uncompiled source code instead of binaries."""


class NoExecutableFoundError(ArchiveInstallerError):
    """Raised when no valid executable candidate can be found in the archive."""


@dataclass
class InstallPaths:
    """Resolved destination paths for user-scoped archive installations."""

    apps_dir: Path
    registry_file: Path
    bin_dir: Path
    desktop_dir: Path
    pixmaps_dir: Path
    hicolor_dir: Path

    @classmethod
    def for_home(cls, home_dir: str | Path | None = None) -> InstallPaths:
        home = Path(home_dir).expanduser().resolve() if home_dir else Path.home().resolve()
        apps_dir = home / ".local" / "share" / "superinstall-apps"
        return cls(
            apps_dir=apps_dir,
            registry_file=apps_dir / "registry.json",
            bin_dir=home / ".local" / "bin",
            desktop_dir=home / ".local" / "share" / "applications",
            pixmaps_dir=home / ".local" / "share" / "pixmaps",
            hicolor_dir=home / ".local" / "share" / "icons" / "hicolor",
        )


@dataclass
class CandidateExecutable:
    """Potential executable detected inside an extracted archive."""

    rel_path: str
    name: str
    score: int
    is_elf: bool
    is_script: bool


@dataclass
class CandidateIcon:
    """Icon candidate found inside an extracted archive."""

    rel_path: str
    format: str
    width: int
    height: int
    score: int


@dataclass
class DetectedApp:
    """Metadata and ranked candidates extracted from an archive."""

    name: str
    slug: str
    version: str
    comment: str
    categories: list[str] = field(default_factory=lambda: ["Utility"])
    terminal: bool = False
    inner_root: str = ""
    candidates_exec: list[CandidateExecutable] = field(default_factory=list)
    selected_exec: str | None = None
    candidates_icon: list[CandidateIcon] = field(default_factory=list)
    selected_icon: str | None = None
    existing_desktop_path: str | None = None


@dataclass
class InstallConfig:
    """Resolved installation configuration."""

    app_name: str
    app_slug: str
    version: str = "1.0.0"
    comment: str = ""
    categories: list[str] = field(default_factory=lambda: ["Utility"])
    exec_rel_path: str = ""
    icon_rel_path: str | None = None
    custom_icon_path: str | None = None
    terminal: bool = False


@dataclass
class InstalledApp:
    """Persisted registry record for an installed archive application."""

    id: str
    name: str
    version: str
    comment: str
    categories: list[str]
    install_dir: str
    binary_path: str
    symlink_path: str
    desktop_file: str
    icon_path: str | None
    installed_at: float
    archive_source: str | None = None
    size_bytes: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> InstalledApp:
        return cls(
            id=data.get("id", ""),
            name=data.get("name", ""),
            version=data.get("version", "1.0.0"),
            comment=data.get("comment", ""),
            categories=list(data.get("categories", ["Utility"])),
            install_dir=data.get("install_dir", ""),
            binary_path=data.get("binary_path", ""),
            symlink_path=data.get("symlink_path", ""),
            desktop_file=data.get("desktop_file", ""),
            icon_path=data.get("icon_path"),
            installed_at=float(data.get("installed_at", 0.0)),
            archive_source=data.get("archive_source"),
            size_bytes=int(data.get("size_bytes", 0)),
        )


def parse_archive_argument(arg: str | Path | None) -> Path | None:
    """Parses a filesystem path or file:// URI into a validated archive Path."""
    if not arg:
        return None
    raw = str(arg).strip().strip("'\"")
    if not raw:
        return None
    if raw.startswith("file://"):
        parsed = urllib.parse.urlparse(raw)
        path_str = urllib.parse.unquote(parsed.path)
    else:
        path_str = raw
    try:
        resolved = Path(path_str).expanduser().resolve()
        return resolved if resolved.is_file() else None
    except OSError:
        return None


def is_supported_archive(file_path: str | Path) -> bool:
    """Checks extension and magic bytes to determine if a file is a supported archive."""
    path = Path(file_path)
    if not path.is_file():
        return False

    name_lower = path.name.lower()
    if any(name_lower.endswith(ext) for ext in SUPPORTED_ARCHIVE_EXTENSIONS):
        return True

    try:
        with open(path, "rb") as f:
            header = f.read(265)
        if header.startswith(b"\x1f\x8b"):
            return True
        if header.startswith(b"BZh"):
            return True
        if header.startswith(b"\xfd7zXZ\x00"):
            return True
        if header.startswith(b"PK\x03\x04"):
            return True
        if len(header) >= 262 and header[257:262] == b"ustar":
            return True
    except OSError:
        return False
    return False


def is_safe_path(target_dir: Path, candidate_path: Path) -> bool:
    """Returns True only if candidate_path resolves inside target_dir."""
    try:
        resolved_target = os.path.realpath(target_dir)
        resolved_candidate = os.path.realpath(candidate_path)
        return os.path.commonpath([resolved_target, resolved_candidate]) == resolved_target
    except Exception:
        return False


def _validate_archive_member_name(member_name: str, dst: Path) -> Path:
    """Validates a relative archive member name against Zip-Slip traversal."""
    if not member_name:
        raise ArchiveError("Empty entry name encountered in archive.")
    # Normalize Windows-style separators before checking traversal.
    normalized = member_name.replace("\\", "/")
    if normalized.startswith("/") or "\x00" in normalized:
        raise ArchiveError(f"Unsafe absolute or null-byte archive path: {member_name}")
    parts = [p for p in normalized.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise ArchiveError(f"Path traversal detected in archive entry: {member_name}")

    target_path = dst / normalized
    if not is_safe_path(dst, target_path):
        raise ArchiveError(f"Path traversal detected in archive entry: {member_name}")
    return target_path


def extract_archive_safely(
    archive_path: str | Path,
    dest_dir: str | Path,
    progress_callback: Callable[[float, str], None] | None = None,
) -> Path:
    """Extracts .tar.*, or .zip into dest_dir with strict Zip-Slip protection."""
    src = Path(archive_path).expanduser().resolve()
    dst = Path(dest_dir).expanduser().resolve()

    if not src.is_file():
        raise ArchiveError(f"Archive file not found: {src}")

    dst.mkdir(parents=True, exist_ok=True)
    name_lower = src.name.lower()

    if zipfile.is_zipfile(src):
        _extract_zip_safely(src, dst, progress_callback)
    elif tarfile.is_tarfile(src) or name_lower.endswith(
        (".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2", ".tar")
    ):
        _extract_tar_safely(src, dst, progress_callback)
    elif name_lower.endswith(".zip"):
        _extract_zip_safely(src, dst, progress_callback)
    else:
        raise ArchiveError(f"Unsupported or corrupted archive format: {src.name}")

    return dst


def _extract_tar_safely(
    src: Path,
    dst: Path,
    progress_callback: Callable[[float, str], None] | None = None,
) -> None:
    try:
        with tarfile.open(src, "r:*") as tar:
            members = tar.getmembers()
            total = len(members)

            for m in members:
                if m.isdev() or m.ischr() or m.isblk() or m.isfifo():
                    raise ArchiveError(f"Unsupported special file in archive: {m.name}")

                target_path = _validate_archive_member_name(m.name, dst)

                if m.issym():
                    link = m.linkname.replace("\\", "/")
                    if link.startswith("/") or "\x00" in link:
                        raise ArchiveError(f"Unsafe symlink target in archive: {m.name} -> {m.linkname}")
                    if not is_safe_path(dst, target_path.parent / link):
                        raise ArchiveError(f"Symlink escapes extraction directory: {m.name} -> {m.linkname}")
                elif m.islnk():
                    link = m.linkname.replace("\\", "/")
                    if link.startswith("/") or "\x00" in link:
                        raise ArchiveError(f"Unsafe hardlink target in archive: {m.name} -> {m.linkname}")
                    if not is_safe_path(dst, dst / link):
                        raise ArchiveError(f"Hardlink escapes extraction directory: {m.name} -> {m.linkname}")

            for idx, m in enumerate(members):
                if hasattr(tarfile, "data_filter"):
                    tar.extract(m, path=dst, filter="data")
                else:
                    tar.extract(m, path=dst)
                if progress_callback and total > 0:
                    progress_callback((idx + 1) / total, m.name)
    except ArchiveError:
        raise
    except (tarfile.TarError, OSError) as exc:
        raise ArchiveError(f"Failed to extract tar archive: {exc}") from exc


def _extract_zip_safely(
    src: Path,
    dst: Path,
    progress_callback: Callable[[float, str], None] | None = None,
) -> None:
    try:
        with zipfile.ZipFile(src, "r") as zf:
            infolist = zf.infolist()
            total = len(infolist)

            for info in infolist:
                target_path = _validate_archive_member_name(info.filename, dst)
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    link_target = zf.read(info).decode("utf-8", errors="replace").strip()
                    if link_target.startswith("/") or not is_safe_path(dst, target_path.parent / link_target):
                        raise ArchiveError(
                            f"Unsafe symlink entry in zip archive: {info.filename} -> {link_target}"
                        )

            for idx, info in enumerate(infolist):
                extracted = Path(zf.extract(info, path=dst))
                unix_mode = (info.external_attr >> 16) & 0o777
                if unix_mode and not info.is_dir() and extracted.exists() and not extracted.is_symlink():
                    try:
                        os.chmod(extracted, unix_mode)
                    except OSError:
                        pass
                if progress_callback and total > 0:
                    progress_callback((idx + 1) / total, info.filename)
    except ArchiveError:
        raise
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchiveError(f"Failed to extract zip archive: {exc}") from exc


def clean_app_name(raw_name: str) -> str:
    """Converts an archive or directory name into a clean display title."""
    s = raw_name
    for ext in SUPPORTED_ARCHIVE_EXTENSIONS:
        if s.lower().endswith(ext):
            s = s[: -len(ext)]
            break

    patterns = (
        r"[-_](linux|ubuntu|debian|windows|darwin|macos|x86[-_]64|amd64|x64|x86|i386|i686|arm64|aarch64|portable|bin|appimage|tar|gz|xz|zip)\b",
        r"[-_]v?\d+(\.\d+)*(-[a-zA-Z0-9.]+)?\b",
    )
    for pat in patterns:
        s = re.sub(pat, "", s, flags=re.IGNORECASE)

    clean = re.sub(r"[-_]+", " ", s).strip()
    if clean.islower() or clean.isupper():
        return clean.title()
    return clean if clean else raw_name


def clean_slug(name: str) -> str:
    """Converts an application name into a filesystem-safe identifier."""
    slug = re.sub(r"[^a-zA-Z0-9-_]+", "-", name.lower()).strip("-")
    return slug if slug else "custom-app"


def extract_version(text: str) -> str:
    """Parses a semantic version string from text or filename."""
    cleaned = re.sub(
        r"[-_](linux|ubuntu|debian|windows|darwin|macos|x86[-_]64|amd64|x64|x86|i386|i686|arm64|aarch64|portable|bin|tar|gz|xz|bz2|zip)\b",
        "",
        text,
        flags=re.IGNORECASE,
    )
    match = re.search(r"\bv?(\d+\.\d+(?:\.\d+)?(?:-(?:alpha|beta|rc|dev|pre)[a-zA-Z0-9.]*)?)\b", cleaned, re.IGNORECASE)
    return match.group(1) if match else "1.0.0"


def _read_elf_type(path: Path) -> int | None:
    """Returns ELF e_type (ET_EXEC=2, ET_DYN=3, etc.) or None if not an ELF file."""
    try:
        with open(path, "rb") as f:
            hdr = f.read(20)
        if len(hdr) < 18 or hdr[:4] != b"\x7fELF":
            return None
        ei_data = hdr[5]
        endian = "<" if ei_data == 1 else ">" if ei_data == 2 else None
        if not endian:
            return None
        (e_type,) = struct.unpack(f"{endian}H", hdr[16:18])
        return e_type
    except OSError:
        return None


def is_elf_executable(path: Path) -> bool:
    """Checks whether path is a compiled ELF executable (excluding .so/object files)."""
    if not path.is_file() or path.is_symlink():
        return False
    name_lower = path.name.lower()
    if re.search(r"\.so(\.\d+)*$", name_lower) or name_lower.endswith((".o", ".a", ".la")):
        return False
    e_type = _read_elf_type(path)
    return e_type in (ET_EXEC, ET_DYN)


def is_shell_script(path: Path) -> bool:
    """Checks whether path starts with a #! shebang."""
    if not path.is_file() or path.is_symlink():
        return False
    try:
        with open(path, "rb") as f:
            return f.read(2) == b"#!"
    except OSError:
        return False


def get_png_dimensions(path: Path) -> tuple[int, int]:
    """Reads width and height from a PNG IHDR chunk without external libraries."""
    try:
        with open(path, "rb") as f:
            data = f.read(24)
        if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
            w = int.from_bytes(data[16:20], byteorder="big")
            h = int.from_bytes(data[20:24], byteorder="big")
            return w, h
    except OSError:
        pass
    return 0, 0


def _resolve_root_dir(base_path: Path) -> tuple[Path, str]:
    """Unwraps a single top-level directory if the archive has one."""
    entries = [p for p in base_path.iterdir() if p.name not in (".", "..")]
    if len(entries) == 1 and entries[0].is_dir() and not entries[0].is_symlink():
        return entries[0], entries[0].name
    return base_path, ""


def _is_helper_or_ignored_binary(path: Path) -> bool:
    """Returns True for shared libs, crashpad, chrome-sandbox, and helper scripts."""
    name_lower = path.name.lower()
    if any(pat.search(name_lower) for pat in IGNORED_EXEC_PATTERNS):
        return True
    if any(sub in name_lower for sub in HELPER_BINARY_SUBSTRINGS):
        return True
    if any(pat.search(name_lower) for pat in HELPER_NAME_PATTERNS):
        return True
    return False


def reject_if_source_archive(extract_dir: str | Path) -> None:
    """Raises SourceCodeArchiveError if the archive contains build files and no ELF executables."""
    base_path = Path(extract_dir).resolve()
    root_dir, _ = _resolve_root_dir(base_path)

    found_markers: list[str] = []
    has_compiled_elf = False

    for p in root_dir.rglob("*"):
        if not p.is_file() or p.is_symlink():
            continue
        if p.name in SOURCE_BUILD_MARKERS and p.name not in found_markers:
            found_markers.append(p.name)
        if not has_compiled_elf and is_elf_executable(p):
            has_compiled_elf = True

    if found_markers and not has_compiled_elf:
        markers_str = ", ".join(sorted(found_markers))
        raise SourceCodeArchiveError(
            f"Source code archives are not supported (detected {markers_str} with no compiled ELF executable). "
            "Please build the project first or download a prebuilt binary release."
        )


def _parse_desktop_metadata(
    desktop_file: Path,
    default_name: str,
    default_slug: str,
) -> dict[str, Any]:
    """Parses Name, Comment, Categories, Terminal, Exec, Icon from a .desktop file."""
    meta: dict[str, Any] = {
        "name": default_name,
        "slug": default_slug,
        "comment": f"{default_name} Application",
        "categories": ["Utility"],
        "terminal": False,
        "preferred_exec_name": None,
        "preferred_icon_name": None,
        "preferred_icon_stem": None,
    }
    try:
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(desktop_file, encoding="utf-8")
        if not parser.has_section("Desktop Entry"):
            return meta
        sec = parser["Desktop Entry"]
        if sec.get("Name"):
            meta["name"] = sec["Name"].strip()
            meta["slug"] = clean_slug(meta["name"])
        if sec.get("Comment"):
            meta["comment"] = sec["Comment"].strip()
        elif sec.get("GenericName"):
            meta["comment"] = sec["GenericName"].strip()
        if sec.get("Categories"):
            cats = [c.strip() for c in sec["Categories"].split(";") if c.strip()]
            if cats:
                meta["categories"] = cats
        if "Terminal" in sec:
            meta["terminal"] = sec.getboolean("Terminal", fallback=False)
        if sec.get("Exec"):
            raw_exec = sec["Exec"].split()[0].strip("\"'")
            meta["preferred_exec_name"] = Path(raw_exec).name
        if sec.get("Icon"):
            raw_icon = sec["Icon"].strip("\"'")
            meta["preferred_icon_name"] = Path(raw_icon).name
            meta["preferred_icon_stem"] = Path(raw_icon).stem
    except Exception:
        pass
    return meta


def scan_candidate_executables(
    base_path: Path,
    root_dir: Path,
    app_slug: str,
    preferred_exec_name: str | None = None,
) -> list[CandidateExecutable]:
    """Scans root_dir for compiled ELF binaries and shebang scripts, returning a ranked list."""
    candidates: list[CandidateExecutable] = []

    for p in root_dir.rglob("*"):
        if not p.is_file() or p.is_symlink():
            continue
        if _is_helper_or_ignored_binary(p):
            continue

        is_elf = is_elf_executable(p)
        is_script = is_shell_script(p)
        is_exec_bit = os.access(p, os.X_OK)

        # Require either ELF executable magic or a #! shebang script.
        if not (is_elf or is_script):
            continue

        score = 0
        rel_to_root = p.relative_to(root_dir)
        depth = len(rel_to_root.parts)
        score -= depth * 5

        if is_elf:
            score += 40
        if is_script:
            score += 20
        if is_exec_bit:
            score += 15

        stem_lower = p.stem.lower()
        name_lower = p.name.lower()
        is_setup_or_updater = bool(
            INSTALLER_OR_UPDATER_PATTERN.match(p.name)
            or INSTALLER_OR_UPDATER_PATTERN.match(p.stem)
        )

        if is_setup_or_updater:
            # Strictly penalize install.sh, setup.sh, and updater scripts below compiled ELF binaries.
            score -= 200
        else:
            if preferred_exec_name and (p.name == preferred_exec_name or p.stem == preferred_exec_name):
                score += 120

            if stem_lower == app_slug or name_lower == app_slug:
                score += 70
            elif app_slug and app_slug in stem_lower:
                score += 35

            if stem_lower in ("start", "run", "launch", "app", "main", "apprun"):
                score += 25

            if len(rel_to_root.parts) == 1:
                score += 30
            elif len(rel_to_root.parts) == 2 and rel_to_root.parts[0] in ("bin", "usr"):
                score += 25
            elif len(rel_to_root.parts) == 3 and rel_to_root.parts[:2] == ("usr", "bin"):
                score += 25

        if any(kw in stem_lower for kw in ("daemon", "node", "helper", "worker")):
            score -= 60

        candidates.append(
            CandidateExecutable(
                rel_path=str(p.relative_to(base_path)),
                name=p.name,
                score=score,
                is_elf=is_elf,
                is_script=is_script,
            )
        )

    candidates.sort(key=lambda c: (c.score, c.is_elf, -len(c.rel_path)), reverse=True)
    return candidates


def scan_candidate_icons(
    base_path: Path,
    root_dir: Path,
    app_slug: str,
    preferred_icon_name: str | None = None,
    preferred_icon_stem: str | None = None,
) -> list[CandidateIcon]:
    """Scans root_dir for icon assets and returns a ranked list."""
    candidates: list[CandidateIcon] = []

    for p in root_dir.rglob("*"):
        if not p.is_file() or p.is_symlink():
            continue
        ext = p.suffix.lower()
        if ext not in (".svg", ".png", ".xpm", ".ico"):
            continue

        stem_lower = p.stem.lower()
        score = 0
        w, h = 0, 0

        if ext == ".svg":
            score += 75
            w, h = 512, 512
        elif ext == ".png":
            w, h = get_png_dimensions(p)
            if w == 0:
                dim_match = re.search(r"(\d+)", stem_lower)
                if dim_match:
                    val = int(dim_match.group(1))
                    if val in (16, 24, 32, 48, 64, 128, 256, 512, 1024):
                        w, h = val, val
            if w >= 512:
                score += 65
            elif w >= 256:
                score += 55
            elif w >= 128:
                score += 45
            elif w >= 64:
                score += 30
            elif w >= 48:
                score += 20
            elif w >= 32:
                score += 15
            else:
                score += 5
        elif ext == ".xpm":
            score += 10
        elif ext == ".ico":
            score += 5

        if preferred_icon_name and (
            p.name == preferred_icon_name
            or p.stem == preferred_icon_name
            or (preferred_icon_stem and p.stem == preferred_icon_stem)
        ):
            score += 150

        if stem_lower == app_slug:
            score += 60
        elif stem_lower in ("icon", "logo", "app"):
            score += 45
        elif re.search(r"(^|[-_])(logo|icon|app)([-_0-9]|$)", stem_lower):
            score += 35
        elif app_slug and app_slug in stem_lower:
            score += 30

        if any(
            kw in stem_lower
            for kw in ("white", "black", "dark", "light", "mono", "symbolic", "tray", "badge", "indicator", "status")
        ):
            score -= 40

        if any(part in ("icons", "pixmaps", "assets", "img", "images", "res", "resources") for part in p.parts):
            score += 20
        if any(part in ("hicolor", "apps", "512x512", "256x256", "128x128", "scalable") for part in p.parts):
            score += 20

        candidates.append(
            CandidateIcon(
                rel_path=str(p.relative_to(base_path)),
                format=ext.lstrip("."),
                width=w,
                height=h,
                score=score,
            )
        )

    candidates.sort(key=lambda c: (c.score, c.width * c.height), reverse=True)
    return candidates


def detect_app(extract_dir: str | Path, source_archive_name: str = "") -> DetectedApp:
    """Validates non-source archive contents and detects executable/icon candidates."""
    base_path = Path(extract_dir).resolve()
    reject_if_source_archive(base_path)

    root_dir, inner_root_rel = _resolve_root_dir(base_path)
    base_name_guess = source_archive_name or root_dir.name
    default_name = clean_app_name(base_name_guess)
    default_slug = clean_slug(default_name)
    app_version = extract_version(source_archive_name or root_dir.name)

    desktop_files = sorted(
        (p for p in root_dir.rglob("*.desktop") if p.is_file()),
        key=lambda p: len(p.relative_to(root_dir).parts),
    )
    existing_desktop = desktop_files[0] if desktop_files else None

    if existing_desktop:
        meta = _parse_desktop_metadata(existing_desktop, default_name, default_slug)
    else:
        meta = {
            "name": default_name,
            "slug": default_slug,
            "comment": f"{default_name} Application",
            "categories": ["Utility"],
            "terminal": False,
            "preferred_exec_name": None,
            "preferred_icon_name": None,
            "preferred_icon_stem": None,
        }

    candidates_exec = scan_candidate_executables(
        base_path=base_path,
        root_dir=root_dir,
        app_slug=meta["slug"],
        preferred_exec_name=meta["preferred_exec_name"],
    )
    candidates_icon = scan_candidate_icons(
        base_path=base_path,
        root_dir=root_dir,
        app_slug=meta["slug"],
        preferred_icon_name=meta["preferred_icon_name"],
        preferred_icon_stem=meta["preferred_icon_stem"],
    )

    return DetectedApp(
        name=meta["name"],
        slug=meta["slug"],
        version=app_version,
        comment=meta["comment"],
        categories=meta["categories"],
        terminal=meta["terminal"],
        inner_root=inner_root_rel,
        candidates_exec=candidates_exec,
        selected_exec=candidates_exec[0].rel_path if candidates_exec else None,
        candidates_icon=candidates_icon,
        selected_icon=candidates_icon[0].rel_path if candidates_icon else None,
        existing_desktop_path=str(existing_desktop.relative_to(base_path)) if existing_desktop else None,
    )


def generate_fallback_svg_icon(app_name: str, dest_path: Path) -> Path:
    """Generates a clean vector SVG icon from the application's initial letter."""
    initial = html.escape((app_name.strip()[:1] or "A").upper())
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    hue = sum(ord(ch) for ch in app_name) * 37 % 360
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 256 256">\n'
        "  <defs>\n"
        '    <linearGradient id="grad" x1="0%" y1="0%" x2="100%" y2="100%">\n'
        f'      <stop offset="0%" stop-color="hsl({hue}, 80%, 55%)" />\n'
        f'      <stop offset="100%" stop-color="hsl({(hue + 45) % 360}, 85%, 40%)" />\n'
        "    </linearGradient>\n"
        "  </defs>\n"
        '  <rect width="256" height="256" rx="56" fill="url(#grad)" />\n'
        '  <text x="128" y="165" font-family="system-ui, -apple-system, sans-serif" '
        f'font-size="120" font-weight="bold" fill="#ffffff" text-anchor="middle">{initial}</text>\n'
        "</svg>\n"
    )
    with open(dest_path, "w", encoding="utf-8") as f:
        f.write(svg)
    os.chmod(dest_path, 0o644)
    return dest_path


def _get_dir_size(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for fname in files:
            fp = os.path.join(root, fname)
            if not os.path.islink(fp):
                try:
                    total += os.path.getsize(fp)
                except OSError:
                    pass
    return total


def _refresh_desktop_caches(desktop_dir: Path, hicolor_dir: Path) -> None:
    try:
        if shutil.which("update-desktop-database") and desktop_dir.is_dir():
            subprocess.run(["update-desktop-database", str(desktop_dir)], check=False, capture_output=True)
        if shutil.which("gtk-update-icon-cache") and hicolor_dir.is_dir():
            subprocess.run(["gtk-update-icon-cache", "-q", "-t", str(hicolor_dir)], check=False, capture_output=True)
    except Exception:
        pass


def _load_registry_dict(registry_file: Path) -> dict[str, InstalledApp]:
    apps: dict[str, InstalledApp] = {}
    if not registry_file.is_file():
        return apps
    try:
        with open(registry_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        for item in data.get("apps", []):
            app = InstalledApp.from_dict(item)
            if app.id:
                apps[app.id] = app
    except Exception:
        pass
    return apps


def _write_registry_dict(registry_file: Path, apps: dict[str, InstalledApp]) -> None:
    registry_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = registry_file.with_suffix(".json.tmp")
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump({"apps": [a.to_dict() for a in apps.values()]}, f, indent=2)
    os.replace(tmp_file, registry_file)


def list_installed_archive_apps(home_dir: str | Path | None = None) -> list[InstalledApp]:
    """Returns all installed archive applications sorted alphabetically."""
    paths = InstallPaths.for_home(home_dir)
    apps = _load_registry_dict(paths.registry_file)
    return sorted(apps.values(), key=lambda a: a.name.lower())


def get_installed_archive_app(app_id_or_name: str, home_dir: str | Path | None = None) -> InstalledApp | None:
    """Finds an installed archive application by ID or case-insensitive name."""
    query = app_id_or_name.strip().lower()
    for app in list_installed_archive_apps(home_dir=home_dir):
        if app.id.lower() == query or app.name.lower() == query:
            return app
    return None


def _deploy_icon(
    config: InstallConfig,
    detected: DetectedApp,
    extracted_root: Path,
    app_install_dir: Path,
    paths: InstallPaths,
) -> str:
    """Deploys an SVG/PNG icon or generates a fallback SVG icon; returns final icon path."""
    source_icon: Path | None = None

    if config.custom_icon_path and Path(config.custom_icon_path).is_file():
        source_icon = Path(config.custom_icon_path)
    elif config.icon_rel_path:
        icon_rel = config.icon_rel_path
        if detected.inner_root and icon_rel.startswith(f"{detected.inner_root}/"):
            icon_rel = icon_rel[len(detected.inner_root) + 1 :]
        for candidate in (
            app_install_dir / icon_rel,
            extracted_root / config.icon_rel_path,
            extracted_root / icon_rel,
            app_install_dir / Path(config.icon_rel_path).name,
        ):
            if candidate.is_file():
                source_icon = candidate
                break

    if source_icon and source_icon.suffix.lower() == ".svg":
        dest_pixmap = paths.pixmaps_dir / f"{config.app_slug}.svg"
        dest_hicolor = paths.hicolor_dir / "scalable" / "apps" / f"{config.app_slug}.svg"
        dest_hicolor.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_icon, dest_pixmap)
        shutil.copy2(source_icon, dest_hicolor)
        os.chmod(dest_pixmap, 0o644)
        os.chmod(dest_hicolor, 0o644)
        return str(dest_pixmap)

    if source_icon and source_icon.suffix.lower() == ".png":
        dest_pixmap = paths.pixmaps_dir / f"{config.app_slug}.png"
        shutil.copy2(source_icon, dest_pixmap)
        os.chmod(dest_pixmap, 0o644)
        w, _ = get_png_dimensions(dest_pixmap)
        size = next((s for s in (512, 256, 128, 64, 48, 32, 24, 16) if w >= s), 256)
        dest_hicolor = paths.hicolor_dir / f"{size}x{size}" / "apps" / f"{config.app_slug}.png"
        dest_hicolor.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dest_pixmap, dest_hicolor)
        os.chmod(dest_hicolor, 0o644)
        return str(dest_pixmap)

    # Fallback vector SVG when no usable PNG/SVG icon is present.
    dest_pixmap = paths.pixmaps_dir / f"{config.app_slug}.svg"
    dest_hicolor = paths.hicolor_dir / "scalable" / "apps" / f"{config.app_slug}.svg"
    dest_hicolor.parent.mkdir(parents=True, exist_ok=True)
    generate_fallback_svg_icon(config.app_name, dest_pixmap)
    shutil.copy2(dest_pixmap, dest_hicolor)
    os.chmod(dest_hicolor, 0o644)
    return str(dest_pixmap)


def _resolve_target_binary(
    app_install_dir: Path,
    exec_rel_path: str,
    inner_root: str,
) -> Path:
    rel = exec_rel_path
    if inner_root and rel.startswith(f"{inner_root}/"):
        rel = rel[len(inner_root) + 1 :]
    candidate = app_install_dir / rel
    if candidate.is_file():
        return candidate
    fallback = app_install_dir / Path(exec_rel_path).name
    if fallback.is_file():
        return fallback
    raise NoExecutableFoundError(f"Selected executable '{exec_rel_path}' not found after installation.")


def _ensure_bundled_executables_chmod(app_install_dir: Path, target_binary: Path) -> None:
    """Applies executable permissions to target_binary and bundled ELF/shebang helper executables."""
    try:
        os.chmod(target_binary, os.stat(target_binary).st_mode | 0o755)
    except OSError:
        pass

    for p in app_install_dir.rglob("*"):
        if not p.is_file() or p.is_symlink():
            continue
        if is_elf_executable(p) or is_shell_script(p):
            try:
                os.chmod(p, os.stat(p).st_mode | 0o755)
            except OSError:
                pass


def _is_electron_app(app_install_dir: Path, target_binary: Path) -> bool:
    """Detects Electron/Chromium bundles by chrome-sandbox or resources/app.asar markers."""
    for base in {target_binary.parent, app_install_dir}:
        if (base / "chrome-sandbox").exists():
            return True
        if (base / "resources" / "app.asar").exists() or (base / "resources" / "default_app.asar").exists():
            return True
    return False


def _apparmor_restricts_userns() -> bool:
    """Returns True if Ubuntu/Linux AppArmor restricts unprivileged user namespaces."""
    sys_flag = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
    try:
        return sys_flag.is_file() and sys_flag.read_text(encoding="utf-8").strip() == "1"
    except OSError:
        return False


def _needs_electron_no_sandbox(app_install_dir: Path, target_binary: Path) -> bool:
    """Returns True when an Electron bundle requires --no-sandbox for user-local launches."""
    if not _is_electron_app(app_install_dir, target_binary):
        return False
    for base in {target_binary.parent, app_install_dir}:
        sandbox = base / "chrome-sandbox"
        if sandbox.is_file():
            try:
                st = os.stat(sandbox)
                if st.st_uid == 0 and (st.st_mode & 0o4000):
                    return False
            except OSError:
                pass
    return _apparmor_restricts_userns() or any(
        (b / "chrome-sandbox").is_file() for b in (target_binary.parent, app_install_dir)
    )


def install_detected_app(
    extracted_root: str | Path,
    detected: DetectedApp,
    config: InstallConfig | None = None,
    source_archive: str | Path | None = None,
    home_dir: str | Path | None = None,
    progress_callback: Callable[[float, str], None] | None = None,
) -> InstalledApp:
    """Deploys an already-extracted & detected archive into ~/.local/share/superinstall-apps."""
    root = Path(extracted_root).resolve()
    paths = InstallPaths.for_home(home_dir)

    if config is None:
        if not detected.selected_exec:
            raise NoExecutableFoundError("No compiled ELF executable or launcher script found in archive.")
        config = InstallConfig(
            app_name=detected.name,
            app_slug=clean_slug(detected.slug or detected.name),
            version=detected.version,
            comment=detected.comment,
            categories=list(detected.categories) or ["Utility"],
            exec_rel_path=detected.selected_exec,
            icon_rel_path=detected.selected_icon,
            terminal=detected.terminal,
        )

    if not config.exec_rel_path:
        raise NoExecutableFoundError("No executable path configured for installation.")

    if progress_callback:
        progress_callback(0.55, "Preparing installation directories...")

    paths.apps_dir.mkdir(parents=True, exist_ok=True)
    paths.bin_dir.mkdir(parents=True, exist_ok=True)
    paths.desktop_dir.mkdir(parents=True, exist_ok=True)
    paths.pixmaps_dir.mkdir(parents=True, exist_ok=True)
    (paths.hicolor_dir / "scalable" / "apps").mkdir(parents=True, exist_ok=True)

    app_install_dir = paths.apps_dir / config.app_slug
    if app_install_dir.exists():
        shutil.rmtree(app_install_dir)

    src_files = (root / detected.inner_root) if (detected.inner_root and (root / detected.inner_root).is_dir()) else root
    if progress_callback:
        progress_callback(0.65, f"Installing files into {app_install_dir}...")
    shutil.copytree(src_files, app_install_dir, symlinks=True)

    target_binary = _resolve_target_binary(app_install_dir, config.exec_rel_path, detected.inner_root)
    _ensure_bundled_executables_chmod(app_install_dir, target_binary)

    symlink_path = paths.bin_dir / config.app_slug
    if symlink_path.is_symlink() or symlink_path.exists():
        symlink_path.unlink()
    os.symlink(target_binary, symlink_path)

    if progress_callback:
        progress_callback(0.8, "Configuring icon and desktop launcher...")

    final_icon_path = _deploy_icon(config, detected, root, app_install_dir, paths)

    categories_str = ";".join(config.categories or ["Utility"])
    if not categories_str.endswith(";"):
        categories_str += ";"
    terminal_str = "true" if config.terminal else "false"
    desktop_file_path = paths.desktop_dir / f"{config.app_slug}.desktop"

    extra_args = "--no-sandbox " if _needs_electron_no_sandbox(app_install_dir, target_binary) else ""
    exec_cmd = f'"{symlink_path}" {extra_args}%U'
    working_dir = target_binary.parent
    desktop_content = (
        "[Desktop Entry]\n"
        "Version=1.0\n"
        "Type=Application\n"
        f"Name={config.app_name}\n"
        f"Comment={config.comment or config.app_name}\n"
        f"Exec={exec_cmd}\n"
        f"Icon={final_icon_path}\n"
        f"Path={working_dir}\n"
        f"Terminal={terminal_str}\n"
        "StartupNotify=true\n"
        f"Categories={categories_str}\n"
    )
    with open(desktop_file_path, "w", encoding="utf-8") as f:
        f.write(desktop_content)
    os.chmod(desktop_file_path, 0o644)

    if progress_callback:
        progress_callback(0.9, "Refreshing desktop and icon caches...")
    _refresh_desktop_caches(paths.desktop_dir, paths.hicolor_dir)

    record = InstalledApp(
        id=config.app_slug,
        name=config.app_name,
        version=config.version,
        comment=config.comment,
        categories=list(config.categories) or ["Utility"],
        install_dir=str(app_install_dir),
        binary_path=str(target_binary),
        symlink_path=str(symlink_path),
        desktop_file=str(desktop_file_path),
        icon_path=final_icon_path,
        installed_at=time.time(),
        archive_source=str(Path(source_archive).resolve()) if source_archive else None,
        size_bytes=_get_dir_size(app_install_dir),
    )

    registry = _load_registry_dict(paths.registry_file)
    registry[record.id] = record
    _write_registry_dict(paths.registry_file, registry)

    if progress_callback:
        progress_callback(1.0, f"{config.app_name} installed successfully.")
    return record


def install_archive(
    archive_path: str | Path,
    exec_rel_path: str | None = None,
    icon_rel_path: str | None = None,
    app_name: str | None = None,
    home_dir: str | Path | None = None,
    progress_callback: Callable[[float, str], None] | None = None,
) -> InstalledApp:
    """Safely extracts, validates, and installs an application archive, always cleaning temp files."""
    src = Path(archive_path).expanduser().resolve()
    if not is_supported_archive(src):
        raise ArchiveError(f"Unsupported or missing archive: {src}")

    temp_dir = Path(tempfile.mkdtemp(prefix="superinstall_extract_"))
    try:
        def _extract_progress(frac: float, fname: str) -> None:
            if progress_callback:
                progress_callback(frac * 0.45, f"Extracting {fname}")

        extract_archive_safely(src, temp_dir, progress_callback=_extract_progress)

        if progress_callback:
            progress_callback(0.5, "Inspecting archive contents...")

        detected = detect_app(temp_dir, source_archive_name=src.name)
        if not detected.candidates_exec:
            raise NoExecutableFoundError(
                f"No compiled ELF executable or launcher script was detected inside {src.name}."
            )

        chosen_name = app_name.strip() if app_name and app_name.strip() else detected.name
        chosen_slug = clean_slug(chosen_name) if app_name and app_name.strip() else detected.slug
        chosen_exec = exec_rel_path or detected.selected_exec or detected.candidates_exec[0].rel_path
        chosen_icon = icon_rel_path if icon_rel_path is not None else detected.selected_icon

        config = InstallConfig(
            app_name=chosen_name,
            app_slug=chosen_slug,
            version=detected.version,
            comment=detected.comment,
            categories=list(detected.categories) or ["Utility"],
            exec_rel_path=chosen_exec,
            icon_rel_path=chosen_icon,
            terminal=detected.terminal,
        )
        return install_detected_app(
            extracted_root=temp_dir,
            detected=detected,
            config=config,
            source_archive=src,
            home_dir=home_dir,
            progress_callback=progress_callback,
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def uninstall_archive_app(app_id: str, home_dir: str | Path | None = None) -> tuple[bool, str]:
    """Deletes an archive-installed app's folder, .desktop file, symlink, icons, and registry entry."""
    paths = InstallPaths.for_home(home_dir)
    app = get_installed_archive_app(app_id, home_dir=home_dir)
    if not app:
        return False, f"Application '{app_id}' not found in archive registry."

    errors: list[str] = []

    if app.symlink_path:
        sym = Path(app.symlink_path)
        if sym.is_symlink() or sym.is_file():
            try:
                sym.unlink()
            except OSError as exc:
                errors.append(f"Failed removing symlink: {exc}")

    if app.desktop_file:
        dt = Path(app.desktop_file)
        if dt.is_file():
            try:
                dt.unlink()
            except OSError as exc:
                errors.append(f"Failed removing .desktop file: {exc}")

    if app.icon_path:
        ic = Path(app.icon_path)
        if ic.is_file():
            try:
                ic.unlink()
            except OSError:
                pass

    for ext in (".png", ".svg", ".ico", ".xpm"):
        pix = paths.pixmaps_dir / f"{app.id}{ext}"
        if pix.is_file():
            try:
                pix.unlink()
            except OSError:
                pass
    if paths.hicolor_dir.is_dir():
        for icon_file in paths.hicolor_dir.glob(f"*/apps/{app.id}.*"):
            try:
                icon_file.unlink()
            except OSError:
                pass

    if app.install_dir:
        inst = Path(app.install_dir)
        if inst.is_dir():
            try:
                shutil.rmtree(inst)
            except OSError as exc:
                errors.append(f"Failed removing install directory: {exc}")

    registry = _load_registry_dict(paths.registry_file)
    registry.pop(app.id, None)
    _write_registry_dict(paths.registry_file, registry)

    _refresh_desktop_caches(paths.desktop_dir, paths.hicolor_dir)

    if errors:
        return False, f"Partially removed {app.name}: {'; '.join(errors)}"
    return True, f"Successfully uninstalled {app.name}."
