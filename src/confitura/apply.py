"""Aplica los montajes de la vista previa y deshace el cambio si algo falla.

Diseño en docs/ejecutor.md. systemd monta y desmonta: el ejecutor no tiene CAP_SYS_ADMIN.
"""

import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

from .jobs import Failure, Operation
from .mounts import BINDS, ROLES, SHARED, is_bind, parse_roles, prepare, read, render, stray, volume_of
from .storage import inventory

STEPS = ("check", "save", "unmount", "protect", "write", "mount", "verify", "restore")
PLAN_ID = re.compile(r"[0-9a-f]{64}")
TEMPORARY = ".fstab.confitura-"
# systemd puede revisar un disco grande antes de montarlo.
MOUNT_TIMEOUT = 1800
KEEP = 10


def command(*args, timeout=120):
    """Ejecuta un programa fijo. Su salida se descarta: el detalle queda en el diario de systemd."""
    try:
        return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=timeout).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def mounted():
    """Carpeta de origen dentro del volumen y opciones de cada ruta montada, según el núcleo."""
    found = {}
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = line.split()
        found[fields[4]] = fields[3], set(fields[5].split(","))
    return found


def unit(path):
    # Las rutas de ROLES y SHARED solo tienen letras. No hace falta systemd-escape.
    return path[1:].replace("/", "-") + ".mount"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _sync(directory):
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class Storage:
    def __init__(self, state, fstab=Path("/etc/fstab"), base=Path("/"),
                 command=command, mounted=mounted, inventory=inventory, in_use=dict):
        self.state = Path(state) / "storage"
        self.in_use = in_use
        self.fstab, self.base = fstab, base
        self.command, self.mounted, self.inventory = command, mounted, inventory

    def operation(self):
        return Operation(STEPS, self.parse, self.run, self.recover)

    @staticmethod
    def parse(args):
        if set(args) != {"roles", "plan_id"} or not isinstance(args["plan_id"], str):
            raise ValueError
        if not PLAN_ID.fullmatch(args["plan_id"]):
            raise ValueError
        roles = parse_roles({"roles": args["roles"]})
        summary = {"plan_id": args["plan_id"], "mounts": [
            {"role": role, "path": path, "uuid": roles[role]["uuid"]}
            for role, path in ROLES.items() if role in roles]}
        return {"roles": roles, "plan_id": args["plan_id"]}, summary

    def run(self, params, step, job):
        step("check")
        try:
            text = read(self.fstab)
        except (OSError, ValueError):
            raise Failure("fstab_unreadable")
        preview, before, after = prepare(params["roles"], self.inventory(), text, self.base, self.in_use())
        if preview["plan_id"] != params["plan_id"]:
            raise Failure("plan_changed")
        new = render(text, list(after.values()))
        active = self.mounted()

        def changed(path):
            # Un bind sigue al volumen compartido aunque su línea sea la misma.
            return before.get(path) != after.get(path) or (
                is_bind(before[path]) and before[SHARED] != after[SHARED])

        # El volumen compartido va delante de sus bind al montar y detrás al desmontar.
        first = sorted(before, key=lambda p: p != SHARED)
        journal = {
            "original": digest(text), "new": digest(new),
            "stop": [p for p in reversed(first) if changed(p) and p in active],
            "start": [p for p in after if changed(p) or p not in active],
            "binds": [p for p in after if is_bind(after[p])],
            "convert": volume_of(before, SHARED) != volume_of(after, SHARED),
            "expected": {m["path"]: m["uuid"] for m in preview["mounts"]}}
        if new == text and not journal["start"]:
            return self._verify(journal)
        step("save")
        try:
            self._save(job, text, journal)
        except OSError:
            raise Failure("save_failed")
        try:
            self._change(journal, new, text, step)
        except Exception as error:
            code = error.error if isinstance(error, Failure) else "internal"
            try:
                step("restore")
            except Exception:
                pass  # El historial puede fallar, por ejemplo con el disco lleno. Recuperar es prioritario.
            raise Failure(code, self._restore(job, journal))

    def recover(self, job):
        """Tras un corte, termina el cambio si fstab ya es el nuevo. Si no, lo deshace."""
        try:
            journal = json.loads((self.state / (job["id"] + ".json")).read_text())
        except (FileNotFoundError, ValueError):
            # Falta o está incompleto: se guarda entero antes del primer cambio.
            return "failed", "interrupted", "not_needed"
        self._clean()
        if job["step"] != "restore" and digest(read(self.fstab)) == journal["new"]:
            try:
                for path in journal["start"]:
                    if path not in self.mounted():
                        self._protect(path)
                self._mount(journal["start"], journal)
                self._verify(journal)
                return "succeeded", None, "not_needed"
            except (Failure, OSError):
                pass  # Se deshace a continuación y el trabajo queda como interrumpido.
        return "failed", "interrupted", self._restore(job["id"], journal)

    # Pasos

    def _save(self, job, text, journal):
        self.state.mkdir(mode=0o700, exist_ok=True)
        for name, content in ((job + ".fstab", text), (job + ".json", json.dumps(journal))):
            # SECURITY: fstab puede contener credenciales. Solo root lee la copia.
            descriptor = os.open(self.state / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content.encode())
                stream.flush()
                os.fsync(stream.fileno())
        _sync(self.state)
        copies = sorted(self.state.glob("*.fstab"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
        for old in copies[KEEP:]:
            old.with_suffix(".json").unlink(missing_ok=True)
            old.unlink()

    def _change(self, journal, new, text, step):
        if journal["stop"]:
            step("unmount")
            for path in journal["stop"]:
                # RISK: sin forzar ni cerrar procesos. Un disco ocupado cancela el cambio.
                self._stop(path)
                if path in self.mounted():
                    raise Failure("disk_busy")
        step("protect")
        for path in journal["start"]:
            self._protect(path)
        if new != text:
            step("write")
            self._write(new, journal["original"])
        step("mount")
        self._mount(journal["start"], journal)
        step("verify")
        self._verify(journal)

    def _stop(self, path):
        return self.command("/usr/bin/systemctl", "stop", unit(path))

    def _protect(self, path):
        """Deja la carpeta vacía e inmutable: sin disco, nada puede escribir en la SD."""
        folder = self.base / path[1:]
        try:
            if folder.is_symlink():
                raise Failure("folder_not_empty")
            # /srv/confitura no existe hasta que se comparte el primer volumen.
            for missing in (folder.parent, folder):
                if not missing.exists():
                    missing.mkdir()
                    missing.chmod(0o755)
            with os.scandir(folder) as content:
                if next(content, None):
                    raise Failure("folder_not_empty")
        except OSError:
            raise Failure("folder_failed")
        if not self.command("/usr/bin/chattr", "+i", str(folder)):
            raise Failure("folder_failed")

    def _write(self, content, expected):
        """Sustituye fstab de una vez, solo si sigue siendo el esperado."""
        # RISK: un fstab dañado puede impedir el arranque. Hay copia previa, la
        # sustitución es atómica y las líneas propias llevan nofail.
        temporary = None
        try:
            info = os.lstat(self.fstab)
            if not stat.S_ISREG(info.st_mode) or (info.st_uid, info.st_gid) != (os.geteuid(), os.getegid()):
                raise Failure("fstab_unusual")
            descriptor, temporary = tempfile.mkstemp(prefix=TEMPORARY, dir=self.fstab.parent)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content.encode())
                stream.flush()
                os.fchmod(stream.fileno(), stat.S_IMODE(info.st_mode))
                os.fsync(stream.fileno())
            if digest(read(self.fstab)) != expected:
                raise Failure("fstab_changed")
            os.replace(temporary, self.fstab)
            temporary = None
            _sync(self.fstab.parent)
        except (OSError, ValueError):
            raise Failure("fstab_failed")
        finally:
            if temporary:
                os.unlink(temporary)

    def _mount(self, paths, journal=None):
        """Con journal prepara además las carpetas del volumen compartido."""
        # .get: el trabajo interrumpido puede ser de una versión sin volumen compartido.
        binds = journal.get("binds", []) if journal else []
        if not self.command("/usr/bin/systemctl", "daemon-reload"):
            raise Failure("mount_failed")
        for path in paths:
            if path in binds:
                self._folder(path)
            if not self.command("/usr/bin/systemctl", "start", unit(path), timeout=MOUNT_TIMEOUT):
                raise Failure("mount_failed")
            if path == SHARED and journal and journal.get("convert"):
                try:
                    if stray(self.base / SHARED[1:]):
                        raise Failure("volume_has_files")
                except OSError:
                    raise Failure("volume_folder_failed")

    def _folder(self, path):
        """Crea en el volumen compartido la carpeta que se verá en path."""
        folder = self.base / BINDS[path][1:]
        try:
            if not os.path.lexists(folder):
                folder.mkdir()
                folder.chmod(0o755)
                _sync(folder.parent)
            # SECURITY: un enlace guardado en el disco expondría en /media otra carpeta del equipo.
            if folder.is_symlink() or not folder.is_dir():
                raise Failure("volume_folder_failed")
        except OSError:
            raise Failure("volume_folder_failed")

    def _verify(self, journal):
        volumes = {v["uuid"]: v["mounts"] for d in self.inventory() or [] for v in d["volumes"]}
        active = self.mounted()
        for path, uuid in journal["expected"].items():
            source, options = active.get(path, (None, set()))
            folder = "/" + Path(path).name if path in journal.get("binds", []) else "/"
            if path not in volumes.get(uuid, []) or source != folder or not {"nosuid", "nodev"} <= options:
                raise Failure("verify_failed")

    def _clean(self):
        for leftover in self.fstab.parent.glob(TEMPORARY + "*"):
            leftover.unlink()

    def _restore(self, job, journal):
        """Vuelve al estado anterior. manual si no puede asegurarlo."""
        try:
            current = digest(read(self.fstab))
            if current not in (journal["original"], journal["new"]):
                return "manual"  # Alguien lo ha editado. No se sobrescribe.
            for path in reversed(journal["start"]):
                self._stop(path)  # También cancela un montaje que siga en espera.
            if current != journal["original"]:
                original = read(self.state / (job + ".fstab"))
                if digest(original) != journal["original"]:
                    return "manual"
                self._write(original, current)
            self._mount(list(reversed(journal["stop"])))
            active = self.mounted()
            left = set(journal["start"]) - set(journal["stop"])
            restored = all(p in active for p in journal["stop"]) and not left & set(active)
            return "restored" if restored else "manual"
        except (Failure, OSError, ValueError):
            return "manual"


# Textos para la terminal. El panel tiene los suyos en panel.js.
ERRORS = {
    "plan_changed": "Los discos o /etc/fstab han cambiado desde la vista previa.",
    "fstab_unreadable": "No se puede leer /etc/fstab.",
    "save_failed": "No se ha podido guardar la copia de /etc/fstab.",
    "disk_busy": "El disco está en uso. Cierra lo que lo use y repite el cambio.",
    "folder_not_empty": "La carpeta de destino contiene archivos o es un enlace.",
    "folder_failed": "No se ha podido preparar la carpeta de destino.",
    "fstab_unusual": "/etc/fstab es un enlace o no pertenece a root.",
    "fstab_changed": "Otro programa ha modificado /etc/fstab durante el cambio.",
    "fstab_failed": "No se ha podido escribir /etc/fstab.",
    "mount_failed": "systemd no ha podido montar el disco.",
    "volume_has_files": "El disco tiene archivos fuera de las carpetas Biblioteca y Descargas. Muévelos antes de compartirlo.",
    "volume_folder_failed": "No se han podido preparar las carpetas Biblioteca y Descargas dentro del disco.",
    "verify_failed": "El disco montado no es el esperado.",
    "interrupted": "El trabajo se interrumpió, por ejemplo por un corte de luz.",
    "internal": "Error interno. Revisa el diario de confitura-executor.service.",
}
RECOVERY = {
    "not_needed": "No se ha cambiado nada.",
    "restored": "Se ha recuperado el estado anterior.",
    "kept": "Las copias anteriores se conservan.",
    "copied": "La copia está hecha, pero sin comprobar.",
    "manual_timer": "Repite el cambio. Si vuelve a fallar, revisa sudo systemctl status confitura-backup-daily.timer",
    "repeat": "El disco ha quedado a medias. Hay que repetir el formateo.",
    "manual": "Hay que revisarlo a mano. La copia de /etc/fstab está en /var/lib/confitura-executor/storage.",
}
