"""Disk retention (Nov 24 2026): logs and evidence folders had no limit (131 log files, unrotated lag.txt, failure / screenshot folders forever).

run() keeps:
  logs/lag.txt and logs/*.log over 2 MB -> only their last 512 KB
  logs/*.txt / *.log / *.err older than 14 days -> deleted (the running app's own log is always recent, so it stays)
  users/<id>/failures/* and site_shots/* older than 14 days -> deleted (failure evidence for two weeks is enough to debug)
  users/<id>/ai_usage.jsonl, autoapply_steps.jsonl over 4 MB -> last 2 MB kept (whole lines)
Never touched: Chrome profiles (sign-ins), jobs / verdicts / applications, sessions, power.json, app.pid.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DAYS = 14
_KEEP_NAMES = {"power.json", "app.pid", "stopped"}


def _tail(p: Path, max_bytes: int, keep: int) -> bool:
    try:
        if p.stat().st_size <= max_bytes:
            return False
        with p.open("rb") as f:
            f.seek(-keep, 2)
            data = f.read()
        nl = data.find(b"\n")
        p.write_bytes(data[nl + 1:] if nl >= 0 else data)
        return True
    except OSError:
        return False


def run() -> dict[str, int]:
    out = {"trimmed": 0, "deleted_files": 0, "deleted_dirs": 0}
    cut = time.time() - DAYS * 86400
    logs = ROOT / "logs"
    if logs.is_dir():
        for p in logs.iterdir():
            if not p.is_file() or p.name in _KEEP_NAMES:
                continue
            try:
                if p.suffix in (".txt", ".log", ".err") and p.stat().st_mtime < cut:
                    p.unlink()
                    out["deleted_files"] += 1
                    continue
            except OSError:
                continue
            if p.suffix in (".txt", ".log", ".err"):
                out["trimmed"] += _tail(p, 2_000_000, 512_000)
    runs = logs / "site_runs"   # one log per company-site job (site_apply): kept 14 days like the rest
    for p in (runs.iterdir() if runs.is_dir() else []):
        try:
            if p.is_file() and p.stat().st_mtime < cut:
                p.unlink()
                out["deleted_files"] += 1
        except OSError:
            pass
    users_dir = ROOT / "users"
    for udir in (users_dir.iterdir() if users_dir.is_dir() else []):
        if not udir.is_dir():
            continue
        for sub in ("failures", "site_shots", "site_trace"):   # site_trace = flight recorder (applybot/trace.py)
            d = udir / sub
            if not d.is_dir():
                continue
            for item in d.iterdir():
                try:
                    if item.stat().st_mtime >= cut:
                        continue
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)
                        out["deleted_dirs"] += 1
                    else:
                        item.unlink()
                        out["deleted_files"] += 1
                except OSError:
                    continue
        for name in ("ai_usage.jsonl", "autoapply_steps.jsonl"):
            out["trimmed"] += _tail(udir / name, 4_000_000, 2_000_000)
    return out
