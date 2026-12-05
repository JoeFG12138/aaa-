"""Bounded command execution for Agent tools.

The command still runs inside the workbench workspace; this module adds the
missing lifecycle controls: a wall-clock timeout that kills descendants,
optional CPU/memory ceilings and bounded captured output.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
from pathlib import Path
from typing import Any

from .workspace import DATA_ROOT

LIMITS_PATH = DATA_ROOT / ".agent_memory" / "sandbox_limits.json"
DEFAULT_LIMITS: dict[str, int] = {
    "max_memory_mb": 512,
    "max_cpu_seconds": 60,
    "max_output_bytes": 1_048_576,
}

_WINDOWS = os.name == "nt"
if _WINDOWS:
    import ctypes
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong), ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong), ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong), ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_void_p),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


def load_limits() -> dict[str, int]:
    limits = dict(DEFAULT_LIMITS)
    if LIMITS_PATH.exists():
        try:
            value = json.loads(LIMITS_PATH.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                for key in limits:
                    try:
                        limits[key] = max(1, int(value.get(key, limits[key])))
                    except (TypeError, ValueError):
                        pass
        except (OSError, ValueError):
            pass
    return limits


def save_limits(value: dict[str, Any]) -> dict[str, int]:
    cleaned: dict[str, int] = {}
    for key, default in DEFAULT_LIMITS.items():
        try:
            cleaned[key] = max(1, int((value or {}).get(key, default)))
        except (TypeError, ValueError):
            cleaned[key] = default
    LIMITS_PATH.parent.mkdir(parents=True, exist_ok=True)
    LIMITS_PATH.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return cleaned


def _truncate_output(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[输出已截断，上限 {limit} 字节]"


def _windows_job(limits: dict[str, int]):
    kernel32 = ctypes.windll.kernel32
    job = kernel32.CreateJobObjectW(None, None)
    if not job or job == -1:
        return None
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    basic = info.BasicLimitInformation
    basic.LimitFlags = (
        0x2000  # KILL_ON_JOB_CLOSE
        | 0x100  # PROCESS_MEMORY
        | 0x200  # JOB_MEMORY
        | 0x8  # ACTIVE_PROCESS
    )
    memory_limit = int(limits["max_memory_mb"]) * 1024 * 1024
    info.ProcessMemoryLimit = memory_limit
    info.JobMemoryLimit = memory_limit
    basic.ActiveProcessLimit = 8
    ok = kernel32.SetInformationJobObject(
        job, 9, ctypes.byref(info), ctypes.sizeof(info)
    )
    if not ok:
        kernel32.CloseHandle(job)
        return None
    return job


def run_command(argv: list[str], *, cwd: str | Path, timeout: float,
                limits: dict[str, int] | None = None) -> dict[str, Any]:
    """Run a command with lifecycle controls and return captured output."""
    cfg = dict(limits or load_limits())
    timeout = max(1.0, min(float(timeout or 60), 600.0))
    cpu_seconds = max(1, min(int(cfg.get("max_cpu_seconds", 60)), int(timeout) + 1))
    output_limit = max(1024, int(cfg.get("max_output_bytes", 1_048_576)))
    job = None
    preexec_fn = None
    popen_kwargs: dict[str, Any] = {}
    if _WINDOWS:
        job = _windows_job(cfg)
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        import resource

        def preexec_fn():  # noqa: N802 - required by subprocess API
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
            memory = int(cfg.get("max_memory_mb", 512)) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (memory, memory))

        popen_kwargs["start_new_session"] = True
    sandbox_note = "job-object" if job else ("rlimit" if not _WINDOWS else "process-only")
    process = subprocess.Popen(
        argv, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        preexec_fn=preexec_fn, **popen_kwargs,
    )
    if job is not None:
        try:
            handle = getattr(process, "_handle", None)
            if handle is not None:
                ctypes.windll.kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(handle))
        except Exception:
            pass
    timed_out = False
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        if job is not None:
            try:
                ctypes.windll.kernel32.TerminateJobObject(job, 1)
            except Exception:
                process.kill()
        elif not _WINDOWS:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except Exception:
                process.kill()
        else:
            process.kill()
        try:
            stdout, stderr = process.communicate(timeout=5)
        except Exception:
            stdout, stderr = "", "进程超时并被终止"
    finally:
        if job is not None:
            try:
                ctypes.windll.kernel32.CloseHandle(job)
            except Exception:
                pass
    return {
        "returncode": process.returncode,
        "stdout": _truncate_output(stdout or "", output_limit),
        "stderr": _truncate_output(stderr or "", output_limit),
        "timed_out": timed_out,
        "sandbox": sandbox_note,
        "limits": {
            "timeout_seconds": timeout,
            "max_memory_mb": int(cfg.get("max_memory_mb", 512)),
            "max_cpu_seconds": cpu_seconds,
            "max_output_bytes": output_limit,
        },
    }
