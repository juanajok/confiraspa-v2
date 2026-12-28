"""Copias locales con fecha y comprobación restaurando una muestra.

Diseño en docs/ejecutor.md. El ejecutor deja una petición y arranca confitura-backup.service,
que copia y comprueba. Esa unidad no puede escribir en la Biblioteca.
"""

import calendar
import hashlib
import json
import os
import random
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

from .apply import command
from .formatting import store
from .jobs import Failure, Operation
from .mounts import ROLES, TRASH

UNIT = "confitura-backup.service"
TIMER = "confitura-backup-daily.timer"
STAMP = re.compile(r"[0-9]{8}T[0-9]{6}Z")
FOLDER = ROLES["backup"] + "/Confitura"
LIBRARY = "Biblioteca"
# Además de la Biblioteca, las copias que hacen de sus ajustes las propias aplicaciones.
# Copiar sus bases de datos abiertas podría dejarlas incoherentes.
SOURCES = {LIBRARY: ROLES["library"], **{
    "Ajustes/" + app: f"/var/lib/{app}/Backups/scheduled" for app in ("prowlarr", "sonarr", "radarr", "lidarr")}}
HOUR = "04:00"
KEEP = 7
KEEP_MAX = 60
# SECURITY: además de las que se elijan, la primera copia de cada uno de estos días. Sin esto,
# quien controle el panel podría desplazar las copias buenas en unos minutos.
RECENT = 7 * 24 * 3600
STAMP_FORMAT = "%Y%m%dT%H%M%SZ"
FACTS = 64 * 1024
FUTURE = 20 * 366 * 24 * 3600
# Una primera copia de varios terabytes puede durar muchas horas.
TIMEOUT = 24 * 3600
LATE = 48 * 3600
MARGIN = 2 ** 30
SAMPLE_FILES = 50
SAMPLE_BYTES = 2 ** 30
# Además de la muestra, un archivo grande: si no, las películas nunca se comprobarían.
LARGE_BYTES = 20 * 2 ** 30


def _device(path):
    return os.stat(path).st_dev


def problem(base=Path("/"), device=_device):
    """Motivo por el que no se puede copiar, o None."""
    # Se compara el sistema de archivos y no la lista de montajes: systemd añade los
    # suyos en cada unidad y una carpeta de la SD parecería un disco montado.
    try:
        root = device(base)
        library, backup = (device(base / ROLES[role][1:]) for role in ("library", "backup"))
    except OSError:
        return "backup_not_ready"
    if root in (library, backup):
        return "backup_not_ready"
    return "backup_same_disk" if library == backup else None


def moment(name, now=None):
    """Fecha del nombre de una copia. None si no es verosímil: el disco puede venir de otro equipo."""
    try:
        value = calendar.timegm(time.strptime(name, STAMP_FORMAT)) if STAMP.fullmatch(name) else None
    except ValueError:
        return None
    limit = (time.time() if now is None else now) + FUTURE
    return value if value is not None and value < limit else None


def _remove(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def _facts(path):
    """Datos de una copia. SECURITY: el disco puede venir preparado. No se sigue un enlace ni se espera a una tubería."""
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return {}
            data = json.loads(stream.read(FACTS))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    found = {key: data.get(key) if type(data.get(key)) is int and 0 <= data[key] < 2 ** 53 else None
             for key in ("finished", "files", "bytes", "differs")}
    checked = data.get("checked")
    if (isinstance(checked, dict) and set(checked) == {"at", "files"}
            and all(type(value) is int and 0 <= value < 2 ** 33 for value in checked.values())):
        found["checked"] = checked
    if found["finished"] and found["finished"] >= 2 ** 33:
        found["finished"] = None
    return found


def listing(folder, now=None):
    """Copias terminadas, de la más reciente a la más antigua."""
    try:
        with os.scandir(folder) as content:
            names = sorted((entry.name for entry in content if moment(entry.name, now) is not None
                            and entry.is_dir(follow_symlinks=False)), reverse=True)
    except OSError:
        return []
    found = []
    for name in names:
        data = _facts(folder / name / "copia.json")
        found.append({"id": name, **{key: data.get(key) for key in ("finished", "files", "bytes", "checked", "differs")}})
    return found


class Backup:
    """Parte del ejecutor: no copia nada, solo guarda los ajustes y arranca la unidad."""

    def __init__(self, state, base=Path("/"), command=command, device=_device, now=time.time):
        self.state = Path(state) / "backup"
        self.base, self.command, self.device, self.now = base, command, device, now

    def operations(self):
        return {
            "backup.configure": Operation(("check", "schedule"), self.parse_configure, self.configure,
                                          self.recover_configure),
            "backup.run": Operation(("check", "copy", "restore_test"), self.parse_run, self.run, self.recover_run),
            "backup.check": Operation(("check", "restore_test"), self.parse_check, self.check, self.recover_check),
        }

    def queries(self):
        return {"backup.status": self.status, "backup.list": self.list}

    # Consultas

    def _read(self, name, default):
        try:
            data = json.loads((self.state / name).read_text())
        except (OSError, ValueError):
            return dict(default)
        return {**default, **data}

    def config(self):
        return self._read("config.json", {"enabled": False, "keep": KEEP, "since": None})

    def status(self):
        """No toca los discos: el panel la pide cada pocos segundos."""
        config, last = self.config(), self._read("last.json", {"at": None, "ok": None, "error": None})
        reference = max(last["ok"] or 0, config["since"] or 0)
        # Una fecha futura procede de un reloj mal puesto: la Raspberry no lo conserva apagada.
        overdue = abs(self.now() - reference) > LATE
        return {"enabled": config["enabled"], "keep": config["keep"], "hour": HOUR, "last": last,
                "late": bool(config["enabled"] and overdue)}

    def list(self):
        reason = problem(self.base, self.device)
        folder = self.base / FOLDER[1:]
        free = None
        copies = []
        if reason is None:
            copies = listing(folder, self.now())
            space = os.statvfs(folder.parent)
            free = space.f_bavail * space.f_frsize
        return {**self.status(), "path": FOLDER, "problem": reason, "free_bytes": free, "copies": copies}

    # Programación

    @staticmethod
    def parse_configure(args):
        if set(args) != {"enabled", "keep"} or not isinstance(args["enabled"], bool):
            raise ValueError
        if type(args["keep"]) is not int or not 1 <= args["keep"] <= KEEP_MAX:
            raise ValueError
        return args, dict(args)

    def _schedule(self, enabled):
        return self.command("/usr/bin/systemctl", "enable" if enabled else "disable", "--now", TIMER)

    def configure(self, params, step, job):
        step("check")
        if params["enabled"]:
            self._ready()
        before = self.config()
        step("schedule")
        self.state.mkdir(mode=0o700, exist_ok=True)
        since = before["since"] if before["enabled"] else int(self.now())
        store(self.state / "config.json", {**params, "since": since if params["enabled"] else None})
        if not self._schedule(params["enabled"]):
            store(self.state / "config.json", before)
            restored = self._schedule(before["enabled"])
            raise Failure("schedule_failed", "not_needed" if restored else "manual_timer")

    def recover_configure(self, job):
        config = self.config()
        if not self._schedule(config["enabled"]):
            return "failed", "schedule_failed", "manual_timer"
        if {key: config[key] for key in ("enabled", "keep")} == job["summary"]:
            return "succeeded", None, "not_needed"
        return "failed", "interrupted", "not_needed"

    # Copia y comprobación

    @staticmethod
    def parse_run(args):
        if args:
            raise ValueError
        return {}, {}

    @staticmethod
    def parse_check(args):
        if set(args) != {"copy"} or not isinstance(args["copy"], str) or not STAMP.fullmatch(args["copy"]):
            raise ValueError
        return args, dict(args)

    def _ready(self):
        reason = problem(self.base, self.device)
        if reason:
            raise Failure(reason)

    def run(self, params, step, job):
        step("check")
        copied = False
        try:
            self._ready()
            step("copy")
            copy = self._unit(job, {"action": "copy", "keep": self.config()["keep"]}, "copy_failed", "kept")
            copied = True
            step("restore_test")
            self._unit(job, {"action": "check", "copy": copy}, "check_failed", "copied")
        except Failure as error:
            self._record(copied, error.error)
            raise
        except Exception:
            self._withdraw()
            self._record(copied, "internal")
            raise Failure("internal", "copied" if copied else "kept")
        self._record(True, None)

    def check(self, params, step, job):
        step("check")
        self._ready()
        step("restore_test")
        try:
            self._unit(job, {"action": "check", "copy": params["copy"]}, "check_failed", "kept")
        except Failure as error:
            self._record(False, error.error)
            raise
        # Una comprobación correcta resuelve el aviso de otra fallida, no el de una copia sin terminar.
        if self.status()["last"]["error"] in ("copy_differs", "nothing_to_compare", "check_failed"):
            self._record(False, None)

    def recover_run(self, job):
        result = self._wait(job["id"])
        done = result.get("state") == "done"
        copied = done or result.get("action") == "check"
        if done and result["action"] == "check":
            self._record(True, None)
            return "succeeded", None, "not_needed"
        self._record(copied, "interrupted")
        return "failed", "interrupted", "copied" if copied else "kept"

    def recover_check(self, job):
        if self._wait(job["id"]).get("state") == "done":
            return "succeeded", None, "not_needed"
        return "failed", "interrupted", "kept"

    def _unit(self, job, request, error, recovery):
        """Arranca la unidad y espera. Devuelve la copia sobre la que ha trabajado."""
        self.state.mkdir(mode=0o700, exist_ok=True)
        store(self.state / "request.json", {"job": job, **request})
        self.command("/usr/bin/systemctl", "start", UNIT, timeout=TIMEOUT + 600)
        self._withdraw()
        result = self._result(job)
        if result.get("action") != request["action"] or result.get("state") != "done":
            same = result.get("action") == request["action"]
            raise Failure(result.get("error") if same and result.get("error") else error, recovery)
        return result["copy"]

    def _wait(self, job):
        """Si la unidad sigue trabajando espera a que termine. Nunca repite la petición."""
        self._withdraw()
        self.command("/usr/bin/systemctl", "start", UNIT, timeout=TIMEOUT + 600)
        return self._result(job)

    def _withdraw(self):
        (self.state / "request.json").unlink(missing_ok=True)

    def _result(self, job):
        result = self._read("result.json", {})
        return result if result.get("job") == job else {}

    def _record(self, copied, error):
        previous = self._read("last.json", {"ok": None})
        now = int(self.now())
        self.state.mkdir(mode=0o700, exist_ok=True)
        store(self.state / "last.json", {"at": now, "ok": now if copied else previous["ok"], "error": error})


def execute(*args, data=None, pass_fds=()):
    """Ejecuta un programa fijo. Sus errores van al diario de la unidad."""
    options = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
    try:
        return subprocess.run(args, stdout=subprocess.DEVNULL, pass_fds=pass_fds, **options).returncode
    except OSError:
        return 127


def _directory(base, path):
    """Abre una carpeta sin seguir enlaces en ningún tramo."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    current = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    for part in Path(path).parts[1:]:
        try:
            following = os.open(part, flags, dir_fd=current)
        finally:
            os.close(current)
        current = following
    return current


def _hash(path):
    result = hashlib.sha256()
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as stream:
        while True:
            chunk = stream.read(2 ** 20)
            if not chunk:
                return result.digest()
            result.update(chunk)


def _forget(path):
    """Retira el archivo de la memoria: la prueba debe leerlo del disco."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.posix_fadvise(descriptor, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(descriptor)


class Copier:
    """Parte de confitura-backup.service."""

    def __init__(self, state, base=Path("/"), execute=execute, device=_device, now=time.time, margin=MARGIN):
        self.state = Path(state) / "backup"
        self.base, self.execute, self.device, self.now, self.margin = base, execute, device, now, margin
        self.folder = base / FOLDER[1:]

    def main(self):
        path = self.state / "request.json"
        try:
            request = json.loads(path.read_text())
        except FileNotFoundError:
            return
        path.unlink()  # Un reinicio de la unidad o del equipo no la repite.
        result = {"job": request["job"], "action": request["action"], "copy": request.get("copy"),
                  "state": "started", "error": None}
        store(self.state / "result.json", result)
        try:
            if request["action"] == "copy":
                result["copy"] = self.copy(request["keep"])
            else:
                self.check(request["copy"])
            result["state"] = "done"
        except Failure as failure:
            result.update(state="failed", error=failure.error)
        except OSError as error:
            # SECURITY: solo el tipo. El mensaje incluiría nombres de archivos.
            print("Error de lectura o escritura:", error.errno, file=sys.stderr)
            result.update(state="failed", error="copy_failed" if request["action"] == "copy" else "check_failed")
        finally:
            if result["state"] == "started":
                result["state"] = "failed"
            store(self.state / "result.json", result)

    def _ready(self):
        reason = problem(self.base, self.device)
        if reason:
            raise Failure(reason)

    def _rsync(self, *args, **options):
        # Los atributos security y trusted necesitan más privilegios de los que tiene la unidad.
        return self.execute("/usr/bin/rsync", "-aAX", "--numeric-ids", "--filter=-x security.*",
                            "--filter=-x trusted.*", *args, **options)

    # Copia

    def copy(self, keep):
        self._ready()
        self._prepare()
        library = self.base / SOURCES[LIBRARY][1:]
        # Un disco vacío por error acabaría desplazando las copias buenas.
        if not set(os.listdir(library)) - {"lost+found", TRASH}:
            raise Failure("source_empty")
        self._prune(keep)
        partial = sorted(self.folder.glob("parcial-*"), reverse=True)
        # Restos de copias interrumpidas: se conservan los tres últimos, si caben.
        while partial and (len(partial) > 3 or self._free() < self.margin):
            _remove(partial.pop())
        if self._free() < self.margin:
            raise Failure("backup_full")
        # Lo que ya estaba copiado se enlaza: no se transfiere ni ocupa otra vez. Se copia a una
        # carpeta nueva porque rsync cambiaría los permisos dentro de las copias anteriores.
        bases = list(partial)
        done = listing(self.folder, self.now())
        # Si la última no coincidía con los originales, enlazarla repetiría el daño.
        if done and not done[0]["differs"]:
            bases.append(self.folder / done[0]["id"])
        stamp = self._stamp([copy["id"] for copy in done] + [old.name[len("parcial-"):] for old in partial])
        target = self.folder / ("parcial-" + stamp)
        target.mkdir(mode=0o700)
        for name, path in SOURCES.items():
            try:
                # SECURITY: cada aplicación controla su carpeta y podría desviarla con un enlace.
                source = _directory(self.base, path)
            except OSError as error:
                if name == LIBRARY:
                    raise
                if not isinstance(error, FileNotFoundError):
                    print(f"{name}: no es una carpeta normal y no se copia", file=sys.stderr)
                continue
            destination = target / name
            destination.mkdir(parents=True)
            links = [f"--link-dest={folder / name}" for folder in bases if (folder / name).is_dir()]
            try:
                code = self._rsync("--one-file-system", "--exclude=/lost+found", f"--exclude=/{TRASH}",
                                   # La unidad no puede crear dispositivos, y no son contenido.
                                   "--no-devices", "--no-specials", *links, "--",
                                   f"/proc/self/fd/{source}/", f"{destination}/", pass_fds=(source,))
            finally:
                os.close(source)
            # 24: algún archivo se ha borrado mientras se copiaba.
            if code not in (0, 24):
                raise Failure("backup_full" if self._free() < self.margin else
                              "copy_partial" if code == 23 else "copy_failed")
        # Si el disco se ha desconectado, lo copiado puede estar incompleto.
        self._ready()
        if not os.listdir(target / LIBRARY):
            raise Failure("source_empty")
        sizes = [size for _, size in self._files(target)]
        store(target / "copia.json", {"finished": int(self.now()), "files": len(sizes), "bytes": sum(sizes),
                                       "checked": None, "differs": None})
        os.sync()
        os.rename(target, self.folder / stamp)
        os.sync()
        try:
            for old in partial:
                _remove(old)
            self._prune(keep)
        except OSError as error:
            # La copia ya está hecha. Se volverá a limpiar en la siguiente.
            print("No se han podido retirar copias antiguas:", error.errno, file=sys.stderr)
        return stamp

    def _stamp(self, used):
        """Fecha de la copia, siempre posterior a las que ya hay aunque el reloj haya retrocedido."""
        known = [value for value in (moment(name, self.now()) for name in used) if value is not None]
        return time.strftime(STAMP_FORMAT, time.gmtime(max([int(self.now()), *(value + 1 for value in known)])))

    def _prepare(self):
        try:
            self.folder.mkdir(mode=0o700)
        except FileExistsError:
            pass
        info = os.lstat(self.folder)
        # SECURITY: otra cuenta no debe poder desviar las copias ni leerlas.
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
            raise Failure("backup_folder")
        os.chmod(self.folder, 0o700)
        for pattern in ("borrar-*", "prueba-*"):
            for old in self.folder.glob(pattern):
                _remove(old)

    def _free(self):
        space = os.statvfs(self.folder)
        return space.f_bavail * space.f_frsize

    def _prune(self, keep):
        # RISK: borra copias. Solo carpetas terminadas con el formato de fecha propio, nunca
        # la última comprobada ni la última dudosa, que puede ser la buena si falla el original. Se renombran
        # antes para que un corte no deje una a medias.
        copies = listing(self.folder, self.now())
        saved = {copy["id"] for copy in copies[:keep]}
        # Si el reloj retrocedió, el nombre es posterior a la fecha real: vale la guardada. Una fecha
        # futura cuenta como reciente: el reloj puede ir atrasado. copies va de la más reciente a la
        # más antigua: queda la primera de cada día.
        dates = {copy["id"]: copy["finished"] or moment(copy["id"], self.now()) for copy in copies}
        saved.update({int(date // 86400): name for name, date in dates.items() if date > self.now() - RECENT}.values())
        saved.update([copy["id"] for copy in copies if copy["checked"] and not copy["differs"]][:1])
        saved.update([copy["id"] for copy in copies if copy["differs"]][:1])
        for copy in copies:
            if copy["id"] not in saved:
                doomed = self.folder / ("borrar-" + copy["id"])
                os.rename(self.folder / copy["id"], doomed)
                shutil.rmtree(doomed)

    # Comprobación

    @staticmethod
    def _files(folder):
        """Archivos normales de una copia, con su tamaño. No sigue enlaces."""
        def stop(error):
            raise error

        for name in SOURCES:
            top = folder / name
            if not top.is_dir():
                continue
            for parent, _, files in os.walk(top, onerror=stop):
                for item in files:
                    path = os.path.join(parent, item)
                    info = os.lstat(path)
                    if stat.S_ISREG(info.st_mode):
                        yield os.path.relpath(path, folder), info.st_size

    def _sample(self, folder):
        files = list(self._files(folder))
        random.shuffle(files)
        room = min(LARGE_BYTES, self._free() - self.margin)
        large = next((name for name, size in files if SAMPLE_BYTES < size <= room), None)
        chosen, total = [], 0
        for name, size in files:
            if len(chosen) < SAMPLE_FILES and total + size <= SAMPLE_BYTES:
                chosen.append(name)
                total += size
        return chosen + [large] if large else chosen

    def _original(self, name):
        source = next(key for key in SOURCES if name.startswith(key + "/"))
        return self.base / SOURCES[source][1:] / name[len(source) + 1:]

    def check(self, copy):
        """Restaura una muestra en una carpeta temporal y la compara con los originales."""
        self._ready()
        self._prepare()
        folder = self.folder / copy
        if not folder.is_dir() or folder.is_symlink():
            raise Failure("copy_missing")
        copies = listing(self.folder, self.now())
        data = next(item for item in copies if item["id"] == copy)
        # Otra muestra al azar podría no incluir el archivo dañado: la marca es definitiva.
        if data["differs"]:
            raise Failure("copy_differs")
        sample = self._sample(folder)
        os.sync()
        for name in sample:
            _forget(folder / name)
        trial = self.folder / ("prueba-" + copy)
        trial.mkdir(mode=0o700)
        try:
            names = b"\0".join(map(os.fsencode, sample))
            if self._rsync("--from0", "--files-from=-", "--", f"{folder}/", f"{trial}/", data=names):
                raise Failure("backup_full" if self._free() < self.margin else "check_failed")
            compared = 0
            for name in sample:
                try:
                    compared += self._compare(folder / name, trial / name, self._original(name))
                except Failure:
                    self._distrust(copies, folder / name, name)
                    raise
            if not compared:
                raise Failure("nothing_to_compare")
            data["checked"] = {"at": int(self.now()), "files": compared}
            self._describe(data)
        finally:
            shutil.rmtree(trial)

    def _describe(self, data):
        store(self.folder / data["id"] / "copia.json", {key: value for key, value in data.items() if key != "id"})

    def _distrust(self, copies, damaged, name):
        """Marca todas las copias que comparten el archivo y retira los restos que podrían enlazarlo."""
        inode = os.lstat(damaged).st_ino
        for data in copies:
            try:
                shared = os.lstat(self.folder / data["id"] / name).st_ino == inode
            except (FileNotFoundError, NotADirectoryError):
                continue
            if shared:
                data.update(checked=None, differs=int(self.now()))
                self._describe(data)
        for old in self.folder.glob("parcial-*"):
            _remove(old)

    @staticmethod
    def _compare(copied, restored, original):
        """True si el original no ha cambiado desde la copia y lo restaurado es idéntico."""
        saved, back = os.lstat(copied), os.lstat(restored)
        keys = ("st_size", "st_mtime_ns", "st_mode", "st_uid", "st_gid")
        if any(getattr(saved, key) != getattr(back, key) for key in keys):
            raise Failure("copy_differs")
        try:
            before = os.lstat(original)
            digest = _hash(original) if stat.S_ISREG(before.st_mode) else None
            after = os.lstat(original)
        except (FileNotFoundError, NotADirectoryError):
            return False
        # Un archivo editado después de copiarlo no dice nada sobre la copia.
        if any((item.st_size, item.st_mtime_ns) != (saved.st_size, saved.st_mtime_ns) for item in (before, after)):
            return False
        if digest != _hash(restored):
            raise Failure("copy_differs")
        return True


# Textos para la terminal. El panel tiene los suyos en panel.js.
ERRORS = {
    "backup_not_ready": "Hacen falta la Biblioteca y el disco de Copias, asignados y conectados.",
    "backup_same_disk": "Copias y Biblioteca están en el mismo volumen.",
    "backup_folder": f"{FOLDER} no es una carpeta de root.",
    "source_empty": "La Biblioteca está vacía.",
    "backup_full": "Falta espacio en el disco de Copias. Libera espacio o usa un disco mayor. "
                   "Las copias de los últimos siete días no se retiran aunque conserves menos.",
    "copy_failed": "La copia no ha terminado. Revisa sudo journalctl -u confitura-backup.service -n 50",
    "copy_partial": "Algunos archivos no se han podido leer o copiar, y la copia no se ha guardado. "
                    "Cuáles: sudo journalctl -u confitura-backup.service -n 50",
    "copy_missing": "Esa copia ya no existe.",
    "copy_differs": "Los archivos restaurados no coinciden con los originales. Revisa el estado de los dos discos.",
    "nothing_to_compare": "Los archivos elegidos han cambiado desde la copia. No se ha podido comprobar.",
    "check_failed": "No se ha podido restaurar la muestra.",
    "schedule_failed": "No se ha podido cambiar la programación.",
}


if __name__ == "__main__":
    Copier(sys.argv[1]).main()
