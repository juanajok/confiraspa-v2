"""Lecturas independientes de Linux, sin invocar el instalador."""

import socket
from pathlib import Path
from shutil import disk_usage


def _uptime(path: Path):
    try:
        seconds = int(float(path.read_text().split()[0]))
        return seconds if seconds >= 0 else None
    except (OSError, ValueError, IndexError, OverflowError):
        return None


def _memory(path: Path):
    try:
        fields = {}
        for line in path.read_text().splitlines():
            key, _, value = line.partition(":")
            if key in ("MemTotal", "MemAvailable"):
                amount, unit = value.split()
                if unit != "kB":
                    return None
                fields[key] = int(amount) * 1024
        total, available = fields["MemTotal"], fields["MemAvailable"]
    except (OSError, KeyError, ValueError):
        return None
    if total <= 0 or not 0 <= available <= total:
        return None
    return {"total_bytes": total, "available_bytes": available}


def snapshot(proc: Path = Path("/proc"), root: Path = Path("/")) -> dict:
    """Una lectura fallida deja su campo a null y conserva las demás."""
    try:
        usage = disk_usage(root)
        disk = {"total_bytes": usage.total, "used_bytes": usage.used}
    except OSError:
        disk = None
    try:
        hostname = socket.gethostname() or None
    except OSError:
        hostname = None
    return {
        "hostname": hostname,
        "uptime_seconds": _uptime(proc / "uptime"),
        "memory": _memory(proc / "meminfo"),
        "root_disk": disk,
    }
