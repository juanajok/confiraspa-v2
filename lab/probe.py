"""Operaciones de prueba del ejecutor. Solo existen dentro de la imagen de ensayo.

Comprueban que root sin CAP_SYS_ADMIN puede proteger una carpeta, escribir en /etc
y pedir a systemd que monte, con el aislamiento de confitura-executor.service.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, "/opt/confitura")
from confitura.executor import main  # noqa: E402
from confitura.jobs import Failure, Operation  # noqa: E402

FOLDER = Path("/media/Prueba")
UNIT = "media-Prueba.mount"


def parse(args):
    if set(args) != {"mode"} or args["mode"] not in ("mount", "unmount", "hang"):
        raise ValueError
    return args, args


def run(params, step, job):
    if params["mode"] == "hang":
        step("esperar")
        time.sleep(600)
    if params["mode"] == "unmount":
        step("desmontar")
        subprocess.run(["systemctl", "stop", UNIT], check=True)
        if os.path.ismount(FOLDER):
            raise Failure("still_mounted", "manual")
        return
    step("proteger")
    FOLDER.mkdir()
    FOLDER.chmod(0o755)
    subprocess.run(["chattr", "+i", FOLDER], check=True)
    step("escribir")
    temporary = Path("/etc/.lab-probe.tmp")
    temporary.write_text("prueba\n")
    temporary.replace("/etc/lab-probe")
    step("montar")
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "start", UNIT], check=True)
    if not os.path.ismount(FOLDER):
        raise Failure("not_visible", "manual")


def recover(job):
    return "failed", "interrupted", "not_needed"


main({"lab.probe": Operation(("esperar", "proteger", "escribir", "montar", "desmontar"), parse, run, recover)})
