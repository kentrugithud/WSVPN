"""Проверка и загрузка обновлений через GitHub Releases."""
import json
import urllib.error
import urllib.request

from netutil import ssl_ctx
from version import REPO, VERSION, is_newer


def fetch_latest(timeout=10):
    """Последний релиз: dict(version, url, notes, assets=[(name, url)]) или None, если релизов ещё нет."""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": f"WSVPN/{VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx()) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return {
        "version": data.get("tag_name") or "",
        "url": data.get("html_url") or f"https://github.com/{REPO}/releases",
        "notes": data.get("body") or "",
        "assets": [(a["name"], a["browser_download_url"]) for a in data.get("assets", [])],
    }


def pick_asset(assets):
    """Установщик из релиза: файл .exe (лучше с «Setup» в имени), например WSVPN-Setup-1.5.exe"""
    exes = [(n, u) for n, u in assets if n.lower().endswith(".exe")]
    for n, u in exes:
        if "setup" in n.lower():
            return n, u
    return exes[0] if exes else None


def download(url, dest, progress=None):
    if not url.startswith(f"https://github.com/{REPO}/"):
        raise ValueError("Недопустимый адрес загрузки")
    req = urllib.request.Request(url, headers={"User-Agent": f"WSVPN/{VERSION}"})
    part = str(dest) + ".part"
    with urllib.request.urlopen(req, timeout=30, context=ssl_ctx()) as r, open(part, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    import os
    if os.path.getsize(part) < 1_000_000:
        os.remove(part)
        raise ValueError("Файл скачался не полностью")
    if os.path.exists(dest):
        os.remove(dest)
    os.rename(part, dest)
