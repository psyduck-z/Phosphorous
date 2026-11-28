import hashlib
import zipfile

import pytest

from phosphorous import updater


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
    z = _zip(tmp_path, {"Phosphorous/Phosphorous.exe": "exe"})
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
    z = _zip(tmp_path, {"Phosphorous/Phosphorous.exe": "exe", "Phosphorous/_internal/a.dll": "x"})
    root = updater.extract(z, tmp_path / "s")
    assert (root / "Phosphorous.exe").exists() and root.name == "Phosphorous"
    with pytest.raises(ValueError, match="Unsafe"):
        updater.extract(_zip(tmp_path, {"../evil.exe": "x"}), tmp_path / "s2")
    with pytest.raises(ValueError, match="does not contain"):
        updater.extract(_zip(tmp_path, {"readme.txt": "x"}), tmp_path / "s3")


def test_offline_check_raises_connection_error(monkeypatch):
    def no_network(*a, **k):
        raise OSError("Network is unreachable")

    monkeypatch.setattr(updater.urllib.request, "urlopen", no_network)
    with pytest.raises(ConnectionError):
        updater.check("psyduck-z/Phosphorous")
