"""Кнопка «Тест»: проверяет Worker и (если подключено) весь путь через VPN-адаптер."""
import asyncio
import socket
import ssl
import time
from urllib.parse import urlencode

import websockets

from netutil import ssl_ctx

REQ = "HEAD / HTTP/1.1\r\nHost: {h}\r\nUser-Agent: WSVPN-test\r\nConnection: close\r\n\r\n"


async def _ws_tls_probe(worker, host, port, timeout):
    """TLS-рукопожатие и HTTP-запрос к сайту ЧЕРЕЗ Worker (без адаптера)."""
    t0 = time.time()
    url = f"wss://{worker}/apiws?" + urlencode({"dst": host, "port": port})
    ws = await websockets.connect(url, ssl=ssl_ctx(), max_size=None, open_timeout=timeout, ping_interval=None)
    try:
        inc, out = ssl.MemoryBIO(), ssl.MemoryBIO()
        tls = ssl_ctx().wrap_bio(inc, out, server_hostname=host)

        async def flush():
            data = out.read()
            if data:
                await ws.send(data)

        async def feed():
            data = await asyncio.wait_for(ws.recv(), timeout)
            inc.write(data if isinstance(data, (bytes, bytearray)) else data.encode())

        while True:
            try:
                tls.do_handshake()
                break
            except ssl.SSLWantReadError:
                await flush()
                await feed()
        await flush()
        tls.write(REQ.format(h=host).encode())
        await flush()
        buf = b""
        while b"\r\n" not in buf:
            try:
                chunk = tls.read(4096)
                if not chunk:
                    break
                buf += chunk
            except ssl.SSLWantReadError:
                await feed()
        status = buf.split(b"\r\n")[0].decode(errors="replace") or "ответ получен"
        return int((time.time() - t0) * 1000), status
    finally:
        try:
            await ws.close()
        except Exception:
            pass


def probe_worker(worker, host, port=443, timeout=12):
    """-> (ok, миллисекунды, пояснение)"""
    try:
        ms, status = asyncio.run(_ws_tls_probe(worker, host, port, timeout))
        return True, ms, status
    except websockets.exceptions.ConnectionClosed:
        return False, 0, "Worker принял соединение, но не смог подключиться к сайту"
    except asyncio.TimeoutError:
        return False, 0, "нет ответа (таймаут)"
    except Exception as e:
        code = getattr(e, "status_code", None)
        if code is None and getattr(e, "response", None) is not None:
            code = getattr(e.response, "status_code", None)
        if code:
            return False, 0, f"Worker ответил HTTP {code} (проверьте адрес и код Worker)"
        return False, 0, f"{type(e).__name__}: {e}"


def probe_vpn(host="www.youtube.com"):
    """Весь путь: DNS-правило -> маршрут -> адаптер -> tun2socks -> SOCKS -> Worker -> сайт."""
    try:
        ip = socket.gethostbyname(host)
    except OSError as e:
        return False, f"DNS не отвечает ({e})"
    if not ip.startswith(("198.18.", "198.19.")):
        return False, f"DNS-правило не сработало ({host} → {ip}). Переподключитесь"
    try:
        t0 = time.time()
        with socket.create_connection((ip, 443), timeout=12) as s:
            with ssl_ctx().wrap_socket(s, server_hostname=host) as ss:
                ss.settimeout(12)
                ss.sendall(REQ.format(h=host).encode())
                line = ss.recv(256).split(b"\r\n")[0].decode(errors="replace")
        return True, f"{int((time.time() - t0) * 1000)} мс ({line})"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def run_tests(worker, vpn_running):
    """-> (всё_хорошо, текст для окна)"""
    if not worker:
        return False, "Не указан адрес Worker.\nВпишите домен в поле «Worker» и нажмите «Сохранить»."
    lines, good = [], True
    for name, host in (("YouTube", "www.youtube.com"), ("Telegram", "web.telegram.org")):
        ok, ms, detail = probe_worker(worker, host)
        good = good and ok
        lines.append(("✔ " if ok else "✖ ") + f"{name} через Worker: " +
                     (f"работает ({ms} мс)" if ok else f"не работает\n    {detail}"))
    if vpn_running:
        ok, detail = probe_vpn()
        good = good and ok
        lines.append(("✔ " if ok else "✖ ") + "Через VPN-адаптер: " + ("работает, " + detail if ok else f"не работает\n    {detail}"))
    else:
        lines.append("ℹ VPN не подключён: проверен только Worker.\n    Нажмите «Подключить» и повторите тест, чтобы проверить весь путь.")
    head = "Всё работает" if good else "Есть проблемы"
    return good, f"{head}\n\nWorker: {worker}\n\n" + "\n".join(lines)
