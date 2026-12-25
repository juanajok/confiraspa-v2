"""Nombre del equipo y zona horaria. Los cambian systemd-hostnamed y systemd-timedated.

Diseño en docs/ejecutor.md.
"""

import os
import re
import tempfile
from pathlib import Path

from .apply import command
from .jobs import Failure, Operation

STEPS = ("check", "zone", "hosts", "name", "verify", "restore")
NAME = re.compile(r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
LOOPBACK = "127.0.1.1"  # Debian asocia aquí el nombre del equipo.
ERRORS = {
    "zone_failed": "No se ha podido cambiar la zona horaria.",
    "hosts_failed": "No se ha podido cambiar /etc/hosts.",
    "name_failed": "No se ha podido cambiar el nombre.",
}
RECOVERY = {"manual": "Los ajustes pueden haber quedado a medias. Repite el cambio."}


def valid_name(name):
    return (isinstance(name, str) and bool(NAME.fullmatch(name)) and not name.isdigit()
            and name.lower() != "localhost")


def zones(root=Path("/")):
    """Zonas de tzdata con su nombre actual, ordenadas."""
    try:
        lines = (root / "usr/share/zoneinfo/zone.tab").read_text().splitlines()
    except OSError:
        lines = []
    return sorted({"Etc/UTC", *(line.split("\t")[2] for line in lines if line and not line.startswith("#"))})


def current(root=Path("/")):
    """Ajustes guardados. None en lo que no se pueda leer."""
    try:
        name = (root / "etc/hostname").read_text().strip() or None
    except OSError:
        name = None
    try:
        zone = os.readlink(root / "etc/localtime").partition("zoneinfo/")[2] or None
    except FileNotFoundError:
        zone = "UTC"  # Así lo deja systemd con esa zona.
    except OSError:
        zone = None
    return {"hostname": name, "timezone": zone}


def describe(root=Path("/")):
    now = current(root)
    # Una zona antigua o UTC no figura en la lista. Se conserva mientras no se cambie.
    return {**now, "zones": sorted({*zones(root), *filter(None, [now["timezone"]])})}


def render(text, name, old=None):
    """/etc/hosts con el nombre nuevo. Conserva los alias y el resto de líneas."""
    lines, found = text.splitlines(), None
    for index, line in enumerate(lines):
        entry, mark, comment = line.partition("#")
        address, *names = entry.split() or [""]
        if address != LOOPBACK:
            continue
        if name in names:
            return text
        if found is None:
            found = index
            # También el nombre completo, como servidor.casa.lan.
            names = [name + item[len(old):] if old and (item + ".").startswith(old + ".") else item for item in names]
            names = names if name in names else [name, *names]
            changed = f"{LOOPBACK}\t{' '.join(names)}" + (" " + mark + comment if mark else "")
    if found is None:
        lines.append(f"{LOOPBACK}\t{name}")
    else:
        lines[found] = changed
    return "\n".join(lines) + "\n"


class Settings:
    def __init__(self, state, command=command, root=Path("/")):
        self.state = Path(state) / "settings"
        self.command, self.root = command, root
        self.hosts = root / "etc/hosts"

    def operation(self):
        return Operation(STEPS, self.parse, self.run, self.recover)

    def parse(self, args):
        if set(args) != {"hostname", "timezone"} or not valid_name(args["hostname"]):
            raise ValueError
        if args["timezone"] not in describe(self.root)["zones"]:
            raise ValueError
        return dict(args), dict(args)

    def run(self, params, step, job):
        step("check")
        before = current(self.root)
        try:
            text = self.hosts.read_text() if self.hosts.exists() else ""
        except (OSError, UnicodeError):
            raise Failure("hosts_failed")
        try:
            self._apply(params, render(text, params["hostname"], before["hostname"]), text, step)
        except Failure as error:
            step("restore")
            raise Failure(error.error, "restored" if self._restore(before, text) else "manual")

    def _apply(self, params, changed, text, step):
        step("zone")
        if not self._zone(params["timezone"]):
            raise Failure("zone_failed")
        # Antes que el nombre: así el equipo siempre puede resolver el suyo.
        step("hosts")
        if changed != text:
            try:
                self.state.mkdir(mode=0o700, exist_ok=True)
                (self.state / "hosts").write_text(text)
                self._write(changed)
            except OSError:
                raise Failure("hosts_failed")
        step("name")
        if not self._name(params["hostname"]):
            raise Failure("name_failed")
        step("verify")
        if current(self.root) != params:
            raise Failure("name_failed")
        # Anuncia el nombre nuevo en la red. Es opcional y puede no estar instalado.
        self.command("/usr/bin/systemctl", "try-restart", "avahi-daemon.service")

    def _zone(self, zone):
        return current(self.root)["timezone"] == zone or self.command("/usr/bin/timedatectl", "set-timezone", zone)

    def _name(self, name):
        # Se repite aunque ya esté guardado: tras un corte puede faltar el del núcleo.
        return self.command("/usr/bin/hostnamectl", "set-hostname", name)

    def _write(self, text):
        """Sustituye /etc/hosts de una vez. Todos los programas deben poder leerlo."""
        descriptor, temporary = tempfile.mkstemp(prefix=".hosts.confitura-", dir=self.hosts.parent)
        try:
            with os.fdopen(descriptor, "w") as stream:
                stream.write(text)
                os.fchmod(stream.fileno(), 0o644)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.hosts)
        except BaseException:
            os.unlink(temporary)
            raise

    def _restore(self, before, text):
        try:
            if text and self.hosts.read_text() != text:
                self._write(text)
        except OSError:
            return False
        done = [self._zone(before["timezone"])] if before["timezone"] else []
        if before["hostname"]:
            done.append(self._name(before["hostname"]))
        return all(done)

    def recover(self, job):
        """Repetirlo no tiene efectos añadidos: un cambio cortado se termina."""
        for temporary in self.hosts.parent.glob(".hosts.confitura-*"):
            temporary.unlink()
        try:
            self.run(job["summary"], lambda name: None, job["id"])
        except Failure as error:
            return "failed", error.error, "manual"  # El estado anterior ya estaba a medias.
        return "succeeded", None, "not_needed"
