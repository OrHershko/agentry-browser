import hashlib
import io
import zipfile

from agentry_browser import browser_build as B


def test_every_platform_has_a_pinned_hash():
    assert B.asset("Windows", "AMD64") == B.asset("Windows", "ARM64") == "win.x86_64"
    assert B.asset("Linux", "aarch64") == "lin.arm64"
    assert B.asset("Darwin", "arm64") == "mac.arm64"
    assert B.asset("Linux", "riscv64") is None


def _zip(name):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, "x")
    return buf.getvalue()


def _serve(monkeypatch, data, expected):
    def fake(url, dest):
        dest.write_bytes(data)
        return hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(B, "_download", fake)
    monkeypatch.setitem(B._SHA256, B.asset(), expected)


def _exe_name():
    return B._EXE[B.asset().split(".")[0]]


def test_install_accepts_the_pinned_archive(tmp_path, monkeypatch):
    data = _zip(_exe_name())
    _serve(monkeypatch, data, hashlib.sha256(data).hexdigest())
    assert B.install(tmp_path) == (True, B.VERSION)
    assert B.executable(tmp_path) and not (tmp_path / "download.zip").exists()


def test_install_refuses_a_wrong_checksum(tmp_path, monkeypatch):
    _serve(monkeypatch, _zip(_exe_name()), "0" * 64)
    ok, why = B.install(tmp_path)
    assert not ok and "checksum" in why
    assert list(tmp_path.iterdir()) == []


def test_install_refuses_a_path_outside_the_folder(tmp_path, monkeypatch):
    data = _zip("../../evil")
    _serve(monkeypatch, data, hashlib.sha256(data).hexdigest())
    ok, why = B.install(tmp_path / "root")
    assert not ok and "unsafe path" in why
    assert not (tmp_path / "evil").exists() and B.executable(tmp_path / "root") is None
