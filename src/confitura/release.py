"""Busca, verifica e instala versiones de Confitura. Diseño en docs/ejecutor.md.

Se ejecuta en confitura-update.service. Antes de cambiar nada guarda una copia de este
archivo, que deshace el cambio al arrancar si se va la luz. Por eso solo usa la
biblioteca estándar y no importa nada más de Confitura.
"""

import fcntl
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import time
from pathlib import Path

REPOSITORY = "juanajok/confiraspa-v2"
LISTING = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=100"
DOWNLOAD = f"https://github.com/{REPOSITORY}/releases/download/"
TAG = "confitura-v"
VERSION = re.compile(r"(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})"
                     r"(?:-(alpha|beta|rc)\.([1-9][0-9]{0,3}))?")
STAGES = ("alpha", "beta", "rc", None)
FREE = 200 * 1024 * 1024
MAX_PACKAGE = 50 * 1024 * 1024
MAX_CONTENT = 100 * 1024 * 1024
MAX_FILES = 2000
LOCKS = ("run/lock/confitura_install.lock", "run/lock/confiraspa_install.lock")
UNITS = "etc/systemd/system"
RECOVER = "confitura-recover.service"
# Lo que se guarda y se devuelve: programa, configuración, unidades y bases de datos. No
# incluye los discos ni las aplicaciones, que la actualización no toca.
TRACKED = ("opt/confitura", "etc/confitura", "usr/local/bin/confitura", UNITS + "/confitura*",
           UNITS + "/*.wants/confitura*", "etc/tmpfiles.d/confitura.conf",
           UNITS + "/smbd.service.d/confitura.conf",
           "var/lib/confitura-executor/jobs.sqlite*")
# SECURITY: esta carpeta la controla el panel. Solo se copian estos nombres, si son archivos normales
# y de tamaño razonable: otra cosa impediría actualizar o llenaría la tarjeta.
PANEL = tuple("var/lib/confitura/admin.sqlite" + suffix for suffix in ("", "-journal", "-wal", "-shm"))
PANEL_SIZE = 16 * 1024 * 1024
# Solo pide la copia diaria al ejecutor y espera si no está. Detenerla perdería la copia de ese día.
CLIENT = "confitura-backup-daily.service"
RECOVER_UNIT = """[Unit]
Description=Recuperación de una actualización interrumpida de Confitura
Before=confitura.service confitura-executor.service confitura-backup-daily.timer
StartLimitIntervalSec=0

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I /var/lib/confitura-update/recover.py recover
TimeoutStartSec=600

[Install]
WantedBy=multi-user.target
"""


class Problem(Exception):
    def __init__(self, error, recovery="not_needed"):
        super().__init__(error)
        self.error, self.recovery = error, recovery


def order(version):
    """Clave para comparar versiones. ValueError si no es una versión de Confitura."""
    match = VERSION.fullmatch(version) if isinstance(version, str) else None
    if not match:
        raise ValueError("Versión no válida")
    major, minor, patch, stage, number = match.groups()
    return int(major), int(minor), int(patch), STAGES.index(stage), int(number or 0)


def package(version):
    return f"confitura-{version}.tar.gz"


def newest(releases, installed):
    """La versión publicada más reciente, o None. Una estable no propone versiones de prueba."""
    found = []
    for release in releases if isinstance(releases, list) else ():
        try:
            tag = release["tag_name"]
            version = tag[len(TAG):]
            sizes = {asset["name"]: asset["size"] for asset in release["assets"]}
            key = order(version)
            if (not tag.startswith(TAG) or release["draft"] or key <= order(installed)
                    or "-" in version and "-" not in installed
                    or package(version) + ".sig" not in sizes):
                continue
            found.append((key, version, int(sizes[package(version)])))
        except (KeyError, TypeError, ValueError):
            continue  # Las releases de Confiraspa están en el mismo repositorio.
    return max(found)[1:] if found else None


def execute(*args, **options):
    """Ejecuta un programa fijo. Su salida va al diario de la unidad."""
    try:
        return subprocess.run(args, stdin=subprocess.DEVNULL, **options).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def fetch(url, path, limit):
    # SECURITY: solo HTTPS, también al redirigir. El origen lo demuestra la firma, no el servidor.
    return execute("/usr/bin/curl", "-q", "--fail", "--silent", "--show-error", "--location",
                   "--proto", "=https", "--proto-redir", "=https", "--retry", "3", "--connect-timeout", "20",
                   "--max-time", "900", "--max-filesize", str(limit), "--output", str(path), "--", url)


def answers(panel):
    """El ejecutor responde por su socket y, salvo que estuviera detenido, el panel por HTTPS."""
    # Sin validar el certificado: la petición no sale del equipo, y uno caducado no es un fallo de la versión.
    if panel and not execute("/usr/bin/curl", "-q", "--noproxy", "*", "--fail", "--silent", "--max-time", "10",
                             "--insecure", "--output", "/dev/null", "https://127.0.0.1:8443/api/v1/auth/session"):
        return False
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(10)
            conn.connect("/run/confitura-executor.sock")
            conn.sendall(b'{"op": "job.list", "args": {}}\n')
            data = b""
            while not data.endswith(b"\n"):
                chunk = conn.recv(65536)
                if not chunk:
                    return False
                data += chunk
        return "jobs" in json.loads(data)
    except (OSError, ValueError):
        return False


def sync_folder(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write(path, content, mode=0o600):
    """Sustituye el archivo entero o no lo toca."""
    temporary = path.with_name("." + path.name + ".tmp")
    temporary.unlink(missing_ok=True)
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(content)
        os.fchmod(stream.fileno(), mode)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    sync_folder(path.parent)


def erase(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def swap(source, target):
    """Sustituye target cuando la copia ya está completa."""
    temporary = target.with_name("." + target.name + ".confitura")
    erase(temporary)
    duplicate(source, temporary)
    erase(target)
    os.replace(temporary, target)


def duplicate(source, target):
    """Copia con propietario, permisos y enlaces, tal como están."""
    info = source.lstat()
    if source.is_symlink():
        target.symlink_to(os.readlink(source))
    elif source.is_dir():
        target.mkdir(mode=0o700)
        for child in source.iterdir():
            duplicate(child, target / child.name)
    else:
        shutil.copyfile(source, target)
    os.chown(target, info.st_uid, info.st_gid, follow_symlinks=False)
    if not source.is_symlink():
        os.chmod(target, info.st_mode & 0o7777)


def extract(archive, target, prefix):
    """Extrae solo archivos y carpetas corrientes, dentro de target."""
    total = 0
    with tarfile.open(archive, "r:gz") as tar:
        for number, member in enumerate(tar):
            parts = Path(member.name).parts
            total += member.size
            if (not (member.isreg() or member.isdir()) or parts[:1] != (prefix,) or ".." in parts
                    or number >= MAX_FILES or total > MAX_CONTENT):
                raise ValueError("Contenido no admitido")
            path = target.joinpath(*parts[1:])
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, "xb") as stream:
                    shutil.copyfileobj(tar.extractfile(member), stream)


class Release:
    def __init__(self, root=Path("/"), execute=execute, fetch=fetch, answers=answers, sleep=time.sleep,
                 free=lambda path: shutil.disk_usage(path).free):
        self.root, self.execute, self.fetch, self.answers = root, execute, fetch, answers
        self.sleep, self.free = sleep, free
        self.base = root / "var/lib/confitura-update"
        self.state = root / "var/lib/confitura-executor/update"
        self.program = root / "opt/confitura/confitura"
        self.units = root / UNITS
        self.journal = self.base / "pending.json"
        self.previous, self.new = self.base / "previous", self.base / "new"
        self.held = []

    def main(self):
        path = self.state / "request.json"
        try:
            request = json.loads(path.read_text())
        except FileNotFoundError:
            return
        path.unlink()
        self.result = {"job": request["job"], "state": "running", "step": "check",
                       "error": None, "recovery": "not_needed"}
        try:
            if request["action"] == "install":
                self._install(request["version"])
            else:
                self._check()
            self.result["state"] = "done"
        except Problem as problem:
            self.result.update(state="failed", error=problem.error, recovery=problem.recovery)
        except Exception as error:
            print("Actualización fallida:", type(error).__name__, file=sys.stderr)
            self.result.update(state="failed", error="internal",
                               recovery="manual" if self.journal.exists() else "not_needed")
        self._report()
        if self.result["state"] == "done" and request["action"] == "install":
            self._commit()

    def _report(self):
        write(self.state / "result.json", json.dumps(self.result).encode())

    def _step(self, name):
        self.result["step"] = name
        self._report()

    def _systemctl(self, *args):
        return self.execute("/usr/bin/systemctl", *args)

    def installed(self):
        return (self.program / "VERSION").read_text().strip()

    # Antes de cambiar nada

    def _check(self):
        self._step("check")
        installed = self.installed()
        path = self.base / "releases.json"
        path.unlink(missing_ok=True)
        if not self.fetch(LISTING, path, 10 * 1024 * 1024):
            raise Problem("offline")
        try:
            found = newest(json.loads(path.read_text()), installed)
        except (OSError, ValueError):
            raise Problem("offline")
        finally:
            path.unlink(missing_ok=True)
        version, size = found or (None, None)
        self._offer({"version": version, "size": size, "checked_at": int(time.time())})

    def _offer(self, data):
        # El panel lo lee sin privilegios. No contiene nada reservado.
        write(self.base / "available.json", json.dumps(data).encode(), 0o644)

    def _install(self, version):
        self._step("check")
        if self.journal.exists():
            # RISK: la copia de ese cambio es lo único que queda de la versión anterior. No se toca.
            # Al terminar esta unidad, ExecStopPost lo resuelve.
            raise Problem("unfinished", "manual")
        key = self.program / "release.pem"
        if not key.exists():
            raise Problem("no_key")
        # SECURITY: una versión antigua también está firmada. Volver a ella recuperaría sus fallos.
        if order(version) <= order(self.installed()):
            raise Problem("not_newer")
        if min(self.free(self.base), self.free(self.root / "opt")) < FREE:
            raise Problem("no_space")
        for folder in (self.new, self.previous, self.base / "download"):
            erase(folder)
        self._step("download")
        (self.base / "download").mkdir(mode=0o700)
        name = package(version)
        archive = self.base / "download" / name
        for suffix, limit in ((".sig", 4096), ("", MAX_PACKAGE)):
            if not self.fetch(DOWNLOAD + TAG + version + "/" + name + suffix, Path(str(archive) + suffix), limit):
                raise Problem("download_failed")
        self._step("verify")
        # SECURITY: se comprueba la firma antes de abrir el paquete, con la clave de la versión instalada.
        if not self.execute("/usr/bin/openssl", "dgst", "-sha256", "-verify", str(key),
                            "-signature", str(archive) + ".sig", str(archive)):
            raise Problem("untrusted")
        self.new.mkdir(mode=0o700)
        try:
            extract(archive, self.new, "confitura-" + version)
            inside = (self.new / "src/confitura/VERSION").read_text().strip()
        except (OSError, ValueError, tarfile.TarError):
            raise Problem("bad_package")
        if inside != version or not (self.new / "deploy/install.sh").is_file():
            raise Problem("bad_package")
        self._replace(version)

    # El cambio

    def _tracked(self, base):
        # La unidad de recuperación solo existe mientras hay un cambio a medias.
        found = [path for pattern in TRACKED for path in sorted(base.glob(pattern)) if path.name != RECOVER]
        for path in (base / name for name in PANEL):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_size <= PANEL_SIZE:
                found.append(path)
        return found

    def _names(self):
        return [path.name for path in self.units.glob("confitura*.*")
                if path.suffix in (".service", ".socket", ".timer", ".path")
                and path.name not in (RECOVER, CLIENT, "confitura-update.service")]

    def _lock(self):
        for path in LOCKS:
            # SECURITY: /run/lock admite archivos de cualquier usuario. No se siguen enlaces.
            self.held.append(os.open(self.root / path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
            for _ in range(60):
                try:
                    fcntl.flock(self.held[-1], fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    self.sleep(1)
            else:
                raise Problem("busy")

    def _mark(self, active, saved=False, restored=False):
        """Lo que hace falta para salir de aquí si el proceso muere: qué arrancar y si hay que restaurar."""
        write(self.journal, json.dumps({"job": self.result["job"], "active": active, "saved": saved,
                                        "restored": restored}).encode())

    def _replace(self, version):
        self._step("save")
        active = [name for name in self._names() if self._systemctl("is-active", "--quiet", name)]
        self._prepare()
        self._mark(active)
        # El ejecutor tiene los bloqueos de este trabajo: al detenerse los suelta. Cuando
        # vuelva a arrancar esperará a que terminemos y leerá el resultado.
        try:
            if not self._systemctl("stop", *self._names()):
                raise Problem("stop_failed")
            self._lock()
            # Alguien pudo instalar otra versión a mano mientras se descargaba esta.
            if order(version) <= order(self.installed()):
                raise Problem("not_newer")
            self._save()
        except Exception as error:
            restarted = self._systemctl("start", *active)
            self._discard()
            raise Problem(error.error if isinstance(error, Problem) else "save_failed",
                          "not_needed" if restarted else "manual")
        try:
            # RISK: desde aquí un corte deja el programa a medias. Con esta marca se restaura la copia.
            self._mark(active, saved=True)
            self._step("install")
            if not self.execute("/bin/bash", str(self.new / "deploy/install.sh"), "--actualizar",
                                umask=0o022):
                raise Problem("install_failed")
            self._step("start")
            if not self._healthy():
                raise Problem("unhealthy")
            # El instalador solo arranca el panel y el ejecutor.
            timers = [name for name in active if name.endswith(".timer") and (self.units / name).exists()]
            if timers and not self._systemctl("start", *timers):
                raise Problem("unhealthy")
            os.sync()  # Un corte posterior no puede dejar archivos vacíos.
        except Exception as error:
            code = error.error if isinstance(error, Problem) else "internal"
            raise Problem(code, self._undo(active))

    def _prepare(self):
        """Deja lista la recuperación antes de detener nada."""
        write(self.base / "recover.py", Path(__file__).read_bytes())
        # No forma parte de la instalación: nadie más escribe esta unidad.
        write(self.units / RECOVER, RECOVER_UNIT.encode(), 0o644)
        wants = self.units / "multi-user.target.wants"
        wants.mkdir(exist_ok=True)
        (wants / RECOVER).unlink(missing_ok=True)
        (wants / RECOVER).symlink_to("/" + UNITS + "/" + RECOVER)
        sync_folder(wants)

    def _save(self):
        self.previous.mkdir(mode=0o700)
        for path in self._tracked(self.root):
            target = self.previous / path.relative_to(self.root)
            target.parent.mkdir(parents=True, exist_ok=True)
            duplicate(path, target)
        os.sync()

    def _forgive(self):
        # Si la versión nueva se cayó varias veces, systemd tampoco arrancaría la anterior.
        self._systemctl("reset-failed", *self._names())

    def _healthy(self, panel=True):
        """Tres respuestas seguidas: un servicio que arranca y se cae no vale."""
        good, deadline = 0, time.monotonic() + 180
        for _ in range(60):
            if time.monotonic() > deadline:
                break
            good = good + 1 if self.answers(panel) else 0
            if good == 3:
                return True
            self.sleep(2)
        return False

    def _copies(self):
        saved = {path.relative_to(self.previous) for path in self._tracked(self.previous)}
        if Path("opt/confitura") not in saved or Path("etc/confitura") not in saved:
            raise OSError("La copia no está completa")
        return saved

    def _restore(self):
        """Se puede repetir desde el principio. Cada archivo sigue en su sitio hasta tener su copia lista."""
        saved = self._copies()
        for name in sorted(saved):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            swap(self.previous / name, self.root / name)
        for path in self._tracked(self.root):
            if path.relative_to(self.root) not in saved:
                erase(path)
        os.sync()

    def _undo(self, active):
        try:
            self._step("restore")
        except OSError:
            pass  # Recuperar es prioritario, aunque el disco lleno impida anotarlo.
        try:
            self._systemctl("stop", *self._names())
            self._restore()
            self._mark(active, restored=True)
        except OSError:
            return "manual"  # Se conservan la copia y la marca. ExecStopPost lo reintenta.
        self._forgive()
        started = self._systemctl("daemon-reload") and self._systemctl("start", *active)
        healthy = started and self._healthy("confitura.service" in active)
        self._discard()
        return "restored" if healthy else "manual"

    def _discard(self):
        """Primero la marca: sin ella, la recuperación no hace nada."""
        self.journal.unlink(missing_ok=True)
        sync_folder(self.base)
        for folder in (self.previous, self.new, self.base / "download"):
            erase(folder)
        # La unidad, al final: si se corta aquí, el siguiente arranque termina de limpiar.
        for path in (self.units / RECOVER, self.units / "multi-user.target.wants" / RECOVER):
            path.unlink(missing_ok=True)

    def _commit(self):
        self._discard()
        self._systemctl("daemon-reload")
        self._offer({"version": None, "size": None, "checked_at": int(time.time())})

    def _pending(self):
        try:
            return json.loads(self.journal.read_text())
        except FileNotFoundError:
            return None

    def recover(self):
        """Tras un corte: vuelve a la versión anterior, si se tocó, y arranca lo que estaba en marcha."""
        journal = self._pending()
        if journal is None:
            if any(self.units.glob("**/" + RECOVER)):  # El cambio terminó. Solo faltaba quitarla.
                self._discard()
                self._systemctl("daemon-reload")
            return
        active = journal["active"]
        if journal["saved"]:
            self._copies()  # Sin copia no hay nada que restaurar: mejor no detener lo que funcione.
            self._systemctl("daemon-reload")
            # El ejecutor puede tener el bloqueo mientras espera a nuestra unidad.
            self._systemctl("stop", *self._names())
            try:
                self._lock()
            except (Problem, OSError):
                self._systemctl("--no-block", "start", *active)
                raise
            # Mientras tanto pudo terminar una instalación a mano, que sustituye a este cambio.
            journal = self._pending()
            if journal:
                self._restore()
        if journal:
            self.result = {"job": journal["job"], "state": "failed", "step": "restore", "error": "interrupted",
                           "recovery": "restored" if journal["saved"] or journal["restored"] else "not_needed"}
            try:
                self.state.mkdir(mode=0o700, exist_ok=True)
                self._report()
            except OSError as error:  # Ya está restaurado: repetirlo en cada arranque perdería cambios.
                print("No se ha podido anotar el resultado:", type(error).__name__, file=sys.stderr)
        self._forgive()
        self._systemctl("daemon-reload")
        # Al arrancar el equipo, esperar a otras unidades desde esta lo bloquearía.
        self._systemctl("--no-block", "start", *active)
        self._discard()
        self._systemctl("daemon-reload")


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["recover"]:
        Release().recover()
    else:
        Release().main()
