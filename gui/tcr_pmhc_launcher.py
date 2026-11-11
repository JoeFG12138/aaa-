"""Windows GUI launcher for the packaged TCR-pMHC Streamlit workbench."""

from __future__ import annotations

import os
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


def resource_path(relative: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / relative


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def serve(port: int) -> None:
    from streamlit.web import cli as stcli

    app = resource_path("gui/tcr_pmhc_app.py")
    os.environ["TCR_PMHC_ROOT"] = str(project_root())
    sys.argv = [
        "streamlit", "run", str(app), "--server.headless", "true",
        "--server.address", "127.0.0.1", "--server.port", str(port),
        "--browser.gatherUsageStats", "false",
    ]
    stcli.main()


def is_ready(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "/_stcore/health", timeout=1) as response:
            return response.status == 200
    except Exception:
        return False


def launch_window(port: int, process: subprocess.Popen) -> None:
    import tkinter as tk
    from tkinter import messagebox

    url = f"http://127.0.0.1:{port}"
    root = tk.Tk()
    root.title("TCR-pMHC 数据库工作台")
    root.geometry("460x220")
    root.resizable(False, False)
    root.configure(padx=28, pady=24)

    title = tk.Label(root, text="TCR-pMHC 数据库工作台", font=("Microsoft YaHei", 16, "bold"))
    title.pack(pady=(6, 10))
    status = tk.Label(root, text="正在启动本地服务...", font=("Microsoft YaHei", 10))
    status.pack(pady=(0, 16))

    buttons = tk.Frame(root)
    buttons.pack()

    def open_browser():
        webbrowser.open(url)

    def stop():
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        root.destroy()

    def on_close():
        if messagebox.askyesno("退出工作台", "停止本地服务并退出？"):
            stop()

    tk.Button(buttons, text="打开数据库界面", command=open_browser, width=16).grid(row=0, column=0, padx=6)
    tk.Button(buttons, text="停止服务并退出", command=stop, width=16).grid(row=0, column=1, padx=6)
    root.protocol("WM_DELETE_WINDOW", on_close)

    def wait_for_server():
        deadline = time.time() + 60
        while time.time() < deadline and process.poll() is None:
            if is_ready(url):
                root.after(0, lambda: status.config(text=f"服务已启动：{url}"))
                root.after(0, open_browser)
                return
            time.sleep(0.5)
        message = "服务启动失败。请确认 EXE 与 data 文件夹位于同一项目目录。"
        root.after(0, lambda: status.config(text=message, fg="#b42318", wraplength=400))

    threading.Thread(target=wait_for_server, daemon=True).start()
    root.mainloop()


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--serve":
        serve(int(sys.argv[2]))
        return
    root = project_root()
    if not (root / "data" / "inventory").exists():
        import tkinter.messagebox as messagebox
        messagebox.showerror("缺少数据目录", "请将 TCR_pMHC_Workbench.exe 放在包含 data 文件夹的项目目录中。")
        return
    port = free_port()
    process = subprocess.Popen([sys.executable, "--serve", str(port)], cwd=root, env={**os.environ, "TCR_PMHC_ROOT": str(root)})
    launch_window(port, process)


if __name__ == "__main__":
    main()
