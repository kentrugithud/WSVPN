"""Компилятор WSVPN (Windows 10 / 11, 64 бит).

    python build.py          собрать установщик WSVPN-Setup-<версия>.exe
    python build.py --deps   только скачать tun2socks.exe и wintun.dll (для запуска из исходников)

Нужен 64-разрядный Python 3.9+ (python.org). Версия берётся из version.py.
"""
import argparse
import os
import re
import shutil
import struct
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(SRC))
from version import VERSION  # noqa: E402

T2S_URL = "https://github.com/xjasonlyu/tun2socks/releases/latest/download/tun2socks-windows-amd64.zip"
WINTUN_URL = "https://www.wintun.net/builds/wintun-0.14.1.zip"

VERSION_TEMPLATE = """VSVersionInfo(
  ffi=FixedFileInfo(filevers=({tup}), prodvers=({tup}), mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Igor Krivosheev'),
      StringStruct('FileDescription', '{desc}'),
      StringStruct('FileVersion', '{dotted}'),
      StringStruct('InternalName', '{name}'),
      StringStruct('LegalCopyright', 'Igor Krivosheev'),
      StringStruct('OriginalFilename', '{name}.exe'),
      StringStruct('ProductName', 'WSVPN'),
      StringStruct('ProductVersion', '{dotted}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def die(msg):
    print("\n[ERROR] " + msg)
    sys.exit(1)


def step(msg):
    print("\n=== " + msg)


def version_file(path, desc, name):
    nums = (list(int(x) for x in re.findall(r"\d+", VERSION)) + [0, 0, 0, 0])[:4]
    path.write_text(VERSION_TEMPLATE.format(tup=", ".join(map(str, nums)), dotted=".".join(map(str, nums)),
                                            desc=desc, name=name), encoding="utf-8")


def download(url, dest):
    print("  downloading", url)
    try:
        from netutil import ssl_ctx
        ctx = ssl_ctx()
    except Exception:
        ctx = None
    req = urllib.request.Request(url, headers={"User-Agent": "WSVPN-build"})
    with urllib.request.urlopen(req, timeout=60, context=ctx) as r, open(str(dest), "wb") as f:
        shutil.copyfileobj(r, f)


def extract_one(zip_path, predicate, dest):
    with zipfile.ZipFile(str(zip_path)) as z:
        for n in z.namelist():
            if predicate(n):
                with z.open(n) as s, open(str(dest), "wb") as d:
                    shutil.copyfileobj(s, d)
                return
    die(f"Required file not found inside {Path(zip_path).name}")


def fetch_deps(dest_dir, cache):
    """tun2socks.exe (amd64) и wintun.dll (amd64) -> dest_dir"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    t2s = cache / "tun2socks-windows-amd64.zip"
    download(T2S_URL, t2s)
    extract_one(t2s, lambda n: n.lower().endswith(".exe"), dest_dir / "tun2socks.exe")
    wz = cache / "wintun-0.14.1.zip"
    if not wz.exists():
        download(WINTUN_URL, wz)
    extract_one(wz, lambda n: n.replace("\\", "/").lower().endswith("bin/amd64/wintun.dll"),
                dest_dir / "wintun.dll")


def pyinstaller(name, script, work, ver_file, extra):
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--noconsole",
           "--uac-admin", "--name", name, "--icon", str(SRC / "wsvpn.ico"), "--version-file", str(ver_file),
           "--distpath", str(work / "dist"), "--workpath", str(work / "build"), "--specpath", str(work),
           "--paths", str(SRC),
           "--add-data", str(SRC / "wsvpn.ico") + os.pathsep + ".",
           "--add-data", str(SRC / "logo.png") + os.pathsep + "."] + extra + [str(SRC / script)]
    if subprocess.call(cmd) != 0:
        die(f"PyInstaller failed to build {name}")
    return work / "dist" / (name + ".exe")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--deps", action="store_true", help="only download tun2socks.exe and wintun.dll")
    a = ap.parse_args()

    if sys.platform != "win32":
        die("The build must be run on Windows.")
    bits = struct.calcsize("P") * 8
    if bits != 64:
        die("This Python is 32-bit, but WSVPN is built for 64-bit Windows 10/11.\n"
            "  Install 64-bit Python (Windows installer 64-bit) from https://www.python.org/downloads/windows/\n"
            "  and run this file again.")
    if sys.version_info[:2] < (3, 8):
        die("Python 3.8 or newer is required.")
    if sys.version_info.releaselevel != "final":
        die(f"This Python ({sys.version.split()[0]}) is a pre-release (beta/rc): many libraries have no packages for it.\n"
            "  Install a stable Python 3.12 or 3.13 (Windows installer 64-bit) from\n"
            "  https://www.python.org/downloads/windows/ and run this file again.")
    if sys.version_info[:2] > (3, 13):
        print("[WARNING] Python " + sys.version.split()[0] + " is very new and not tested with WSVPN. "
              "If the build fails, install Python 3.12 or 3.13.")

    cache = SRC / "_build" / "cache"
    if a.deps:
        step("Downloading tun2socks and wintun")
        fetch_deps(SRC, cache)
        print("\nDone: tun2socks.exe and wintun.dll are in", SRC)
        return

    work = SRC / "_build" / "work"
    shutil.rmtree(str(work), ignore_errors=True)
    work.mkdir(parents=True)
    print(f"WSVPN v{VERSION}, Python {sys.version.split()[0]} (64-bit)")

    step("1/4 Installing libraries")
    if subprocess.call([sys.executable, "-m", "pip", "install", "--upgrade", "-r",
                        str(SRC / "requirements.txt"), "pyinstaller"]) != 0:
        die("Could not install libraries (check your internet connection).")

    step("2/4 tun2socks and wintun")
    payload = work / "payload"
    fetch_deps(payload, cache)

    step("3/4 Building WSVPN.exe")
    vf = work / "version_app.txt"
    version_file(vf, "WSVPN", "WSVPN")
    app_exe = pyinstaller("WSVPN", "wsvpn.py", work, vf, ["--hidden-import", "pystray._win32"])
    shutil.copy2(str(app_exe), str(payload / "WSVPN.exe"))

    step("4/4 Building the installer")
    name = f"WSVPN-Setup-{VERSION}"
    vf2 = work / "version_setup.txt"
    version_file(vf2, "WSVPN Setup", name)
    extra = []
    for f in ("WSVPN.exe", "tun2socks.exe", "wintun.dll"):
        extra += ["--add-data", str(payload / f) + os.pathsep + "payload"]
    setup_exe = pyinstaller(name, "setup.py", work, vf2, extra)
    dest = SRC / (name + ".exe")
    shutil.copy2(str(setup_exe), str(dest))
    print(f"\nInstaller: {dest}")


if __name__ == "__main__":
    main()
