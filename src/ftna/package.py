"""Build the Windows package: dist/FantasyTracker-Windows.zip, for friends who aren't technical.

Usage (from the project root, on the Mac):
    uv run ftna-package

The zip holds a FantasyTracker folder with "Install Fantasy Tracker.bat", "READ ME FIRST.txt" and app/:
the repo's files (git-tracked plus new ones not ignored; no data/, no frontend sources) and the built
frontend, which the backend serves at http://localhost:8300, so Windows needs neither Node nor git.
The installer (windows/install.ps1) copies app/ to %LOCALAPPDATA%\\FantasyTracker, installs uv and
the packages, makes the desktop icon and walks through loading the Chrome extension.
"""
import shutil
import struct
import subprocess
import sys
import zipfile

from ftna.config import ROOT

OUT = ROOT / "dist" / "FantasyTracker-Windows.zip"
TOP = "FantasyTracker"
SKIP_PREFIXES = ("frontend/", "data/", "dist/", ".idea/")
SKIP_FILES = {".gitignore", "CLAUDE.md"}
SKIP_SUFFIXES = (".numbers",)
CRLF_SUFFIXES = (".bat", ".ps1", ".txt")  # Windows scripts and notes want Windows line endings


def _ico_from_png(png: bytes) -> bytes:
    """A one-image .ico wrapping the PNG as is (Windows Vista and later read PNG icons)."""
    width, height = struct.unpack(">II", png[16:24])
    size = lambda n: 0 if n >= 256 else n  # 0 means 256
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", size(width), size(height), 0, 0, 1, 32, len(png), 6 + 16)
    return header + entry + png


def _files() -> list[str]:
    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                            cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()
    return sorted(f for f in listed if (ROOT / f).is_file() and not f.startswith(SKIP_PREFIXES)
                  and f not in SKIP_FILES and not f.endswith(SKIP_SUFFIXES))


def _add(z: zipfile.ZipFile, data: bytes, name: str) -> None:
    if name.endswith(CRLF_SUFFIXES):
        data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    z.writestr(f"{TOP}/{name}", data)


def main() -> None:
    npm = shutil.which("npm")
    if npm is None:
        sys.exit("npm wasn't found: it's needed to build the frontend.")
    frontend = ROOT / "frontend"
    if not (frontend / "node_modules").is_dir():
        subprocess.run([npm, "install"], cwd=frontend, check=True)
    subprocess.run([npm, "run", "build"], cwd=frontend, check=True)
    dist = frontend / "dist"

    OUT.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        windows = ROOT / "windows"
        _add(z, (windows / "Install.bat").read_bytes(), "Install Fantasy Tracker.bat")
        _add(z, (windows / "READ ME FIRST.txt").read_bytes(), "READ ME FIRST.txt")
        _add(z, (windows / "Start.bat").read_bytes(), "app/Start Fantasy Tracker.bat")
        _add(z, _ico_from_png((frontend / "public" / "icon-192.png").read_bytes()), "app/windows/icon.ico")
        files = _files()
        for f in files:
            _add(z, (ROOT / f).read_bytes(), f"app/{f}")
        built = sorted(p for p in dist.rglob("*") if p.is_file())
        for p in built:
            _add(z, p.read_bytes(), f"app/frontend/dist/{p.relative_to(dist).as_posix()}")
    print(f"\n{OUT} ({OUT.stat().st_size / 1e6:.1f} MB, {len(files) + len(built) + 4} files)")
    print("Send it as is; READ ME FIRST.txt inside tells your friend what to do.")


if __name__ == "__main__":
    main()
