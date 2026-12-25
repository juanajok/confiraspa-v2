"""Nombre y zona horaria sobre un árbol temporal, sin tocar el equipo."""
import os
import tempfile
import unittest
from pathlib import Path

from confitura.jobs import Failure
from confitura.settings import Settings, current, describe, render, valid_name

HOSTS = "127.0.0.1\tlocalhost\n::1\t\tlocalhost\n\n127.0.1.1\t\traspberrypi\n192.168.1.9 nas\n"
WANTED = {"hostname": "servidor", "timezone": "Europe/Madrid"}


class SettingsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "etc").mkdir()
        (self.root / "usr/share/zoneinfo").mkdir(parents=True)
        (self.root / "usr/share/zoneinfo/zone.tab").write_text(
            "# comentario\nES\t+4024-00341\tEurope/Madrid\tSpain\nGB\t+513030-0000731\tEurope/London\n")
        (self.root / "etc/hosts").write_text(HOSTS)
        (self.root / "etc/hostname").write_text("raspberrypi\n")
        self.zone("Europe/London")
        self.calls, self.fail, self.steps = [], None, []
        self.settings = Settings(self.root, self.command, self.root)

    def zone(self, name):
        link = self.root / "etc/localtime"
        link.unlink(missing_ok=True)
        link.symlink_to("../usr/share/zoneinfo/" + name)

    def command(self, program, action, value):
        self.calls.append(action)
        if self.fail == action:
            self.fail = None  # Solo falla el cambio, no la vuelta atrás.
            return False
        if action == "set-timezone":
            self.zone(value)
        elif action == "set-hostname":
            (self.root / "etc/hostname").write_text(value + "\n")
        return True

    def hosts(self):
        return (self.root / "etc/hosts").read_text()

    def test_change_and_repeat(self):
        for _ in range(2):
            self.settings.run(WANTED, self.steps.append, "a")
            self.assertEqual(current(self.root), WANTED)
            self.assertEqual(self.hosts(), HOSTS.replace("127.0.1.1\t\traspberrypi", "127.0.1.1\tservidor"))
        self.assertEqual((self.root / "etc/hosts").stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.calls.count("set-timezone"), 1)
        self.assertTrue(set(self.steps) <= set(self.settings.operation().steps))

    def test_failures_restore(self):
        for action, error in (("set-timezone", "zone_failed"), ("set-hostname", "name_failed")):
            self.fail = action
            with self.assertRaises(Failure) as caught:
                self.settings.run(WANTED, self.steps.append, "a")
            self.assertEqual((caught.exception.error, caught.exception.recovery), (error, "restored"))
            self.assertEqual(current(self.root), {"hostname": "raspberrypi", "timezone": "Europe/London"})
            self.assertEqual(self.hosts(), HOSTS)

    def test_interrupted(self):
        """Un corte tras cambiar la zona y a mitad de /etc/hosts se termina al arrancar."""
        self.zone(WANTED["timezone"])
        (self.root / "etc/.hosts.confitura-x").write_text("a medias")
        job = {"id": "a", "summary": WANTED}
        self.assertEqual(self.settings.recover(job), ("succeeded", None, "not_needed"))
        self.assertEqual(current(self.root), WANTED)
        self.assertEqual([p.name for p in (self.root / "etc").iterdir() if p.name.startswith(".")], [])
        self.fail = "set-hostname"
        self.assertEqual(self.settings.recover(job), ("failed", "name_failed", "manual"))

    def test_parse(self):
        self.assertEqual(self.settings.parse(WANTED), (WANTED, WANTED))
        for bad in ({}, {**WANTED, "x": 1}, {**WANTED, "timezone": "Europe/Nada"}, {**WANTED, "timezone": "../x"},
                    {**WANTED, "timezone": []}, {**WANTED, "hostname": None}):
            with self.assertRaises(ValueError):
                self.settings.parse(bad)
        for name in ("a", "Mi-Pi4", "a" * 63):
            self.assertTrue(valid_name(name))
        for name in ("", "-a", "a-", "a b", "a.b", "ñu", "a\n", "123", "localhost", "a" * 64, "$(id)"):
            self.assertFalse(valid_name(name), name)

    def test_unusual_files(self):
        self.assertEqual(render("", "x"), "127.0.1.1\tx\n")
        self.assertEqual(render("#127.0.1.1 no\n127.0.1.1 a\n127.0.1.1 b", "x"),
                         "#127.0.1.1 no\n127.0.1.1\tx a\n127.0.1.1 b\n")
        # Conserva alias, nombre completo y comentario. Si ya figura, no toca nada.
        text = "127.0.1.1 pi.casa.lan pi nube pinar # mío\n"
        self.assertEqual(render(text, "x", "pi"), "127.0.1.1\tx.casa.lan x nube pinar # mío\n")
        self.assertEqual(render(text, "nube", "pi"), text)
        # Una zona que ya no figura en la lista se puede conservar.
        self.zone("GB")
        self.assertIn("GB", describe(self.root)["zones"])
        os.unlink(self.root / "etc/localtime")
        self.assertEqual(current(self.root)["timezone"], "UTC")
        os.unlink(self.root / "etc/hosts")
        self.settings.run(WANTED, self.steps.append, "a")
        self.assertEqual(self.hosts(), "127.0.1.1\tservidor\n")


if __name__ == "__main__":
    unittest.main()
