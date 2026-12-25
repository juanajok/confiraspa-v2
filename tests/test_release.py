"""Versiones firmadas sobre un árbol temporal, con OpenSSL y el empaquetador reales."""
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from confitura import release
from confitura.jobs import Failure
from confitura.release import Release, extract, newest, order
from confitura.update import Update, describe

REPO = Path(__file__).resolve().parents[1]
OLD, NEW = "0.1.0-beta.1", "0.1.0-beta.2"
SERVICES = {"confitura.service", "confitura-executor.service"}


def published(version, draft=False, signed=True):
    names = [f"confitura-{version}.tar.gz"] + [f"confitura-{version}.tar.gz.sig"] * signed
    return {"tag_name": "confitura-v" + version, "draft": draft, "assets": [{"name": n, "size": 7} for n in names]}


class VersionTests(unittest.TestCase):
    def test_order(self):
        versions = ["0.1.0-alpha.9", "0.1.0-alpha.10", "0.1.0-beta.1", "0.1.0-rc.1", "0.1.0", "0.1.1-alpha.1", "0.10.0"]
        self.assertEqual(sorted(reversed(versions), key=order), versions)
        for bad in ("", "1.0", "01.0.0", "1.0.0-beta", "1.0.0-beta.0", "1.0.0/../x", "1.0.0\n", "١.0.0", None, 1, ["1.0.0"]):
            with self.assertRaises(ValueError):
                order(bad)

    def test_newest(self):
        others = [{"tag_name": "v1.1.0", "draft": False, "assets": []}, {}, None, 3, published(OLD),
                  published("0.3.0", draft=True), published("0.4.0", signed=False)]
        self.assertIsNone(newest(others, OLD))
        self.assertIsNone(newest({"message": "límite"}, OLD))
        offered = [*others, published(NEW), published("0.1.0"), published("0.2.0-alpha.1")]
        self.assertEqual(newest(offered, OLD), ("0.2.0-alpha.1", 7))
        # Quien usa una versión estable no recibe versiones de prueba.
        self.assertEqual(newest(offered, "0.0.9"), ("0.1.0", 7))


class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.work = Path(directory.name)
        tree = cls.work / "tree"
        tree.mkdir()
        shutil.copy(REPO / "LICENSE", tree)
        for name in ("deploy", "web", "forge", "src"):
            shutil.copytree(REPO / name, tree / name, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("key", "other"):
            subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                            "-out", cls.work / name], check=True, stderr=subprocess.DEVNULL)
        subprocess.run(["openssl", "pkey", "-in", cls.work / "key", "-pubout", "-out", tree / "deploy/release.pem"],
                       check=True)
        (tree / "src/confitura/VERSION").write_text(NEW + "\n")
        cls.tree, cls.out = tree, cls.work / "out"
        cls.out.mkdir()
        cls.build(cls.work / "key", cls.out).check_returncode()

    @classmethod
    def build(cls, key, out):
        return subprocess.run(["bash", cls.tree / "deploy/package.sh", key, out], capture_output=True, text=True)

    def setUp(self):
        self.reset()

    def reset(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = root = Path(directory.name)
        files = {"opt/confitura/confitura/VERSION": OLD + "\n", "opt/confitura/confitura/server.py": "anterior",
                 "etc/confitura/key.pem": "clave", "usr/local/bin/confitura": "orden",
                 "etc/systemd/system/confitura.service": "unidad", "etc/systemd/system/confitura-executor.service": "e",
                 "etc/systemd/system/ajena.service": "ajena", "var/lib/confitura/admin.sqlite": "cuenta",
                 "var/lib/confitura-executor/jobs.sqlite": "trabajos"}
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        (root / "etc/confitura/key.pem").chmod(0o600)
        (root / "etc/systemd/system/multi-user.target.wants").mkdir()
        (root / "etc/systemd/system/multi-user.target.wants/confitura.service").symlink_to("../confitura.service")
        shutil.copy(self.tree / "deploy/release.pem", root / "opt/confitura/confitura/release.pem")
        for name in ("run/lock", "var/lib/confitura-update", "var/lib/confitura-executor/update"):
            (root / name).mkdir(parents=True)
        self.listing = [published(NEW)]
        self.faults, self.calls, self.active, self.health, self.space = set(), [], {"confitura.service", "confitura-executor.service"}, True, 10**9
        self.source = self.out
        self.before = self.tree_state()

    def tree_state(self):
        """Todo lo que la recuperación tiene que devolver, con sus permisos."""
        found = {}
        for path in sorted(self.root.rglob("*")):
            name = str(path.relative_to(self.root))
            if path.is_dir() or path.name == release.RECOVER or name.startswith(("run/", "var/lib/confitura-update", "var/lib/confitura-executor/update")):
                continue
            found[name] = os.readlink(path) if path.is_symlink() else (path.read_text(), path.stat().st_mode)
        return found

    def execute(self, program, *args, **options):
        self.calls.append((program.rsplit("/", 1)[-1], *args))
        if program.endswith("openssl"):
            return release.execute(program, *args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if program.endswith("bash"):
            return self.replace(Path(args[0]).parents[1])
        action, names = args[0], [a for a in args[1:] if not a.startswith("-")]
        if action == "is-active":
            return names[0] in self.active
        if action in self.faults:
            return False
        if action == "stop":
            self.active -= set(names)
        if "start" in args:
            self.active |= set(args[args.index("start") + 1:])
        return True

    def replace(self, new):
        """Lo que haría install.sh: archivos y unidades nuevas, y cambios en la base de datos."""
        self.assertFalse(self.active)  # Con el panel y el ejecutor detenidos.
        self.assertTrue((self.root / "var/lib/confitura-update/pending.json").exists())
        shutil.copy(new / "src/confitura/VERSION", self.root / "opt/confitura/confitura/VERSION")
        (self.root / "opt/confitura/confitura/nuevo.py").write_text("nuevo")
        (self.root / "etc/systemd/system/confitura-nueva.timer").write_text("t")
        (self.root / "etc/confitura/key.pem").write_text("otra")
        (self.root / "var/lib/confitura/admin.sqlite").write_text("esquema nuevo")
        if "cut" in self.faults:
            (self.root / "opt/confitura/confitura/server.py").write_text("")
            raise KeyboardInterrupt
        self.active |= {"confitura.service", "confitura-executor.service"}
        return "install" not in self.faults

    def fetch(self, url, path, limit):
        if "fetch" in self.faults:
            return False
        if url == release.LISTING:
            path.write_text(json.dumps(self.listing))
        else:
            self.assertTrue(url.startswith(f"https://github.com/juanajok/confiraspa-v2/releases/download/confitura-v{NEW}/"))
            shutil.copy(self.source / url.rsplit("/", 1)[1], path)
        return True

    def answers(self, panel):
        healthy = self.health or (self.root / "opt/confitura/confitura/VERSION").read_text().strip() == OLD
        return healthy and {"confitura.service", "confitura-executor.service"} <= self.active

    def make(self):
        return Release(self.root, self.execute, self.fetch, self.answers, lambda seconds: None, lambda path: self.space)

    def ask(self, action="install", version=NEW):
        state = self.root / "var/lib/confitura-executor/update"
        (state / "request.json").write_text(json.dumps({"job": "a", "action": action, "version": version}))
        worker = self.make()
        try:
            worker.main()
        finally:
            for descriptor in worker.held:
                os.close(descriptor)
        self.assertFalse((state / "request.json").exists())
        result = json.loads((state / "result.json").read_text())
        return result["state"], result["error"], result["recovery"]

    def assert_clean(self):
        base = self.root / "var/lib/confitura-update"
        self.assertEqual({p.name for p in base.iterdir() if p.suffix != ".tmp"} - {"available.json", "recover.py"}, set())
        self.assertEqual(list(self.root.glob("etc/systemd/system/**/confitura-recover.service")), [])

    def test_check(self):
        self.assertIsNone(describe(self.root)["checked_at"])
        self.assertEqual(self.ask("check"), ("done", None, "not_needed"))
        result = describe(self.root)
        self.assertEqual((result["version"], result["available"], result["size"], result["enabled"]), (OLD, NEW, 7, True))
        (self.root / "opt/confitura/confitura/VERSION").write_text("0.1.0")
        self.assertIsNone(describe(self.root)["available"])
        self.faults = {"fetch"}
        self.assertEqual(self.ask("check"), ("failed", "offline", "not_needed"))

    def test_install(self):
        self.assertEqual(self.ask(), ("done", None, "not_needed"))
        self.assertEqual(describe(self.root)["version"], NEW)
        self.assertEqual((self.root / "etc/systemd/system/ajena.service").read_text(), "ajena")
        self.assert_clean()
        # Repetirla no vuelve a instalar.
        self.assertEqual(self.ask(), ("failed", "not_newer", "not_needed"))

    def test_daily_copy(self):
        """El temporizador vuelve a quedar en marcha y la copia que espera turno no se detiene."""
        units = self.root / release.UNITS
        for name in ("confitura-backup-daily.timer", "confitura-backup-daily.service"):
            (units / name).write_text("copias")
        everything = self.active | {"confitura-backup-daily.timer", "confitura-backup-daily.service"}
        self.active = set(everything) - {"confitura-backup-daily.service"}
        self.assertEqual(self.ask(), ("done", None, "not_needed"))
        self.assertIn("confitura-backup-daily.timer", self.active)
        self.assertFalse([call for call in self.calls if "stop" in call and "confitura-backup-daily.service" in call])

    def test_panel_folder(self):
        """Lo que deje un panel comprometido en su carpeta no impide actualizar."""
        folder = self.root / "var/lib/confitura"
        os.mkfifo(folder / "admin.sqlite-journal")
        (folder / "admin.sqlite-x").mkdir()
        (folder / "admin.sqlite-wal").symlink_to("/etc/passwd")
        self.assertEqual(self.ask(), ("done", None, "not_needed"))
        self.assertTrue((folder / "admin.sqlite-x").is_dir())

    def test_lock_unavailable(self):
        """Sin poder abrir el bloqueo, la recuperación no deja los servicios parados."""
        self.faults = {"cut"}
        with self.assertRaises(KeyboardInterrupt):
            self.ask()
        self.active = set(SERVICES)
        lock = self.root / release.LOCKS[0]
        lock.unlink()
        lock.symlink_to("/x")
        with self.assertRaises(OSError):
            self.recover()
        self.assertEqual(self.active, SERVICES)
        lock.unlink()
        self.recover()
        self.assertEqual(self.tree_state(), self.before)

    def test_rejected(self):
        """Nada de esto llega a detener Confitura."""
        bad = self.root / "run/bad"
        shutil.copytree(self.out, bad)
        name = f"confitura-{NEW}.tar.gz"

        def sign(key="key"):
            subprocess.run(["openssl", "dgst", "-sha256", "-sign", self.work / key, "-out", bad / (name + ".sig"),
                            bad / name], check=True)

        self.source = bad
        sign("other")
        self.assertEqual(self.ask(), ("failed", "untrusted", "not_needed"))
        shutil.copy(self.out / (name + ".sig"), bad)
        with open(bad / name, "ab") as stream:
            stream.write(b"x")
        self.assertEqual(self.ask(), ("failed", "untrusted", "not_needed"))
        # Firmado, pero con otra versión dentro.
        with tarfile.open(bad / name, "w:gz") as tar:
            tar.add(REPO / "deploy/install.sh", f"confitura-{NEW}/deploy/install.sh")
            tar.add(REPO / "src/confitura/VERSION", f"confitura-{NEW}/src/confitura/VERSION")
        sign()
        self.assertEqual(self.ask(), ("failed", "bad_package", "not_needed"))
        self.assertEqual(self.ask(version="0.0.9"), ("failed", "not_newer", "not_needed"))
        self.space = 10**8
        self.assertEqual(self.ask(), ("failed", "no_space", "not_needed"))
        (self.root / "opt/confitura/confitura/release.pem").unlink()
        self.assertEqual(self.ask(), ("failed", "no_key", "not_needed"))
        self.assertFalse(any("stop" in call for call in self.calls))

    def test_restored(self):
        for change, error in (({"install"}, "install_failed"), (set(), "unhealthy")):
            self.faults, self.health = change, bool(change)
            self.assertEqual(self.ask(), ("failed", error, "restored"))
            self.assertEqual(self.tree_state(), self.before)
            self.assertEqual(self.active, {"confitura.service", "confitura-executor.service"})
            self.assert_clean()

    def test_not_stopped(self):
        self.faults = {"stop"}
        self.assertEqual(self.ask(), ("failed", "stop_failed", "not_needed"))
        self.assertEqual(self.tree_state(), self.before)
        self.assert_clean()

    def test_power_cut(self):
        self.faults = {"cut"}
        with self.assertRaises(KeyboardInterrupt):
            self.ask()
        base = self.root / "var/lib/confitura-update"
        # La copia no depende del programa a medio cambiar.
        self.assertEqual((base / "recover.py").read_bytes(), Path(release.__file__).read_bytes())
        self.assertTrue((self.root / "etc/systemd/system/multi-user.target.wants/confitura-recover.service").is_symlink())
        # Otro corte a mitad de la recuperación: se repite desde el principio.
        broken = self.make()
        broken._report = lambda: (_ for _ in ()).throw(KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            broken.recover()
        shutil.rmtree(self.root / "opt/confitura")
        for descriptor in broken.held:
            os.close(descriptor)
        worker = self.make()
        worker.recover()
        for descriptor in worker.held:
            os.close(descriptor)
        self.assertEqual(self.tree_state(), self.before)
        self.assertEqual(self.active, {"confitura.service", "confitura-executor.service"})
        self.assertIn(("systemctl", "--no-block", "start"), [call[:3] for call in self.calls])
        self.assert_clean()
        self.assertEqual(Update(self.root / "var/lib/confitura-executor", lambda *a, **k: True, self.root)
                         .recover({"id": "a"}), ("failed", "interrupted", "restored"))
        self.calls.clear()
        self.make().recover()  # Sin nada a medias no toca los servicios.
        self.assertEqual(self.calls, [])

    def recover(self):
        worker = self.make()
        try:
            worker.recover()
        finally:
            for descriptor in worker.held:
                os.close(descriptor)

    def test_killed_anywhere(self):
        """El proceso muere en cada línea del cambio, con y sin fallo de la versión nueva."""
        class Killed(BaseException):
            pass

        watched = {"_replace", "_mark", "_prepare", "_save", "_undo", "_restore", "_discard", "_commit", "swap"}
        for fail in (set(), {"install"}):
            point, finished = 0, False
            while not finished:
                point += 1
                self.reset()
                self.faults, count = set(fail), 0

                def trace(frame, event, argument):
                    nonlocal count
                    if frame.f_code.co_filename != release.__file__ or frame.f_code.co_name not in watched:
                        return None
                    if event == "line":
                        count += 1
                        if count == point:
                            raise Killed
                    return trace

                previous = sys.gettrace()
                sys.settrace(trace)
                try:
                    self.ask()
                    finished = True
                except Killed:
                    pass
                finally:
                    sys.settrace(previous)
                if (self.root / "var/lib/confitura-update/pending.json").exists():
                    self.recover()
                with self.subTest(fail=fail, point=point):
                    self.assertEqual(self.active, SERVICES)
                    if fail or describe(self.root)["version"] == OLD:
                        self.assertEqual(self.tree_state(), self.before)
                    state = Update(self.root / "var/lib/confitura-executor", lambda *a, **k: True, self.root)
                    self.assertEqual(state.recover({"id": "a"})[0] == "succeeded", describe(self.root)["version"] == NEW)
                    self.recover()  # El arranque siguiente quita lo que sobre, también la copia de las claves.
                    # Si murió antes de detener nada puede quedar el paquete, que es público.
                    for name in ("new", "download"):
                        shutil.rmtree(self.root / "var/lib/confitura-update" / name, ignore_errors=True)
                    self.assert_clean()
            self.assertGreater(point, 40)

    def test_unfinished(self):
        """Con una recuperación pendiente no se empieza otra actualización ni se pierde la copia."""
        self.faults = {"cut"}
        with self.assertRaises(KeyboardInterrupt):
            self.ask()
        self.faults = set()
        self.assertEqual(self.ask(), ("failed", "unfinished", "manual"))
        self.recover()
        self.assertEqual(self.tree_state(), self.before)
        # Una marca sin copia no borra ni detiene nada.
        broken = self.root / "var/lib/confitura-update/pending.json"
        broken.write_text(json.dumps({"job": "a", "active": [], "saved": True, "restored": False}))
        with self.assertRaises(OSError):
            self.recover()
        self.assertEqual(self.tree_state(), self.before)
        self.assertEqual(self.active, SERVICES)

    def test_recover_locked(self):
        """Si otra instalación no suelta el bloqueo, no se dejan los servicios parados."""
        self.faults = {"cut"}
        with self.assertRaises(KeyboardInterrupt):
            self.ask()
        self.active = set(SERVICES)
        with open(self.root / release.LOCKS[0], "w") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            with self.assertRaises(release.Problem):
                self.recover()
        self.assertEqual(self.active, SERVICES)
        self.recover()
        self.assertEqual(self.tree_state(), self.before)

    def test_replaced_by_hand(self):
        """Una instalación a mano que termina mientras se espera el bloqueo no se deshace."""
        self.faults = {"cut"}
        with self.assertRaises(KeyboardInterrupt):
            self.ask()
        worker = self.make()

        def installed():
            (self.root / "var/lib/confitura-update/pending.json").unlink()
            (self.root / "opt/confitura/confitura/VERSION").write_text("0.2.0")

        worker._lock = installed
        worker.recover()
        self.assertEqual(describe(self.root)["version"], "0.2.0")
        self.assertEqual(self.active, SERVICES)

    def test_panel_stopped(self):
        """Volver atrás con el panel detenido desde antes también cuenta como recuperado."""
        self.active, self.faults = {"confitura-executor.service"}, {"install"}
        asked = []
        self.answers = lambda panel: asked.append(panel) or True
        self.assertEqual(self.ask(), ("failed", "install_failed", "restored"))
        self.assertEqual(set(asked), {False})

    def test_extract(self):
        for kind in ("../fuera", "/fuera", "otra/x", "enlace"):
            path = self.root / "run/x.tar.gz"
            with tarfile.open(path, "w:gz") as tar:
                member = tarfile.TarInfo("p/enlace" if kind == "enlace" else "p/" + kind if kind[0] == "." else kind)
                if kind == "enlace":
                    member.type, member.linkname = tarfile.SYMTYPE, "/etc/passwd"
                tar.addfile(member)
            with self.assertRaises(ValueError):
                extract(path, self.root / "run", "p")

    def test_package(self):
        name = f"confitura-{NEW}.tar.gz"
        again = self.root / "run/again"
        again.mkdir()
        self.build(self.work / "key", again).check_returncode()
        self.assertEqual((again / name).read_bytes(), (self.out / name).read_bytes())
        self.assertIn("Ya existe", self.build(self.work / "key", again).stderr)
        self.assertIn("no corresponde", self.build(self.work / "other", again).stderr)
        with tarfile.open(self.out / name) as tar:
            names = tar.getnames()
        self.assertFalse([n for n in names if "__pycache__" in n or n.endswith("key")])
        with tempfile.TemporaryDirectory() as folder:
            extract(self.out / name, Path(folder), "confitura-" + NEW)
            result = subprocess.run(["bash", folder + "/deploy/install.sh", "--dry-run"], capture_output=True, text=True)
        self.assertIn("Confitura " + NEW, result.stdout)


class UpdateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "opt/confitura/confitura").mkdir(parents=True)
        (self.root / "opt/confitura/confitura/release.pem").touch()
        self.result, self.steps = {"job": "a", "state": "done"}, []
        self.update = Update(self.root, self.command, self.root)

    def command(self, *args, timeout):
        self.request = json.loads((self.root / "update/request.json").read_text())
        (self.root / "update/result.json").write_text(json.dumps(self.result))

    def test_parse(self):
        self.assertEqual(self.update.parse_check({}), ({}, {}))
        self.assertEqual(self.update.parse_install({"version": NEW})[1], {"version": NEW})
        for bad in ({}, {"version": "x"}, {"version": None}, {"version": NEW, "x": 1}):
            with self.assertRaises(ValueError):
                self.update.parse_install(bad)
        with self.assertRaises(ValueError):
            self.update.parse_check({"x": 1})

    def test_run(self):
        self.update.run_install({"version": NEW}, self.steps.append, "a")
        self.assertEqual(self.request, {"job": "a", "action": "install", "version": NEW})
        self.assertFalse((self.root / "update/request.json").exists())
        for result, expected in (({"job": "a", "state": "failed", "error": "untrusted", "recovery": "not_needed"},
                                  ("untrusted", "not_needed")),
                                 ({"job": "a", "state": "running"}, ("interrupted", "not_needed")),
                                 ({"job": "otro", "state": "done"}, ("interrupted", "not_needed"))):
            self.result = result
            with self.assertRaises(Failure) as caught:
                self.update.run_check({}, self.steps.append, "a")
            self.assertEqual((caught.exception.error, caught.exception.recovery), expected)
        (self.root / "opt/confitura/confitura/release.pem").unlink()
        with self.assertRaises(Failure) as caught:
            self.update.run_check({}, self.steps.append, "a")
        self.assertEqual(caught.exception.error, "no_key")
        self.assertTrue(set(self.steps) <= set(self.update.install().steps))


if __name__ == "__main__":
    unittest.main()
