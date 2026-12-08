"""WSVPN: YouTube / Telegram через Cloudflare Worker.
Значок в трее, виртуальный адаптер WSVPN (Wintun + tun2socks), SOCKS5 -> WebSocket."""
import asyncio
import copy
import ctypes
import ipaddress
import json
import logging
import os
import queue
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import webbrowser
import winreg
from pathlib import Path
from tkinter import messagebox, ttk
from urllib.parse import urlencode

import pystray
import websockets
from PIL import Image, ImageDraw

import diagnostics
import nrpt
import updater
from netutil import ssl_ctx
from version import VERSION

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent
DIR = APP_DIR  # здесь лежат tun2socks.exe и wintun.dll
DATA_DIR = Path(os.environ.get("APPDATA") or APP_DIR) / "WSVPN"  # конфиг и логи
DATA_DIR.mkdir(parents=True, exist_ok=True)
CFG_PATH = DATA_DIR / "config.json"
LOG_PATH = DATA_DIR / "wsvpn.log"
if not CFG_PATH.exists() and (APP_DIR / "config.json").exists():  # перенос старого конфига
    try:
        shutil.copy(APP_DIR / "config.json", CFG_PATH)
    except OSError:
        pass

ADAPTER = "WSVPN"
TUN_IP = "10.77.0.1"
NOWIN = 0x08000000  # CREATE_NO_WINDOW
DETACHED = 0x00000008


def resource_path(name):
    return Path(getattr(sys, "_MEIPASS", APP_DIR)) / name


DEFAULT_CFG = {
    "worker": "",
    "socks": "127.0.0.1:10808",
    "check_updates": True,
    "services": {
        "youtube": {
            "enabled": True,
            "domains": ["youtube.com", "youtu.be", "googlevideo.com", "ytimg.com", "ggpht.com",
                        "youtube-nocookie.com", "youtubei.googleapis.com"],
            "cidrs": [],
        },
        "telegram": {
            "enabled": True,
            "domains": ["telegram.org", "t.me", "telegram.me", "telesco.pe", "tdesktop.com", "cdn-telegram.org"],
            "cidrs": ["149.154.160.0/20", "91.108.4.0/22", "91.108.8.0/22", "91.108.12.0/22",
                      "91.108.16.0/22", "91.108.20.0/22", "91.108.56.0/22", "95.161.64.0/20", "185.76.151.0/24"],
        },
    },
    "auto_connect": False,
}

_log_handler = logging.FileHandler(str(LOG_PATH), encoding="utf-8")  # (basicConfig(encoding=) есть только в 3.9+)
_log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logging.basicConfig(handlers=[_log_handler], level=logging.INFO)
log = logging.getLogger("wsvpn")


def sanitize_worker(text):
    """'https://my.workers.dev/abc' -> 'my.workers.dev'"""
    t = (text or "").strip()
    for pre in ("https://", "http://", "wss://", "ws://"):
        if t.lower().startswith(pre):
            t = t[len(pre):]
    return t.split("/")[0].split("?")[0].strip()


def load_config():
    if not CFG_PATH.exists():
        CFG_PATH.write_text(json.dumps(DEFAULT_CFG, indent=2, ensure_ascii=False), encoding="utf-8")
        return copy.deepcopy(DEFAULT_CFG)
    cfg = copy.deepcopy(DEFAULT_CFG)
    cfg.update(json.loads(CFG_PATH.read_text(encoding="utf-8")))
    cfg["services"].pop("discord", None)  # Discord не поддерживается
    if "YOUR-WORKER" in cfg.get("worker", ""):
        cfg["worker"] = ""
    cfg["worker"] = sanitize_worker(cfg.get("worker", ""))
    cfg.pop("token", None)  # токен больше не используется
    return cfg


def save_config(cfg):
    CFG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def msgbox(text, title="WSVPN"):
    threading.Thread(target=lambda: ctypes.windll.user32.MessageBoxW(0, text, title, 0x10), daemon=True).start()


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevate():
    """Перезапуск с правами администратора (из .py и из собранного .exe)."""
    if getattr(sys, "frozen", False):
        exe, args = sys.executable, None
    else:
        exe = sys.executable
        if exe.lower().endswith("python.exe"):
            exe = exe[:-10] + "pythonw.exe"
        args = f'"{APP_DIR / "wsvpn.py"}"'
    ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, args, str(APP_DIR), 1)


def dec(b):
    for enc in ("oem", "cp866", "utf-8"):
        try:
            return b.decode(enc, "replace").strip()
        except LookupError:
            continue
    return ""


def run(*args):
    p = subprocess.run(args, capture_output=True, creationflags=NOWIN)
    return p.returncode, dec(p.stdout + p.stderr)


# ---------------------------------------------------------------- fake DNS (отдельный поток)
class FakeDNS:
    """Отвечает на A-запросы виртуальными IP из 198.18.0.0/15 и помнит, какому домену принадлежит IP."""
    BASE = (198 << 24) | (18 << 16)

    def __init__(self):
        self.lock = threading.Lock()
        self.by_name, self.by_ip = {}, {}
        self.next = self.BASE + 10
        self.sock = None

    def start(self, port=53):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", port))
        self.sock = s
        threading.Thread(target=self.loop, args=(s,), daemon=True).start()

    def stop(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def loop(self, s):
        while True:
            try:
                data, addr = s.recvfrom(1500)
            except ConnectionResetError:  # Windows: ICMP от закрытого порта клиента, не ошибка
                continue
            except OSError:
                return
            try:
                resp = self.answer(data)
                if resp:
                    s.sendto(resp, addr)
            except Exception:
                log.exception("dns")

    def alloc(self, name):
        with self.lock:
            if name in self.by_name:
                return self.by_name[name]
            ip = self.next
            self.next += 1
            if self.next > self.BASE + 0x1FFF0:
                self.next = self.BASE + 10
            old = self.by_ip.get(ip)
            if old:
                self.by_name.pop(old, None)
            self.by_name[name], self.by_ip[ip] = ip, name
            return ip

    def lookup(self, ip_str):
        try:
            ip = int(ipaddress.IPv4Address(ip_str))
        except ValueError:
            return None
        with self.lock:
            return self.by_ip.get(ip)

    def answer(self, pkt):
        if len(pkt) < 12 or struct.unpack(">H", pkt[4:6])[0] != 1:
            return None
        pos, labels = 12, []
        while True:
            if pos >= len(pkt):
                return None
            n = pkt[pos]
            pos += 1
            if n == 0:
                break
            if n & 0xC0 or pos + n > len(pkt):
                return None
            labels.append(pkt[pos:pos + n].decode("ascii", "replace"))
            pos += n
        if pos + 4 > len(pkt):
            return None
        qtype = struct.unpack(">H", pkt[pos:pos + 2])[0]
        qend = pos + 4
        name = ".".join(labels).lower()
        resp = bytearray(pkt[:qend])
        resp[2], resp[3] = 0x81, 0x80
        resp[4:6] = b"\x00\x01"
        resp[6:12] = b"\x00\x00\x00\x00\x00\x00"
        if qtype == 1:  # A
            resp[7] = 1
            resp += b"\xC0\x0C\x00\x01\x00\x01\x00\x00\x00\x3C\x00\x04" + struct.pack(">I", self.alloc(name))
        return bytes(resp)  # AAAA и прочее: пустой ответ -> используется IPv4


# ---------------------------------------------------------------- SOCKS5 -> WebSocket
def socks_reply(code):
    return bytes([5, code, 0, 1, 0, 0, 0, 0, 0, 0])


async def handle_socks(r, w, cfg, dns):
    ws = None
    try:
        hdr = await asyncio.wait_for(r.readexactly(2), 15)
        if hdr[0] != 5:
            return
        await r.readexactly(hdr[1])
        w.write(b"\x05\x00")
        req = await asyncio.wait_for(r.readexactly(4), 15)
        if req[1] != 1:  # UDP не поддерживается
            w.write(socks_reply(7))
            return
        atyp = req[3]
        if atyp == 1:
            host = socket.inet_ntoa(await r.readexactly(4))
        elif atyp == 3:
            n = (await r.readexactly(1))[0]
            host = (await r.readexactly(n)).decode("ascii", "replace")
        elif atyp == 4:
            host = socket.inet_ntop(socket.AF_INET6, await r.readexactly(16))
        else:
            w.write(socks_reply(8))
            return
        port = struct.unpack(">H", await r.readexactly(2))[0]

        if host.startswith(("198.18.", "198.19.")):
            name = dns.lookup(host)
            if not name:
                w.write(socks_reply(4))
                return
            host = name

        url = f"wss://{cfg['worker']}/apiws?" + urlencode({"dst": host, "port": port})
        try:
            ws = await websockets.connect(url, ssl=ssl_ctx(), max_size=None, open_timeout=10, ping_interval=None)
        except Exception as e:
            log.warning("ws connect %s:%s: %s", host, port, e)
            w.write(socks_reply(5))
            return
        w.write(socks_reply(0))
        await w.drain()

        async def up():
            while True:
                d = await r.read(32768)
                if not d:
                    return
                await ws.send(d)

        async def down():
            async for m in ws:
                w.write(m if isinstance(m, (bytes, bytearray)) else m.encode())
                await w.drain()

        tasks = [asyncio.ensure_future(up()), asyncio.ensure_future(down())]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in tasks:
            t.cancel()
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, OSError):
        pass
    except Exception:
        log.exception("socks")
    finally:
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        try:
            w.close()
        except Exception:
            pass


# ---------------------------------------------------------------- движок
class Engine:
    def __init__(self):
        self.running = False
        self.loop = self.thread = self.proc = self.logf = None
        self.dns = self.socks_server = None
        self.cfg = {}
        self.domains, self.cidrs = [], []

    def start(self, dns_port=53):
        cfg = load_config()
        if not cfg["worker"]:
            raise RuntimeError("Укажите адрес Worker в окне программы (поле Worker) и нажмите «Сохранить».")
        if not (DIR / "tun2socks.exe").exists() or not (DIR / "wintun.dll").exists():
            raise RuntimeError("Не найдены tun2socks.exe / wintun.dll рядом с программой. Переустановите WSVPN.")
        self.cfg = cfg
        svc = cfg.get("services", {})
        self.domains = [d for v in svc.values() if v.get("enabled", True) for d in v.get("domains", [])]
        self.cidrs = [c for v in svc.values() if v.get("enabled", True) for c in v.get("cidrs", [])]
        nrpt.remove()  # чистим хвосты от прошлого запуска
        try:
            self.start_servers(dns_port)
            self.start_tun()
            self.running = True
            log.info("VPN started")
        except Exception:
            self.stop()
            raise

    def start_servers(self, dns_port):
        self.dns = FakeDNS()
        try:
            self.dns.start(dns_port)
        except OSError as e:
            self.dns = None
            raise RuntimeError(f"Не удалось занять 127.0.0.1:{dns_port} (порт занят?): {e}")

        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        host, port = self.cfg["socks"].rsplit(":", 1)
        dns = self.dns

        async def serve():
            self.socks_server = await asyncio.start_server(
                lambda r, w: handle_socks(r, w, self.cfg, dns), host, int(port))

        asyncio.run_coroutine_threadsafe(serve(), self.loop).result(15)

    def start_tun(self):
        self.logf = open(DATA_DIR / "tun2socks.log", "wb")
        self.proc = subprocess.Popen(
            [str(DIR / "tun2socks.exe"), "--device", f"tun://{ADAPTER}",
             "--proxy", f"socks5://{self.cfg['socks']}", "--loglevel", "warn"],
            cwd=str(DIR), stdout=self.logf, stderr=subprocess.STDOUT, creationflags=NOWIN)

        for _ in range(30):
            if run("netsh", "interface", "show", "interface", f"name={ADAPTER}")[0] == 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError(f"Адаптер {ADAPTER} не появился (см. tun2socks.log)")
        time.sleep(0.5)

        code, out = run("netsh", "interface", "ip", "set", "address", f"name={ADAPTER}",
                        "source=static", f"addr={TUN_IP}", "mask=255.255.255.0", "gateway=none")
        if code != 0:
            raise RuntimeError(f"netsh set address: {out}")

        for prefix in ["198.18.0.0/15"] + list(self.cidrs):
            code, out = run("netsh", "interface", "ipv4", "add", "route", f"prefix={prefix}",
                            f"interface={ADAPTER}", f"nexthop={TUN_IP}", "metric=1", "store=active")
            if code != 0:
                log.warning("route %s: %s", prefix, out)

        ok, out = nrpt.add(self.domains)
        if not ok:
            log.warning("NRPT: %s", out)
        run("ipconfig", "/flushdns")

    def stop(self):
        nrpt.remove()
        if self.proc:
            try:
                self.proc.kill()
                self.proc.wait(5)
            except Exception:
                pass
            self.proc = None
        if self.logf:
            self.logf.close()
            self.logf = None
        if self.loop:
            async def close():
                if self.socks_server:
                    self.socks_server.close()
            try:
                asyncio.run_coroutine_threadsafe(close(), self.loop).result(5)
            except Exception:
                pass
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(5)
            self.loop = self.thread = self.socks_server = None
        if self.dns:
            self.dns.stop()
            self.dns = None
        run("ipconfig", "/flushdns")
        self.running = False
        log.info("VPN stopped")


# ---------------------------------------------------------------- трей + окно
ICON_OFF = None
ICON_ON = None
engine = Engine()
busy = threading.Lock()
ui_q = queue.Queue()
tray = None


def make_icon(color):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, 60, 60), fill=color)
    d.ellipse((14, 14, 50, 50), fill=(255, 255, 255, 255))
    d.ellipse((22, 22, 42, 42), fill=color)
    return img


def do_toggle():
    if not busy.acquire(blocking=False):
        return
    try:
        if engine.running:
            engine.stop()
        else:
            try:
                engine.start()
            except Exception as e:
                log.exception("start failed")
                msgbox(str(e))
                ui_q.put("show")
    finally:
        busy.release()
        ui_q.put("refresh")


def do_reconnect():
    with busy:
        try:
            engine.stop()
            engine.start()
        except Exception as e:
            log.exception("reconnect failed")
            msgbox(str(e))
    ui_q.put("refresh")


def open_config():
    subprocess.Popen(["notepad.exe", str(CFG_PATH)])


def bind_clipboard(entry):
    """Ctrl+V/C/X/A работают и в русской раскладке (по коду клавиши)."""
    def on_key(e):
        k = e.keycode
        if k == 86:
            entry.event_generate("<<Paste>>")
        elif k == 67:
            entry.event_generate("<<Copy>>")
        elif k == 88:
            entry.event_generate("<<Cut>>")
        elif k == 65:
            entry.select_range(0, "end")
            entry.icursor("end")
        else:
            return None
        return "break"
    entry.bind("<Control-KeyPress>", on_key)


class UpdateDialog:
    """Окно «Доступно обновление»: Скачать и установить / Открыть страницу релиза / Обновлю позже."""

    def __init__(self, app, info):
        self.app, self.info = app, info
        self.q = queue.Queue()
        t = self.top = tk.Toplevel(app.root)
        t.title("Доступно обновление WSVPN")
        t.resizable(False, False)
        t.transient(app.root)
        try:
            t.iconbitmap(str(resource_path("wsvpn.ico")))
        except Exception:
            pass
        t.protocol("WM_DELETE_WINDOW", self.later)
        tk.Label(t, text=f"Доступна новая версия {info['version']}", font=("Segoe UI", 13, "bold")
                 ).pack(padx=16, pady=(14, 0), anchor="w")
        tk.Label(t, text=f"У вас установлена v{VERSION}. Обновление необязательно.", fg="#555"
                 ).pack(padx=16, pady=(0, 8), anchor="w")
        box = tk.Text(t, width=58, height=8, wrap="word", font=("Segoe UI", 9))
        box.insert("1.0", (info["notes"] or "Описание релиза не указано.").strip()[:1500])
        box.config(state="disabled")
        box.pack(padx=16)
        self.bar = ttk.Progressbar(t, maximum=100)
        self.status = tk.Label(t, text="", fg="#555", anchor="w")
        self.status.pack(fill="x", padx=16, pady=(6, 0))
        row = tk.Frame(t)
        row.pack(padx=16, pady=12)
        green = "#2e9e4f"
        self.b_install = tk.Button(row, text="Скачать и установить", bg=green, fg="white", activebackground=green,
                                   activeforeground="white", relief="flat", font=("Segoe UI", 9, "bold"),
                                   width=21, height=2, command=self.install)
        self.b_page = tk.Button(row, text="Открыть страницу релиза", width=21, height=2, command=self.open_page)
        self.b_later = tk.Button(row, text="Обновлю позже", width=14, height=2, command=self.later)
        for b in (self.b_install, self.b_page, self.b_later):
            b.pack(side="left", padx=3)

    def later(self):
        self.top.destroy()

    def open_page(self):
        webbrowser.open(self.info["url"])
        self.top.destroy()

    def lock(self, locked):
        st = "disabled" if locked else "normal"
        for b in (self.b_install, self.b_page, self.b_later):
            b.config(state=st)

    def install(self):
        asset = updater.pick_asset(self.info["assets"])
        if not asset:
            messagebox.showinfo("WSVPN", "В релизе нет установщика для вашей системы.\nОткрою страницу релиза.",
                                parent=self.top)
            self.open_page()
            return
        name, url = asset
        dest = Path(tempfile.gettempdir()) / name
        self.lock(True)
        self.bar.pack(fill="x", padx=16, before=self.status)
        self.status.config(text="Скачиваю...", fg="#555")
        threading.Thread(target=self._download, args=(url, dest), daemon=True).start()
        self.top.after(100, self._poll)

    def _download(self, url, dest):
        try:
            updater.download(url, dest, lambda d, t: self.q.put(("p", d, t)))
            self.q.put(("ok", dest))
        except Exception as e:
            log.exception("download failed")
            self.q.put(("err", str(e)))

    def _poll(self):
        try:
            while True:
                m = self.q.get_nowait()
                if m[0] == "p":
                    done, total = m[1], m[2]
                    if total:
                        self.bar["value"] = done * 100 / total
                    self.status.config(text=f"Скачано {done // 1024 // 1024} МБ" +
                                       (f" из {total // 1024 // 1024} МБ" if total else ""))
                elif m[0] == "ok":
                    self.status.config(text="Запускаю установщик...", fg="#2e9e4f")
                    threading.Thread(target=self._apply, args=(m[1],), daemon=True).start()
                    return
                elif m[0] == "err":
                    self.status.config(text="Ошибка загрузки", fg="#c0392b")
                    messagebox.showerror("WSVPN", f"Не удалось скачать обновление:\n{m[1]}\n\n"
                                         "Можно открыть страницу релиза и скачать вручную.", parent=self.top)
                    self.bar.pack_forget()
                    self.lock(False)
                    return
        except queue.Empty:
            pass
        self.top.after(100, self._poll)

    @staticmethod
    def _apply(dest):
        with busy:
            if engine.running:
                engine.stop()
            nrpt.remove()
        try:
            subprocess.Popen([str(dest), "--update"], creationflags=DETACHED)
        except OSError as e:
            msgbox(f"Не удалось запустить установщик: {e}")
            ui_q.put("refresh")
            return
        ui_q.put("quit")


class App:
    ON = "#2e9e4f"
    HINT = "Закрытие окна сворачивает программу в трей."

    def __init__(self):
        r = self.root = tk.Tk()
        r.title(f"WSVPN v{VERSION}")
        r.resizable(False, False)
        r.minsize(380, 0)
        try:
            r.iconbitmap(str(resource_path("wsvpn.ico")))
        except Exception:
            pass
        r.protocol("WM_DELETE_WINDOW", self.hide)
        self.checking = False

        head = tk.Frame(r, bg="black")
        head.pack(fill="x")
        try:
            self.logo = tk.PhotoImage(file=str(resource_path("logo.png")))
            tk.Label(head, image=self.logo, bg="black").pack(pady=(10, 0))
        except Exception:
            tk.Label(head, text="WSVPN", fg="white", bg="black", font=("Segoe UI", 20, "bold")).pack(pady=10)
        tk.Label(head, text=f"v{VERSION}", fg="#999", bg="black", font=("Segoe UI", 9)).pack(pady=(0, 8))

        self.status = tk.Label(r, text="", font=("Segoe UI", 14, "bold"))
        self.status.pack(pady=(12, 4))

        self.test_btn = tk.Button(r, text="Тест", width=34, height=2, relief="flat", bg=self.ON, fg="white",
                                  activebackground=self.ON, activeforeground="white",
                                  font=("Segoe UI", 10, "bold"), command=self.on_test)
        self.test_btn.pack(pady=6)

        row2 = tk.Frame(r)
        row2.pack(pady=6)
        self.main_btn = tk.Button(row2, text="Подключить", width=15, height=2,
                                  font=("Segoe UI", 10, "bold"), command=self.on_main)
        self.main_btn.pack(side="left", padx=5)
        self.upd_btn = tk.Button(row2, text="Проверить обновления", width=19, height=2,
                                 font=("Segoe UI", 10), command=lambda: self.check_updates(True))
        self.upd_btn.pack(side="left", padx=5)

        box = tk.LabelFrame(r, text=" Настройки подключения ", padx=10, pady=6)
        box.pack(fill="x", padx=14, pady=(6, 0))
        tk.Label(box, text="Worker (домен):", anchor="w").pack(fill="x")
        self.e_worker = tk.Entry(box)
        self.e_worker.pack(fill="x", pady=(0, 4))
        tk.Button(box, text="Сохранить", command=self.on_save).pack(fill="x", pady=(2, 4))
        bind_clipboard(self.e_worker)

        self.hint = tk.Label(r, text=self.HINT, fg="#777", font=("Segoe UI", 8))
        self.hint.pack(pady=(8, 8))

        self.e_worker.insert(0, load_config()["worker"])
        r.after(150, self.poll)

    # ---- настройки
    def flash(self, text):
        self.hint.config(text=text, fg=self.ON)
        self.root.after(2500, lambda: self.hint.config(text=self.HINT, fg="#777"))

    def apply_fields(self):
        """Сохранить Worker из поля в config.json. True если что-то изменилось."""
        cfg = load_config()
        worker = sanitize_worker(self.e_worker.get())
        self.e_worker.delete(0, "end")
        self.e_worker.insert(0, worker)
        if worker == cfg["worker"]:
            return False
        cfg["worker"] = worker
        save_config(cfg)
        return True

    def on_save(self):
        changed = self.apply_fields()
        self.flash("Сохранено" if changed else "Без изменений")
        if changed and engine.running:
            threading.Thread(target=do_reconnect, daemon=True).start()

    def on_main(self):
        if not engine.running:
            self.apply_fields()
        threading.Thread(target=do_toggle, daemon=True).start()

    # ---- тест
    def on_test(self):
        if not engine.running:
            self.apply_fields()
        worker = load_config()["worker"]
        running = engine.running
        self.test_btn.config(state="disabled", text="Проверяю...")

        def work():
            try:
                ok, text = diagnostics.run_tests(worker, running)
            except Exception as e:
                log.exception("test failed")
                ok, text = False, f"Ошибка теста: {e}"
            ui_q.put(("test_done", ok, text))
        threading.Thread(target=work, daemon=True).start()

    def on_test_done(self, ok, text):
        self.test_btn.config(state="normal", text="Тест")
        self.show()
        (messagebox.showinfo if ok else messagebox.showwarning)("Результат теста", text, parent=self.root)

    # ---- обновления
    def check_updates(self, manual):
        if self.checking:
            return
        self.checking = True
        if manual:
            self.upd_btn.config(state="disabled", text="Проверяю...")

        def work():
            try:
                info = updater.fetch_latest()
                if info and updater.is_newer(info["version"], VERSION):
                    ui_q.put(("update_found", info, manual))
                else:
                    ui_q.put(("update_none", info, manual))
            except Exception as e:
                log.warning("update check failed: %s", e)
                ui_q.put(("update_error", str(e), manual))
        threading.Thread(target=work, daemon=True).start()

    def on_update_result(self, m):
        kind, data, manual = m
        self.checking = False
        self.upd_btn.config(state="normal", text="Проверить обновления")
        if kind == "update_found":
            self.show()
            UpdateDialog(self, data)
        elif not manual:
            return
        elif kind == "update_none":
            if data is None:
                text = "На GitHub пока нет опубликованных релизов."
            else:
                text = f"У вас последняя версия (v{VERSION})."
            messagebox.showinfo("Обновления", text, parent=self.root)
        else:
            messagebox.showwarning("Обновления", f"Не удалось проверить обновления:\n{data}", parent=self.root)

    # ---- состояние
    def refresh(self):
        if engine.running:
            self.status.config(text="● Подключено", fg=self.ON)
            self.main_btn.config(text="Отключить")
        else:
            self.status.config(text="● Отключено", fg="#888")
            self.main_btn.config(text="Подключить")
        if tray is not None:
            tray.icon = ICON_ON if engine.running else ICON_OFF
            tray.title = f"WSVPN v{VERSION}: " + ("подключено" if engine.running else "отключено")
            try:
                tray.update_menu()
            except Exception:
                pass

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.refresh()

    def hide(self):
        self.root.withdraw()

    def poll(self):
        try:
            while True:
                m = ui_q.get_nowait()
                kind = m[0] if isinstance(m, tuple) else m
                if kind == "refresh":
                    self.refresh()
                elif kind == "show":
                    self.show()
                elif kind == "quit":
                    self.root.quit()
                    return
                elif kind == "test_done":
                    self.on_test_done(m[1], m[2])
                elif kind.startswith("update_"):
                    self.on_update_result(m)
        except queue.Empty:
            pass
        self.root.after(150, self.poll)


def main():
    global tray, ICON_OFF, ICON_ON
    kernel = ctypes.windll.kernel32
    mutex = kernel.CreateMutexW(None, False, "Global\\WSVPN_single")  # noqa: F841
    if kernel.GetLastError() == 183:  # уже запущен
        return
    if not is_admin():
        elevate()
        return
    cfg = load_config()
    nrpt.remove()  # на случай аварийного завершения в прошлый раз
    try:  # старый автозапуск (в версии 1.0 он не работал) - убираем
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                            0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, "WSVPN")
    except OSError:
        pass

    ICON_OFF = make_icon((140, 140, 140, 255))
    ICON_ON = make_icon((40, 180, 80, 255))
    app = App()

    def on_show(icon, item):
        ui_q.put("show")

    def on_toggle(icon, item):
        threading.Thread(target=do_toggle, daemon=True).start()

    def on_cfg(icon, item):
        open_config()

    def on_log(icon, item):
        subprocess.Popen(["notepad.exe", str(LOG_PATH)])

    def on_quit(icon, item):
        def bye():
            with busy:
                if engine.running:
                    engine.stop()
            ui_q.put("quit")
        threading.Thread(target=bye, daemon=True).start()

    menu = pystray.Menu(
        pystray.MenuItem("Открыть окно программы", on_show, default=True),
        pystray.MenuItem(lambda item: "Отключить" if engine.running else "Подключить", on_toggle),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Открыть настройки (конфиг)", on_cfg),
        pystray.MenuItem("Открыть лог", on_log),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Выход", on_quit),
    )
    tray = pystray.Icon("WSVPN", ICON_OFF, f"WSVPN v{VERSION}: отключено", menu)
    tray.run_detached()

    app.refresh()
    if cfg.get("auto_connect"):
        threading.Thread(target=do_toggle, daemon=True).start()
    if cfg.get("check_updates", True):
        app.root.after(4000, lambda: app.check_updates(False))
    app.root.mainloop()
    try:
        tray.stop()
    except Exception:
        pass
    try:
        app.root.destroy()
    except Exception:
        pass


if __name__ == "__main__":
    main()
