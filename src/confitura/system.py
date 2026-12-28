"""Lecturas independientes de Linux, sin invocar el instalador."""

import json
import shlex
import socket
import subprocess
import time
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


# Sin una pasada en este tiempo, los parches se dan por atrasados.
PATCHES_LATE = 3 * 24 * 3600


def _patches(root):
    """Parches automáticos: si están activados, la última pasada y si piden reiniciar."""
    enabled = False
    if (root / "usr/bin/unattended-upgrade").exists():
        output = _read_command("/usr/bin/apt-config", "shell", "upgrade", "APT::Periodic::Unattended-Upgrade",
                               "lists", "APT::Periodic::Update-Package-Lists")
        values = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
        # apt-config omite lo que no está definido.
        enabled = all(values.get(key, "'0'") not in ("'0'", "''") for key in ("upgrade", "lists")) if output else None
    try:
        last = int((root / "var/lib/apt/periodic/upgrade-stamp").stat().st_mtime)
    except OSError:
        last = None
    return {"enabled": enabled, "last": last,
            "late": bool(enabled and last is not None and time.time() - last > PATCHES_LATE),
            "reboot": (root / "run/reboot-required").exists()}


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
    interfaces = _interfaces()
    return {
        "interfaces": interfaces,
        "sample_seconds": time.monotonic(),
        "services": _services(root),
        "patches": _patches(root),
        "alerts": _alerts(sys),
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


def _read_command(*args):
    try:
        # systemctl puede devolver un código de error y resultados parciales.
        return subprocess.run(args, timeout=4, capture_output=True, text=True).stdout
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return ""


def _interfaces():
    output = _read_command("/usr/sbin/ip", "-j", "-s", "address", "show")
    try:
        items = []
        for link in json.loads(output):
            if "LOOPBACK" in link["flags"]:
                continue
            stats = link.get("stats64", {})
            items.append({
                "name": link["ifname"], "index": link["ifindex"],
                "up": "UP" in link["flags"] and "LOWER_UP" in link["flags"],
                "addresses": [a["local"] for a in link["addr_info"]
                              if a["family"] in ("inet", "inet6")],
                "rx": stats.get("rx", {}).get("bytes"),
                "tx": stats.get("tx", {}).get("bytes"),
            })
        return items
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


UNITS = ("confitura.service", "ssh.service", "smbd.service", "plexmediaserver.service",
         "transmission-daemon.service", "amule-daemon.service", "sonarr.service",
         "radarr.service", "confitura-trash.timer", "apt-daily.timer", "apt-daily-upgrade.timer")


def unit_installed(root, name):
    return any((root / directory / name).is_file()
               for directory in ("etc/systemd/system", "run/systemd/system",
                                 "usr/local/lib/systemd/system", "usr/lib/systemd/system",
                                 # aMule 2.3.3 solo trae script SysV: systemd genera aquí su unidad.
                                 "run/systemd/generator.late"))


def _services(root):
    stopped = set((_text(root / "var/lib/confitura/stopped-services") or "").splitlines())
    # Una sola consulta al gestor evita cargar cada unidad ausente por D-Bus.
    output = _read_command("/usr/bin/systemctl", "list-units", "--all", "--no-pager",
                           "--output=json", *UNITS)
    try:
        rows = json.loads(output)
        if not isinstance(rows, list) or not rows:
            return dict.fromkeys(UNITS, "unknown")
        loaded = {item["unit"]: item for item in rows}
    except (ValueError, KeyError, TypeError):
        return dict.fromkeys(UNITS, "unknown")

    states = {}
    for name in UNITS:
        unit = loaded.get(name)
        if unit is None:
            # Una unidad instalada e inactiva puede haberse descargado de memoria.
            if not unit_installed(root, name):
                continue
            active = "inactive"
        elif unit.get("active") == "failed":
            active = "failed"
        elif unit.get("load") == "not-found":
            continue
        elif unit.get("load") == "loaded" and unit.get("active") in ("active", "inactive"):
            active = unit["active"]
        else:
            active = "unknown"
        if active == "inactive" and name in stopped and name.endswith(".service"):
            active = "stopped"
        states[name] = active
    return states


def _alerts(sys):
    voltage = limited = None
    for hw in (sys / "class/hwmon").glob("hwmon*"):
        if _text(hw / "name") in ("rpi_volt", "raspberrypi_hwmon"):
            alarm = _integer(hw / "in0_lcrit_alarm")
            if alarm in (0, 1):
                voltage = bool(alarm)
    for device in (sys / "class/thermal").glob("cooling_device*"):
        if (_text(device / "type") or "").startswith(("thermal-cpufreq-", "cpufreq-cpu")):
            state = _integer(device / "cur_state")
            if state is not None and state >= 0:
                limited = state > 0
                if limited:
                    break
    return {"undervoltage": voltage, "thermal_limit": limited}
