"""Small Windows EXE launcher that starts the local Streamlit workbench."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path


def project_root() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]


def _has_streamlit(candidate: str) -> bool:
    """Check the interpreter itself, rather than trusting PATH aliases."""
    try:
        result = subprocess.run(
            [candidate, "-c", "import streamlit"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def find_python() -> str | None:
    configured = os.getenv("TCR_PMHC_PYTHON")
    preferred = r"D:\anaconda3\python.exe"
    # A configured or project-standard interpreter is an explicit user choice.
    # Let the real Streamlit launch report any module error instead of rejecting
    # it here because a security scanner or a cold Python start exceeded the
    # probe timeout.
    for candidate in (configured, preferred):
        if candidate and Path(candidate).exists():
            return str(Path(candidate).resolve())
    candidates = [
        shutil.which("python"),
        shutil.which("python3"),
        shutil.which("py"),
        os.path.expandvars(r"%USERPROFILE%\anaconda3\python.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python312\python.exe"),
        r"C:\Program Files\Python311\python.exe",
    ]
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate:
            continue
        resolved = str(Path(candidate).resolve())
        if resolved.lower() in seen or not Path(resolved).exists():
            continue
        seen.add(resolved.lower())
        if _has_streamlit(resolved):
            return resolved
    return None


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def ready(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "/_stcore/health", timeout=1) as response:
            return response.status == 200
    except Exception:
        return False


def main() -> None:
    import tkinter as tk
    from tkinter import messagebox

    root_dir = project_root()
    app = root_dir / "gui" / "tcr_pmhc_app.py"
    python = find_python()
    if not app.exists() or not (root_dir / "data" / "inventory").exists():
        messagebox.showerror("缺少项目文件", "请将 EXE 放在包含 data 和 gui 文件夹的 TCR-pMHC 项目目录中。")
        return
    if not python:
        messagebox.showerror(
            "缺少 Streamlit",
            "未找到安装了 Streamlit 的 Python。请安装 Streamlit，或将 TCR_PMHC_PYTHON 设置为正确的 Python 路径。",
        )
        return
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    log_dir = root_dir / "data" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "streamlit_launcher.log"
    log_handle = log_path.open("a", encoding="utf-8")
    log_handle.write(f"\n--- launch {time.strftime('%Y-%m-%d %H:%M:%S')} ---\npython={python}\napp={app}\n")
    log_handle.flush()
    process = subprocess.Popen(
        [python, "-m", "streamlit", "run", str(app), "--server.headless", "true", "--server.address", "127.0.0.1", "--server.port", str(port), "--browser.gatherUsageStats", "false"],
        cwd=root_dir,
        env={**os.environ, "TCR_PMHC_ROOT": str(root_dir)},
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )

    window = tk.Tk()
    window.title("TCR-pMHC 数据库工作台")
    window.geometry("460x220")
    window.resizable(False, False)
    window.configure(padx=28, pady=24)
    tk.Label(window, text="TCR-pMHC 数据库工作台", font=("Microsoft YaHei", 16, "bold")).pack(pady=(8, 10))
    status = tk.Label(window, text="正在启动本地服务...", font=("Microsoft YaHei", 10))
    status.pack(pady=(0, 18))

    controls = tk.Frame(window)
    controls.pack()
    tk.Button(controls, text="打开数据库界面", width=16, command=lambda: webbrowser.open(url)).grid(row=0, column=0, padx=6)

    def stop():
        if process.poll() is None:
            process.terminate()
        try:
            log_handle.close()
        except OSError:
            pass
        window.destroy()

    tk.Button(controls, text="停止服务并退出", width=16, command=stop).grid(row=0, column=1, padx=6)
    window.protocol("WM_DELETE_WINDOW", lambda: stop() if messagebox.askyesno("退出工作台", "停止本地服务并退出？") else None)

    def wait_for_server():
        for _ in range(120):
            if process.poll() is not None:
                try:
                    log_handle.flush()
                    with log_path.open("r", encoding="utf-8", errors="replace") as saved_log:
                        detail = saved_log.read()[-500:].strip().replace("\n", " ")
                except OSError:
                    detail = "无法读取启动日志"
                message = f"服务启动失败：{detail or '请查看 data\\logs\\streamlit_launcher.log'}"
                window.after(0, lambda: status.config(text=message, fg="#b42318", wraplength=410, justify="left"))
                try:
                    log_handle.close()
                except OSError:
                    pass
                return
            if ready(url):
                window.after(0, lambda: status.config(text=f"服务已启动：{url}"))
                window.after(0, lambda: webbrowser.open(url))
                return
            time.sleep(0.5)
        window.after(0, lambda: status.config(text="服务启动超时。", fg="#b42318"))

    threading.Thread(target=wait_for_server, daemon=True).start()
    window.mainloop()


if __name__ == "__main__":
    main()
