"""WSVPN Setup / Uninstall (Igor Krivosheev).
Один и тот же exe: установщик, а скопированный как Uninstall.exe, он же деинсталлятор.
Флаг --update: установка без вопросов (используется автообновлением внутри программы)."""
import ctypes
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import winreg
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import nrpt
from version import VERSION, parse_version

APPNAME = "WSVPN"
PUBLISHER = "Igor Krivosheev"
APP_KEY = r"Software\WSVPN"
UNINST_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\WSVPN"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
FILES = ["WSVPN.exe", "tun2socks.exe", "wintun.dll"]
NOWIN = 0x08000000
DETACHED = 0x00000008


def res(name):
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / name


def run(*args):
    return subprocess.run(args, capture_output=True, creationflags=NOWIN)


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevate():
    exe = sys.executable
    args = " ".join('"%s"' % a for a in (sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv))
    ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, args or None, None, 1)


def self_exe():
    return Path(sys.executable) if getattr(sys, "frozen", False) else None


def installed_info():
    """-> (папка, версия) уже установленной программы или (None, None)"""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, APP_KEY, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            folder = winreg.QueryValueEx(k, "InstallDir")[0]
    except OSError:
        return None, None
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, UNINST_KEY, 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            ver = winreg.QueryValueEx(k, "DisplayVersion")[0]
    except OSError:
        ver = "?"
    return folder, ver


def default_dir():
    folder, _ = installed_info()
    if folder:
        return folder
    base = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or r"C:\Program Files"
    return str(Path(base) / APPNAME)


def start_menu_dir():
    return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft" / "Windows" / \
        "Start Menu" / "Programs" / APPNAME


def desktop_lnk():
    return Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop" / f"{APPNAME}.lnk"


def shortcut(lnk, target, workdir, icon):
    lnk = Path(lnk)
    lnk.parent.mkdir(parents=True, exist_ok=True)

    def q(p):
        return str(p).replace("'", "''")
    script = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{q(lnk)}');"
              f"$s.TargetPath='{q(target)}';$s.WorkingDirectory='{q(workdir)}';"
              f"$s.IconLocation='{q(icon)},0';$s.Save()")
    run("powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script)


def write_registry(install_dir):
    flags = winreg.KEY_WRITE | winreg.KEY_WOW64_64KEY
    exe, unin = install_dir / "WSVPN.exe", install_dir / "Uninstall.exe"
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, APP_KEY, 0, flags) as k:
        winreg.SetValueEx(k, "InstallDir", 0, winreg.REG_SZ, str(install_dir))
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, UNINST_KEY, 0, flags) as k:
        for name, val in (("DisplayName", APPNAME), ("DisplayVersion", VERSION), ("Publisher", PUBLISHER),
                          ("DisplayIcon", str(exe)), ("InstallLocation", str(install_dir)),
                          ("UninstallString", f'"{unin}"')):
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
        winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, 40000)


def stop_app():
    run("taskkill", "/F", "/IM", "WSVPN.exe")
    run("taskkill", "/F", "/IM", "tun2socks.exe")
    time.sleep(1)
    try:
        nrpt.remove()  # если программу убили, DNS-правило могло остаться
    except Exception:
        pass


def do_install(install_dir, payload, desktop, progress):
    install_dir = Path(install_dir)
    progress(3, "Закрываю запущенный WSVPN...")
    stop_app()
    progress(10, "Создаю папку...")
    install_dir.mkdir(parents=True, exist_ok=True)
    for i, f in enumerate(FILES):
        progress(15 + i * 20, f"Копирую {f}...")
        src = Path(payload) / f
        if not src.exists():
            raise FileNotFoundError(f"В установщике нет файла {f}")
        shutil.copy2(str(src), str(install_dir / f))
    progress(78, "Создаю деинсталлятор...")
    me = self_exe()
    if me:
        shutil.copy2(str(me), str(install_dir / "Uninstall.exe"))
    progress(84, "Записываю в реестр...")
    write_registry(install_dir)
    progress(90, "Создаю ярлыки...")
    exe = install_dir / "WSVPN.exe"
    shortcut(start_menu_dir() / f"{APPNAME}.lnk", exe, install_dir, exe)
    if me:
        un = install_dir / "Uninstall.exe"
        shortcut(start_menu_dir() / "Удалить WSVPN.lnk", un, install_dir, un)
    if desktop:
        shortcut(desktop_lnk(), exe, install_dir, exe)
    progress(100, "Готово")


def do_uninstall(install_dir, progress):
    install_dir = Path(install_dir)
    progress(5, "Закрываю WSVPN...")
    stop_app()
    progress(40, "Удаляю файлы...")
    for f in FILES:
        try:
            (install_dir / f).unlink()
        except OSError:
            pass
    progress(60, "Удаляю ярлыки...")
    shutil.rmtree(str(start_menu_dir()), ignore_errors=True)
    try:
        desktop_lnk().unlink()
    except OSError:
        pass
    progress(75, "Чищу реестр...")
    for key in (UNINST_KEY, APP_KEY):
        try:
            winreg.DeleteKeyEx(winreg.HKEY_LOCAL_MACHINE, key, winreg.KEY_WOW64_64KEY, 0)
        except OSError:
            pass
    try:  # автозапуск из старой версии 1.0
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, "WSVPN")
    except OSError:
        pass
    progress(88, "Удаляю настройки и логи...")
    if os.environ.get("APPDATA"):
        shutil.rmtree(str(Path(os.environ["APPDATA"]) / "WSVPN"), ignore_errors=True)
    progress(95, "Удаляю деинсталлятор...")
    me = self_exe()
    if me:  # exe нельзя удалить, пока он работает: удалим чуть позже отдельным процессом
        subprocess.Popen(f'cmd /c ping 127.0.0.1 -n 3 >nul & del /f /q "{me}" & rmdir "{install_dir}"',
                         shell=True, creationflags=NOWIN | DETACHED)
    progress(100, "Готово")


# ------------------------------------------------------------------ окно
class SetupApp:
    GREEN = "#2e9e4f"
    ORANGE = "#b9770e"

    def __init__(self, uninstall, auto=False):
        self.uninstall = uninstall
        self.q = queue.Queue()
        self.warn_newer = False
        r = self.root = tk.Tk()
        r.title(f"WSVPN {'Uninstall' if uninstall else 'Setup'} v{VERSION}")
        r.resizable(False, False)
        r.minsize(440, 0)
        try:
            r.iconbitmap(str(res("wsvpn.ico")))
        except Exception:
            pass

        head = tk.Frame(r, bg="black")
        head.pack(fill="x")
        try:
            self.logo = tk.PhotoImage(file=str(res("logo.png")))
            tk.Label(head, image=self.logo, bg="black").pack(pady=(12, 0))
        except Exception:
            tk.Label(head, text="WSVPN", fg="white", bg="black", font=("Segoe UI", 22, "bold")).pack(pady=10)
        sub = "Удаление программы" if uninstall else "Установка программы"
        tk.Label(head, text=f"{sub}  ·  v{VERSION}  ·  {PUBLISHER}", fg="#999", bg="black",
                 font=("Segoe UI", 9)).pack(pady=(0, 10))

        body = tk.Frame(r, padx=18, pady=10)
        body.pack(fill="x")
        self.dir_var = tk.StringVar(value=default_dir())
        self.desk = tk.BooleanVar(value=True)
        self.launch = tk.BooleanVar(value=True)
        self.opts = []
        go_text = "Удалить" if uninstall else "Установить"

        if uninstall:
            tk.Label(body, text="WSVPN будет удалён с этого компьютера\nвместе с настройками и логами.",
                     justify="left", font=("Segoe UI", 10)).pack(anchor="w", pady=(4, 8))
        else:
            folder, ver = installed_info()
            if folder:  # программа уже установлена: предупреждаем
                cur, new = parse_version(ver), parse_version(VERSION)
                if cur < new:
                    note, go_text = f"Найдена установленная версия v{ver}.\nБудет выполнено обновление до v{VERSION}.", "Обновить"
                elif cur == new:
                    note, go_text = f"Версия v{ver} уже установлена.\nБудет выполнена переустановка.", "Переустановить"
                else:
                    note, go_text = (f"Внимание: установлена более новая версия v{ver}!\n"
                                     f"Вы устанавливаете более старую v{VERSION}."), "Всё равно установить"
                    self.warn_newer = True
                tk.Label(body, text=note, justify="left", fg=self.ORANGE, font=("Segoe UI", 10, "bold")
                         ).pack(anchor="w", pady=(0, 8))
            tk.Label(body, text="Папка установки:", anchor="w").pack(fill="x")
            row = tk.Frame(body)
            row.pack(fill="x", pady=(0, 8))
            self.entry = tk.Entry(row, textvariable=self.dir_var)
            self.entry.pack(side="left", fill="x", expand=True)
            self.browse = tk.Button(row, text="Обзор...", command=self.on_browse)
            self.browse.pack(side="left", padx=(6, 0))
            if folder:  # обновляем в ту же папку
                self.entry.config(state="disabled")
                self.browse.config(state="disabled")
            else:
                self.opts += [self.entry, self.browse]
            for var, text in ((self.desk, "Ярлык на рабочем столе"),
                              (self.launch, "Запустить WSVPN после установки")):
                c = tk.Checkbutton(body, text=text, variable=var, anchor="w")
                c.pack(fill="x")
                self.opts.append(c)

        self.bar = ttk.Progressbar(body, maximum=100)
        self.bar.pack(fill="x", pady=(12, 2))
        self.status = tk.Label(body, text="", anchor="w", fg="#555")
        self.status.pack(fill="x")

        btns = tk.Frame(r, pady=10)
        btns.pack()
        self.go = tk.Button(btns, text=go_text, width=18, height=2,
                            bg=self.GREEN, fg="white", activebackground=self.GREEN, activeforeground="white",
                            relief="flat", font=("Segoe UI", 10, "bold"), command=self.on_go)
        self.go.pack(side="left", padx=6)
        self.cancel = tk.Button(btns, text="Отмена", width=14, height=2, font=("Segoe UI", 10),
                                command=r.destroy)
        self.cancel.pack(side="left", padx=6)
        r.after(100, self.poll)
        if auto and not uninstall:  # автообновление из программы
            r.after(700, self.on_go)

    def on_browse(self):
        d = filedialog.askdirectory(initialdir=self.dir_var.get(), title="Папка установки")
        if d:
            self.dir_var.set(str(Path(d) / APPNAME) if Path(d).name.lower() != "wsvpn" else d)

    def progress(self, pct, text):
        self.q.put(("p", pct, text))

    def set_enabled(self, on):
        st = "normal" if on else "disabled"
        self.go.config(state=st)
        self.cancel.config(state=st)
        for w in self.opts:
            w.config(state=st)

    def on_go(self):
        path = self.dir_var.get().strip()
        if not self.uninstall:
            if not path:
                messagebox.showerror("WSVPN", "Укажите папку установки.")
                return
            if self.warn_newer and not messagebox.askyesno(
                    "WSVPN", "Установлена более новая версия.\nЗаменить её на более старую?"):
                return
        self.set_enabled(False)
        if self.uninstall:
            target = lambda: self.work(lambda p: do_uninstall(Path(sys.executable).parent, p))
        else:
            target = lambda: self.work(lambda p: do_install(path, res("payload"), self.desk.get(), p))
        threading.Thread(target=target, daemon=True).start()

    def work(self, fn):
        try:
            fn(self.progress)
            self.q.put(("done",))
        except Exception as e:
            self.q.put(("err", str(e)))

    def poll(self):
        try:
            while True:
                m = self.q.get_nowait()
                if m[0] == "p":
                    self.bar["value"] = m[1]
                    self.status.config(text=m[2])
                elif m[0] == "done":
                    self.finish()
                elif m[0] == "err":
                    self.status.config(text="Ошибка", fg="#c0392b")
                    messagebox.showerror("WSVPN", m[1])
                    self.cancel.config(state="normal", text="Закрыть")
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def finish(self):
        if self.uninstall:
            self.status.config(text="WSVPN удалён", fg=self.GREEN)
            messagebox.showinfo("WSVPN", "WSVPN удалён.")
            self.root.destroy()
            return
        self.status.config(text="Установка завершена", fg=self.GREEN)
        self.go.config(text="Закрыть", state="normal", command=self.root.destroy)
        if self.launch.get():
            exe = Path(self.dir_var.get().strip()) / "WSVPN.exe"
            try:
                subprocess.Popen([str(exe)], cwd=str(exe.parent), creationflags=DETACHED)
            except OSError as e:
                messagebox.showerror("WSVPN", f"Не удалось запустить WSVPN: {e}")
            if "--update" in sys.argv:
                self.root.after(1500, self.root.destroy)


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    if not is_admin():
        elevate()
        return
    uninstall = "--uninstall" in sys.argv or Path(sys.executable).name.lower().startswith("uninstall")
    SetupApp(uninstall, auto="--update" in sys.argv).root.mainloop()


if __name__ == "__main__":
    main()
