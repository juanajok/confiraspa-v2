"""Formatea un disco sin contenido reconocible. No tiene vuelta atrás.

Diseño en docs/ejecutor.md. El ejecutor valida la petición y la entrega a
confitura-format.service, la única unidad con acceso a los discos.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from .apply import command
from .jobs import Failure, Operation
from .storage import inventory

STEPS = ("check", "format", "verify")
UNIT = "confitura-format.service"
TTL = 300
# La unidad se detiene a los 30 minutos. El ejecutor espera algo más.
TIMEOUT = 1860
FORMAT_ID = re.compile(r"[0-9a-f]{64}")
# Nombre de la partición mientras no tiene sistema de archivos.
MARK = "confitura-incompleto"
LABEL = "confitura"
# Inicio habitual de la primera partición, en sectores de 512 bytes. Permite
# reconocer datos aunque se haya borrado la tabla de particiones.
STARTS = (63, 2048, 32768, 264192, 409640)


def interrupted(disk):
    """Resto de un formateo de Confitura que no llegó a crear el sistema de archivos."""
    if disk["table"] != "gpt" or len(disk["volumes"]) != 1:
        return False
    volume, = disk["volumes"]
    return volume["type"] == "part" and volume["partlabel"] == MARK and not volume["filesystem"]


def problem(disk):
    """Motivo por el que no se puede formatear, o None."""
    if disk["protected"]:
        return "Disco protegido"
    if not disk["size_bytes"]:
        return "Sin medio"
    if disk["read_only"]:
        return "Solo lectura"
    if any(v["mounts"] for v in disk["volumes"]):
        return "En uso"
    if (disk["table"] or disk["volumes"]) and not interrupted(disk):
        found = {disk["table"], *(v["filesystem"] for v in disk["volumes"])} - {None}
        return "Tiene contenido reconocible" + (": " + ", ".join(sorted(found)) if found else "")
    return None


def annotate_format(disks):
    for disk in disks:
        disk["format_problem"] = problem(disk)
    return disks


def digest(disk, issued):
    """Cambia si el disco deja de ser el que vio el propietario."""
    facts = [disk[key] for key in ("id", "name", "size_bytes", "model", "serial", "table")]
    facts += [[v["name"], v["partlabel"], v["filesystem"]] for v in disk["volumes"]]
    return hashlib.sha256(json.dumps([facts, issued]).encode()).hexdigest()


def ending(disk):
    """Caracteres que debe escribir el propietario."""
    return (disk["serial"] or disk["id"].split(":", 1)[1])[-4:]


def find(disks, name):
    return next((d for d in disks or [] if d["id"] and d["id"] == name), None)


def preview(name, disks, now=time.time):
    disk = find(disks, name)
    error = problem(disk) if disk else "El disco ya no está o ha cambiado. Vuelve a consultar los discos"
    if error:
        return {"errors": [error + "."], "disk": None, "issued": None, "format_id": None}
    issued = int(now())
    shown = {key: disk[key] for key in ("id", "name", "model", "size_bytes", "transport")}
    shown.update(serial=disk["serial"] or disk["id"].split(":", 1)[1], interrupted=interrupted(disk))
    return {"errors": [], "disk": shown, "issued": issued, "format_id": digest(disk, issued)}


def store(path, data):
    temporary = path.with_suffix(".tmp")
    # SECURITY: en el disco de Copias, un enlace con este nombre llevaría la escritura a otro archivo.
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class Format:
    """Parte del ejecutor: no abre el disco."""

    def __init__(self, state, command=command, inventory=inventory, now=time.time, sleep=time.sleep):
        self.state = Path(state) / "format"
        self.command, self.inventory, self.now, self.sleep = command, inventory, now, sleep

    def operation(self):
        return Operation(STEPS, self.parse, self.run, self.recover)

    @staticmethod
    def parse(args):
        if set(args) != {"disk", "issued", "format_id", "confirm"} or type(args["issued"]) is not int:
            raise ValueError
        for key, limit in (("disk", 256), ("format_id", 64), ("confirm", 4)):
            if not isinstance(args[key], str) or not 0 < len(args[key]) <= limit:
                raise ValueError
        if not FORMAT_ID.fullmatch(args["format_id"]):
            raise ValueError
        return args, {"disk": args["disk"], "format_id": args["format_id"]}

    def run(self, params, step, job):
        step("check")
        if not -5 <= self.now() - params["issued"] <= TTL:
            raise Failure("format_expired")
        disk = find(self.inventory(), params["disk"])
        if not disk or digest(disk, params["issued"]) != params["format_id"] or problem(disk):
            raise Failure("disk_changed")
        if params["confirm"].upper() != ending(disk).upper():
            raise Failure("confirm_mismatch")
        try:
            step("format")
            self.state.mkdir(mode=0o700, exist_ok=True)
            store(self.state / "request.json", {"job": job, **{k: params[k] for k in ("disk", "issued", "format_id")}})
            self.command("/usr/bin/systemctl", "start", UNIT, timeout=TIMEOUT)
            self._withdraw()
            result = self._result(job)
            if result.get("state") != "done":
                raise Failure(result.get("error") or "format_failed", self._recovery(result))
            step("verify")
            if not self._formatted(params["disk"]):
                raise Failure("format_failed", "repeat")
        except Failure:
            raise
        except Exception:
            # Sin petición la unidad no hace nada, aunque arranque después.
            self._withdraw()
            raise Failure("internal", self._recovery(self._result(job)))

    def recover(self, job):
        """Nunca vuelve a formatear: solo espera a la unidad y mira cómo quedó el disco."""
        self._withdraw()
        # Si la unidad sigue trabajando, espera a que termine. Si no, arranca sin petición y no hace nada.
        self.command("/usr/bin/systemctl", "start", UNIT, timeout=TIMEOUT)
        result = self._result(job["id"])
        if result.get("state") in ("started", "done") and self._formatted(job["summary"]["disk"]):
            return "succeeded", None, "not_needed"
        return "failed", "interrupted", self._recovery(result)

    def _withdraw(self):
        (self.state / "request.json").unlink(missing_ok=True)

    def _result(self, job):
        try:
            result = json.loads((self.state / "result.json").read_text())
        except (OSError, ValueError):
            return {}
        return result if result.get("job") == job else {}

    @staticmethod
    def _recovery(result):
        return "repeat" if result.get("started") else "not_needed"

    def _formatted(self, name):
        for attempt in range(10):
            disk = find(self.inventory(), name)
            if disk and [(v["type"], v["filesystem"]) for v in disk["volumes"]] == [("part", "ext4")]:
                return True
            self.sleep(1)  # udev publica el volumen nuevo con algo de retraso.
        return False


def execute(*args, text=None):
    """Ejecuta un programa fijo. Su salida va al diario de la unidad."""
    options = {"input": text.encode()} if text else {"stdin": subprocess.DEVNULL}
    try:
        return subprocess.run(args, **options).returncode == 0
    except OSError:
        return False


def signatures(device, size):
    """Lee el disco sin pasar por udev. Devuelve los tipos reconocidos."""
    result = subprocess.run(["/usr/sbin/wipefs", "--no-act", "--json", device],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    if result.returncode:
        raise OSError("wipefs")
    found = {s["type"] for s in json.loads(result.stdout)["signatures"]} if result.stdout.strip() else set()
    for start in STARTS:
        if start * 512 >= size:
            continue
        code = subprocess.run(["/usr/sbin/blkid", "--probe", "--offset", str(start * 512), device],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=120).returncode
        if code != 2:  # 2 significa que no reconoce nada. Cualquier otro caso impide formatear.
            found.add("partition")
    return found


class Formatter:
    """Parte de confitura-format.service: comprueba otra vez el disco y lo formatea."""

    def __init__(self, state, execute=execute, inventory=inventory, signatures=signatures, dev=Path("/dev")):
        self.state = Path(state) / "format"
        self.execute, self.inventory, self.signatures, self.dev = execute, inventory, signatures, dev

    def main(self):
        path = self.state / "request.json"
        try:
            request = json.loads(path.read_text())
        except FileNotFoundError:
            return
        # RISK: formatear es irreversible. La petición se borra antes de empezar para
        # que un reinicio de la unidad o del equipo no la repita.
        path.unlink()
        result = {"job": request["job"], "state": "failed", "error": "format_failed", "started": False}
        try:
            self._format(request, result)
            result.update(state="done", error=None)
        except Failure as failure:
            result.update(state="failed", error=failure.error)
        finally:
            store(self.state / "result.json", result)

    def _format(self, request, result):
        disk = find(self.inventory(), request["disk"])
        if not disk:
            raise Failure("disk_changed")
        device = self.dev / disk["name"]
        try:
            # Mientras está abierto, el núcleo no da su nombre a otro disco.
            held = os.open(device, os.O_RDONLY | os.O_CLOEXEC)
        except OSError:
            raise Failure("disk_unreadable")
        try:
            disk = find(self.inventory(), request["disk"])
            if not disk or digest(disk, request["issued"]) != request["format_id"] or problem(disk):
                raise Failure("disk_changed")
            self._check(str(device), disk)
            result.update(state="started", started=True)
            store(self.state / "result.json", result)
            self._write(str(device))
        finally:
            os.close(held)

    def _check(self, device, disk):
        try:
            # O_EXCL falla si el disco está montado o lo usa otra capa, como LVM o RAID.
            os.close(os.open(device, os.O_RDONLY | os.O_EXCL | os.O_CLOEXEC))
        except OSError:
            raise Failure("disk_busy")
        try:
            found = self.signatures(device, disk["size_bytes"])
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            raise Failure("disk_unreadable")
        if found - ({"gpt", "PMBR"} if interrupted(disk) else set()):
            raise Failure("disk_has_content")

    def _write(self, device):
        partition = device + ("p1" if device[-1].isdigit() else "1")
        table = f'label: gpt\ntype=linux, name="{MARK}"\n'
        done = (self.execute("/usr/sbin/sfdisk", "--quiet", "--lock=yes", "--wipe=always",
                             "--wipe-partitions=always", device, text=table)
                and self.execute("/usr/bin/udevadm", "settle", "--timeout=60")
                # Sin -F: rechaza un volumen que otro programa haya montado entretanto.
                and self.execute("/usr/sbin/mkfs.ext4", "-q", "-m", "0", "-L", LABEL, partition)
                and self.execute("/usr/sbin/sfdisk", "--quiet", "--lock=yes", "--part-label", device, "1", LABEL)
                and self.execute("/usr/bin/udevadm", "settle", "--timeout=60"))
        if not done:
            raise Failure("format_failed")


# Textos para la terminal. El panel tiene los suyos en panel.js.
ERRORS = {
    "format_expired": "La confirmación ha caducado. Vuelve a empezar.",
    "disk_changed": "El disco ha cambiado desde la confirmación.",
    "confirm_mismatch": "Los caracteres no coinciden con el número de serie.",
    "disk_busy": "El disco está en uso.",
    "disk_unreadable": "No se puede leer el disco.",
    "disk_has_content": "El disco tiene contenido que la vista previa no detectaba.",
    "format_failed": "El formateo ha fallado.",
}


if __name__ == "__main__":
    Formatter(sys.argv[1]).main()
