import hashlib
import io
import urllib.error
import zipfile

import pytest

from phosphorus import updater


def release(tag="v0.3.0", digest=None, **kw):
    asset = {"name": updater.ASSET_NAME, "browser_download_url": "https://x/z.zip", "size": 10}
    if digest:
        asset["digest"] = digest
    return {"tag_name": tag, "assets": [asset], "body": "notes", "html_url": "https://x", **kw}


def test_version_compare():
    assert updater.is_newer("v0.3.0", "0.2.0")
    assert updater.is_newer("v0.10.0", "0.9.9")
    assert not updater.is_newer("v0.2.0", "0.2.0")
    assert not updater.is_newer("v0.1.9", "0.2.0")


def test_pick_update():
    info = updater.pick_update(release(digest="sha256:abc"), "0.2.0")
    assert info.version == "0.3.0" and info.sha256 == "abc" and info.url.endswith("z.zip")
    assert updater.pick_update(release("v0.2.0"), "0.2.0") is None
    assert updater.pick_update(release(prerelease=True), "0.2.0") is None
    assert updater.pick_update({"tag_name": "v9", "assets": []}, "0.2.0") is None


def _zip(tmp_path, files):
    z = tmp_path / "u.zip"
    with zipfile.ZipFile(z, "w") as f:
        for name, data in files.items():
            f.writestr(name, data)
    return z


def test_download_verifies_checksum(tmp_path):
    z = _zip(tmp_path, {"Phosphorus/Phosphorus.exe": "exe"})
    good = hashlib.sha256(z.read_bytes()).hexdigest()
    info = updater.UpdateInfo("0.3.0", z.as_uri(), z.stat().st_size, good, "", "")
    seen = []
    out = updater.download(info, tmp_path / "dl", progress=seen.append)
    assert out.read_bytes() == z.read_bytes() and seen[-1] == 1.0
    bad = updater.UpdateInfo("0.3.0", z.as_uri(), 0, "0" * 64, "", "")
    with pytest.raises(ValueError, match="checksum"):
        updater.download(bad, tmp_path / "dl2")
    assert not (tmp_path / "dl2" / updater.ASSET_NAME).exists()


def test_extract_finds_app_and_rejects_bad_archives(tmp_path):
    z = _zip(tmp_path, {"Phosphorus/Phosphorus.exe": "exe", "Phosphorus/_internal/a.dll": "x"})
    root = updater.extract(z, tmp_path / "s")
    assert (root / "Phosphorus.exe").exists() and root.name == "Phosphorus"
    with pytest.raises(ValueError, match="Unsafe"):
        updater.extract(_zip(tmp_path, {"../evil.exe": "x"}), tmp_path / "s2")
    with pytest.raises(ValueError, match="does not contain"):
        updater.extract(_zip(tmp_path, {"readme.txt": "x"}), tmp_path / "s3")


def test_offline_check_raises_connection_error(monkeypatch):
    def no_network(*a, **k):
        raise urllib.error.URLError(OSError("[Errno 11001] getaddrinfo failed"))

    monkeypatch.setattr(updater, "_open", no_network)
    with pytest.raises(ConnectionError, match="no internet"):
        updater.check("psyduck-z/Phosphorous")


class FakeResponse(io.BytesIO):
    def __init__(self, data=b"", headers=None, url=""):
        super().__init__(data)
        self.headers, self.url = headers or {}, url

    def geturl(self):
        return self.url

    def __enter__(self):
        return self


def test_api_limit_falls_back_to_the_release_page(monkeypatch):
    calls = []

    def fake_open(url, timeout, follow=True, accept="*/*"):
        calls.append(url)
        if "api.github.com" in url:  # shared school network: hourly limit used up
            raise urllib.error.HTTPError(url, 403, "rate limit exceeded", {}, None)
        if url.endswith("/releases/latest"):
            assert not follow
            raise urllib.error.HTTPError(url, 302, "Found", {
                "Location": "https://github.com/o/r/releases/tag/v9.1.0"}, None)
        if url.endswith("Phosphorus-windows.zip.sha256"):
            return FakeResponse(b"ab12  Phosphorus-windows.zip\n")
        if url.endswith(".sha256"):  # an ordinary release: no installer checksum
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        raise AssertionError(url)

    monkeypatch.setattr(updater, "_open", fake_open)
    info = updater.check("o/r")
    assert info.version == "9.1.0" and info.sha256 == "ab12"
    assert info.url == "https://github.com/o/r/releases/download/v9.1.0/Phosphorus-windows.zip"


def test_reasons_are_readable():
    import ssl

    assert "certificate" in updater.explain(urllib.error.URLError(ssl.SSLCertVerificationError(
        1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")))
    assert "limiting" in updater.explain(urllib.error.HTTPError("u", 403, "x", {}, None))
    assert "firewall" in updater.explain(urllib.error.URLError(OSError("[WinError 10013] x")))
    assert "in time" in updater.explain(urllib.error.URLError(TimeoutError("timed out")))


def test_certificate_problem_tries_the_next_check(monkeypatch):
    import ssl

    tried = []

    class Opener:
        def __init__(self, name):
            self.name = name

        def open(self, req, timeout):
            tried.append(self.name)
            if self.name == "windows":
                raise urllib.error.URLError(ssl.SSLCertVerificationError(1, "verify failed"))
            return FakeResponse(b"ok")

    ctxs = [("windows", "w"), ("python", "p"), ("certifi", "c")]
    monkeypatch.setattr(updater, "_contexts", lambda: ctxs)
    names = iter(n for n, _ in ctxs)
    monkeypatch.setattr(updater.urllib.request, "HTTPSHandler", lambda context: None)
    monkeypatch.setattr(updater.urllib.request, "build_opener", lambda *h: Opener(next(names)))
    assert updater._open("https://x", 5).read() == b"ok"
    assert tried == ["windows", "python"]


def test_release_with_only_a_setup_is_installed_with_it():
    rel = {"tag_name": "v0.7.0", "body": "", "html_url": "https://x", "assets": [
        {"name": "Phosphorus-Setup.exe", "browser_download_url": "https://x/s.exe", "size": 8,
         "digest": "sha256:cd"}]}
    info = updater.pick_update(rel, "0.6.0")
    assert (info.kind, info.name, info.url, info.sha256) == (
        "setup", "Phosphorus-Setup.exe", "https://x/s.exe", "cd")
    assert updater.pick_update(release(), "0.2.0").kind == "zip"


def test_setup_only_release_found_through_the_release_page(monkeypatch):
    def fake_open(url, timeout, follow=True, accept="*/*"):
        if "api.github.com" in url:
            raise urllib.error.HTTPError(url, 403, "rate limit exceeded", {}, None)
        if url.endswith("/releases/latest"):
            raise urllib.error.HTTPError(url, 302, "Found", {
                "Location": "https://github.com/o/r/releases/tag/v9.0.0"}, None)
        if url.endswith("Phosphorus-Setup.exe.sha256"):
            return FakeResponse(b"ef34  Phosphorus-Setup.exe\n")
        if url.endswith(".sha256"):
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        raise AssertionError(url)

    monkeypatch.setattr(updater, "_open", fake_open)
    info = updater.check("o/r")
    assert (info.kind, info.sha256) == ("setup", "ef34")
    assert info.url == "https://github.com/o/r/releases/download/v9.0.0/Phosphorus-Setup.exe"


def test_download_uses_the_files_own_name(tmp_path, monkeypatch):
    data = b"MZ installer"
    monkeypatch.setattr(updater, "_open", lambda url, timeout, **k: FakeResponse(data))
    info = updater.UpdateInfo("0.6.0", "https://x/s.exe", len(data),
                              hashlib.sha256(data).hexdigest(), "", "", "Phosphorus-Setup.exe", "setup")
    assert updater.download(info, tmp_path).name == "Phosphorus-Setup.exe"


def test_old_name_bridge_zip_is_ignored():
    # releases also carry "Phosphorous-windows.zip" (0.5.3) for versions from before
    # the rename; Phosphorus itself never takes it
    old = {"name": "Phosphorous-windows.zip", "browser_download_url": "https://x/old.zip", "size": 9}
    new = {"name": "Phosphorus-windows.zip", "browser_download_url": "https://x/new.zip", "size": 9}
    rel = {"tag_name": "v0.7.0", "body": "", "html_url": "https://x", "assets": [old, new]}
    assert updater.pick_update(rel, "0.6.0").url == "https://x/new.zip"
    assert updater.pick_update({**rel, "assets": [old]}, "0.6.0") is None


def test_check_with_no_network_at_all_is_a_quiet_connection_error():
    # the real code path, no fakes: every socket is blocked (tests/conftest.py)
    with pytest.raises(ConnectionError):
        updater.check("psyduck-z/Phosphorous", timeout=2)


def test_download_without_a_checksum_is_refused(tmp_path, monkeypatch):
    data = b"MZ installer"

    def fake_open(url, timeout, **k):
        if url.endswith(".sha256"):
            raise TimeoutError("timed out")  # the checksum file couldn't be fetched
        return FakeResponse(data)

    monkeypatch.setattr(updater, "_open", fake_open)
    info = updater.UpdateInfo("0.6.0", "https://x/s.exe", len(data), None, "", "",
                              "Phosphorus-Setup.exe", "setup")
    with pytest.raises(ValueError, match="checksum"):
        updater.download(info, tmp_path)
    assert not (tmp_path / "Phosphorus-Setup.exe").exists()
    good = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(updater, "_open", lambda url, timeout, **k: FakeResponse(
        f"{good}  Phosphorus-Setup.exe\n".encode() if url.endswith(".sha256") else data))
    assert updater.download(info, tmp_path).read_bytes() == data  # fetched, then checked
