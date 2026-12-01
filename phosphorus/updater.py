"""Self-update from GitHub Releases.

* ``check()`` asks the GitHub API for the newest release (no account needed,
  the repo is public). If the API can't be used (blocked on the network, or
  its hourly limit is used up on a shared school/office connection) it falls
  back to the plain release page. Any network problem just means "no update" -
  the app keeps working fully offline.
* Secure connections are checked by Windows itself (``truststore``), like a
  browser does, so a PC whose certificate list Python can't read, or a network
  that inspects HTTPS with its own certificate, still works.
* ``download()`` fetches Phosphorus-windows.zip and verifies its SHA-256
  against the digest GitHub publishes for the asset (or the ``.sha256`` file
  next to it on the release).
* ``apply()`` unpacks it and hands over to a small PowerShell helper that waits
  for Phosphorus to exit, swaps in the new files (rolling back if anything
  fails), and starts the new version. Only Phosphorus' own files are touched.
* A release without that zip but with a Setup.exe is installed by running the
  installer silently instead, which starts the app again afterwards. (That's
  how versions from before the rename to Phosphorus move over.)
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import __version__

log = logging.getLogger(__name__)

ASSET_NAME = "Phosphorus-windows.zip"
# What a release may offer, best first. (Releases also carry a zip with the old
# "Phosphorous" name, only to bring versions from before the rename up.)
CANDIDATES = ((ASSET_NAME, "zip"), ("Phosphorus-Setup.exe", "setup"))
API = "https://api.github.com/repos/{repo}/releases/latest"
LATEST_PAGE = "https://github.com/{repo}/releases/latest"
DOWNLOAD = "https://github.com/{repo}/releases/download/{tag}/{name}"
UA = f"Phosphorus-updater/{__version__}"


@dataclass
class UpdateInfo:
    version: str
    url: str
    size: int
    sha256: str | None
    notes: str
    page: str
    name: str = ASSET_NAME
    kind: str = "zip"  # "zip": swap the files in place; "setup": run the installer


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
    assets = {a.get("name"): a for a in release.get("assets", [])}
    for name, kind in CANDIDATES:
        a = assets.get(name)
        if a is None:
            continue
        digest = a.get("digest") or ""
        return UpdateInfo(
            version=tag.lstrip("v"),
            url=a["browser_download_url"],
            size=int(a.get("size", 0)),
            sha256=digest.split(":", 1)[1] if digest.startswith("sha256:") else None,
            notes=(release.get("body") or "").strip(),
            page=release.get("html_url", ""),
            name=name, kind=kind,
        )
    return None


# ---- network ------------------------------------------------------------------------

def _contexts() -> list[tuple[str, ssl.SSLContext]]:
    """Ways to check GitHub's certificate, best first."""
    out = []
    try:
        import truststore  # Windows' own certificate check (what browsers use)

        out.append(("windows", truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)))
    except Exception as e:
        log.debug("truststore unavailable: %s", e)
    out.append(("python", ssl.create_default_context()))
    try:
        import certifi

        out.append(("certifi", ssl.create_default_context(cafile=certifi.where())))
    except Exception:
        pass
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _open(url: str, timeout: float, follow: bool = True, accept: str = "*/*"):
    """urlopen that tries each certificate check in turn (only on certificate errors)."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    last: Exception | None = None
    for name, ctx in _contexts():
        handlers = [urllib.request.HTTPSHandler(context=ctx)]
        if not follow:
            handlers.append(_NoRedirect())
        try:
            return urllib.request.build_opener(*handlers).open(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except Exception as e:
            reason = getattr(e, "reason", e)
            if isinstance(reason, ssl.SSLError) or isinstance(e, ssl.SSLError):
                log.info("Certificate check '%s' failed for %s: %s", name, url, reason)
                last = e
                continue
            raise
    raise last or OSError("no way to make a secure connection")


def explain(e: BaseException) -> str:
    """Short human reason for a failed check (shown in Settings)."""
    reason = getattr(e, "reason", e)
    if isinstance(e, urllib.error.HTTPError):
        if e.code in (403, 429):
            return "GitHub is limiting requests from this network, try again later"
        return f"GitHub answered {e.code}"
    if isinstance(reason, ssl.SSLError) or "CERTIFICATE" in str(reason).upper():
        return "the secure connection was blocked (certificate problem)"
    text = str(reason).lower()
    if "timed out" in text or isinstance(reason, TimeoutError):
        return "no answer in time (slow or blocked network)"
    if "getaddrinfo" in text or "name or service" in text or "11001" in text:
        return "no internet (couldn't look up github.com)"
    if "10013" in text or "forbidden by its access" in text:
        return "blocked by a firewall"
    return str(reason)[:120]


def _check_api(repo: str, timeout: float) -> UpdateInfo | None:
    with _open(API.format(repo=repo), timeout, accept="application/vnd.github+json") as r:
        release = json.load(r)
    log.info("Update check (API): latest %s, running %s", release.get("tag_name"), __version__)
    return pick_update(release)


def _check_page(repo: str, timeout: float) -> UpdateInfo | None:
    """Without the API: the release page redirects to .../releases/tag/vX.Y.Z."""
    url = LATEST_PAGE.format(repo=repo)
    try:
        with _open(url, timeout, follow=False) as r:
            location = r.headers.get("Location") or r.geturl()
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 303, 307, 308):
            raise
        location = e.headers.get("Location", "")
    m = re.search(r"/releases/tag/([^/?#]+)", location or "")
    if not m:
        raise ConnectionError(f"unexpected answer from {url}")
    tag = urllib.request.unquote(m.group(1))
    log.info("Update check (page): latest %s, running %s", tag, __version__)
    if not is_newer(tag):
        return None
    # which file the release has is told by its checksum file
    page = f"https://github.com/{repo}/releases/tag/{tag}"
    for name, kind in CANDIDATES:
        try:
            with _open(DOWNLOAD.format(repo=repo, tag=tag, name=name + ".sha256"), timeout) as r:
                sha = r.read(200).decode("ascii", "replace").split()[0]
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            log.info("No checksum file for %s: %s", tag, e)
            sha = None
        except Exception as e:
            log.info("No checksum file for %s: %s", tag, e)
            sha = None
        return UpdateInfo(version=tag.lstrip("v"), url=DOWNLOAD.format(repo=repo, tag=tag, name=name),
                          size=0, sha256=sha, notes="", page=page, name=name, kind=kind)
    return UpdateInfo(version=tag.lstrip("v"),
                      url=DOWNLOAD.format(repo=repo, tag=tag, name=ASSET_NAME), size=0,
                      sha256=None, notes="", page=page)


def check(repo: str, timeout: float = 15.0, routes: tuple[str, ...] = ("api", "page")
          ) -> UpdateInfo | None:
    """Newest release if newer than this build, else None.

    Raises ConnectionError (with a readable reason) when GitHub can't be reached."""
    errors = []
    for route in routes:
        try:
            return (_check_api if route == "api" else _check_page)(repo, timeout)
        except Exception as e:
            log.info("Update check via %s failed: %s", route, e)
            errors.append(e)
    raise ConnectionError(explain(errors[0]) if errors else "no route") from (
        errors[-1] if errors else None)


def download(info: UpdateInfo, dest_dir: Path,
             progress: Callable[[float], None] = lambda f: None) -> Path:
    sha = info.sha256 or _fetch_sha(info.url)
    if not sha:  # never install something that can't be checked
        raise ValueError("The update's checksum couldn't be fetched, so it can't be checked. "
                         "Try again later.")
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / info.name
    h = hashlib.sha256()
    with _open(info.url, timeout=60) as r, open(path, "wb") as f:
        total = info.size or int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 16):
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            if total:
                progress(min(1.0, done / total))
    if h.hexdigest().lower() != sha.lower():
        path.unlink(missing_ok=True)
        raise ValueError("Downloaded update is corrupted (checksum mismatch)")
    return path


def _fetch_sha(url: str, timeout: float = 30.0) -> str | None:
    """The release's "<file>.sha256" next to the download; None if it can't be had."""
    try:
        with _open(url + ".sha256", timeout) as r:
            sha = r.read(200).decode("ascii", "replace").split()[0]
    except Exception as e:
        log.info("No checksum for %s: %s", url, e)
        return None
    return sha if re.fullmatch(r"[0-9a-fA-F]{64}", sha) else None


def extract(zip_path: Path, staging: Path) -> Path:
    """Unzip and return the folder that contains Phosphorus.exe."""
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
    for exe in staging.rglob("Phosphorus.exe"):
        return exe.parent
    raise ValueError("Update archive does not contain Phosphorus.exe")


HELPER = r'''
param([string]$App, [string]$New, [int]$WaitPid, [string]$Log, [int]$Relaunch)
function Say($m) { Add-Content -Path $Log -Value ("{0:u} updater: {1}" -f (Get-Date), $m) }
Say "waiting for Phosphorus (pid $WaitPid) to close"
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
if ($Relaunch -eq 1) { Start-Process -FilePath (Join-Path $App "Phosphorus.exe") -WorkingDirectory $App }
'''


def apply(zip_path: Path, app_dir: Path, wait_pid: int, log_path: Path,
          relaunch: bool = True) -> subprocess.Popen:
    """Stage the update and start the helper. Caller should exit right after."""
    if sys.platform != "win32":
        raise RuntimeError("Self-update is only supported for the Windows build")
    # staged inside the app's own folder: the helper's Move-Item (PowerShell 5.1) can't
    # move folders from %TEMP% on C: to an app on another drive
    try:
        work = Path(tempfile.mkdtemp(prefix=STAGE, dir=app_dir))
    except OSError:
        work = Path(tempfile.mkdtemp(prefix=STAGE))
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


def run_setup(setup: Path) -> subprocess.Popen:
    """Install a downloaded Setup.exe silently; it closes this app and starts the
    new one when it's done (``/launch=1``). Caller should exit right after."""
    if sys.platform != "win32":
        raise RuntimeError("Installing is only supported on Windows")
    args = [str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/launch=1"]
    log.info("Handing over to the installer: %s", setup)
    NEW_GROUP, BREAKAWAY = 0x00000200, 0x01000000
    try:
        return subprocess.Popen(args, creationflags=NEW_GROUP | BREAKAWAY, close_fds=True)
    except OSError:
        return subprocess.Popen(args, creationflags=NEW_GROUP, close_fds=True)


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


STAGE = "~update-"  # where an update is unpacked before it's swapped in


def cleanup_old_files() -> None:
    """Remove *.old and staging leftovers of a previous update (best effort)."""
    if not can_self_update():
        return
    for p in [*app_dir().glob("*.old"), *app_dir().glob(STAGE + "*")]:
        try:
            shutil.rmtree(p) if p.is_dir() else p.unlink()
        except OSError:
            pass

