"""Instala aplicaciones del catálogo: Samba y Transmission.

Diseño en docs/ejecutor.md. El ejecutor valida la petición y la entrega a
confitura-app.service, la única unidad que puede instalar paquetes.
"""

import grp
import hashlib
import json
import os
import pwd
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import namedtuple
from pathlib import Path

from . import transmission
from .apply import command
from .formatting import execute, store
from .jobs import Failure, Operation
from .mounts import NAMES, ROLES, TRASH, assigned, source_check
from .storage import inventory
from .system import unit_installed

STEPS = ("check", "download", "install", "configure", "start", "verify", "restore", "stop", "update", "remove")
ACTIONS = ("start", "stop", "update", "remove")
UNIT = "confitura-app.service"
RUN = Path("/run/confitura-app")
# La unidad se detiene a los 30 minutos. El ejecutor espera algo más.
TIMEOUT = 1860
PLAN_ID = re.compile(r"[0-9a-f]{64}")
# Solo ASCII visible: es lo que se puede teclear en cualquier televisor o equipo.
PASSWORD = re.compile(r"[!-~]([ -~]{8,62})[!-~]")
FREE = 300 * 1024 * 1024

# Aplicaciones que se pueden instalar y su nombre.
APPS = {"samba": "Samba", "transmission": "Transmission"}
SHARE = ROLES["library"]
USER = "familia"
COMMENT = "Carpetas compartidas de Confitura"
GROUP = "confitura-datos"
SERVICE = "smbd.service"
CONF = "etc/samba/smb.conf"
PREVIOUS = "etc/samba/smb.conf.antes-de-confitura"
DROPIN = "etc/systemd/system/smbd.service.d/confitura.conf"
MARK = "# Generado por Confitura. Una nueva instalación sustituye este archivo."
MODULE = "usr/lib/*/samba/vfs/recycle.so"
# Lo borrado desde la red se aparta. confitura-trash.service lo elimina a los 30 días. Lo que se
# borra dentro de la papelera desaparece. Sobrescribir un archivo no guarda la versión anterior.
RECYCLE = f"""   vfs objects = recycle
   recycle:repository = {TRASH}
   recycle:keeptree = yes
   recycle:versions = yes
   recycle:directory_mode = 0775
   recycle:subdir_mode = 0775
"""
# SECURITY: sin invitados, sin impresoras, sin carpetas creadas por usuarios y solo
# desde redes privadas. Las copias no se comparten: un equipo infectado las cifraría.
PLAIN = f"""{MARK}
[global]
   server role = standalone server
   server string = Confitura
   workgroup = WORKGROUP
   map to guest = Never
   restrict anonymous = 2
   disable netbios = yes
   smb ports = 445
   hosts allow = 127.0.0.1 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16
   load printers = no
   disable spoolss = yes
   printcap name = /dev/null
   usershare max shares = 0
   logging = systemd

[{NAMES["library"]}]
   path = {SHARE}
   valid users = {USER}
   read only = no
   force group = {GROUP}
   create mask = 0664
   directory mask = 2775
   veto files = /lost+found/
"""
# PLAIN es la configuración de las versiones sin papelera: refresh la reconoce y la actualiza.
CONFIG = PLAIN + RECYCLE
SOURCE_CHECK = source_check(SHARE)
# Sin disco no arranca y al desconectarlo se detiene: nada se escribe en la SD. Si está
# habilitado, arranca también al montar el disco: systemd no lo reintenta si este llega tarde.
DEPENDENCY = f"""{MARK}
[Unit]
RequiresMountsFor={SHARE}
BindsTo=media-Biblioteca.mount
After=media-Biblioteca.mount
AssertPathIsMountPoint={SHARE}

[Service]
ExecStartPre=/bin/sh -c '{SOURCE_CHECK}'
# Un disco recién asignado es de root y nadie podría escribir. Con «-», un fallo queda en
# el registro sin impedir el arranque: al instalar el paquete el grupo todavía no existe.
ExecStartPre=-/usr/bin/chgrp {GROUP} {SHARE}
ExecStartPre=-/usr/bin/chmod g+rwxs {SHARE}

[Install]
WantedBy=media-Biblioteca.mount
"""
ACCOUNTS = f"""g {GROUP} -
u {USER} - "{COMMENT}" /nonexistent /usr/sbin/nologin
m {USER} {GROUP}
"""
ENVIRONMENT = {"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8",
               # Conserva la configuración que se escribe antes de instalar.
               "UCF_FORCE_CONFFOLD": "1"}
APT = ("/usr/bin/apt-get", "-q", "-y", "-o", "DPkg::Lock::Timeout=300", "-o", "Dpkg::Use-Pty=0",
       # Ante un archivo de configuración editado, se conserva: nadie puede responder a la pregunta.
       "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold",
       "-o", "Acquire::Retries=3", "-o", "Acquire::http::Timeout=30", "-o", "Acquire::https::Timeout=30")
# RISK: instalar puede obligar a quitar otros paquetes. --no-remove lo cancela.
# --fix-broken permite repetir una instalación que se cortó con dependencias a medias.
INSTALL = ("install", "--no-remove", "--no-install-recommends", "--fix-broken", "samba")
UPGRADE = ("install", "--only-upgrade", "--no-remove", "--no-install-recommends", "samba")
# RISK: remove conserva la configuración y las cuentas. purge las borraría: no se usa nunca.
REMOVE = ("remove", "samba")
MODULES = ("install", "--no-remove", "--no-install-recommends", "samba-vfs-modules")
# Sin nombrar samba: así apt acepta terminar una actualización cortada entre dos bibliotecas.
FIX = ("install", "--fix-broken", "--no-remove", "--no-install-recommends")
CONFIGURE = ("/usr/bin/dpkg", "--force-confdef", "--force-confold", "--configure", "-a")

# role es la función de disco que necesita. files son los archivos que se restauran si falla.
App = namedtuple("App", "id package service port role conf dropin dependency config")
SPECS = {
    "samba": App("samba", "samba", SERVICE, 445, "library", CONF, DROPIN, DEPENDENCY, CONFIG),
    "transmission": App("transmission", transmission.PACKAGE, transmission.SERVICE, transmission.PORT,
                        "downloads", transmission.CONF, transmission.DROPIN, transmission.DEPENDENCY,
                        json.dumps(transmission.SETTINGS, sort_keys=True)),
}


# Vista previa, sin permisos especiales


def status(root=Path("/"), app="samba"):
    """absent, managed (la instaló Confitura) o foreign (instalada por otro medio)."""
    spec = SPECS[app]
    if not unit_installed(root, spec.service):
        return "absent"
    try:
        # Los ajustes de Transmission son JSON y no admiten comentarios: la marca va en su unidad.
        with open(root / (spec.conf if app == "samba" else spec.dropin), encoding="utf-8", errors="replace") as stream:
            return "managed" if stream.readline().rstrip("\n") == MARK else "foreign"
    except OSError:
        return "foreign"


def refresh(root=Path("/"), command=command):
    """La llama el instalador: un Samba ya instalado recibe la unidad y la papelera de esta versión."""
    for spec in SPECS.values():
        _renew(root / spec.dropin, lambda text: text.startswith(MARK) and text != spec.dependency, spec.dependency)
    # Solo si nadie la ha editado. Sin el módulo, el recurso dejaría de abrirse.
    if any(root.glob(MODULE)) and _renew(root / CONF, lambda text: text == PLAIN, CONFIG):
        command("/usr/bin/systemctl", "try-reload-or-restart", SERVICE)


def _renew(path, outdated, content):
    try:
        text = path.read_text(errors="surrogateescape")
    except FileNotFoundError:
        return False
    if not outdated(text):
        return False
    temporary = path.with_suffix(".tmp")  # systemd solo lee los .conf.
    temporary.write_text(content)
    temporary.chmod(0o644)
    os.replace(temporary, path)
    return True


def running(root=Path("/"), command=command, app="samba"):
    """None si no la gestiona Confitura."""
    if status(root, app) != "managed":
        return None
    return command("/usr/bin/systemctl", "is-active", "--quiet", SPECS[app].service)


def in_use(root=Path("/"), command=command):
    """Funciones que está usando una aplicación en marcha: no se pueden cambiar."""
    return {ROLES[spec.role]: APPS[app] for app, spec in SPECS.items() if running(root, command, app)}


def _warnings(root, app):
    found = []
    try:
        if re.search(r"^ENABLED=yes", (root / "etc/ufw/ufw.conf").read_text(), re.M):
            found.append(f"El cortafuegos UFW está activo y puede bloquear {APPS[app]}. "
                         f"Permite el puerto {SPECS[app].port} desde tu red.")
    except OSError:
        pass  # Sin UFW, o sin permiso para saberlo.
    if app != "samba":
        return found
    try:
        with os.scandir(root / SHARE[1:]) as content:
            if any(entry.name != "lost+found" and not entry.is_symlink()
                   and not entry.stat(follow_symlinks=False).st_mode & 0o002
                   and not _shared(entry.stat(follow_symlinks=False)) for entry in content):
                found.append("El disco ya tiene archivos. Los que pertenezcan a otro usuario pueden quedar "
                             "en solo lectura. Confitura no cambia sus permisos.")
    except OSError:
        pass  # El panel puede no tener permiso de lectura.
    return found


def _shared(info):
    try:
        return info.st_gid == grp.getgrnam(GROUP).gr_gid and bool(info.st_mode & 0o020)
    except KeyError:
        return False


def preview(app, disks, choices, root=Path("/")):
    """Qué se haría. plan_id cambia si deja de ser cierto lo que vio el propietario."""
    if app not in APPS:
        raise ValueError
    errors = []
    spec = SPECS[app]
    path, folder = ROLES[spec.role], NAMES[spec.role]
    current = status(root, app)
    if current == "foreign":
        errors.append(f"{APPS[app]} ya está instalado por otro medio. Confitura no lo modifica.")
    choice = choices.get(spec.role)
    if disks is None:
        errors.append("No se han podido consultar los discos.")
    elif not choice:
        errors.append(f"Asigna antes un disco a {folder}.")
    elif not any(v["uuid"] == choice["uuid"] and path in v["mounts"] for d in disks for v in d["volumes"]):
        errors.append(f"El disco de {folder} no está conectado o no está montado.")
    if errors:
        return {"errors": errors, "warnings": [], "plan_id": None}
    content = json.dumps([app, spec.config, spec.dependency, current, choice], sort_keys=True).encode()
    place = {"share": folder, "path": path} if app == "samba" else {"path": path + "/torrents", "port": spec.port}
    return {"errors": [], "warnings": _warnings(root, app), "name": APPS[app], "installed": current == "managed",
            **place, "user": USER, "plan_id": hashlib.sha256(content).hexdigest()}


def valid_password(password):
    return isinstance(password, str) and bool(PASSWORD.fullmatch(password))


# Ejecutor


class Install:
    """Parte del ejecutor: ni instala paquetes ni tiene red."""

    def __init__(self, state, run=RUN, command=command, inventory=inventory, assigned=assigned, root=Path("/")):
        self.state, self.requests = Path(state) / "app", Path(run)
        self.command, self.inventory, self.assigned, self.root = command, inventory, assigned, root

    def operation(self):
        return Operation(STEPS, self.parse, self.run, self.recover)

    @staticmethod
    def parse(args):
        if set(args) != {"app", "plan_id", "password"} or not all(isinstance(v, str) for v in args.values()):
            raise ValueError
        if args["app"] not in APPS or not PLAN_ID.fullmatch(args["plan_id"]) or not valid_password(args["password"]):
            raise ValueError
        # SECURITY: el resumen se guarda en el historial. No incluye la contraseña.
        return args, {"app": args["app"], "plan_id": args["plan_id"]}

    def run(self, params, step, job):
        step("check")
        disks = self.inventory()
        if preview(params["app"], disks, self.assigned(disks or []), self.root)["plan_id"] != params["plan_id"]:
            raise Failure("plan_changed")
        # SECURITY: la contraseña solo pasa por memoria. La unidad borra el archivo al leerlo.
        self._perform(job, step, {"action": "install", "app": params["app"], "password": params["password"]},
                      "install_failed")

    def _perform(self, job, step, request, interrupted):
        try:
            self.state.mkdir(mode=0o700, exist_ok=True)
            store(self.requests / "request.json", {"job": job, **request})
        except OSError:
            self._withdraw()
            raise Failure("save_failed")
        self._start(job, step)
        result = self._result(job)
        if result.get("state") not in ("done", "failed"):
            # Sin resultado final, la unidad se detuvo a medias.
            result = {**self._repair(job, request["app"]), "error": interrupted}
        if result.get("state") != "done":
            raise Failure(result["error"], result.get("recovery") or "manual")

    def recover(self, job):
        """Nunca repite la instalación: la contraseña ya no existe. Repara y deja la aplicación detenida."""
        self._withdraw()
        self._start(job["id"])  # Si la unidad sigue en marcha, espera a que termine.
        result = self._result(job["id"])
        if result.get("state") not in ("done", "failed"):
            app = (job.get("summary") or {}).get("app", "samba")
            result = {**self._repair(job["id"], app), "error": "interrupted"}
        if result.get("state") == "done":
            return "succeeded", None, "not_needed"
        return "failed", result["error"], result.get("recovery") or "manual"

    def _repair(self, job, app):
        self.state.mkdir(mode=0o700, exist_ok=True)
        store(self.requests / "request.json", {"job": job, "action": "repair", "app": app})
        self._start(job)
        result = self._result(job)
        return result if result.get("state") in ("done", "failed") else {}

    def _start(self, job, step=None):
        worker = threading.Thread(target=self.command, args=("/usr/bin/systemctl", "start", UNIT),
                                  kwargs={"timeout": TIMEOUT})
        worker.start()
        shown = "check"
        while worker.is_alive():
            worker.join(1)
            current = self._result(job).get("step")
            if step and current in STEPS and current != shown:
                try:
                    step(current)
                    shown = current
                except Exception:
                    pass  # Solo es informativo. Un fallo del historial no debe abandonar la instalación.
        self._withdraw()

    def _withdraw(self):
        for name in ("request.json", "request.tmp"):  # store escribe antes el segundo.
            (self.requests / name).unlink(missing_ok=True)

    def _result(self, job):
        try:
            result = json.loads((self.state / "result.json").read_text())
            return result if result["job"] == job else {}
        except (OSError, ValueError, KeyError, TypeError):
            return {}


class Manage(Install):
    """Inicia, detiene, actualiza o desinstala lo que instaló Confitura."""

    @staticmethod
    def parse(args):
        if set(args) != {"app", "action"} or not all(isinstance(v, str) for v in args.values()):
            raise ValueError
        if args["app"] not in APPS or args["action"] not in ACTIONS:
            raise ValueError
        return args, dict(args)

    def run(self, params, step, job):
        step("check")
        self._perform(job, step, {"action": params["action"], "app": params["app"]}, "interrupted")


# Unidad confitura-app.service


def listening(port=445):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=10).close()
        return True
    except OSError:
        return False


def package(name="samba"):
    """Estado del paquete según dpkg. absent si no está o solo quedan sus ajustes."""
    result = subprocess.run(["/usr/bin/dpkg-query", "-W", "-f", "${db:Status-Status}", name],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    return "absent" if result.returncode or result.stdout in ("not-installed", "config-files") else result.stdout


def account():
    """Comentario de la cuenta, o None si no existe."""
    try:
        return pwd.getpwnam(USER).pw_gecos
    except KeyError:
        return None


def share_folder(path):
    """Deja escribir al grupo en la carpeta principal. No toca su contenido ni su propietario."""
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchown(descriptor, -1, grp.getgrnam(GROUP).gr_gid)
        os.fchmod(descriptor, os.fstat(descriptor).st_mode & 0o7777 | 0o2070)
    finally:
        os.close(descriptor)


def own(descriptor, user):
    entry = pwd.getpwnam(user)
    os.fchown(descriptor, entry.pw_uid, entry.pw_gid)


class Installer:
    def __init__(self, state, run=RUN, root=Path("/"), execute=execute, package=None, account=account,
                 listening=None, ismount=os.path.ismount, share_folder=share_folder,
                 free=lambda: shutil.disk_usage("/").free, sleep=time.sleep, own=own):
        self.state, self.requests, self.root = Path(state) / "app", Path(run), root
        self.app, self.own = SPECS["samba"], own
        self.execute, self.account = execute, account
        self.package = package or (lambda: globals()["package"](self.app.package))
        self.listening = listening or (lambda: globals()["listening"](self.app.port))
        self.ismount, self.share_folder, self.free = ismount, share_folder, free
        self.sleep, self.journal = sleep, self.state / "journal.json"

    def main(self):
        path = self.requests / "request.json"
        try:
            request = json.loads(path.read_text())
        except FileNotFoundError:
            return
        path.unlink()
        self.result = {"job": request["job"], "state": "running", "step": "check",
                       "error": None, "recovery": "not_needed"}
        try:
            self.app = SPECS[request.get("app", "samba")]
            if request["action"] == "repair":
                self._repair()
            elif request["action"] in ACTIONS:
                self._manage(request["action"])
            else:
                self._install(request["password"])
            self.result["state"] = "done"
        except Failure as failure:
            self.result.update(state="failed", error=failure.error, recovery=failure.recovery)
        except Exception as error:
            # SECURITY: el mensaje podría contener argumentos. Solo se registra el tipo.
            print("Instalación fallida:", type(error).__name__, file=sys.stderr)
            self.result.update(state="failed", error="internal", recovery="manual")
        finally:
            store(self.state / "result.json", self.result)
        if self.result["state"] == "done":
            # Después del resultado: un corte entre ambos no debe deshacer lo que terminó bien.
            self.journal.unlink(missing_ok=True)

    def _restoring(self):
        try:
            self._step("restore")
        except OSError:
            pass  # Recuperar es prioritario, aunque el disco lleno impida anotarlo.

    def _step(self, name):
        self.result["step"] = name
        store(self.state / "result.json", self.result)

    def _systemctl(self, *args):
        return self.execute("/usr/bin/systemctl", *args)

    def _install(self, password):
        self._step("check")
        # El de un intento anterior ya se usó. Describe un estado que puede haber cambiado.
        self.journal.unlink(missing_ok=True)
        if status(self.root, self.app.id) == "foreign":
            raise Failure("app_foreign")
        if not self._mounted():
            raise Failure("disk_missing")
        if self.app.id == "samba" and self.account() not in (None, COMMENT):
            raise Failure("account_exists")
        fresh = self.package() != "installed"
        if fresh:
            if self.package() == "absent" and self.listening():
                raise Failure("port_busy")
            if self.free() < FREE:
                raise Failure("no_space")
            self._step("download")
            self._download()
        journal = {"job": self.result["job"], "action": "install",
                   "active": not fresh and self._systemctl("is-active", "--quiet", self.app.service),
                   "fresh": fresh, "files": {name: self._read(name) for name in (self.app.conf, self.app.dropin)}}
        store(self.journal, journal)
        try:
            change = self._change if self.app.id == "samba" else self._change_transmission
            change(password, fresh, journal)
        except Exception as error:
            code = error.error if isinstance(error, Failure) else "internal"
            self._restoring()
            raise Failure(code, self._undo(journal))

    def _download(self):
        """Todavía no cambia la configuración ni instala nada nuevo."""
        if self.package() != "absent":
            # Resto de una instalación interrumpida. Si no basta, apt-get completa lo que falte.
            self.execute(*CONFIGURE)
        # Un repositorio ajeno caído no debe impedirlo: si faltan los paquetes, falla el paso siguiente.
        self.execute(*APT, "update")
        self._fetch(self._with_package(INSTALL))

    def _with_package(self, command):
        return (*command[:-1], self.app.package)

    def _mounted(self):
        return self.ismount(self.root / ROLES[self.app.role][1:])

    def _fetch(self, command):
        if not self.execute(*APT, "--simulate", *command):
            # Puede ser el resto de una operación cortada.
            if not self._complete() or not self.execute(*APT, "--simulate", *command):
                raise Failure("packages_unavailable")
        self._insist("download_failed", "--download-only", *command)

    def _insist(self, error, *command):
        """apt no espera si otra actualización está consultando o descargando."""
        for wait in (10, 30, None):
            if self.execute(*APT, *command):
                return
            if wait:
                self.sleep(wait)
        raise Failure(error)

    def _complete(self):
        """RISK: termina también otros paquetes a medias, como pide dpkg tras un corte. No quita ninguno."""
        self.execute(*CONFIGURE)
        return self.execute(*APT, *FIX)

    def _change(self, password, fresh, journal):
        self._step("install" if fresh else "configure")
        previous = self._read(CONF)
        if previous is not None and not previous.startswith(MARK + "\n"):
            copy, number = PREVIOUS, 0
            while self._read(copy) not in (None, previous):  # No pisa la copia de otro intento.
                number += 1
                copy = f"{PREVIOUS}.{number}"
            self._write(copy, previous)
        # Va antes que el paquete: Debian arranca Samba nada más instalarlo.
        self._write(CONF, CONFIG)
        self._write(DROPIN, DEPENDENCY)
        if fresh:
            if not self.execute(*APT, *INSTALL):
                raise Failure("install_failed")
            self._step("configure")
        # En Debian 12 la papelera va en otro paquete, que samba solo recomienda.
        if not any(self.root.glob(MODULE)) and not self.execute(*APT, *MODULES):
            raise Failure("install_failed")
        # El paquete no debe haber cambiado la configuración.
        if self._read(CONF) != CONFIG or not self.execute("/usr/bin/testparm", "-s", str(self.root / CONF)):
            raise Failure("config_failed")
        if not self.execute("/usr/bin/systemd-sysusers", "-", text=ACCOUNTS) or self.account() != COMMENT:
            raise Failure("account_failed")
        if not self.ismount(self.root / SHARE[1:]):
            raise Failure("disk_missing")
        try:
            self.share_folder(self.root / SHARE[1:])
        except (OSError, KeyError):
            raise Failure("folder_failed")
        journal["password"] = True  # Desde aquí no se puede volver a la anterior.
        store(self.journal, journal)
        # SECURITY: por la entrada estándar. En los argumentos la vería cualquier usuario.
        if not self.execute("/usr/bin/smbpasswd", "-s", "-a", USER, text=f"{password}\n{password}\n"):
            raise Failure("account_failed")
        self._step("start")
        self._systemctl("daemon-reload")
        self._systemctl("disable", "--now", "nmbd.service")  # Sin NetBIOS no hace falta.
        if not self._systemctl("enable", SERVICE) or not self._systemctl("restart", SERVICE):
            raise Failure("start_failed")
        self._verify()

    def _change_transmission(self, password, fresh, journal):
        self._step("install" if fresh else "configure")
        # Va antes que el paquete: Debian lo arranca nada más instalarlo.
        self._write(transmission.DROPIN, transmission.DEPENDENCY)
        if fresh:
            if not self.execute(*APT, *self._with_package(INSTALL)):
                raise Failure("install_failed")
            self._step("configure")
        self._systemctl("daemon-reload")
        # RISK: al detenerse reescribe sus ajustes. Si siguiera en marcha, pisaría los nuevos.
        if not self._systemctl("stop", transmission.SERVICE) or self._systemctl("is-active", "--quiet", transmission.SERVICE):
            raise Failure("stop_failed")
        if not self.execute("/usr/bin/systemd-sysusers", "-", text=transmission.ACCOUNTS):
            raise Failure("account_failed")
        if not self._mounted():
            raise Failure("disk_missing")
        try:
            for name in transmission.FOLDERS:
                folder = self.root / transmission.SHARE[1:] / name
                folder.mkdir(mode=0o755, exist_ok=True)
                self.share_folder(folder)  # No sigue enlaces.
        except (OSError, KeyError):
            raise Failure("folder_failed")
        try:
            content = transmission.settings(self._read(transmission.CONF), password)
        except ValueError:
            raise Failure("config_failed")
        self._write(transmission.CONF, content)
        self._step("start")
        if not self._systemctl("enable", transmission.SERVICE) or not self._systemctl("restart", transmission.SERVICE):
            raise Failure("start_failed")
        self._verify()

    def _undo(self, journal):
        """restored si queda como antes, repeat si los paquetes se quedan con Samba detenido y
        password si Samba sigue en marcha, quizá ya con la contraseña nueva."""
        try:
            present = self.package() != "absent"
            service = self.app.service
            if present and not journal["active"]:
                # Se conserva la configuración propia: identifica la instalación para repetirla.
                self._systemctl("disable", "--now", service)
                return "manual" if self._systemctl("is-active", "--quiet", service) else "repeat"
            if present and self.app.id == "transmission":
                self._systemctl("stop", service)  # Antes de restaurar: al detenerse reescribe.
            for name, content in journal["files"].items():
                if content is None:
                    (self.root / name).unlink(missing_ok=True)
                else:
                    self._write(name, content)
            self._systemctl("daemon-reload")
            if not present:
                return "restored"
            if not self._systemctl("restart", service) or not self.listening():
                return "manual"
            return "password" if journal.get("password") else "restored"
        except (OSError, subprocess.SubprocessError):
            return "manual"

    def _manage(self, action):
        self._step("check")
        self.journal.unlink(missing_ok=True)
        current = status(self.root, self.app.id)
        if current != "managed":
            raise Failure("app_absent" if current == "absent" else "app_foreign")
        if action == "start" and not self._mounted():
            raise Failure("disk_missing")
        if action == "update":
            if self.free() < FREE:
                raise Failure("no_space")
            self._step("download")
            # Sin índices nuevos diría que está al día sin saberlo.
            self._insist("update_unavailable", "-o", "APT::Update::Error-Mode=any", "update")
            self._fetch(self._with_package(UPGRADE))
        # Comprueba las dependencias sin cambiar nada: no se arrastra a otros programas.
        if action == "remove" and not self.execute("/usr/bin/dpkg", "--simulate", "--remove", self.app.package):
            raise Failure("remove_blocked")
        journal = {"job": self.result["job"], "action": action,
                   "active": self._systemctl("is-active", "--quiet", self.app.service)}
        store(self.journal, journal)
        try:
            {"start": self._start, "stop": self._stop, "update": self._update, "remove": self._remove}[action](journal)
        except Exception as error:
            code = error.error if isinstance(error, Failure) else "internal"
            self._restoring()
            whole = action != "update" or self._complete()
            raise Failure(code, self._settle(journal) if whole else "manual")

    def _start(self, journal):
        self._step("start")
        if not self._systemctl("enable", self.app.service) or not self._systemctl("start", self.app.service):
            raise Failure("start_failed")
        self._verify()

    def _verify(self):
        self._step("verify")
        # Transmission avisa antes de atender su puerto.
        for _ in range(15 if self.app.id == "transmission" else 0):
            if self.listening():
                break
            self.sleep(2)
        if not self._systemctl("is-active", "--quiet", self.app.service) or not self.listening():
            raise Failure("start_failed")

    def _stop(self, journal):
        """También lo deshabilita: si no, volvería al reiniciar o al montar el disco."""
        self._step("stop")
        service = self.app.service
        if not self._systemctl("disable", "--now", service) or self._systemctl("is-active", "--quiet", service):
            raise Failure("stop_failed")

    def _update(self, journal):
        self._step("update")
        # Transmission reescribe sus ajustes al reiniciarse: solo se protege la configuración de Samba.
        previous = self._read(CONF) if self.app.id == "samba" else None
        done = self.execute(*APT, *self._with_package(UPGRADE))
        if previous is not None and self._read(CONF) != previous:
            self._write(CONF, previous)
        if not done:
            raise Failure("update_failed")
        self._systemctl("daemon-reload")
        if journal["active"]:
            if not self._systemctl("restart", self.app.service):
                raise Failure("start_failed")
            self._verify()
        else:
            self._systemctl("stop", self.app.service)  # El paquete puede arrancarlo al actualizarse.

    def _remove(self, journal):
        self._stop(journal)
        self._step("remove")
        if not self.execute(*APT, *self._with_package(REMOVE)) or self.package() == "installed":
            raise Failure("remove_failed")
        self._systemctl("daemon-reload")

    def _settle(self, journal):
        """Tras un fallo: running si sigue en marcha, repeat si queda detenido."""
        service = self.app.service
        try:
            if journal["active"] and journal["action"] in ("start", "update"):
                for _ in range(18):  # Al arrancar el equipo, el disco puede tardar en montarse.
                    if self._mounted():
                        return "running" if self._systemctl("start", service) and self.listening() else "manual"
                    self.sleep(5)
                return "disk"  # Sigue habilitado: vuelve al montar el disco.
            if journal["action"] == "update":
                self._systemctl("stop", service)  # Sigue habilitado si lo estaba.
            else:
                self._systemctl("disable", "--now", service)
            return "manual" if self._systemctl("is-active", "--quiet", service) else "repeat"
        except (OSError, subprocess.SubprocessError):
            return "manual"

    def _repair(self):
        self._restoring()
        try:
            journal = json.loads(self.journal.read_text())
        except FileNotFoundError:
            journal = {}
        # Se guarda antes del primer cambio. El de otro trabajo describe un estado anterior.
        if journal.get("job") != self.result["job"]:
            raise Failure("interrupted")
        action, whole = journal["action"], True
        if action == "remove":
            self.execute(*CONFIGURE)
            if self.package() not in ("installed", "absent"):
                self.execute(*APT, *self._with_package(REMOVE))  # Se cortó mientras borraba los archivos.
            if self.package() == "absent":
                self._systemctl("daemon-reload")
                return
        elif action == "update":
            whole = self._complete()
            if self.package() != "installed":  # Se cortó al desempaquetarlo. La versión nueva está descargada.
                whole = self.execute(*APT, *self._with_package(INSTALL))
        elif journal.get("fresh"):
            self.execute(*CONFIGURE)
        recovery = self._undo(journal) if action == "install" else self._settle(journal)
        if not whole:
            recovery = "manual"
        self.journal.unlink()
        raise Failure("interrupted", recovery)

    def _read(self, name):
        """Conserva cualquier contenido, también el que no sea UTF-8 o use saltos de Windows."""
        # SECURITY: la cuenta de Transmission puede escribir en la carpeta de sus ajustes. Un enlace
        # haría que root copiara ahí cualquier archivo del sistema.
        flags = os.O_NOFOLLOW if name == transmission.CONF else 0
        try:
            with open(self.root / name, encoding="utf-8", errors="surrogateescape", newline="",
                      opener=lambda path, mode: os.open(path, mode | flags)) as stream:
                return stream.read()
        except FileNotFoundError:
            return None

    def _write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".confitura-", dir=path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", errors="surrogateescape", newline="") as stream:
                stream.write(content)
                if name == transmission.CONF:  # Lleva el resumen de la contraseña.
                    self.own(stream.fileno(), transmission.ACCOUNT)
                    os.fchmod(stream.fileno(), 0o600)
                else:
                    os.fchmod(stream.fileno(), 0o644)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except BaseException:
            os.unlink(temporary)
            raise


# Textos para la terminal. El panel tiene los suyos en panel.js.
def errors(app="samba"):
    name, spec = APPS[app], SPECS[app]
    return {
        "plan_changed": f"El disco o {name} han cambiado desde la vista previa. Vuelve a empezar.",
        "app_foreign": f"{name} ya está instalado por otro medio. Confitura no lo modifica.",
        "disk_missing": f"El disco de {NAMES[spec.role]} no está montado.",
        "account_exists": f"Ya existe en el equipo un usuario llamado {USER} que no es de Confitura.",
        "port_busy": f"Otro programa usa ya el puerto {spec.port}.",
        "no_space": "No hay espacio suficiente en el disco del sistema. Hacen falta 300 MB.",
        "packages_unavailable": f"No se encuentran los paquetes de {name} o entran en conflicto con otros instalados. "
                                "Revisa la conexión a Internet.",
        "download_failed": "No se han podido descargar los paquetes. Revisa la conexión a Internet. "
                           "Si el equipo se está actualizando, espera a que termine.",
        "install_failed": "La instalación de los paquetes no ha terminado.",
        "config_failed": f"La configuración de {name} no es la esperada.",
        "account_failed": "No se ha podido preparar la cuenta.",
        "folder_failed": f"No se ha podido preparar la carpeta {NAMES[spec.role]}.",
        "start_failed": f"{name} no arranca. Revisa sudo journalctl -u {spec.service} -n 50",
        "save_failed": "No se ha podido guardar la petición.",
        "app_absent": f"{name} no está instalado.",
        "stop_failed": f"{name} no se detiene.",
        "update_unavailable": "No se han podido consultar las actualizaciones. Revisa la conexión a Internet. "
                              "Si el equipo se está actualizando, espera a que termine.",
        "update_failed": "La actualización de los paquetes no ha terminado.",
        "remove_blocked": f"Otro programa instalado necesita {name}. Desinstálalo antes.",
        "remove_failed": "No se ha podido desinstalar.",
    }


def recoveries(app="samba"):
    name, disk = APPS[app], NAMES[SPECS[app].role]
    return {"repeat": f"{name} ha quedado detenido. Puedes repetir la operación.",
            "running": f"{name} sigue en marcha.",
            "disk": f"{name} volverá a arrancar cuando se monte el disco de {disk}.",
            "password": f"{name} sigue en marcha, pero la contraseña puede ser ya la nueva. Repite el cambio."}


ERRORS, RECOVERY = errors(), recoveries()


if __name__ == "__main__":
    os.environ.update(ENVIRONMENT)
    Installer(sys.argv[1]).main()
