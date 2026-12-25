"""Aplicación de montajes con un systemd simulado. No monta nada ni necesita root."""
import io
import json
import re
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from confitura import __main__ as terminal
from confitura.apply import ERRORS, KEEP, RECOVERY, STEPS, Storage, unit
from confitura.jobs import Failure
from confitura.mounts import BEGIN, BINDS, ROLES, SHARED, assigned, plan, read

ONE = "11111111-1111-4111-8111-111111111111"
TWO = "22222222-2222-4222-8222-222222222222"
LIBRARY, DOWNLOADS = "/media/Biblioteca", "/media/Descargas"
PATHS = [SHARED, *ROLES.values()]
OTHER = "PARTUUID=root / ext4 defaults 0 1\n//nas/x /mnt/x cifs password=secreto 0 0\n"


class Crash(BaseException):
    """Corte de luz: no pasa por ningún except Exception."""


class Machine:
    """Discos, fstab y systemd simulados."""

    def __init__(self, base):
        self.fstab, self.base = base / "etc/fstab", base
        self.fstab.parent.mkdir()
        (base / "media").mkdir()
        (base / "srv").mkdir()
        self.shared = base / SHARED[1:]
        self.files = {ONE: set(), TWO: set()}  # Carpetas en la raíz de cada volumen.
        self.fstab.write_text(OTHER)
        self.active = {}
        self.busy, self.broken, self.calls, self.protected = set(), set(), [], set()
        self.crash_at = self.on_call = None
        self.connected = {ONE: "sda", TWO: "sdb"}
        self.options = {"rw", "nosuid", "nodev"}

    def inventory(self):
        return [{"id": "serial:" + name, "protected": False, "volumes": [{
            "name": name + "1", "type": "part", "partuuid": None, "uuid": uuid, "label": None,
            "filesystem": "ext4", "mounts": [p for p, u in self.active.items() if u == uuid]}]}
            for uuid, name in self.connected.items()]

    def mounted(self):
        text = self.fstab.read_text()
        return {"/": ("/", {"rw"}), **{
            path: ("/" + Path(path).name if f"{BINDS.get(path)} {path} " in text else "/", self.options)
            for path in self.active}}

    def off(self, path):
        """Desmonta. Al quitar el volumen compartido su contenido deja de verse."""
        if path == SHARED and path in self.active:
            self.files[self.active[path]] = {item.name for item in self.shared.iterdir()}
            shutil.rmtree(self.shared)
            self.shared.mkdir()
        self.active.pop(path, None)

    def reboot(self):
        for path in reversed(PATHS):
            self.off(path)
        for path in PATHS:
            self.command("/usr/bin/systemctl", "start", unit(path))

    def command(self, *args, timeout=None):
        self.calls.append(args)
        if self.on_call:
            self.on_call(args)
        if self.crash_at is not None and len(self.calls) > self.crash_at:
            raise Crash
        if args[0] == "/usr/bin/chattr":
            self.protected.add(args[2])
            return True
        if args[1] == "daemon-reload":
            return True
        path = next(p for p in PATHS if unit(p) == args[2])
        if args[1] == "stop":
            if path in self.busy or path == SHARED and self.bound():
                return False
            self.off(path)
            return True
        if path in self.active:
            return True
        if path not in self.broken and re.search(f"^{BINDS.get(path)} {path} none bind,", self.fstab.read_text(), re.M):
            if SHARED not in self.active or not (self.base / BINDS[path][1:]).is_dir():
                return False
            self.active[path] = self.active[SHARED]
            return True
        match = re.search(f"^UUID=(\\S+) {path} ", self.fstab.read_text(), re.M)
        if not match or path in self.broken or match[1] not in self.connected:
            return False
        self.active[path] = match[1]
        if path == SHARED:
            for name in self.files[match[1]]:
                (self.shared / name).mkdir()
        return True

    def bound(self):
        """Rutas de /media que usan ahora el volumen compartido."""
        return [p for p in BINDS if SHARED in self.active and self.active.get(p) == self.active[SHARED]]


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.reset()

    def reset(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.machine = Machine(self.dir)
        self.steps, self.jobs = [], 0
        self.storage = self.new_storage()

    def new_storage(self):
        m = self.machine
        return Storage(self.dir, m.fstab, m.base, m.command, m.mounted, m.inventory)

    def params(self, **roles):
        roles = {role: {"uuid": uuid, "disk": "serial:" + {ONE: "sda", TWO: "sdb"}[uuid]}
                 for role, uuid in roles.items()}
        preview = plan(roles, self.machine.inventory(), self.machine.fstab, self.machine.base)
        self.assertEqual(preview["errors"], [])
        return self.storage.parse({"roles": roles, "plan_id": preview["plan_id"]})[0]

    def apply(self, params=None, **roles):
        self.jobs += 1
        self.steps = []
        self.storage.run(params or self.params(**roles), self.steps.append, f"job{self.jobs}")

    def assertFails(self, error, recovery, params=None, **roles):
        with self.assertRaises(Failure) as caught:
            self.apply(params, **roles)
        self.assertEqual((caught.exception.error, caught.exception.recovery), (error, recovery))
        self.assertIn(error, ERRORS)
        self.assertEqual(list(self.machine.fstab.parent.iterdir()), [self.machine.fstab])

    def test_apply_change_and_remove(self):
        m = self.machine
        self.apply(library=ONE)
        self.assertEqual(m.active, {LIBRARY: ONE})
        self.assertTrue(m.fstab.read_text().startswith(OTHER + BEGIN))
        self.assertIn(str(self.dir / LIBRARY[1:]), m.protected)
        self.assertEqual(self.steps, ["check", "save", "protect", "write", "mount", "verify"])
        self.assertEqual(assigned(m.inventory(), m.fstab), {"library": {"uuid": ONE, "disk": "serial:sda"}})
        copy = self.dir / "storage/job1.fstab"
        self.assertEqual((copy.read_text(), copy.stat().st_mode & 0o777), (OTHER, 0o600))
        # Repetir no escribe ni monta.
        before, calls = m.fstab.stat().st_ino, len(m.calls)
        self.apply(library=ONE)
        self.assertEqual((m.fstab.stat().st_ino, len(m.calls), self.steps), (before, calls, ["check"]))
        # Intercambio y cambio de volumen en la misma ruta.
        self.apply(downloads=ONE, library=TWO)
        self.assertEqual(m.active, {LIBRARY: TWO, DOWNLOADS: ONE})
        self.apply(downloads=TWO, library=ONE)
        self.assertEqual(m.active, {LIBRARY: ONE, DOWNLOADS: TWO})
        # Un disco configurado que faltaba se monta sin cambiar fstab.
        del m.active[LIBRARY]
        self.apply(downloads=TWO, library=ONE)
        self.assertEqual(m.active, {LIBRARY: ONE, DOWNLOADS: TWO})
        self.assertNotIn("write", self.steps)
        self.apply()
        self.assertEqual((m.active, m.fstab.read_text()), ({}, OTHER))
        self.assertTrue((self.dir / LIBRARY[1:]).is_dir())
        self.assertLessEqual(set(self.steps), set(STEPS))

    def test_mode_and_line_endings_are_kept(self):
        original = "# comentario\r\nPARTUUID=root / ext4 defaults 0 1"
        self.machine.fstab.write_bytes(original.encode())
        self.machine.fstab.chmod(0o640)
        self.apply(library=ONE)
        self.assertTrue(read(self.machine.fstab).startswith(original + "\n" + BEGIN))
        self.assertEqual(self.machine.fstab.stat().st_mode & 0o777, 0o640)

    def test_plan_changed(self):
        params = self.params(library=ONE)
        self.machine.connected = {ONE: "sdc"}
        self.assertFails("plan_changed", "not_needed", params)
        self.machine.connected = {ONE: "sda"}
        self.machine.fstab.write_text(OTHER + f"/dev/x {LIBRARY} ext4 defaults 0 2\n")
        self.assertFails("plan_changed", "not_needed", params)
        self.assertEqual(self.machine.calls, [])

    def test_failures_restore(self):
        m = self.machine
        self.apply(library=ONE)
        previous = m.fstab.read_text()

        def unchanged():
            self.assertEqual((m.fstab.read_text(), m.active), (previous, {LIBRARY: ONE}))

        m.busy = {LIBRARY}
        self.assertFails("disk_busy", "restored", downloads=ONE)
        unchanged()
        m.busy, m.broken = set(), {DOWNLOADS}
        self.assertFails("mount_failed", "restored", downloads=ONE)
        unchanged()
        m.broken = set()
        params = self.params(library=ONE, downloads=TWO)
        m.on_call = lambda args: setattr(m, "options", {"rw"} if args[1] == "start" else m.options)
        self.assertFails("verify_failed", "restored", params)
        m.on_call, m.options = None, {"rw", "nosuid", "nodev"}
        unchanged()
        params = self.params(library=ONE, downloads=TWO)
        with patch.object(self.storage, "_write", side_effect=RuntimeError("secreto")):
            self.assertFails("internal", "restored", params)
        unchanged()
        with patch("confitura.apply.os.open", side_effect=OSError):
            self.assertFails("save_failed", "not_needed", params)
        unchanged()

    def test_shared_volume(self):
        m = self.machine
        self.apply(library=ONE, downloads=ONE)
        everything = {SHARED: ONE, LIBRARY: ONE, DOWNLOADS: ONE}
        self.assertEqual(m.active, everything)
        self.assertEqual({p.name for p in m.shared.iterdir()}, {"Biblioteca", "Descargas"})
        self.assertLessEqual({str(self.dir / p[1:]) for p in everything}, m.protected)
        choice = {"uuid": ONE, "disk": "serial:sda"}
        self.assertEqual(assigned(m.inventory(), m.fstab), {"library": choice, "downloads": choice})
        calls = len(m.calls)
        self.apply(library=ONE, downloads=ONE)
        self.assertEqual(len(m.calls), calls)
        # Los archivos sueltos posteriores no impiden otros cambios.
        (m.shared / "Fotos").mkdir()
        self.apply(library=ONE, downloads=ONE, backup=TWO)
        self.assertEqual(m.active, {**everything, ROLES["backup"]: TWO})
        self.apply(library=ONE, downloads=ONE)
        # Quitar una función conserva la carpeta de la otra.
        self.apply(library=ONE)
        self.assertEqual(m.active, {SHARED: ONE, LIBRARY: ONE})
        self.apply(library=ONE, downloads=TWO)
        self.assertEqual(m.active, {SHARED: ONE, LIBRARY: ONE, DOWNLOADS: TWO})
        self.apply(library=ONE, downloads=ONE)
        self.assertEqual(m.active, everything)
        # Las líneas de /media no cambian con el disco, pero hay que volver a montarlas.
        self.apply(library=TWO, downloads=TWO)
        self.assertEqual(m.active, dict.fromkeys(everything, TWO))
        self.apply()
        self.assertEqual((m.active, m.fstab.read_text()), ({}, OTHER))
        self.assertEqual(m.files, {ONE: {"Biblioteca", "Descargas", "Fotos"}, TWO: {"Biblioteca", "Descargas"}})

    def test_shared_failures(self):
        m = self.machine
        self.apply(library=ONE)
        previous = m.fstab.read_text()

        def unchanged():
            self.assertEqual((m.fstab.read_text(), m.active), (previous, {LIBRARY: ONE}))

        m.files[ONE] = {"Peliculas"}
        self.assertFails("volume_has_files", "restored", library=ONE, downloads=ONE)
        unchanged()
        m.files[ONE] = {"lost+found"}
        m.broken = {DOWNLOADS}
        self.assertFails("mount_failed", "restored", library=ONE, downloads=ONE)
        unchanged()
        m.broken = set()
        # Un enlace en el disco no puede llevar el montaje a otra carpeta.
        m.on_call = lambda args: args[2:] == (unit(LIBRARY),) and m.shared.exists() and \
            args[1] == "start" and SHARED in m.active and self.swap(m.shared / "Descargas")
        self.assertFails("volume_folder_failed", "restored", library=ONE, downloads=ONE)
        m.on_call = None
        unchanged()
        m.files[ONE] = set()
        self.apply(library=ONE, downloads=ONE)
        previous, active = m.fstab.read_text(), dict(m.active)
        for busy in PATHS[:3]:
            m.busy = {busy}
            self.assertFails("disk_busy", "restored", library=TWO, downloads=TWO)
            self.assertEqual((m.fstab.read_text(), m.active), (previous, active))

    @staticmethod
    def swap(folder):
        if folder.is_dir() and not folder.is_symlink():
            folder.rmdir()
        if not folder.is_symlink():
            folder.symlink_to("/etc")

    def test_manual_edit_is_respected(self):
        m = self.machine
        edited = OTHER + "# editado\n"
        params = self.params(library=ONE)
        m.on_call = lambda args: args[0].endswith("chattr") and m.fstab.write_text(edited)
        self.assertFails("fstab_changed", "manual", params)
        self.assertEqual(m.fstab.read_text(), edited)
        m.fstab.write_text(OTHER)
        params = self.params(library=ONE)
        m.broken = {LIBRARY}
        m.on_call = lambda args: args[1] == "start" and m.fstab.write_text(edited)
        self.assertFails("mount_failed", "manual", params)
        self.assertEqual(m.fstab.read_text(), edited)

    def test_unsafe_targets(self):
        m = self.machine
        self.apply(library=ONE)
        params = self.params(library=TWO)
        # Al desmontar aparecen archivos que estaban ocultos en la SD.
        (self.dir / LIBRARY[1:] / "oculto").touch()
        self.assertFails("folder_not_empty", "restored", params)
        self.assertEqual(m.active, {LIBRARY: ONE})
        (self.dir / LIBRARY[1:] / "oculto").unlink()
        self.apply()
        real = m.fstab.rename(self.dir / "real")
        m.fstab.symlink_to(real)
        self.assertFails("fstab_unusual", "restored", library=ONE)
        self.assertTrue(m.fstab.is_symlink())

    def test_interruptions(self):
        self.interrupt({"library": ONE}, {LIBRARY: ONE},
                       {"library": TWO, "downloads": ONE}, {LIBRARY: TWO, DOWNLOADS: ONE})

    def test_shared_interruptions(self):
        both = {SHARED: ONE, LIBRARY: ONE, DOWNLOADS: ONE}
        roles = {"library": ONE, "downloads": ONE}
        self.interrupt({"library": ONE}, {LIBRARY: ONE}, roles, both)
        self.interrupt(roles, both, dict.fromkeys(roles, TWO), dict.fromkeys(both, TWO))

    def interrupt(self, old, old_active, new, new_active):
        """Corta en cada paso y en cada orden. Queda todo como antes o todo aplicado."""
        points = [("step", name) for name in STEPS[:-1]] + [("command", n) for n in range(14)]
        outcomes = set()
        for kind, point in points:
            for reboot in (False, True):
                with self.subTest(kind=kind, point=point, reboot=reboot):
                    self.reset()
                    m = self.machine
                    self.apply(**old)
                    before = m.fstab.read_text()
                    params = self.params(**new)
                    seen = []

                    def step(name):
                        seen.append(name)
                        if (kind, point) == ("step", name):
                            raise Crash

                    if kind == "command":
                        m.crash_at = len(m.calls) + point
                    try:
                        self.storage.run(params, step, "cortado")
                    except Crash:
                        pass
                    m.crash_at = None
                    if reboot:  # systemd monta al arrancar lo que diga fstab.
                        m.reboot()
                    (m.fstab.parent / ".fstab.confitura-resto").touch()
                    result = self.new_storage().recover({"id": "cortado", "step": seen[-1]})
                    if result[0] == "succeeded":
                        self.assertEqual(m.active, new_active)
                        self.assertNotEqual(m.fstab.read_text(), before)
                    else:
                        self.assertEqual(result[:2], ("failed", "interrupted"))
                        self.assertIn(result[2], ("not_needed", "restored"))
                        self.assertEqual((m.active, m.fstab.read_text()), (old_active, before))
                    outcomes.add((result[0], result[2]))
        self.assertEqual(outcomes, {("succeeded", "not_needed"), ("failed", "not_needed"), ("failed", "restored")})

    def test_interrupted_with_disk_gone_or_file_edited(self):
        for edited in (False, True):
            self.reset()
            m = self.machine
            m.on_call = lambda args: args[1] == "daemon-reload" and self.crash()
            with self.assertRaises(Crash):
                self.apply(library=ONE)
            m.on_call = None
            m.connected = {}
            if edited:
                m.fstab.write_text(OTHER + "# editado\n")
            result = self.storage.recover({"id": "job1", "step": "mount"})
            self.assertEqual(result, ("failed", "interrupted", "manual" if edited else "restored"))
            self.assertEqual(m.fstab.read_text(), OTHER + ("# editado\n" if edited else ""))

    @staticmethod
    def crash():
        raise Crash

    def test_copies_are_limited(self):
        for number in range(KEEP + 3):
            self.apply(**({} if number % 2 else {"library": ONE}))
        names = sorted(path.suffix for path in (self.dir / "storage").iterdir())
        self.assertEqual(names, [".fstab"] * KEEP + [".json"] * KEEP)

    def test_parse(self):
        roles = {"library": {"uuid": ONE, "disk": "serial:sda"}}
        params, summary = self.storage.parse({"roles": roles, "plan_id": "a" * 64})
        self.assertEqual(params["roles"], roles)
        self.assertEqual(summary["mounts"], [{"role": "library", "path": LIBRARY, "uuid": ONE}])
        for bad in ({}, {"roles": roles}, {"roles": roles, "plan_id": "x"}, {"roles": roles, "plan_id": None},
                    {"roles": {"root": {}}, "plan_id": "a" * 64}, {"roles": roles, "plan_id": "a" * 64, "path": "/"}):
            with self.assertRaises(ValueError):
                self.storage.parse(bad)

    def test_units_and_texts(self):
        for path in PATHS:
            self.assertRegex(path, r"^(/[A-Za-z]+)+$")
        self.assertEqual(unit(LIBRARY), "media-Biblioteca.mount")
        panel = (Path(__file__).parents[1] / "web/panel.js").read_text()
        for code in [*ERRORS, *RECOVERY, *STEPS]:
            if code != "internal":
                self.assertRegex(panel, rf"\b{code}: '")

    def test_terminal(self):
        m = self.machine
        requests = []

        def call(op, args=None, request_id=None):
            if op == "job.list":
                return {"jobs": []}
            requests.append(args)
            params, _ = self.storage.parse(args)
            job = {"id": "x", "state": "succeeded", "error": None, "recovery": "not_needed"}
            try:
                self.apply(params)
            except Failure as error:
                job.update(state="failed", error=error.error, recovery=error.recovery)
            return {"job": job}

        def run(*arguments, reply="s"):
            output, errors = io.StringIO(), io.StringIO()
            with patch.multiple(terminal, call=call, inventory=m.inventory,
                                assigned=lambda disks: assigned(disks, m.fstab),
                                plan=lambda roles, disks, busy: plan(roles, disks, m.fstab, m.base, busy)), \
                    patch("builtins.input", return_value=reply), \
                    redirect_stdout(output), redirect_stderr(errors):
                code = terminal.main(["montajes", *arguments])
            return code, output.getvalue() + errors.getvalue()

        self.assertIn(ONE, run()[1])
        self.assertIn("No se ha cambiado", run("--biblioteca", ONE, reply="")[1])
        self.assertEqual(requests, [])
        self.assertEqual(run("--biblioteca", ONE)[0], 0)
        self.assertEqual(run("--descargas", TWO)[0], 0)
        self.assertEqual(m.active, {LIBRARY: ONE, DOWNLOADS: TWO})
        self.assertIn("Sin cambios", run("--biblioteca", ONE)[1])
        self.assertEqual(run("--quitar", "descargas")[0], 0)
        self.assertEqual(m.active, {LIBRARY: ONE})
        self.assertEqual(run("--copias", ONE)[0], 1)
        self.assertEqual(run("--descargas", ONE)[0], 0)
        self.assertIn("comparten", run()[1])
        self.assertEqual(run("--quitar", "descargas", "--quitar", "biblioteca")[0], 0)
        self.assertEqual(run("--biblioteca", ONE)[0], 0)
        m.busy = {LIBRARY}
        code, text = run("--quitar", "biblioteca")
        self.assertEqual(code, 1)
        self.assertIn("en uso", text)
        self.assertNotIn("secreto", text + json.dumps(requests))
        m.busy, m.connected = set(), {TWO: "sdb"}
        self.assertIn("no conectado", run()[1])
        self.assertEqual(run("--descargas", TWO)[0], 1)


if __name__ == "__main__":
    unittest.main()
