"""Instalación de Samba con el sistema simulado: sin root, red ni paquetes."""
import io
import json
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from confitura import __main__ as terminal
from confitura.apps import (CONF, CONFIG, DEPENDENCY, DROPIN, ERRORS, INSTALL, MARK, PREVIOUS, RECOVERY, SHARE, STEPS,
                            Install, Installer, in_use, preview, status, valid_password)
from confitura.apply import ERRORS as COMMON, RECOVERY as COMMON_RECOVERY
from confitura.jobs import Failure

PASSWORD = "carpetas-de-casa-9"
CHOICE = {"library": {"uuid": "u1", "disk": "serial:A"}}


class Crash(BaseException):
    pass


class World:
    """dpkg, systemd y Samba reducidos a su estado."""

    def __init__(self, base):
        self.root, self.state, self.run = base / "root", base / "state", base / "run"
        for folder in (self.root, self.state, self.run):
            folder.mkdir()
        self.package, self.account, self.active, self.enabled = "absent", None, False, False
        self.mounted, self.port, self.space, self.password = True, False, 2**30, None
        self.fail, self.crash, self.calls = None, None, []
        self.debian_config = "[homes]\n"
        self.folder_ready, self.waits = False, []
        self.executor = Install(self.state, self.run, self.systemctl, self.disks, lambda _: CHOICE, self.root)

    def disks(self):
        return [{"id": "serial:A", "volumes": [{"uuid": "u1", "mounts": [SHARE] if self.mounted else []}]}]

    def unit(self):
        return Installer(self.state, self.run, self.root, self.execute, lambda: self.package, lambda: self.account,
                         lambda: self.port or self.active, lambda _: self.mounted, self.share, lambda: self.space, self.waits.append)

    def share(self, path):
        assert path == self.root / SHARE[1:]
        self.folder_ready = True

    def systemctl(self, *args, timeout=None):
        assert args == ("/usr/bin/systemctl", "start", "confitura-app.service"), args
        try:
            self.unit().main()
        except Crash:
            return False
        return True

    def place(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def read(self, name):
        path = self.root / name
        return path.read_text() if path.exists() else None

    def install_package(self):
        self.package = "installed"
        self.place("usr/lib/systemd/system/smbd.service", "")
        if self.read(CONF) is None:
            self.place(CONF, self.debian_config)
        # Debian lo arranca con la configuración que encuentre.
        self.active = self.enabled = True
        assert self.read(CONF) == CONFIG, "Samba arrancaría sin la configuración de Confitura"

    def execute(self, *args, text=None):
        name = " ".join(a for a in args if not a.startswith("-o") and "=" not in a)
        self.calls.append((name, text))
        assert PASSWORD not in name
        installing = "apt-get" in name and not re.search("update|--simulate|--download-only", name)
        if self.crash and self.crash in name:
            self.crash = None
            if installing:
                self.install_package()
                self.package = "half-configured"
            raise Crash
        if self.fail and re.search(self.fail, name):
            return False
        if name.endswith("dpkg --configure -a"):
            if self.package == "half-configured":
                self.package = "installed"
        elif installing:
            assert args[-len(INSTALL):] == INSTALL
            self.install_package()
        elif "systemd-sysusers" in name:
            self.account = "Carpetas compartidas de Confitura"
        elif "smbpasswd" in name:
            self.password = text.split("\n")[0]
        elif name.endswith("disable --now smbd.service"):
            self.active = self.enabled = False
        elif name.endswith("enable smbd.service"):
            self.enabled = True
        elif name.endswith("restart smbd.service"):
            self.active = True
        elif "is-active" in name:
            return self.active
        return True


class AppTests(unittest.TestCase):
    def setUp(self):
        self.reset()

    def reset(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.world = World(Path(directory.name))
        self.steps, self.jobs = [], 0

    def plan(self):
        return preview("samba", self.world.disks(), CHOICE, self.world.root)

    def install(self, password=PASSWORD):
        self.jobs += 1
        params, summary = self.world.executor.parse(
            {"app": "samba", "plan_id": self.plan()["plan_id"], "password": password})
        self.assertNotIn(password, json.dumps(summary))
        self.world.executor.run(params, self.steps.append, f"job{self.jobs}")

    def assertFails(self, error, recovery):
        with self.assertRaises(Failure) as caught:
            self.install()
        self.assertEqual((caught.exception.error, caught.exception.recovery), (error, recovery))
        self.assertIn(error, {**COMMON, **ERRORS})
        self.assertIn(recovery, {**COMMON_RECOVERY, **RECOVERY})
        self.assertNoSecret()

    def assertNoSecret(self):
        self.assertFalse((self.world.run / "request.json").exists())
        for path in (*self.world.state.rglob("*"), *self.world.root.rglob("*")):
            if path.is_file():
                self.assertNotIn(PASSWORD.encode(), path.read_bytes())

    def test_install(self):
        self.install()
        world = self.world
        self.assertTrue(world.active and world.enabled and world.folder_ready)
        self.assertEqual((world.password, world.read(CONF), world.read(DROPIN)), (PASSWORD, CONFIG, DEPENDENCY))
        self.assertEqual((status(world.root), world.read(PREVIOUS)), ("managed", None))
        self.assertLessEqual(set(self.steps), set(STEPS))
        self.assertFalse((world.state / "app/journal.json").exists())
        self.assertNoSecret()

    def test_configuration(self):
        for line in ("map to guest = Never", "restrict anonymous = 2", "valid users = familia", "usershare max shares = 0"):
            self.assertIn(line, CONFIG)
        self.assertNotIn("guest ok", CONFIG)
        self.assertNotIn("/media/Backup", CONFIG)
        self.assertIn("BindsTo=media-Biblioteca.mount", DEPENDENCY)
        self.assertIn("WantedBy=media-Biblioteca.mount", DEPENDENCY)

    def test_change_password(self):
        self.install()
        self.world.calls.clear()
        self.assertTrue(self.plan()["installed"])
        self.install("otra-clave-larga-7")
        self.assertEqual(self.world.password, "otra-clave-larga-7")
        self.assertFalse([name for name, _ in self.world.calls if "apt-get" in name])

    def test_rejected_before_changes(self):
        for change, error in (({"port": True}, "port_busy"), ({"space": 1}, "no_space"),
                              ({"account": "Familia García"}, "account_exists"),
                              ({"fail": "--simulate"}, "packages_unavailable"),
                              ({"fail": "--download-only"}, "download_failed")):
            with self.subTest(error=error):
                self.reset()
                vars(self.world).update(change)
                self.assertFails(error, "not_needed")
                self.assertEqual((self.world.package, self.world.read(CONF)), ("absent", None))

    def test_update_failure_is_tolerated(self):
        self.world.fail = "update"
        self.install()
        self.assertTrue(self.world.active)

    def test_failures_after_installing(self):
        for fail, error in (("testparm", "config_failed"), ("sysusers", "account_failed"), ("smbpasswd", "account_failed"),
                            ("restart smbd", "start_failed"), ("systemctl enable", "start_failed")):
            with self.subTest(fail=fail):
                self.reset()
                self.world.fail = fail
                self.assertFails(error, "repeat")
                self.assertFalse(self.world.active or self.world.enabled)
                self.assertEqual(status(self.world.root), "managed")
                self.world.fail = None
                self.install()
                self.assertTrue(self.world.active)

    def test_package_failure_restores(self):
        self.world.place(CONF, "[global]\n# mía\n")
        self.world.fail = "-y install"
        self.assertFails("install_failed", "restored")
        self.assertEqual((self.world.read(CONF), self.world.read(DROPIN)), ("[global]\n# mía\n", None))
        self.world.fail = None
        self.install()
        self.assertEqual(self.world.read(PREVIOUS), "[global]\n# mía\n")

    def test_failure_with_samba_running(self):
        self.install()
        self.world.fail = "smbpasswd"
        self.assertFails("account_failed", "password")
        self.assertTrue(self.world.active and self.world.enabled)
        self.assertEqual(self.world.password, PASSWORD)

    def test_failure_before_the_password(self):
        self.install()
        self.world.fail = "testparm"
        self.assertFails("config_failed", "restored")

    def test_waits_for_another_apt(self):
        self.world.fail = "--download-only"
        world = self.world

        class Waits(list):
            def append(self, seconds):
                super().append(seconds)
                world.fail = None  # La otra actualización ha terminado.

        world.waits = waits = Waits()
        self.install()
        self.assertEqual((world.active, waits), (True, [10]))

    def test_old_journal_is_not_reused(self):
        self.world.place(CONF, "[global]\n# primera\n")
        self.world.fail = "-y install"
        self.assertFails("install_failed", "restored")
        self.world.fail = None
        self.world.place(CONF, "[global]\n# segunda\n")
        self.assertEqual(self.interrupt("--download-only"), ("failed", "interrupted", "not_needed"))
        self.assertEqual(self.world.read(CONF), "[global]\n# segunda\n")
        self.install()
        self.assertEqual((self.world.read(PREVIOUS), self.world.read(PREVIOUS + ".1")),
                         ("[global]\n# primera\n", "[global]\n# segunda\n"))

    def test_cut_after_the_result(self):
        """Un corte justo al terminar no deshace una instalación correcta."""
        with patch.object(Path, "unlink", autospec=True, side_effect=self.crash_on("journal.json")):
            params, _ = self.world.executor.parse(
                {"app": "samba", "plan_id": self.plan()["plan_id"], "password": PASSWORD})
            self.world.executor.run(params, self.steps.append, "cut")
        self.assertEqual(self.world.executor.recover({"id": "cut"}), ("succeeded", None, "not_needed"))
        self.assertTrue(self.world.active)

    @staticmethod
    def crash_on(name):
        original, seen = Path.unlink, []

        def unlink(path, missing_ok=False):
            if path.name == name:
                seen.append(path)
                if len(seen) == 2:  # La primera es la limpieza del principio.
                    raise Crash
            return original(path, missing_ok=missing_ok)
        return unlink

    def test_full_disk_still_stops_samba(self):
        original = Installer._step

        def step(unit, name):
            if name == "restore":
                raise OSError(28, "lleno")
            original(unit, name)

        self.world.fail = "smbpasswd"
        with patch.object(Installer, "_step", step):
            self.assertFails("account_failed", "repeat")
        self.assertFalse(self.world.active or self.world.enabled)

    def test_previous_configuration_in_other_encoding(self):
        content = b"[global]\r\n# Ni\xf1o\r\n"
        self.world.place(CONF, "")
        (self.world.root / CONF).write_bytes(content)
        self.world.fail = "-y install"
        self.assertFails("install_failed", "restored")
        self.assertEqual((self.world.root / CONF).read_bytes(), content)

    def test_withdraw_removes_the_temporary(self):
        (self.world.run / "request.tmp").write_text(PASSWORD)
        self.world.executor._withdraw()
        self.assertEqual(list(self.world.run.iterdir()), [])

    def test_stop_impossible(self):
        self.world.fail = "smbpasswd|disable --now smbd"
        self.assertFails("account_failed", "manual")

    def test_plan_changed(self):
        params, _ = self.world.executor.parse(
            {"app": "samba", "plan_id": self.plan()["plan_id"], "password": PASSWORD})
        self.world.mounted = False
        with self.assertRaises(Failure) as caught:
            self.world.executor.run(params, self.steps.append, "j")
        self.assertEqual(caught.exception.error, "plan_changed")
        self.assertEqual(self.world.calls, [])

    def test_disk_lost_during_install(self):
        original = self.world.install_package

        def lost():
            original()
            self.world.mounted = False

        self.world.install_package = lost
        self.assertFails("disk_missing", "repeat")
        self.assertFalse(self.world.folder_ready or self.world.active)

    def test_foreign(self):
        self.world.install_package = None
        self.world.package = "installed"
        self.world.place("usr/lib/systemd/system/smbd.service", "")
        self.world.place(CONF, "[publico]\n")
        self.assertEqual(status(self.world.root), "foreign")
        self.assertIn("otro medio", self.plan()["errors"][0])
        self.assertEqual(in_use(self.world.root, lambda *_: True), {})
        self.world.place(CONF, MARK + "\n")
        self.assertEqual(in_use(self.world.root, lambda *_: True), {SHARE: "Samba"})
        self.assertEqual(in_use(self.world.root, lambda *_: False), {})

    def interrupt(self, where):
        """El equipo se apaga: se pierde /run y el trabajo queda en marcha."""
        self.world.crash = where
        params, _ = self.world.executor.parse(
            {"app": "samba", "plan_id": self.plan()["plan_id"], "password": PASSWORD})
        with patch.object(self.world.executor, "_repair", side_effect=Crash), self.assertRaises(Crash):
            self.world.executor.run(params, self.steps.append, "cut")
        self.assertNoSecret()
        return self.world.executor.recover({"id": "cut"})

    def test_interrupted(self):
        for where, recovery, package in (("--download-only", "not_needed", "absent"),
                                         ("-y install", "repeat", "installed"), ("sysusers", "repeat", "installed"),
                                         ("smbpasswd", "repeat", "installed"), ("is-active", "repeat", "installed")):
            with self.subTest(where=where):
                self.reset()
                self.assertEqual(self.interrupt(where), ("failed", "interrupted", recovery))
                self.assertEqual(self.world.package, package)
                self.assertFalse(self.world.active or self.world.enabled)
                self.assertNoSecret()
                self.install()
                self.assertTrue(self.world.active)

    def test_recover_finished(self):
        self.install()
        self.assertEqual(self.world.executor.recover({"id": "job1"}), ("succeeded", None, "not_needed"))
        self.assertTrue(self.world.active)

    def test_unit_without_request(self):
        self.world.unit().main()
        self.assertEqual(self.world.calls, [])

    def test_parse(self):
        good = {"app": "samba", "plan_id": "0" * 64, "password": PASSWORD}
        self.world.executor.parse(good)
        for bad in ({}, {**good, "app": "plex"}, {**good, "app": ["samba"]}, {**good, "plan_id": "x"},
                    {**good, "password": "corta"}, {**good, "password": "con\nsalto-de-linea"}, {**good, "extra": "1"}):
            with self.assertRaises(ValueError):
                self.world.executor.parse(bad)
        for text, valid in (("a" * 10, True), ("a" * 64, True), ("a" * 65, False), ("contraseña-larga", False),
                            (" espacio-inicial", False), ("con espacios dentro", True), (None, False)):
            self.assertEqual(valid_password(text), valid, text)

    def test_preview(self):
        self.assertIn("Asigna", preview("samba", [], {}, self.world.root)["errors"][0])
        self.assertIn("consultar", preview("samba", None, CHOICE, self.world.root)["errors"][0])
        self.world.mounted = False
        self.assertIn("montado", self.plan()["errors"][0])
        self.world.mounted = True
        self.assertEqual(self.plan()["warnings"], [])
        self.world.place("etc/ufw/ufw.conf", "ENABLED=yes\n")
        self.world.place(SHARE[1:] + "/Peliculas/x", "")
        warnings = " ".join(self.plan()["warnings"])
        self.assertRegex(warnings, "UFW.*solo lectura")

    def test_terminal(self):
        def run(passwords, answer):
            typed = iter(passwords)
            with (patch.object(terminal, "inventory", self.world.disks), patch.object(terminal, "assigned", lambda _: CHOICE),
                  patch.object(terminal.apps, "status", lambda root=None: "absent"),
                  patch.object(terminal.getpass, "getpass", lambda _: next(typed)),
                  patch.object(terminal, "call", side_effect=answer) as called,
                  redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err):
                code = terminal.main(["instalar", "samba"])
            return code, out.getvalue() + err.getvalue(), called

        done = {"state": "succeeded"}
        code, text, called = run([PASSWORD] * 2, [{}, {"job": done}])
        self.assertEqual(code, 0)
        self.assertIn("smb://", text)
        self.assertNotIn(PASSWORD, text)
        self.assertEqual(called.call_args[0][1]["password"], PASSWORD)
        for passwords, expected in (([PASSWORD, "otra"], "No coinciden"), (["1234567890"] * 2, "fácil")):
            code, text, called = run(passwords, [{}])
            self.assertEqual((code, called.call_count), (1, 1))
            self.assertIn(expected, text)
        failed = {"state": "failed", "error": "start_failed", "recovery": "repeat"}
        code, text, _ = run([PASSWORD] * 2, [{}, {"job": failed}])
        self.assertRegex(text, "no arranca.*repetir la instalación")


if __name__ == "__main__":
    unittest.main()
