"""Self-update from GitHub Releases.

* ``check()`` asks the GitHub API for the newest release (no account needed,
  the repo is public). Any network problem just means "no update" - the app
  keeps working fully offline.
* ``download()`` fetches Phosphorous-windows.zip and verifies its SHA-256
  against the digest GitHub publishes for the asset.
* ``apply()`` unpacks it and hands over to a small PowerShell helper that waits
  for Phosphorous to exit, swaps in the new files (rolling back if anything
  fails), and starts the new version. Only Phosphorous' own files are touched.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import __version__

log = logging.getLogger(__name__)

ASSET_NAME = "Phosphorous-windows.zip"
API = "https://api.github.com/repos/{repo}/releases/latest"
UA = f"Phosphorous-updater/{__version__}"


@dataclass
class UpdateInfo:
    version: str
    url: str
    size: int
    sha256: str | None
    notes: str
    page: str


def parse_version(v: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", v.split("-")[0].split("+")[0])
    return tuple(int(n) for n in nums[:3]) or (0,)


def is_newer(remote: str, local: str = __version__) -> bool:
    return parse_version(remote) > parse_version(local)


def pick_update(release: dict, current: str = __version__) -> UpdateInfo | None:
    """Pure: turn a GitHub release JSON into UpdateInfo if it is newer."""
    if release.get("draft") or release.get("prerelease"):
        return None
    tag = release.get("tag_name", "")
    if not is_newer(tag, current):
        return None
    for a in release.get("assets", []):
        if a.get("name") == ASSET_NAME:
            digest = a.get("digest") or ""
            return UpdateInfo(
                version=tag.lstrip("v"),
                url=a["browser_download_url"],
                size=int(a.get("size", 0)),
                sha256=digest.split(":", 1)[1] if digest.startswith("sha256:") else None,
                notes=(release.get("body") or "").strip(),
                page=release.get("html_url", ""),
            )
    return None


def check(repo: str, timeout: float = 6.0) -> UpdateInfo | None:
    """Newest release if newer than this build, else None.

    Raises ConnectionError when GitHub can't be reached (e.g. offline)."""
    req = urllib.request.Request(API.format(repo=repo), headers={
        "User-Agent": UA, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            release = json.load(r)
    except Exception as e:  # offline, DNS, rate limit, ... - never an error for the user
        log.info("Update check skipped: %s", e)
        raise ConnectionError(str(e)) from e
    info = pick_update(release)
    log.info("Update check: latest %s, running %s", release.get("tag_name"), __version__)
    return info


def download(info: UpdateInfo, dest_dir: Path,
             progress: Callable[[float], None] = lambda f: None) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / ASSET_NAME
    h = hashlib.sha256()
    req = urllib.request.Request(info.url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r, open(path, "wb") as f:
        total = info.size or int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 16):
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            if total:
                progress(min(1.0, done / total))
    if info.sha256 and h.hexdigest().lower() != info.sha256.lower():
        path.unlink(missing_ok=True)
        raise ValueError("Downloaded update is corrupted (checksum mismatch)")
    return path


def extract(zip_path: Path, staging: Path) -> Path:
    """Unzip and return the folder that contains Phosphorous.exe."""
    if staging.exists():
        shutil.rmtree(staging)
    with zipfile.ZipFile(zip_path) as z:
        bad = z.testzip()
        if bad:
            raise ValueError(f"Update archive is damaged ({bad})")
        for n in z.namelist():  # no path tricks
            if n.startswith(("/", "\\")) or ".." in Path(n).parts:
                raise ValueError(f"Unsafe path in update: {n}")
        z.extractall(staging)
    for exe in staging.rglob("Phosphorous.exe"):
        return exe.parent
    raise ValueError("Update archive does not contain Phosphorous.exe")


HELPER = r'''
param([string]$App, [string]$New, [int]$WaitPid, [string]$Log, [int]$Relaunch)
function Say($m) { Add-Content -Path $Log -Value ("{0:u} updater: {1}" -f (Get-Date), $m) }
Say "waiting for Phosphorous (pid $WaitPid) to close"
try { Wait-Process -Id $WaitPid -Timeout 60 -ErrorAction SilentlyContinue } catch {}
Start-Sleep -Milliseconds 500
$moved = @()
try {
  foreach ($item in Get-ChildItem -LiteralPath $New -Force) {
    $target = Join-Path $App $item.Name
    if (Test-Path -LiteralPath $target) {
      Remove-Item -LiteralPath "$target.old" -Recurse -Force -ErrorAction SilentlyContinue
      Rename-Item -LiteralPath $target -NewName ($item.Name + ".old") -ErrorAction Stop
    }
    $moved += $item.Name
    Move-Item -LiteralPath $item.FullName -Destination $target -ErrorAction Stop
  }
  foreach ($n in $moved) { Remove-Item -LiteralPath (Join-Path $App "$n.old") -Recurse -Force -ErrorAction SilentlyContinue }
  Say "installed new version into $App"
} catch {
  Say "FAILED: $_ - rolling back"
  foreach ($n in $moved) {
    $t = Join-Path $App $n
    if (Test-Path -LiteralPath "$t.old") {
      Remove-Item -LiteralPath $t -Recurse -Force -ErrorAction SilentlyContinue
      Rename-Item -LiteralPath "$t.old" -NewName $n
    }
  }
}
if ($Relaunch -eq 1) { Start-Process -FilePath (Join-Path $App "Phosphorous.exe") -WorkingDirectory $App }
'''


def apply(zip_path: Path, app_dir: Path, wait_pid: int, log_path: Path,
          relaunch: bool = True) -> subprocess.Popen:
    """Stage the update and start the helper. Caller should exit right after."""
    if sys.platform != "win32":
        raise RuntimeError("Self-update is only supported for the Windows build")
    work = Path(tempfile.mkdtemp(prefix="phos-update-"))
    new_root = extract(zip_path, work / "staging")
    helper = work / "apply-update.ps1"
    helper.write_text(HELPER, encoding="utf-8")
    args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(helper), "-App", str(app_dir), "-New", str(new_root),
            "-WaitPid", str(wait_pid), "-Log", str(log_path), "-Relaunch", "1" if relaunch else "0"]
    # NO_WINDOW gives PowerShell an invisible console (it dies without one, so
    # never DETACHED_PROCESS). BREAKAWAY keeps it alive after we exit even if
    # we run inside a job object; fall back if the job forbids breaking away.
    NO_WINDOW, NEW_GROUP, BREAKAWAY = 0x08000000, 0x00000200, 0x01000000
    log.info("Handing over to updater: %s -> %s", new_root, app_dir)
    try:
        return subprocess.Popen(args, creationflags=NO_WINDOW | NEW_GROUP | BREAKAWAY,
                                close_fds=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return subprocess.Popen(args, creationflags=NO_WINDOW | NEW_GROUP, close_fds=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)


def can_self_update() -> bool:
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False))


def writable(folder: Path) -> bool:
    """Can we replace files here? (not e.g. C:\\Program Files without admin)"""
    try:
        with tempfile.TemporaryFile(dir=folder):
            return True
    except OSError:
        return False


def app_dir() -> Path:
    return Path(sys.executable).resolve().parent


def due(last_check: float, every_s: float = 24 * 3600) -> bool:
    return time.time() - (last_check or 0) >= every_s


def cleanup_old_files() -> None:
    """Remove *.old leftovers of a previous update (best effort)."""
    if not can_self_update():
        return
    for p in app_dir().glob("*.old"):
        try:
            shutil.rmtree(p) if p.is_dir() else p.unlink()
        except OSError:
            pass

