"""Windows-friendly local desktop companion for AUTO AI APP.

The companion starts the API on loopback only. It intentionally keeps the
bootstrap owner token in memory for the lifetime of this desktop process.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

HOST = "127.0.0.1"
PORT = 8765
BASE_URL = f"http://{HOST}:{PORT}"


def user_data_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "AutoAIApp"


def server_command(frozen: bool | None = None) -> list[str]:
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if is_frozen:
        return [sys.executable, "--run-server"]
    return [sys.executable, "-m", "app.desktop", "--run-server"]


def _request(path: str, token: str | None = None, timeout: float = 2.5) -> dict:
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError("Invalid local API path")
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Owner-Token"] = token
    req = urllib.request.Request(BASE_URL + path, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"Local service returned HTTP {response.status}")
        payload = json.loads(response.read(1_000_000).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Unexpected local API response")
        return payload


class DesktopCompanion:
    def __init__(self) -> None:
        import tkinter as tk
        from tkinter import messagebox

        self.tk = tk
        self.messagebox = messagebox
        self.root = tk.Tk()
        self.root.title("AUTO AI APP — مركز القيادة")
        self.root.geometry("940x640")
        self.root.minsize(780, 540)
        self.root.configure(bg="#101827")
        self.process: subprocess.Popen | None = None
        self.log_handle = None
        self.owner_token = secrets.token_urlsafe(48)
        self.closing = False
        self.status_var = tk.StringVar(value="متوقف")
        self.project_var = tk.StringVar(value="—")
        self.task_var = tk.StringVar(value="—")
        self.job_var = tk.StringVar(value="—")
        self.worker_var = tk.StringVar(value="—")
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(600, self.start)

    def _build_ui(self) -> None:
        tk = self.tk
        bg, panel, fg, muted, accent = "#101827", "#1b2940", "#f3f6fb", "#9eacc2", "#4f8cff"
        header = tk.Frame(self.root, bg=bg, padx=28, pady=24)
        header.pack(fill="x")
        tk.Label(header, text="AUTO AI APP", font=("Segoe UI", 24, "bold"), fg=fg, bg=bg).pack(anchor="e")
        tk.Label(header, text="مركز القيادة المحلي — Windows Companion", font=("Segoe UI", 11), fg=muted, bg=bg).pack(anchor="e", pady=(4, 0))
        controls = tk.Frame(self.root, bg=bg, padx=28)
        controls.pack(fill="x")
        self.start_btn = tk.Button(controls, text="تشغيل المحرك", command=self.start, bg=accent, fg="white", relief="flat", padx=18, pady=10, font=("Segoe UI", 10, "bold"))
        self.start_btn.pack(side="right", padx=(8, 0))
        self.stop_btn = tk.Button(controls, text="إيقاف المحرك", command=self.stop, bg="#34445d", fg=fg, relief="flat", padx=18, pady=10, font=("Segoe UI", 10), state="disabled")
        self.stop_btn.pack(side="right")
        status = tk.Frame(self.root, bg=panel, padx=20, pady=14)
        status.pack(fill="x", padx=28, pady=22)
        tk.Label(status, text="حالة الخدمة", fg=muted, bg=panel, font=("Segoe UI", 10)).pack(anchor="e")
        tk.Label(status, textvariable=self.status_var, fg="#75dfa6", bg=panel, font=("Segoe UI", 17, "bold")).pack(anchor="e", pady=(4, 0))
        grid = tk.Frame(self.root, bg=bg, padx=20)
        grid.pack(fill="both", expand=True, padx=8)
        cards = [("المشاريع النشطة", self.project_var), ("المهام", self.task_var), ("التنفيذ", self.job_var), ("العامل الخلفي", self.worker_var)]
        for index, (label, variable) in enumerate(cards):
            card = tk.Frame(grid, bg=panel, padx=18, pady=18)
            card.grid(row=index // 2, column=index % 2, sticky="nsew", padx=10, pady=10)
            tk.Label(card, text=label, fg=muted, bg=panel, font=("Segoe UI", 10)).pack(anchor="e")
            tk.Label(card, textvariable=variable, fg=fg, bg=panel, font=("Segoe UI", 18, "bold"), justify="right").pack(anchor="e", pady=(8, 0))
        grid.grid_columnconfigure(0, weight=1)
        grid.grid_columnconfigure(1, weight=1)
        grid.grid_rowconfigure(0, weight=1)
        grid.grid_rowconfigure(1, weight=1)
        footer = tk.Frame(self.root, bg=bg, padx=28, pady=12)
        footer.pack(fill="x")
        tk.Label(footer, text=f"واجهة محلية فقط: {BASE_URL}  •  لا يتم فتح منفذ على الشبكة", fg=muted, bg=bg, font=("Segoe UI", 9)).pack(anchor="e")

    def start(self) -> None:
        if self.process and self.process.poll() is None:
            return
        data_dir = user_data_dir()
        (data_dir / "data").mkdir(parents=True, exist_ok=True)
        (data_dir / "logs").mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["AUTO_AI_OWNER_TOKEN"] = self.owner_token
        env["AUTO_AI_DB_PATH"] = str(data_dir / "data" / "auto_ai.sqlite3")
        env.setdefault("AUTO_AI_TENANT_ID", "local-owner")
        self.log_handle = open(data_dir / "logs" / "desktop-service.log", "a", encoding="utf-8")
        kwargs = {"cwd": str(Path(__file__).resolve().parent.parent), "env": env,
                  "stdout": self.log_handle, "stderr": subprocess.STDOUT}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self.process = subprocess.Popen(server_command(), **kwargs)
        except Exception as exc:
            self.status_var.set("تعذر تشغيل المحرك")
            self.messagebox.showerror("AUTO AI APP", f"تعذر تشغيل الخدمة المحلية: {exc}")
            return
        self.status_var.set("جارٍ بدء الخدمة…")
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        threading.Thread(target=self._wait_ready, daemon=True).start()

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline and not self.closing:
            if self.process and self.process.poll() is not None:
                self.root.after(0, lambda: self._set_stopped("توقف المحرك أثناء البدء"))
                return
            try:
                result = _request("/api/v1/health")
                if result.get("status") == "ok":
                    self.root.after(0, lambda: self.status_var.set("الخدمة تعمل على الجهاز المحلي"))
                    self._refresh_metrics()
                    return
            except Exception:
                pass
            time.sleep(0.5)
        if not self.closing:
            self.root.after(0, lambda: self.status_var.set("لم تستجب الخدمة — راجع سجل التشغيل"))

    def _refresh_metrics(self) -> None:
        if self.closing or not self.process or self.process.poll() is not None:
            return
        def fetch() -> None:
            try:
                data = _request("/api/v1/dashboard/summary", self.owner_token)
                projects = data.get("projects", {})
                tasks = data.get("tasks", {})
                jobs = data.get("executions", {})
                worker = data.get("worker", {})
                project_text = str(projects.get("active", 0))
                task_text = "  •  ".join(f"{k}: {v}" for k, v in tasks.items())
                job_text = "  •  ".join(f"{k}: {v}" for k, v in jobs.items())
                worker_text = str(worker.get("state", "غير معروف"))
                self.root.after(0, lambda: self._set_metrics(project_text, task_text, job_text, worker_text))
            except Exception as exc:
                message = str(exc)
                self.root.after(0, lambda message=message: self.status_var.set(f"تعذر تحديث المؤشرات: {message}"))
        threading.Thread(target=fetch, daemon=True).start()
        self.root.after(8000, self._refresh_metrics)

    def _set_metrics(self, projects: str, tasks: str, jobs: str, worker: str) -> None:
        self.project_var.set(projects)
        self.task_var.set(tasks)
        self.job_var.set(jobs)
        self.worker_var.set(worker)

    def stop(self) -> None:
        proc = self.process
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        self.process = None
        self._set_stopped("تم إيقاف المحرك")

    def _set_stopped(self, message: str) -> None:
        self.status_var.set(message)
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")

    def close(self) -> None:
        self.closing = True
        self.stop()
        if self.log_handle:
            self.log_handle.close()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def run_server() -> None:
    import uvicorn
    # Bind explicitly to loopback; the companion must never expose the dev API.
    uvicorn.run("app.main:app", host=HOST, port=PORT, log_level="info", access_log=False)


def main() -> None:
    if "--run-server" in sys.argv[1:]:
        run_server()
        return
    DesktopCompanion().run()


if __name__ == "__main__":
    main()
