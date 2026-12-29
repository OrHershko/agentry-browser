"""The pinned browser build (Camoucat, Camoufox's new name): which asset each platform gets, its SHA-256, and how it is installed.

Standard library only. The hashes are fixed here, so a changed or swapped release asset is refused.
"""
from __future__ import annotations

import hashlib
import os
import platform
import shutil
import urllib.request
import zipfile
from pathlib import Path
from typing import Optional, Tuple

VERSION = "159.0-beta.48"
_URL = "https://github.com/daijro/camoucat/releases/download/v{v}/camoucat-{v}-{asset}.zip"
# (asset name part) -> sha256 of the official zip
_SHA256 = {
    "win.x86_64": "680adb4fe1f55bfd558a37fe7066ec9f1fa399f618b48e8c0387a24e59661e03",
    "win.i686": "90d035268ad1193029a21b429408bfed741032b3f2c72efe82b058a0e4c3a2d3",
    "lin.x86_64": "712e6b1c7485e040ac12b37444730c59623b79276260b99bb7c77295ac6d170b",
    "lin.arm64": "c3e1fb4aa9106180140fdda723c061e6f193aee0ad8a07e5f27000ede421955a",
    "mac.x86_64": "260cca12992c34b5db464dfa4ee7b52a54dd304a1b97cf223250444b78d22042",
    "mac.arm64": "262d445e35e62294f8dbd83c7f9fc61df8c388440620f84d38c2041c14162047",
}
_EXE = {"win": "camoucat.exe", "lin": "camoucat-bin", "mac": "Camoucat.app/Contents/MacOS/camoucat"}


def asset(system: Optional[str] = None, machine: Optional[str] = None) -> Optional[str]:
    os_name = {"Windows": "win", "Linux": "lin", "Darwin": "mac"}.get(system or platform.system())
    m = (machine or platform.machine()).lower()
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "arm64", "aarch64": "arm64", "x86": "i686", "i386": "i686", "i686": "i686"}.get(m)
    if os_name == "win" and arch == "arm64":
        arch = "x86_64"                      # no ARM build for Windows: the x86_64 one runs under emulation
    name = f"{os_name}.{arch}"
    return name if name in _SHA256 else None


def executable(root: Path) -> Optional[Path]:
    """The installed executable of the pinned build under ``root``, or None."""
    a = asset()
    if not a:
        return None
    exe = root / VERSION / _EXE[a.split(".")[0]]
    return exe if exe.is_file() else None


def _download(url: str, dest: Path) -> str:
    digest, done, shown = hashlib.sha256(), 0, -1
    with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        for chunk in iter(lambda: r.read(1 << 20), b""):
            f.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            if total and done * 10 // total > shown:
                shown = done * 10 // total
                print(f"  {done >> 20} of {total >> 20} MB", flush=True)
    return digest.hexdigest()


def _extract(archive: Path, dest: Path) -> None:
    base = dest.resolve()
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            target = (base / info.filename).resolve()
            if not target.is_relative_to(base):
                raise ValueError(f"unsafe path in the archive: {info.filename}")
            z.extract(info, base)
            mode = (info.external_attr >> 16) & 0o777
            if mode and os.name != "nt" and not info.is_dir():
                os.chmod(target, mode | 0o600)


def install(root: Path) -> Tuple[bool, str]:
    """Download, verify and unpack the pinned build into ``root/VERSION``. The folder only appears once it is complete."""
    a = asset()
    if not a:
        return False, f"no Camoucat build for {platform.system()} {platform.machine()}"
    if executable(root):
        return True, f"already installed: {VERSION}"
    root.mkdir(parents=True, exist_ok=True)
    archive, part, final = root / "download.zip", root / (VERSION + ".part"), root / VERSION
    try:
        got = _download(_URL.format(v=VERSION, asset=a), archive)
        if got != _SHA256[a]:
            return False, f"checksum mismatch (expected {_SHA256[a]}, got {got}); nothing was installed"
        shutil.rmtree(part, ignore_errors=True)
        print("unpacking ...", flush=True)
        _extract(archive, part)
        shutil.rmtree(final, ignore_errors=True)
        part.rename(final)
    except (OSError, ValueError, zipfile.BadZipFile) as e:
        return False, str(e)
    finally:
        archive.unlink(missing_ok=True)
        shutil.rmtree(part, ignore_errors=True)
    return (True, VERSION) if executable(root) else (False, "the archive has no browser executable")
