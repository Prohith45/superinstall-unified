"""Unified Flatpak & Snap store search and safe installation engine (GUI-independent)."""
from __future__ import annotations

import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

FLATHUB_REPO_URL = "https://dl.flathub.org/repo/flathub.flatpakrepo"

_ARCHIVE_EXTS = (
    ".tar.gz",
    ".tar.xz",
    ".tar.bz2",
    ".tgz",
    ".txz",
    ".tbz2",
    ".tar",
    ".zip",
)


@dataclass
class StoreResult:
    """Unified search result across Flatpak and Snap stores."""

    source: str       # "flatpak" | "snap"
    name: str
    app_id: str       # Flatpak application ID or Snap package name
    version: str
    summary: str
    remote: str       # e.g. "flathub" or "snapcraft"
    is_classic: bool = False
    is_verified: bool = False
    publisher: str = ""


def clean_query_from_filename(filename: str) -> str:
    """Extracts a clean app search query from a source archive filename."""
    s = Path(filename).name.strip()
    lower = s.lower()
    for ext in _ARCHIVE_EXTS:
        if lower.endswith(ext):
            s = s[: -len(ext)]
            break

    # Iteratively strip branch/release suffixes, OS/arch tags, and semantic versions.
    strip_patterns = (
        r"[-_.](main|master|develop|dev|trunk|head|release|source|src|stable|latest)$",
        r"[-_.](linux|ubuntu|debian|windows|darwin|macos|x86[-_]64|amd64|x64|x86|i386|i686|arm64|aarch64|all|any)$",
        r"[-_.]v?\d+(?:\.\d+)*(?:[-_.](?:alpha|beta|rc|dev|pre)[a-zA-Z0-9.]*)?$",
    )
    changed = True
    while changed:
        changed = False
        for pat in strip_patterns:
            updated = re.sub(pat, "", s, flags=re.IGNORECASE)
            if updated != s:
                s = updated
                changed = True

    cleaned = re.sub(r"[-_.]+", " ", s).strip().lower()
    return cleaned or Path(filename).stem.lower()


def ensure_flathub_remote() -> bool:
    """Adds the Flathub user remote if no Flatpak remotes are configured."""
    if not shutil.which("flatpak"):
        return False
    try:
        res = subprocess.run(
            ["flatpak", "remotes", "--columns=name"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode == 0 and res.stdout.strip():
            return True
        add_res = subprocess.run(
            [
                "flatpak",
                "remote-add",
                "--user",
                "--if-not-exists",
                "flathub",
                FLATHUB_REPO_URL,
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        return add_res.returncode == 0
    except Exception:
        return False


def parse_flatpak_search_output(stdout: str) -> list[StoreResult]:
    """Parses tab-separated `flatpak search --columns=name,description,application,version,remotes` output."""
    results: list[StoreResult] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip("\r\n")
        if not line.strip():
            continue
        if line.strip().lower().startswith("no matches found"):
            continue
        cols = line.split("\t")
        if len(cols) < 3:
            continue

        name = cols[0].strip()
        summary = cols[1].strip() if len(cols) > 1 else ""
        app_id = cols[2].strip() if len(cols) > 2 else ""
        version = cols[3].strip() if len(cols) > 3 else ""
        remotes_raw = cols[4].strip() if len(cols) > 4 else "flathub"
        remote = next((r.strip() for r in remotes_raw.split(",") if r.strip()), "flathub")

        if not name or not app_id or name.lower() == "name" and app_id.lower() in ("application", "application id"):
            continue

        results.append(
            StoreResult(
                source="flatpak",
                name=name,
                app_id=app_id,
                version=version or "latest",
                summary=summary,
                remote=remote,
                is_classic=False,
                is_verified="flathub" in remote.lower(),
                publisher=remote,
            )
        )
    return results


def parse_snap_find_output(stdout: str) -> list[StoreResult]:
    """Parses column-aligned `snap find` output (`Name Version Publisher Notes Summary`)."""
    results: list[StoreResult] = []
    lines = stdout.splitlines()
    header_seen = False

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        lower = line.lower()
        if lower.startswith("no matching snaps") or lower.startswith("error:"):
            continue

        parts = line.split(None, 4)
        if len(parts) < 5:
            continue

        if not header_seen and parts[0].lower() == "name" and parts[1].lower() == "version":
            header_seen = True
            continue

        pkg_name, version, pub_raw, notes, summary = parts
        is_verified = pub_raw.endswith("*")
        publisher = pub_raw.rstrip("*")
        is_classic = "classic" in notes.lower()

        results.append(
            StoreResult(
                source="snap",
                name=pkg_name,
                app_id=pkg_name,
                version=version,
                summary=summary.strip(),
                remote="snapcraft",
                is_classic=is_classic,
                is_verified=is_verified,
                publisher=publisher,
            )
        )
    return results


def search_flatpak(query: str) -> list[StoreResult]:
    """Searches configured Flatpak remotes for `query`."""
    q = query.strip()
    if not q or not shutil.which("flatpak"):
        return []

    ensure_flathub_remote()
    try:
        res = subprocess.run(
            [
                "flatpak",
                "search",
                "--columns=name,description,application,version,remotes",
                q,
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if res.returncode != 0 and not res.stdout:
            return []
        return parse_flatpak_search_output(res.stdout)
    except Exception:
        return []


def search_snap(query: str) -> list[StoreResult]:
    """Searches the Snap Store for `query`."""
    q = query.strip()
    if not q or not shutil.which("snap"):
        return []

    try:
        res = subprocess.run(
            ["snap", "find", q],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if res.returncode != 0 and not res.stdout:
            return []
        return parse_snap_find_output(res.stdout)
    except Exception:
        return []


def _rank_key(result: StoreResult, query_lower: str) -> tuple[int, int, int, int, str]:
    name_l = result.name.lower()
    id_l = result.app_id.lower()
    is_plugin = 1 if ".plugin." in id_l else 0

    if name_l == query_lower or id_l == query_lower or id_l.endswith(f".{query_lower}"):
        match_tier = 0
    elif name_l.startswith(query_lower) or query_lower in name_l.split():
        match_tier = 1
    elif query_lower in name_l or query_lower in id_l:
        match_tier = 2
    else:
        match_tier = 3

    return (
        match_tier,
        is_plugin,
        0 if result.is_verified else 1,
        len(result.name),
        name_l,
    )


def search_stores(
    query: str,
    sources: Iterable[str] = ("flatpak", "snap"),
    limit: int = 25,
) -> list[StoreResult]:
    """Queries Flatpak and Snap concurrently, deduplicates, ranks exact matches first, and caps results."""
    q = query.strip()
    if not q:
        return []

    selected = {s.lower() for s in sources}
    tasks = []
    raw_results: list[StoreResult] = []

    with ThreadPoolExecutor(max_workers=2) as pool:
        if "flatpak" in selected and shutil.which("flatpak"):
            tasks.append(pool.submit(search_flatpak, q))
        if "snap" in selected and shutil.which("snap"):
            tasks.append(pool.submit(search_snap, q))

        for fut in tasks:
            try:
                raw_results.extend(fut.result())
            except Exception:
                pass

    deduped: dict[tuple[str, str], StoreResult] = {}
    for item in raw_results:
        key = (item.source, item.app_id.lower())
        if key not in deduped:
            deduped[key] = item

    q_lower = q.lower()
    ranked = sorted(deduped.values(), key=lambda r: _rank_key(r, q_lower))
    return ranked[:limit]


def get_installed_store_ids() -> tuple[set[str], set[str]]:
    """Returns `(flatpak_app_ids, snap_names)` currently installed on the system."""
    flatpaks: set[str] = set()
    snaps: set[str] = set()

    if shutil.which("flatpak"):
        try:
            res = subprocess.run(
                ["flatpak", "list", "--app", "--columns=application"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    val = line.strip()
                    if val:
                        flatpaks.add(val.lower())
        except Exception:
            pass

    if shutil.which("snap"):
        try:
            res = subprocess.run(
                ["snap", "list"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines()[1:]:
                    parts = line.split()
                    if parts:
                        snaps.add(parts[0].lower())
        except Exception:
            pass

    return flatpaks, snaps


def _stream_install_command(
    cmd: list[str],
    progress_cb: Callable[[int, str], None] | None = None,
) -> tuple[bool, str]:
    last_lines: list[str] = []
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            last_lines.append(line)
            if len(last_lines) > 10:
                last_lines.pop(0)
            match = re.search(r"(\d+)%", line)
            pct = int(match.group(1)) if match else -1
            if progress_cb:
                progress_cb(pct, line)

        rc = proc.wait()
        if rc == 0:
            return True, "install_success"
        detail = "\n".join(last_lines[-4:]) if last_lines else f"Exit code {rc}"
        return False, detail
    except Exception as exc:
        return False, str(exc)


def install_flatpak(
    remote: str,
    app_id: str,
    progress_cb: Callable[[int, str], None] | None = None,
) -> tuple[bool, str]:
    """Installs a Flatpak application in user scope and streams progress."""
    if not shutil.which("flatpak"):
        return False, "Flatpak is not installed on this system."
    target_remote = remote.strip() or "flathub"
    if target_remote == "flathub":
        ensure_flathub_remote()
    cmd = [
        "flatpak",
        "install",
        "--user",
        "-y",
        "--noninteractive",
        target_remote,
        app_id,
    ]
    return _stream_install_command(cmd, progress_cb=progress_cb)


def install_snap(
    name: str,
    is_classic: bool = False,
    progress_cb: Callable[[int, str], None] | None = None,
) -> tuple[bool, str]:
    """Installs a Snap package via pkexec (appending --classic only if required)."""
    if not shutil.which("snap"):
        return False, "Snap (snapd) is not installed on this system."
    cmd = ["pkexec", "snap", "install", name]
    if is_classic:
        cmd.append("--classic")
    return _stream_install_command(cmd, progress_cb=progress_cb)
