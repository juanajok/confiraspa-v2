"""Lecturas independientes de Linux, sin invocar el instalador."""

import shlex
import socket
from pathlib import Path
from shutil import disk_usage


def _uptime(path: Path):
    try:
        seconds = int(float(path.read_text().split()[0]))
        return seconds if seconds >= 0 else None
    except (OSError, ValueError, IndexError, OverflowError):
        return None


def _text(path):
    try:
        return path.read_text().rstrip("\x00\n").strip() or None
    except (OSError, UnicodeError):
        return None


def _integer(path):
    try:
        return int(_text(path) or "")
    except ValueError:
        return None


def _os_name(root):
    for source in ("etc/os-release", "usr/lib/os-release"):
        for line in (_text(root / source) or "").splitlines():
            if line.startswith("PRETTY_NAME="):
                try:
                    value, = shlex.split(line.partition("=")[2])
                    return value or None
                except ValueError:
                    break
    return None


def _revision(proc):
    try:
        data = (proc / "device-tree/system/linux,revision").read_bytes()
        if len(data) == 4:
            return f"{int.from_bytes(data, 'big'):x}"
    except OSError:
        pass
    for line in (_text(proc / "cpuinfo") or "").splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "Revision":
            return value.strip() or None
    return None


def _thermal(sys):
    for zone in sorted((sys / "class/thermal").glob("thermal_zone*")):
        if _text(zone / "type") in {"cpu-thermal", "cpu_thermal", "x86_pkg_temp"}:
            raw = _integer(zone / "temp")
            if raw is not None and -40000 <= raw <= 150000:
                return round(raw / 1000, 1)
    return None


def _cpu_times(proc):
    # guest y guest_nice ya están incluidos en user y nice.
    try:
        with (proc / "stat").open() as stream:
            name, *values = stream.readline().split()
        ticks = [int(value) for value in values[:8]]
        if name != "cpu" or len(ticks) < 5 or min(ticks) < 0:
            return None
        return {"total": sum(ticks), "idle": ticks[3] + ticks[4]}
    except (OSError, ValueError):
        return None


def _meminfo(path):
    fields = {}
    for line in (_text(path) or "").splitlines():
        key, _, value = line.partition(":")
        if key in {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}:
            try:
                amount, unit = value.split()
                if unit == "kB":
                    fields[key] = int(amount) * 1024
            except ValueError:
                continue
    return fields


def _capacity(fields, total_key, available_key):
    total = fields.get(total_key)
    available = fields.get(available_key)
    if total is None or available is None or not 0 <= available <= total:
        return None
    if total_key == "MemTotal" and not total:
        return None
    return {"total_bytes": total, "available_bytes": available}


def _zram(proc):
    # Suma solo el intercambio activo en dispositivos ZRAM.
    rows = (_text(proc / "swaps") or "").splitlines()
    if not rows or rows[0].split()[:4] != ["Filename", "Type", "Size", "Used"]:
        return None
    total = used = 0
    for row in rows[1:]:
        parts = row.split()
        if not parts or not parts[0].startswith("/dev/zram"):
            continue
        try:
            capacity, taken = map(int, parts[2:4])
        except ValueError:
            return None
        if not 0 <= taken <= capacity:
            return None
        total += capacity * 1024
        used += taken * 1024
    return {"total_bytes": total, "used_bytes": used}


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
    fields = _meminfo(proc / "meminfo")
    sys = root / "sys"
    khz = _integer(sys / "devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
    return {
        "model": _text(proc / "device-tree/model"),
        "revision": _revision(proc),
        "os": _os_name(root),
        "kernel": _text(proc / "sys/kernel/osrelease"),
        "cpu_times": _cpu_times(proc),
        "cpu_mhz": round(khz / 1000) if khz and 0 < khz <= 10000000 else None,
        "temperature_c": _thermal(sys),
        "swap": _capacity(fields, "SwapTotal", "SwapFree"),
        "zram": _zram(proc),
        "hostname": hostname,
        "uptime_seconds": _uptime(proc / "uptime"),
        "memory": _capacity(fields, "MemTotal", "MemAvailable"),
        "root_disk": disk,
    }
