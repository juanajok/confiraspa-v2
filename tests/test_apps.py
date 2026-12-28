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
from confitura.apps import (refresh, ACTIONS, CONF, CONFIG, DEPENDENCY, DROPIN, ERRORS, INSTALL, MARK, PLAIN, PREVIOUS, RECOVERY, SHARE, STEPS,
                            Install, Installer, Manage, in_use, preview, running, status, valid_password)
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
        self.version, self.mixed = 1, False  # mixed: bibliotecas de dos versiones.
        self.module = True  # El paquete samba trae la papelera, como en Debian 13.
        self.executor = Install(self.state, self.run, self.systemctl, self.disks, lambda _: CHOICE, self.root)
        self.manager = Manage(self.state, self.run, self.systemctl, self.disks, lambda _: CHOICE, self.root)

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
        if self.module:
            self.place("usr/lib/aarch64-linux-gnu/samba/vfs/recycle.so", "")
        self.place("usr/lib/systemd/system/smbd.service", "")
        if self.read(CONF) is None:
            self.place(CONF, self.debian_config)
        # Debian lo arranca con la configuración que encuentre.
        self.active = self.enabled = True
        assert self.read(CONF) == CONFIG, "Samba arrancaría sin la configuración de Confitura"

    def remove_package(self):
        assert not self.active, "Se quitaría con Samba en marcha"
        self.package = "absent"
        (self.root / "usr/lib/systemd/system/smbd.service").unlink()

    def execute(self, *args, text=None):
        assert "purge" not in args
        name = " ".join(a for a in args if not a.startswith("-o") and "=" not in a)
        self.calls.append((name, text))
        assert PASSWORD not in name
        installing = "apt-get" in name and re.search(" samba$", name) and not re.search(
            "--simulate|--download-only|--only-upgrade|-y remove", name)
        if self.crash == "tras quitar" and "-y remove" in name:
            self.remove_package()
            raise Crash
        if self.crash and self.crash in name:
            self.crash = None
            if installing:
                self.install_package()
                self.package = "half-configured"
            elif "--only-upgrade" in name and "--download-only" not in name:
                self.mixed = True  # samba sigue instalado, con bibliotecas de dos versiones.
            raise Crash
        if self.fail and re.search(self.fail, name):
            return False
        if "--simulate" in name:
            return not self.mixed
        if name.endswith("--fix-broken --no-remove --no-install-recommends"):
            self.mixed = False
        elif name.endswith("--configure -a"):
            if self.package == "half-configured":
                self.package = "installed"
        elif "--only-upgrade" in name and "--download-only" not in name:
            assert "--no-remove" in name
            self.version += 1
            self.place(CONF, self.debian_config)  # Peor caso: el paquete la sustituye.
            self.active = True  # Y lo arranca.
        elif "-y remove" in name:
            self.remove_package()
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
        elif re.search("(restart|start) smbd.service$", name):
            self.active = True
        elif name.endswith("systemctl stop smbd.service"):
            self.active = False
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

    def test_refresh(self):
        """Al instalar Confitura, un Samba anterior recibe la unidad nueva. Una ajena no se toca."""
        refresh(self.world.root)
        self.assertIsNone(self.world.read(DROPIN))
        self.install()
        path = self.world.root / DROPIN
        for before, after in ((MARK + "\n[Unit]\n", DEPENDENCY), ("[Unit]\n", "[Unit]\n")):
            path.write_text(before)
            refresh(self.world.root)
            self.assertEqual(path.read_text(), after)
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])

    def test_refresh_adds_the_trash(self):
        """Un Samba anterior recibe la papelera, salvo que lo hayan editado o falte el módulo."""
        self.install()
        calls = []
        config = self.world.root / CONF
        module = self.world.root / "usr/lib/aarch64-linux-gnu/samba/vfs/recycle.so"
        for before, present, after in ((PLAIN, False, PLAIN), (PLAIN + "# mío\n", True, PLAIN + "# mío\n"),
                                       (PLAIN, True, CONFIG), (CONFIG, True, CONFIG)):
            config.write_text(before)
            module.unlink(missing_ok=True)
            if present:
                self.world.place(str(module.relative_to(self.world.root)), "")
            refresh(self.world.root, lambda *args: calls.append(args))
            self.assertEqual(config.read_text(), after)
        self.assertEqual(calls, [("/usr/bin/systemctl", "try-reload-or-restart", "smbd.service")])

    def test_trash_module_of_debian_12(self):
        """Si el paquete de Samba no trae el módulo, se instala el que lo trae."""
        self.world.module = False
        self.install()
        self.assertTrue([name for name, _ in self.world.calls if name.endswith("samba-vfs-modules")])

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

    def manage(self, action):
        self.jobs += 1
        params, summary = self.world.manager.parse({"app": "samba", "action": action})
        self.assertEqual(summary, {"app": "samba", "action": action})
        self.world.manager.run(params, self.steps.append, f"job{self.jobs}")

    def assertManageFails(self, action, error, recovery):
        with self.assertRaises(Failure) as caught:
            self.manage(action)
        self.assertEqual((caught.exception.error, caught.exception.recovery), (error, recovery))
        self.assertIn(error, {**COMMON, **ERRORS})
        self.assertIn(recovery, {**COMMON_RECOVERY, **RECOVERY})

    def test_stop_and_start(self):
        self.install()
        for _ in range(2):  # Repetirlo no cambia nada.
            self.manage("stop")
            self.assertFalse(self.world.active or self.world.enabled)
        self.assertEqual(running(self.world.root, lambda *_: False), False)
        for _ in range(2):
            self.manage("start")
            self.assertTrue(self.world.active and self.world.enabled)
        self.assertEqual(self.world.password, PASSWORD)
        self.assertFalse((self.world.state / "app/journal.json").exists())

    def test_update(self):
        self.install()
        self.manage("update")
        self.assertEqual((self.world.version, self.world.read(CONF)), (2, CONFIG))
        self.assertTrue(self.world.active)
        self.manage("stop")
        self.manage("update")
        self.assertEqual((self.world.version, self.world.active, self.world.enabled), (3, False, False))

    def test_remove_and_reinstall(self):
        self.install()
        self.world.place(SHARE[1:] + "/foto", "x")
        self.manage("remove")
        self.assertEqual((status(self.world.root), self.world.enabled), ("absent", False))
        self.assertEqual((self.world.read(SHARE[1:] + "/foto"), self.world.read(CONF)), ("x", CONFIG))
        self.assertIsNotNone(self.world.account)
        self.assertManageFails("remove", "app_absent", "not_needed")
        self.install("otra-clave-larga-7")
        self.assertTrue(self.world.active)
        self.assertEqual((self.world.password, self.world.read(SHARE[1:] + "/foto")), ("otra-clave-larga-7", "x"))

    def test_manage_foreign(self):
        self.world.package, self.world.active = "installed", True
        self.world.place("usr/lib/systemd/system/smbd.service", "")
        self.world.place(CONF, "[publico]\n")
        self.assertIsNone(running(self.world.root, lambda *_: True))
        for action in ACTIONS:
            self.assertManageFails(action, "app_foreign", "not_needed")
        self.assertEqual((self.world.calls, self.world.active), ([], True))

    def test_manage_failures(self):
        for action, change, error, recovery, active in (
                ("start", {"mounted": False}, "disk_missing", "not_needed", False),
                ("start", {"fail": "systemctl start smbd"}, "start_failed", "repeat", False),
                ("stop", {"fail": "disable --now smbd"}, "stop_failed", "manual", True),
                ("update", {"space": 1}, "no_space", "not_needed", True),
                ("update", {"fail": "Error|update$"}, "update_unavailable", "not_needed", True),
                ("update", {"fail": "--download-only"}, "download_failed", "not_needed", True),
                ("update", {"fail": "-y install --only-upgrade"}, "update_failed", "running", True),
                ("remove", {"fail": "dpkg --simulate"}, "remove_blocked", "not_needed", True),
                ("remove", {"fail": "-y remove"}, "remove_failed", "repeat", False)):
            with self.subTest(action=action, error=error):
                self.reset()
                self.install()
                if action == "start":
                    self.manage("stop")
                vars(self.world).update(change)
                self.assertManageFails(action, error, recovery)
                self.assertEqual((self.world.active, self.world.read(CONF)), (active, CONFIG))

    def test_manage_interrupted(self):
        for action, where, expected, active in (
                ("stop", "disable --now", ("failed", "interrupted", "repeat"), False),
                ("start", "systemctl start smbd", ("failed", "interrupted", "repeat"), False),
                ("update", "--download-only", ("failed", "interrupted", "not_needed"), True),
                ("update", "-y install --only-upgrade", ("failed", "interrupted", "running"), True),
                ("remove", "-y remove", ("failed", "interrupted", "repeat"), False),
                ("remove", "tras quitar", ("succeeded", None, "not_needed"), False)):
            with self.subTest(action=action, where=where):
                self.reset()
                self.install()
                if action == "start":
                    self.manage("stop")
                self.world.crash = where
                with (patch.object(self.world.manager, "_repair", side_effect=Crash), self.assertRaises(Crash)):
                    self.world.manager.run({"app": "samba", "action": action}, self.steps.append, "cut")
                self.world.crash = None
                self.assertEqual(self.world.manager.recover({"id": "cut"}), expected)
                self.assertEqual(self.world.active, active)

    def test_update_repairs_mixed_libraries(self):
        """Se cortó entre dos bibliotecas y ni la recuperación pudo terminarlo."""
        self.install()
        self.world.mixed = True
        self.world.fail = "--fix-broken --no-remove --no-install-recommends$"
        self.assertManageFails("update", "packages_unavailable", "not_needed")
        self.world.fail = None
        self.manage("update")
        self.assertEqual((self.world.mixed, self.world.active), (False, True))

    def test_update_that_cannot_be_completed(self):
        self.install()
        self.world.fail = "-y install --only-upgrade|--no-install-recommends$"
        self.assertManageFails("update", "update_failed", "manual")

    def test_update_waits_for_another_apt(self):
        self.install()
        world = self.world
        world.fail = "update$"

        class Waits(list):
            def append(self, seconds):
                super().append(seconds)
                world.fail = None

        world.waits = waits = Waits()
        self.manage("update")
        self.assertEqual((world.version, waits), (2, [10]))

    def cut(self, action, where):
        self.world.crash = where
        with (patch.object(self.world.manager, "_repair", side_effect=Crash), self.assertRaises(Crash)):
            self.world.manager.run({"app": "samba", "action": action}, self.steps.append, "cut")
        self.world.crash = None

    def test_update_cut_with_a_late_disk(self):
        self.install()
        self.cut("update", "-y install --only-upgrade")
        self.world.mounted = self.world.active = False
        self.assertEqual(self.world.manager.recover({"id": "cut"}), ("failed", "interrupted", "disk"))
        self.assertTrue(self.world.enabled)

    def test_remove_cut_while_deleting(self):
        self.install()
        self.cut("remove", "-y remove")
        self.world.package = "half-installed"
        self.assertEqual(self.world.manager.recover({"id": "cut"}), ("succeeded", None, "not_needed"))
        self.assertEqual(self.world.package, "absent")

    def test_journal_of_another_job(self):
        """El diario de un trabajo anterior no decide cómo recuperar otro."""
        self.install()
        self.manage("stop")
        self.world.fail = "systemctl start smbd"
        self.assertManageFails("start", "start_failed", "repeat")
        self.world.fail = None
        self.assertTrue((self.world.state / "app/journal.json").exists())
        self.world.active = self.world.enabled = True  # Lo arregla por SSH.
        self.assertEqual(self.world.manager.recover({"id": "otro"}), ("failed", "interrupted", "not_needed"))
        self.assertTrue(self.world.active and self.world.enabled)

    def test_manage_parse(self):
        for bad in ({}, {"app": "samba"}, {"app": "plex", "action": "stop"}, {"app": "samba", "action": "purge"},
                    {"app": "samba", "action": ["stop"]}, {"app": "samba", "action": "stop", "x": 1}):
            with self.assertRaises(ValueError):
                self.world.manager.parse(bad)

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
                  patch.object(terminal.apps, "status", lambda *_: "absent"),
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
        self.assertRegex(text, "no arranca.*repetir la operación")

    def test_terminal_manage(self):
        def run(command, current="managed", typed="s", answer=({"job": {"state": "succeeded"}},)):
            with (patch.object(terminal.apps, "status", lambda *_, **__: current),
                  patch("builtins.input", lambda _: typed),
                  patch.object(terminal, "call", side_effect=[{}, *answer]) as called,
                  redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err):
                code = terminal.main([command, "samba"])
            return code, out.getvalue() + err.getvalue(), [c[0][:2] for c in called.call_args_list[1:]]

        for command, action in terminal.MANAGE.items():
            code, text, sent = run(command)
            self.assertEqual((code, sent), (0, [("app.manage", {"app": "samba", "action": action})]))
            self.assertIn(terminal.done("samba", action), text)
            self.assertEqual(run(command, "absent")[::2], (1, []))
            self.assertEqual(run(command, "foreign")[::2], (1, []))
        self.assertEqual(run("desinstalar", typed="n")[::2], (0, []))


if __name__ == "__main__":
    unittest.main()
