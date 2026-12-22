"""Resume la última ejecución de cada perfil a partir de las consolas serie."""
import os
import re
from pathlib import Path

DEFAULT = Path(__file__).resolve().parents[1] / ".lab-qemu" / "arm64"
PROFILES = ("pi3-512m", "pi3-1", "pi4-1", "pi4-2", "pi4-4", "pi4-8",
            "pi5-2", "pi5-4", "pi5-8", "pi5-16")


def read(path):
    return path.read_text(errors="replace") if path.is_file() else ""


def status(folder, profile):
    runs = list(folder.glob(profile + ".*/install.log"))
    if not runs:
        return "—", "Pendiente", ""
    first = max(runs, key=lambda path: path.stat().st_mtime_ns)
    second = first.with_name("reboot.log")
    install, reboot = read(first), read(second)
    logs = install + reboot
    memory = re.findall(r"MemTotal:\s+(\d+) kB", logs)
    kib = memory[-1] if memory else "—"
    expected = 512 if profile == "pi3-512m" else int(profile.split("-")[1]) * 1024
    if "LAB_FAIL" in logs or "Kernel panic" in logs:
        result = "Fallo"
    elif memory and not all(expected * 768 <= int(n) <= expected * 1024 for n in memory):
        result = "RAM inesperada"
    elif (all(tag in install for tag in ("LAB_OK setup", "LAB_OK repeat", "LAB_REBOOT"))
          and "LAB_OK reboot" in reboot and "LAB_PASS" in reboot and memory):
        result = "Validado"
    elif "LAB_REBOOT" in install:
        result = "Sin confirmar reinicio"
    elif "LAB_OK setup" in install:
        result = "Sin confirmar reinstalación"
    else:
        result = "Sin confirmar alta"
    base = folder / "base.img"
    if base.exists() and first.stat().st_mtime_ns < base.stat().st_mtime_ns:
        result = "Imagen anterior"
    return kib, result, first.parent.name


if __name__ == "__main__":
    root = Path(os.environ.get("LAB_DIR", DEFAULT))
    print(f"{'Perfil':<11} {'KiB de RAM':>12}   {'Resultado':<28} Registro")
    for item in PROFILES:
        size, state, run = status(root, item)
        print(f"{item:<11} {size:>12}   {state:<28} {run}")
