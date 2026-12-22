"""Run the autopilot every market day without remembering to start it.

Windows: a Task Scheduler task (Monday to Saturday, 09:05) runs a small .bat file in your
workspace. macOS/Linux: a crontab line. Your laptop must be on and awake at that time; the
autopilot then works through the day and exits after the evening fetch. Nothing here places
orders: the autopilot scans, alerts, settles paper trades, fetches data and re-runs the gate.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TASK_NAME = "NSE Day Trader autopilot"
START = "09:05"
DAYS = "MON,TUE,WED,THU,FRI,SAT"


def script_path() -> Path:
    return Path(__file__).resolve().parent.parent / "ndt.py"


def windows_plan(ws_root: Path, python: str | None = None, script: Path | None = None) -> tuple[Path, str, list[str]]:
    python = python or sys.executable
    script = script or script_path()
    bat = Path(ws_root) / "ndt_autopilot.bat"
    log = Path(ws_root) / "autopilot.log"
    text = ("@echo off\r\n"
            f'cd /d "{script.parent.parent}"\r\n'
            f'"{python}" "{script}" --workspace "{ws_root}" autopilot >> "{log}" 2>&1\r\n')
    args = ["schtasks", "/Create", "/F", "/TN", TASK_NAME, "/SC", "WEEKLY", "/D", DAYS, "/ST", START,
            "/TR", f'"{bat}"']
    return bat, text, args


def cron_line(ws_root: Path, python: str | None = None, script: Path | None = None) -> str:
    python = python or sys.executable
    script = script or script_path()
    hh, mm = START.split(":")
    return (f'{int(mm)} {int(hh)} * * 1-6 cd "{script.parent.parent}" && "{python}" "{script}" '
            f'--workspace "{ws_root}" autopilot >> "{Path(ws_root) / "autopilot.log"}" 2>&1  # {TASK_NAME}')


def describe(ws_root: Path) -> str:
    if os.name == "nt":
        bat, text, args = windows_plan(ws_root)
        return (f"Windows Task Scheduler task '{TASK_NAME}', {DAYS} at {START}:\n  {' '.join(args)}\n"
                f"It runs {bat}:\n" + "".join("    " + line + "\n" for line in text.strip().splitlines()))
    return ("Add this line with `crontab -e` (times use your computer's clock; it must be on IST):\n  "
            + cron_line(ws_root))


def install(ws_root: Path, run=subprocess.run) -> str:
    if os.name == "nt":
        bat, text, args = windows_plan(ws_root)
        Path(ws_root).mkdir(parents=True, exist_ok=True)
        bat.write_text(text, encoding="utf-8")
        res = run(args, capture_output=True, text=True)
        if res.returncode != 0:
            raise SystemExit(f"Task Scheduler refused: {res.stderr or res.stdout}")
        return f"Scheduled '{TASK_NAME}' {DAYS} at {START}. Log: {Path(ws_root) / 'autopilot.log'}"
    line = cron_line(ws_root)
    current = run(["crontab", "-l"], capture_output=True, text=True)
    existing = current.stdout if current.returncode == 0 else ""
    kept = [l for l in existing.splitlines() if TASK_NAME not in l]
    new = "\n".join(kept + [line]) + "\n"
    res = run(["crontab", "-"], input=new, capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"crontab refused: {res.stderr}")
    return f"Added to crontab: {line}"


def remove(ws_root: Path, run=subprocess.run) -> str:
    if os.name == "nt":
        res = run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME], capture_output=True, text=True)
        return "Removed the scheduled task." if res.returncode == 0 else f"Nothing removed: {res.stderr.strip()}"
    current = run(["crontab", "-l"], capture_output=True, text=True)
    if current.returncode != 0:
        return "No crontab found."
    kept = [l for l in current.stdout.splitlines() if TASK_NAME not in l]
    run(["crontab", "-"], input="\n".join(kept) + ("\n" if kept else ""), capture_output=True, text=True)
    return "Removed the crontab line."
