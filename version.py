"""Единственное место, где хранится версия.
Для нового релиза меняйте ТОЛЬКО VERSION (можно любую: 1.1, 1.5, 2.4, 10.0.3 ...)."""
import re

VERSION = "1.0"
REPO = "kentrugithud/WSVPN"  # GitHub: https://github.com/kentrugithud/WSVPN


def parse_version(text):
    """'v2.4' -> (2, 4); '1.10' -> (1, 10)"""
    m = re.search(r"\d+(?:\.\d+)*", text or "")
    return tuple(int(x) for x in m.group(0).split(".")) if m else (0,)


def is_newer(remote, local):
    a, b = parse_version(remote), parse_version(local)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))
