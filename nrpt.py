"""DNS-правила (NRPT): запросы для выбранных доменов уходят на наш локальный fake-DNS."""
import subprocess

COMMENT = "WSVPN"
NOWIN = 0x08000000


def _ps(script):
    p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-Command", script], capture_output=True, creationflags=NOWIN)
    out = p.stdout + p.stderr
    for enc in ("oem", "cp866", "utf-8"):
        try:
            return p.returncode, out.decode(enc, "replace").strip()
        except LookupError:
            continue
    return p.returncode, ""


def add(domains, server="127.0.0.1"):
    domains = [d.lstrip(".") for d in domains if d]
    if not domains:
        return True, ""
    names = ",".join("'." + d + "'" for d in domains)
    code, out = _ps(f"Add-DnsClientNrptRule -Namespace @({names}) -NameServer '{server}' -Comment '{COMMENT}'")
    return code == 0, out


def remove():
    """Удалить все наши правила (безопасно вызывать сколько угодно раз)."""
    _ps("Get-DnsClientNrptRule | Where-Object { $_.Comment -eq '%s' } | "
        "Remove-DnsClientNrptRule -Force" % COMMENT)
