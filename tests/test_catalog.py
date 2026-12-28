import re
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from confitura import catalog
from confitura.__main__ import main
from confitura.mounts import NAMES

REPO = Path(__file__).parents[1]
APPS = catalog.APPS


class CatalogTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def plan(self, *chosen, backup=False, disks=(), assigned=None):
        return catalog.plan(list(chosen), backup, disks, assigned or {}, self.root)

    def install(self, app):
        mark = APPS[app]["detect"]
        path = self.root / (mark[1:] if mark.startswith("/") else "etc/systemd/system/" + mark)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def test_definitions(self):
        self.assertEqual(len({app["port"] for app in APPS.values()}), len(APPS))
        for name, app in APPS.items():
            with self.subTest(app=name):
                self.assertIn(app["category"], catalog.CATALOG["categories"])
                self.assertLessEqual(set(app["roles"]), set(NAMES))
                self.assertLessEqual(set(app["credentials"]), set(catalog.CATALOG["credentials"]))
                self.assertLessEqual({other for group in app["requires"] for other in group}, set(APPS))
                self.assertTrue(all(path.startswith("/") for path in app["data"]))
        for group in catalog.CATALOG["aliases"].values():
            self.assertLessEqual(set(group), set(APPS))

    def test_profiles_are_complete(self):
        for name, profile in catalog.CATALOG["profiles"].items():
            with self.subTest(profile=name):
                chosen = profile["apps"]["enabled"]
                self.assertEqual(catalog.resolve(chosen), chosen)
                needed = {role for app in chosen for role in APPS[app]["roles"]}
                self.assertEqual(needed | ({"backup"} if "backup" in profile else set()),
                                 set(profile["storage"]["roles"]))

    def test_demo_profiles(self):
        demo = (REPO / "web/demo.js").read_text()
        found = {match[0]: (match[1], match[2], match[3] == "true", re.findall(r"'(\w+)'", match[4]))
                 for match in re.findall(r"\{id:'(\w+)',n:'([^']+)',d:'([^']+)',copia:(\w+),apps:\[([^]]*)\]\}", demo)}
        expected = {name: (p["name"], p["summary"], "backup" in p, p["apps"]["enabled"])
                    for name, p in catalog.CATALOG["profiles"].items() if name != "solo_confitura"}
        self.assertEqual(found, expected)

    def test_empty_selection(self):
        self.assertEqual(self.plan(), {"apps": [], "roles": [], "kept": [], "backup": None})

    def test_dependencies(self):
        for chosen, result in ((["bazarr"], ["transmission", "sonarr", "bazarr"]),
                               (["bazarr", "radarr"], ["transmission", "radarr", "bazarr"]),
                               (["prowlarr"], ["prowlarr"])):
            self.assertEqual(catalog.resolve(chosen), result)
        apps = {app["id"]: app for app in self.plan("bazarr")["apps"]}
        self.assertEqual(apps["bazarr"]["required_by"], [])
        self.assertEqual(apps["sonarr"]["required_by"], ["Bazarr"])
        self.assertEqual(apps["transmission"]["required_by"], ["Sonarr"])
        self.assertEqual(apps["transmission"]["credentials"], ["Usuario de Transmission", "Contraseña de Transmission"])

    def test_installed(self):
        for app in ("samba", "calibre", "plex"):
            self.install(app)
        result = self.plan("samba")
        self.assertTrue(result["apps"][0]["installed"])
        self.assertEqual(result["apps"][0]["credentials"], [])
        self.assertEqual(result["kept"], ["Plex", "Calibre"])
        self.assertEqual([app["id"] for app in catalog.describe(self.root)["apps"] if app["installed"]],
                         ["samba", "plex", "calibre"])

    def test_roles(self):
        choice = {"uuid": "u", "disk": "d"}
        for disks, assigned, state in (((), {}, "missing"), ((), {"library": choice}, "ready"),
                                       ((), {"library": {**choice, "disk": None}}, "disconnected"),
                                       (None, {}, "unknown")):
            role, = self.plan("samba", disks=disks, assigned=assigned)["roles"]
            self.assertEqual((role["name"], role["path"], role["needed_by"], role["state"]),
                             ("Biblioteca", "/media/Biblioteca", ["Samba"], state))
        result = self.plan(backup=True)
        self.assertEqual(result["roles"][0]["needed_by"], ["Copia local"])
        self.assertEqual(result["backup"], {"schedule": "0 4 * * *", "retention": 7})

    def test_parse(self):
        self.assertEqual(catalog.parse({"apps": [], "backup": False}), ([], False))
        for bad in (None, [], {}, {"apps": []}, {"apps": [], "backup": 1}, {"apps": "samba", "backup": True},
                    {"apps": ["otra"], "backup": True}, {"apps": [["samba"]], "backup": True},
                    {"apps": ["arr_suite"], "backup": True}, {"apps": ["samba", "samba"], "backup": True},
                    {"apps": [], "backup": True, "profile": "todo"}):
            with self.assertRaises(ValueError):
                catalog.parse(bad)

    @patch("confitura.__main__.assigned", return_value={})
    @patch("confitura.__main__.inventory", return_value=[])
    def test_terminal(self, *_):
        def output(*arguments):
            with redirect_stdout(StringIO()) as text:
                self.assertEqual(main(["aplicaciones", *arguments]), 0)
            return text.getvalue()

        self.assertIn("NAS familiar: samba --copias", output())
        text = output("sonarr", "--copias")
        self.assertRegex(text, r"instala Samba y Transmission[^$]*Hace falta para Sonarr[^$]*Copias: sin asignar[^$]*Copia local")
        with self.assertRaises(SystemExit), patch("sys.stderr", StringIO()):
            main(["aplicaciones", "otra"])


if __name__ == "__main__":
    unittest.main()
