"""Instalación de Transmission con el sistema simulado: sin root, red ni paquetes."""
import hashlib
import json
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from confitura import transmission
from confitura.apps import (CONFIG, Install, Installer, Manage, errors, in_use, preview, recoveries, refresh,
                            running, status)
from confitura.apply import ERRORS as COMMON, RECOVERY as COMMON_RECOVERY
from confitura.jobs import Failure

PASSWORD = "descargas-de-casa-9"
CHOICE = {"downloads": {"uuid": "u2", "disk": "serial:B"}}
UNIT = "transmission-daemon.service"


class World:
    """dpkg, systemd y Transmission reducidos a su estado."""

    def __init__(self, base):
        self.root, self.state, self.run = base / "root", base / "state", base / "run"
        for folder in (self.root / "media/Descargas", self.state, self.run):
            folder.mkdir(parents=True)
        self.package, self.active, self.enabled, self.mounted = "absent", False, False, True
        self.port_busy, self.fail, self.calls, self.shared, self.owners = False, None, [], [], {}
        self.executor = Install(self.state, self.run, self.systemctl, self.disks, lambda _: CHOICE, self.root)
        self.manager = Manage(self.state, self.run, self.systemctl, self.disks, lambda _: CHOICE, self.root)

    def disks(self):
        return [{"id": "serial:B", "volumes": [{"uuid": "u2", "mounts": [transmission.SHARE] if self.mounted else []}]}]

    def unit(self):
        return Installer(self.state, self.run, self.root, self.execute, lambda: self.package, lambda: None,
                         lambda: self.port_busy or self.active, lambda _: self.mounted, self.share,
                         lambda: 2**30, lambda _: None, self.own)

    def own(self, descriptor, user):
        self.owners[user] = True

    def share(self, path):
        assert not path.is_symlink()
        self.shared.append(str(path.relative_to(self.root)))

    def systemctl(self, *args, timeout=None):
        self.unit().main()
        return True

    def read(self, name):
        path = self.root / name
        return path.read_text() if path.exists() else None

    def settings(self):
        return json.loads(self.read(transmission.CONF))

    def place(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def execute(self, *args, text=None):
        assert "purge" not in args
        name = " ".join(a for a in args if not a.startswith("-o") and "=" not in a)
        self.calls.append(name)
        assert PASSWORD not in name and PASSWORD not in (text or "")
        if self.fail and re.search(self.fail, name):
            return False
        if "-y install" in name and "--download-only" not in name and "--only-upgrade" not in name:
            assert args[-1] == "transmission-daemon"
            self.package = "installed"
            self.place("usr/lib/systemd/system/" + UNIT, "")
            self.place(transmission.CONF, '{"rpc-password": "transmission", "speed-limit-up": 7}')
            self.active = self.enabled = True  # Debian lo arranca solo.
        elif "-y remove" in name:
            assert not self.active and args[-1] == "transmission-daemon"
            self.package = "absent"
            (self.root / "usr/lib/systemd/system" / UNIT).unlink()
        elif name.endswith("disable --now " + UNIT):
            self.active = self.enabled = False
        elif name.endswith("systemctl stop " + UNIT):
            self.active = False
        elif name.endswith("enable " + UNIT):
            self.enabled = True
        elif name.endswith(("restart " + UNIT, "start " + UNIT)):
            self.active = True
        elif "is-active" in name:
            return self.active
        return True


class TransmissionTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.world = World(Path(directory.name))
        self.jobs = 0

    def plan(self):
        return preview("transmission", self.world.disks(), CHOICE, self.world.root)

    def install(self, password=PASSWORD):
        self.jobs += 1
        params, summary = self.world.executor.parse(
            {"app": "transmission", "plan_id": self.plan()["plan_id"], "password": password})
        self.assertNotIn(password, json.dumps(summary))
        self.world.executor.run(params, lambda _: None, f"job{self.jobs}")

    def manage(self, action):
        self.jobs += 1
        params, _ = self.world.manager.parse({"app": "transmission", "action": action})
        self.world.manager.run(params, lambda _: None, f"job{self.jobs}")

    def assertFails(self, error, recovery, action):
        with self.assertRaises(Failure) as caught:
            action()
        self.assertEqual((caught.exception.error, caught.exception.recovery), (error, recovery))
        self.assertIn(recovery, {**COMMON_RECOVERY, **recoveries("transmission")})
        self.assertIn(error, {**COMMON, **errors("transmission")})

    def salted(self, password):
        stored = self.world.settings()["rpc-password"]
        return stored == "{" + hashlib.sha1((password + stored[41:]).encode()).hexdigest() + stored[41:]

    def assertNoSecret(self):
        for path in (*self.world.state.rglob("*"), *self.world.root.rglob("*")):
            if path.is_file():
                self.assertNotIn(PASSWORD.encode(), path.read_bytes())

    def test_preview(self):
        plan = self.plan()
        self.assertEqual((plan["errors"], plan["path"], plan["port"]), ([], "/media/Descargas/torrents", 9091))
        self.world.mounted = False
        self.assertIn("Descargas", self.plan()["errors"][0])

    def test_install(self):
        self.install()
        world, data = self.world, self.world.settings()
        self.assertTrue(world.active and world.enabled)
        self.assertEqual(status(world.root, "transmission"), "managed")
        self.assertEqual(world.shared, ["media/Descargas/torrents", "media/Descargas/torrents/completos",
                                        "media/Descargas/torrents/temp"])
        self.assertTrue(self.salted(PASSWORD))
        self.assertEqual((data["rpc-authentication-required"], data["speed-limit-up"], data["script-torrent-done-enabled"]),
                         (True, 7, False))
        self.assertNotIn("*.*.*.*", data["rpc-whitelist"])
        self.assertEqual((world.root / transmission.CONF).stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(world.owners), ["debian-transmission"])
        self.assertEqual(world.read(transmission.DROPIN), transmission.DEPENDENCY)
        # Se para antes de escribir sus ajustes: al detenerse los reescribiría.
        self.assertIn("/usr/bin/systemctl stop " + UNIT, world.calls)
        self.assertEqual(in_use(world.root, lambda *_: True), {transmission.SHARE: "Transmission"})
        self.assertNoSecret()

    def test_password_change_restores_on_failure(self):
        self.install()
        before = self.world.read(transmission.CONF)
        self.world.fail = "systemctl restart"
        execute = self.world.execute

        def once(*args, text=None):
            done = execute(*args, text=text)
            if "restart" in args:
                self.world.fail = None  # Al restaurar, ya arranca.
            return done

        self.world.execute = once
        self.assertFails("start_failed", "restored", lambda: self.install("otra-clave-larga-7"))
        self.assertEqual(self.world.read(transmission.CONF), before)
        self.assertTrue(self.world.active)

    def test_first_install_that_does_not_start(self):
        self.world.fail = "systemctl restart"
        self.assertFails("start_failed", "repeat", self.install)
        self.assertFalse(self.world.active or self.world.enabled)
        self.world.fail = None
        self.install()
        self.assertTrue(self.world.active)

    def test_links_are_not_followed(self):
        """Ni en las carpetas del disco ni en los ajustes, que su cuenta puede cambiar."""
        secret = self.world.root / "etc/secreto"
        self.world.place("etc/secreto", '{"x": 1}')
        self.install()
        path = self.world.root / transmission.CONF
        path.unlink()
        path.symlink_to(secret)
        with self.assertRaises(Failure):
            self.install()
        self.assertEqual(secret.read_text(), '{"x": 1}')

    def test_port_busy_and_foreign(self):
        self.world.port_busy = True
        self.assertFails("port_busy", "not_needed", self.install)
        self.world.port_busy, self.world.package = False, "installed"
        self.world.place("usr/lib/systemd/system/" + UNIT, "")
        self.assertEqual(status(self.world.root, "transmission"), "foreign")
        self.assertIn("otro medio", self.plan()["errors"][0])
        self.assertFails("app_foreign", "not_needed", lambda: self.manage("remove"))

    def test_manage(self):
        self.install()
        self.manage("stop")
        self.assertFalse(self.world.active or self.world.enabled)
        self.manage("start")
        self.assertTrue(running(self.world.root, lambda *_: True, "transmission"))
        before = self.world.read(transmission.CONF)
        self.manage("update")
        self.manage("remove")
        self.assertEqual(status(self.world.root, "transmission"), "absent")
        self.assertEqual(self.world.read(transmission.CONF), before)

    def test_refresh(self):
        self.install()
        path = self.world.root / transmission.DROPIN
        path.write_text(transmission.MARK + "\n[Unit]\n")
        refresh(self.world.root)
        self.assertEqual(path.read_text(), transmission.DEPENDENCY)
        self.assertNotIn("transmission", CONFIG)


if __name__ == "__main__":
    unittest.main()
