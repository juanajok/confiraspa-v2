"""Copias con rsync de verdad en carpetas temporales. systemd y los discos se simulan."""
import io
import json
import os
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from confitura import __main__ as terminal
from confitura import backup
from confitura.mounts import TRASH
from confitura.apply import ERRORS as COMMON, RECOVERY
from confitura.backup import ERRORS, FOLDER, KEEP, LATE, STAMP, TIMER, UNIT, Backup, Copier, execute, listing, problem
from confitura.executor import Executor, Rejected
from confitura.jobs import Failure

START = 1_800_000_000


class Crash(BaseException):
    """Corte de luz: no pasa por ningún except Exception."""


@unittest.skipUnless(shutil.which("rsync"), "Hace falta rsync")
class BackupTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.state = self.base / "state"
        self.library = self.base / "media/Biblioteca"
        self.folder = self.base / FOLDER[1:]
        self.library.mkdir(parents=True)
        self.folder.parent.mkdir()
        self.state.mkdir()
        self.devices = {"Biblioteca": 1, "Backup": 2}
        self.now = START
        self.calls, self.steps = [], []
        self.jobs = 0
        self.systemd = True
        self.before = None
        self.margin = 0
        self.execute = execute
        self.backup = Backup(self.state, self.base, self.command, self.device, lambda: self.now)
        (self.library / "Series").mkdir()
        (self.library / "Series/uno.mkv").write_text("uno")
        (self.library / "dos\nlíneas.txt").write_text("dos")
        os.symlink("/etc/passwd", self.library / "enlace")

    def device(self, path):
        os.stat(path)
        return self.devices.get(path.name, 0)

    def copier(self):
        return Copier(self.state, self.base, lambda *args, **options: self.execute(*args, **options),
                      self.device, lambda: self.now, self.margin)

    def command(self, *args, timeout=None):
        self.calls.append(args)
        if args[1:] == ("start", UNIT):
            if self.before:
                self.before()
            with redirect_stderr(io.StringIO()):
                self.copier().main()
        return self.systemd

    def run_copy(self):
        self.jobs += 1
        self.now += 86400
        self.backup.run({}, self.steps.append, f"job{self.jobs}")
        return listing(self.folder)[0]["id"]

    def assertFails(self, error, recovery, action):
        with self.assertRaises(Failure) as caught:
            action()
        self.assertEqual((caught.exception.error, caught.exception.recovery), (error, recovery))
        self.assertIn(error, {**COMMON, **ERRORS})
        self.assertIn(recovery, RECOVERY)
        self.assertFalse((self.state / "backup/request.json").exists())

    def ids(self):
        return [copy["id"] for copy in listing(self.folder)]

    def leftovers(self):
        return [p.name for p in self.folder.iterdir() if not STAMP.fullmatch(p.name)]

    def test_copy_and_check(self):
        name = self.run_copy()
        self.assertEqual(self.steps, ["check", "copy", "restore_test"])
        copy, = listing(self.folder)
        self.assertEqual((copy["files"], copy["bytes"], copy["checked"]["files"]), (2, 6, 2))
        saved = self.folder / name / "Biblioteca"
        self.assertEqual((saved / "Series/uno.mkv").read_text(), "uno")
        self.assertEqual(os.readlink(saved / "enlace"), "/etc/passwd")
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(self.backup.status()["last"], {"at": self.now, "ok": self.now, "error": None})

    def test_history(self):
        first = self.run_copy()
        (self.library / "Series/uno.mkv").write_text("otro contenido")
        (self.library / "nuevo").write_text("x")
        (self.library / "dos\nlíneas.txt").chmod(0o600)
        second = self.run_copy()
        old, new = (self.folder / name / "Biblioteca" for name in (first, second))
        # Un cambio o un borrado no alcanza las copias anteriores, ni siquiera a los permisos.
        self.assertEqual((old / "Series/uno.mkv").read_text(), "uno")
        self.assertNotEqual((old / "dos\nlíneas.txt").stat().st_mode, (new / "dos\nlíneas.txt").stat().st_mode)
        third = self.run_copy()
        shared = [(self.folder / name / "Biblioteca/nuevo").stat().st_ino for name in (second, third)]
        self.assertEqual(shared[0], shared[1])

    def test_app_settings(self):
        settings = self.base / "var/lib/sonarr/Backups/scheduled"
        settings.mkdir(parents=True)
        (settings / "ajustes.zip").write_text("z")
        name = self.run_copy()
        self.assertEqual((self.folder / name / "Ajustes/sonarr/ajustes.zip").read_text(), "z")
        self.assertFalse((self.folder / name / "Ajustes/radarr").exists())
        self.assertEqual(listing(self.folder)[0]["checked"]["files"], 3)

    def test_retention(self):
        names = [self.run_copy() for _ in range(KEEP + 2)]
        self.assertEqual(self.ids(), names[:1:-1])
        # Reducir el límite y repetir copias no desplaza las de los últimos días.
        self.backup.configure({"enabled": False, "keep": 2}, self.steps.append, "ajustes")
        for _ in range(4):
            self.now += 60 - 86400
            self.run_copy()
        self.assertEqual(self.ids()[2:], names[:1:-1])
        self.now += 6 * 86400
        names.append(self.run_copy())
        # Hace más de siete días de las demás. Queda la última de aquellas: el límite es dos.
        self.assertEqual(len(self.ids()), 2)
        self.assertEqual(self.ids()[0], names[-1])
        # La última comprobada no se retira aunque salga del límite.
        self.backup.configure({"enabled": False, "keep": 1}, self.steps.append, "ajustes")
        good = names[-1]
        for _ in range(2):
            self.now += 7 * 86400
            for path in ("Series/uno.mkv", "dos\nlíneas.txt"):
                os.utime(self.library / path, (1, 1))
            self.before = lambda: self.touch_before_check()
            self.assertFails("nothing_to_compare", "copied", self.run_copy)
        self.assertIn(good, self.ids())
        self.assertEqual(len(self.ids()), 2)

    def test_foreign_disk(self):
        """Un disco de Copias preparado no cuelga la consulta ni impide copiar."""
        good = self.run_copy()
        for name in ("99999999T999999Z", "99991231T235959Z", "22420316T125631Z", "20260101T000000Z"):
            (self.folder / name).mkdir()
        for name in ("20260102T000000Z", "borrar-x", "parcial-x"):
            os.symlink("/etc", self.folder / name)
        os.mkfifo(self.folder / "20260101T000000Z/copia.json")
        (self.folder / good / "copia.json").write_text(json.dumps(
            {"finished": "\x1b[2J", "files": -1, "bytes": True, "checked": {"at": "x", "files": 1}, "differs": 2 ** 80}))
        self.assertEqual(self.ids(), [good, "20260101T000000Z"])
        self.assertEqual({key: value for key, value in listing(self.folder)[0].items() if key != "id"},
                         dict.fromkeys(("finished", "files", "bytes", "checked", "differs")))
        victim = self.base / "ajeno"
        victim.write_text("x")
        self.before = lambda: [os.symlink(victim, self.folder / name / "copia.tmp") for name in self.ids()[:1]
                               if not (self.folder / name / "copia.tmp").is_symlink()]
        self.assertGreater(self.run_copy(), good)
        self.assertEqual(victim.read_text(), "x")

    def test_recent_copies_after_clock_jump(self):
        """Una copia con fecha adelantada no quita el mínimo de siete días a las siguientes."""
        self.backup.configure({"enabled": False, "keep": 1}, self.steps.append, "ajustes")
        self.now += 400 * 86400
        self.run_copy()
        self.now -= 401 * 86400
        for _ in range(6):
            self.run_copy()
        self.assertGreaterEqual(len(self.ids()), 6)

    def test_unreadable_and_special_files(self):
        os.mkfifo(self.library / "tuberia")
        name = self.run_copy()
        self.assertFalse((self.folder / name / "Biblioteca/tuberia").exists())
        real = self.execute
        self.execute = lambda *args, **options: 23 if "--one-file-system" in args else real(*args, **options)
        self.assertFails("copy_partial", "kept", self.run_copy)

    def touch_before_check(self):
        request = json.loads((self.state / "backup/request.json").read_text())
        if request["action"] == "check":
            for path in ("Series/uno.mkv", "dos\nlíneas.txt"):
                os.utime(self.library / path, (self.now, self.now))

    def test_unverified(self):
        self.before = self.touch_before_check
        self.assertFails("nothing_to_compare", "copied", self.run_copy)
        copy, = listing(self.folder)
        self.assertIsNone(copy["checked"])
        last = self.backup.status()["last"]
        self.assertEqual((last["ok"], last["error"]), (self.now, "nothing_to_compare"))
        self.before = None
        name = copy["id"]
        for path in ("Series/uno.mkv", "dos\nlíneas.txt"):
            info = (self.folder / name / "Biblioteca" / path).stat()
            os.utime(self.library / path, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.backup.check({"copy": name}, self.steps.append, "comprobar")
        self.assertIsNone(self.backup.status()["last"]["error"])
        self.assertTrue(listing(self.folder)[0]["checked"])
        self.assertEqual(self.leftovers(), [])

    def test_damaged_copy(self):
        name = self.run_copy()
        damaged = self.folder / name / "Biblioteca/Series/uno.mkv"
        info = damaged.stat()
        damaged.write_text("mal")  # Mismo tamaño y fecha: solo cambia el contenido.
        os.utime(damaged, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertFails("copy_differs", "kept",
                         lambda: self.backup.check({"copy": name}, self.steps.append, "comprobar"))
        copy, = listing(self.folder)
        self.assertIsNone(copy["checked"])
        self.assertTrue(copy["differs"])
        self.assertEqual(self.backup.status()["last"]["error"], "copy_differs")
        # Enlazar el archivo dañado repetiría el daño: se copia de nuevo.
        self.assertFails("copy_differs", "kept",
                         lambda: self.backup.check({"copy": name}, self.steps.append, "comprobar"))
        again = self.run_copy()
        self.assertEqual((self.folder / again / "Biblioteca/Series/uno.mkv").read_text(), "uno")
        self.assertEqual((self.library / "Series/uno.mkv").read_text(), "uno")

    def test_damage_reaches_shared_copies(self):
        first, second = self.run_copy(), self.run_copy()

        def cut(*args, **options):
            execute(*args, **options)
            raise Crash

        self.execute = cut
        with self.assertRaises(Crash):
            self.run_copy()
        self.execute = execute
        damaged = self.folder / second / "Biblioteca/Series/uno.mkv"
        info = damaged.stat()
        damaged.write_text("mal")
        os.utime(damaged, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertFails("copy_differs", "kept",
                         lambda: self.backup.check({"copy": second}, self.steps.append, "comprobar"))
        self.assertTrue(all(copy["differs"] and not copy["checked"] for copy in listing(self.folder)))
        self.assertEqual(self.ids(), [second, first])
        self.assertEqual(self.leftovers(), [])
        name = self.run_copy()
        self.assertEqual((self.folder / name / "Biblioteca/Series/uno.mkv").read_text(), "uno")

    def test_clock_jumps(self):
        self.backup.configure({"enabled": True, "keep": 1}, self.steps.append, "ajustes")
        self.now += 10 * 365 * 86400
        ahead = self.run_copy()
        self.now = START
        self.assertTrue(self.backup.status()["late"])
        later = self.run_copy()
        self.assertGreater(later, ahead)
        # La anterior sigue: era la última comprobada mientras se hacía esta.
        self.assertEqual(self.ids(), [later, ahead])
        self.assertEqual(listing(self.folder)[0]["finished"], self.now)
        self.assertFalse(self.backup.status()["late"])

    def test_partial_makes_room(self):
        self.run_copy()
        for stamp in ("20270101T000000Z", "20270102T000000Z"):
            (self.folder / ("parcial-" + stamp)).mkdir()
        copier = self.copier()
        copier.margin = 10
        free = lambda: 5 * (3 - len(list(self.folder.glob("parcial-*"))))
        with patch.object(copier, "_free", free):
            copier.copy(7)
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(len(self.ids()), 2)

    def test_redirected_settings(self):
        private = self.base / "privado"
        private.mkdir()
        (private / "clave").write_text("x")
        settings = self.base / "var/lib/sonarr/Backups"
        settings.mkdir(parents=True)
        os.symlink(private, settings / "scheduled")
        name = self.run_copy()
        self.assertFalse((self.folder / name / "Ajustes").exists())

    def test_large_file(self):
        (self.library / "película").write_text("larga" * 10)
        with patch.object(backup, "SAMPLE_BYTES", 20):
            self.run_copy()
            self.assertEqual(listing(self.folder)[0]["checked"]["files"], 3)
            with patch.object(backup, "LARGE_BYTES", 30):
                self.run_copy()
            self.assertEqual(listing(self.folder)[0]["checked"]["files"], 2)

    def test_folder_replaced_by_file(self):
        def replace():
            if json.loads((self.state / "backup/request.json").read_text())["action"] == "check":
                shutil.rmtree(self.library / "Series")
                (self.library / "Series").write_text("x")

        self.before = replace
        self.run_copy()
        self.assertEqual(listing(self.folder)[0]["checked"]["files"], 1)

    def test_not_ready(self):
        self.devices["Backup"] = 0  # La carpeta de la SD, sin el disco.
        self.assertFails("backup_not_ready", "not_needed", self.run_copy)
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.calls, [])
        self.assertEqual(self.backup.list()["problem"], "backup_not_ready")
        self.devices["Backup"] = 1
        self.assertEqual(problem(self.base, self.device), "backup_same_disk")
        shutil.rmtree(self.folder.parent)
        self.assertEqual(problem(self.base, self.device), "backup_not_ready")

    def test_disconnected_while_copying(self):
        first = self.run_copy()

        def unplug(*args, **options):
            code = execute(*args, **options)
            self.devices["Biblioteca"] = 0
            return code

        self.execute = unplug
        self.assertFails("backup_not_ready", "kept", self.run_copy)
        self.assertEqual(self.ids(), [first])

    def test_empty_library(self):
        names = [self.run_copy()]
        shutil.rmtree(self.library)
        (self.library / "lost+found").mkdir(parents=True)
        self.assertFails("source_empty", "kept", self.run_copy)
        self.assertEqual(self.ids(), names)
        # Si solo queda la papelera, también está vacía.
        (self.library / TRASH).mkdir()
        (self.library / TRASH / "borrado").write_text("x")
        self.assertFails("source_empty", "kept", self.run_copy)
        self.assertEqual(self.ids(), names)

    def test_trash_is_not_copied(self):
        (self.library / TRASH).mkdir()
        (self.library / TRASH / "borrado").write_text("x")
        name = self.run_copy()
        self.assertFalse((self.folder / name / "Biblioteca" / TRASH).exists())
        self.assertEqual(listing(self.folder)[0]["files"], 2)

    def test_full_disk(self):
        self.margin = 2 ** 62
        self.assertFails("backup_full", "kept", self.run_copy)

    def test_foreign_folder(self):
        elsewhere = self.base / "otra"
        elsewhere.mkdir()
        os.symlink(elsewhere, self.folder)
        self.assertFails("backup_folder", "kept", self.run_copy)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_resume(self):
        """Un corte deja una carpeta parcial. La siguiente copia la aprovecha y la retira."""
        def cut(*args, **options):
            execute(*args, **options)
            raise Crash

        self.execute = cut
        with self.assertRaises(Crash):
            self.run_copy()
        self.assertEqual(self.ids(), [])
        partial, = self.leftovers()
        inode = (self.folder / partial / "Biblioteca/Series/uno.mkv").stat().st_ino
        self.execute = execute
        job = {"id": "job1", "summary": {}}
        self.assertEqual(self.backup.recover_run(job), ("failed", "interrupted", "kept"))
        self.assertEqual(self.backup.status()["last"]["error"], "interrupted")
        name = self.run_copy()
        self.assertEqual((self.folder / name / "Biblioteca/Series/uno.mkv").stat().st_ino, inode)
        self.assertEqual(self.leftovers(), [])

    def test_recover_after_executor_restart(self):
        (self.state / "backup").mkdir()
        for action, state, expected in (("copy", "done", ("failed", "interrupted", "copied")),
                                        ("check", "failed", ("failed", "interrupted", "copied")),
                                        ("copy", "failed", ("failed", "interrupted", "kept")),
                                        ("check", "done", ("succeeded", None, "not_needed"))):
            (self.state / "backup/request.json").write_text("{}")
            (self.state / "backup/result.json").write_text(json.dumps(
                {"job": "a", "action": action, "copy": "x", "state": state, "error": None}))
            self.assertEqual(self.backup.recover_run({"id": "a"}), expected)
            self.assertFalse((self.state / "backup/request.json").exists())
        self.assertEqual(self.backup.recover_run({"id": "otro"}), ("failed", "interrupted", "kept"))

    def test_unit_without_request(self):
        self.copier().main()
        self.assertFalse((self.state / "backup").exists())

    def test_unit_does_not_start(self):
        self.backup.command = lambda *args, timeout=None: False
        self.assertFails("copy_failed", "kept", self.run_copy)

    def test_schedule(self):
        configure = lambda **params: self.backup.configure(params, self.steps.append, "x")
        configure(enabled=True, keep=3)
        self.assertEqual(self.calls[-1], ("/usr/bin/systemctl", "enable", "--now", TIMER))
        status = self.backup.status()
        self.assertEqual((status["enabled"], status["keep"], status["late"]), (True, 3, False))
        self.now += LATE + 1
        self.assertTrue(self.backup.status()["late"])
        self.run_copy()
        self.assertFalse(self.backup.status()["late"])
        self.systemd = False
        self.assertFails("schedule_failed", "manual_timer", lambda: configure(enabled=False, keep=1))
        self.assertEqual(self.backup.status()["keep"], 3)
        self.systemd = True
        self.assertEqual(self.backup.recover_configure({"summary": {"enabled": True, "keep": 3}})[0], "succeeded")
        self.assertEqual(self.backup.recover_configure({"summary": {"enabled": False, "keep": 3}})[0], "failed")
        configure(enabled=False, keep=3)
        self.now += LATE * 9
        self.assertFalse(self.backup.status()["late"])
        self.devices["Backup"] = 0
        self.assertFails("backup_not_ready", "not_needed", lambda: configure(enabled=True, keep=3))

    def test_parse(self):
        for bad in ({}, {"enabled": 1, "keep": 1}, {"enabled": True, "keep": True}, {"enabled": True, "keep": 0},
                    {"enabled": True, "keep": 61}, {"enabled": True, "keep": 1, "x": 1}):
            self.assertRaises(ValueError, Backup.parse_configure, bad)
        for bad in ({}, {"copy": "../x"}, {"copy": 1}, {"copy": "20260101T000000Z/.."}):
            self.assertRaises(ValueError, Backup.parse_check, bad)
        self.assertRaises(ValueError, Backup.parse_run, {"x": 1})

    def test_queries(self):
        executor = Executor(self.state, {}, self.backup.operations(), (), queries=self.backup.queries())
        ask = lambda **request: executor.answer(json.dumps(request), "panel")
        self.assertEqual(ask(op="backup.status", args={})["keep"], KEEP)
        self.run_copy()
        self.assertEqual(len(ask(op="backup.list", args={})["copies"]), 1)
        for bad in ({"args": {"x": 1}}, {"args": {}, "request_id": "x"}):
            self.assertRaises(Rejected, ask, op="backup.list", **bad)

    def test_terminal(self):
        def call(op, args=None, request_id=None):
            if op in self.backup.queries():
                return self.backup.queries()[op]()
            operation = self.backup.operations()[op]
            params, _ = operation.parse(args)
            self.now += 1
            try:
                operation.run(params, self.steps.append, "terminal" + str(self.now))
                return {"job": {"state": "succeeded", "error": None}}
            except Failure as error:
                return {"job": {"state": "failed", "error": error.error, "recovery": error.recovery}}

        def run(*arguments):
            with patch.object(terminal, "call", call), redirect_stdout(io.StringIO()) as output, \
                    redirect_stderr(output):
                return terminal.main(["copias", *arguments]), output.getvalue()

        self.assertIn("Todavía no hay copias", run()[1])
        self.assertEqual(run("--comprobar")[0], 1)
        self.assertEqual(run("--activar", "--conservar", "3")[0], 0)
        self.assertEqual(self.backup.config()["keep"], 3)
        code, text = run("--ahora")
        self.assertEqual(code, 0, text)
        self.assertIn("comprobada con 2 archivos", run()[1])
        self.assertEqual(run("--comprobar")[0], 0)
        self.assertEqual(run("--conservar", "4")[0], 0)
        self.assertTrue(self.backup.config()["enabled"])
        self.assertEqual(run("--desactivar")[0], 0)
        self.assertFalse(self.backup.config()["enabled"])
        shutil.rmtree(self.library)
        self.library.mkdir()
        self.assertIn("La Biblioteca está vacía. Las copias anteriores se conservan.", run("--ahora")[1])
        self.assertIn("El último intento falló", run()[1])
        self.assertEqual(run("--programada")[0], 0)

    def test_texts(self):
        panel = (Path(__file__).parents[1] / "web/panel.js").read_text()
        steps = [step for operation in self.backup.operations().values() for step in operation.steps]
        for code in [*ERRORS, *steps]:
            self.assertRegex(panel, rf"\b{code}: '")

    def test_scheduled_waits(self):
        job = {"id": "a", "state": "running", "step": "check", "error": None}
        missing = {"job": {**job, "state": "failed", "error": "backup_not_ready"}}
        answers = [{"error": "busy"}, ConnectionRefusedError(), {"job": job}, missing,
                   {"job": job}, {"job": {**job, "step": "copy"}}]
        with patch.object(terminal, "call", side_effect=answers), patch.object(terminal.time, "sleep") as sleep:
            self.assertEqual(terminal.main(["copias", "--programada"]), 0)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [60, 60, 1, 540, 60, 1])
        with patch.object(terminal, "call", side_effect=[missing] * 4), patch.object(terminal.time, "sleep"), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(terminal.main(["copias", "--programada"]), 1)


if __name__ == "__main__":
    unittest.main()
