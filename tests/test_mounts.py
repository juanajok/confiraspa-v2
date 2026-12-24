import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from confitura.mounts import BEGIN, END, ROLES, SHARED, annotate, assigned, parse_roles, plan

ONE = "11111111-1111-4111-8111-111111111111"
TWO = "22222222-2222-4222-8222-222222222222"


def disk(name, uuid, **extra):
    volume = {"name": name + "1", "type": "part", "partuuid": "part-" + name, "uuid": uuid,
              "label": "datos-" + name, "filesystem": "ext4", "mounts": []}
    volume.update(extra)
    return {"id": "serial:" + name, "protected": False, "volumes": [volume]}


def choose(uuid, name):
    return {"uuid": uuid, "disk": "serial:" + name}


class MountTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.fstab = self.base / "fstab"
        self.fstab.write_text("PARTUUID=root / ext4 defaults 0 1\n")
        self.disks = [disk("sda", ONE), disk("sdb", TWO)]

    def plan(self, **roles):
        return plan(roles, self.disks, self.fstab, self.base)

    def assertProblem(self, text, **roles):
        result = self.plan(**roles)
        self.assertIn(text, " ".join(result["errors"]))
        self.assertEqual(result["changes"], [])

    def test_catalog(self):
        catalog = json.loads((Path(__file__).parents[1] / "forge/catalog.json").read_text())
        self.assertEqual(ROLES, {k: v["path"] for k, v in catalog["roles"].items()})

    def test_preview_and_repeat(self):
        before = self.fstab.read_text()
        result = self.plan(library=choose(ONE, "sda"), backup=choose(TWO, "sdb"))
        self.assertEqual(result["errors"], [])
        self.assertEqual([m["path"] for m in result["mounts"]], ["/media/Biblioteca", "/media/Backup"])
        self.assertTrue(all(m["create"] for m in result["mounts"]))
        self.assertTrue(result["changes"][0].startswith(f"+ UUID={ONE} /media/Biblioteca ext4 "))
        self.assertIn("nofail", result["changes"][0])
        self.assertEqual(self.fstab.read_text(), before)
        self.assertFalse((self.base / "media").exists())
        block = [line[2:] for line in result["changes"]]
        self.fstab.write_text("\n".join([before, BEGIN, *block, END, ""]))
        self.assertEqual(self.plan(library=choose(ONE, "sda"), backup=choose(TWO, "sdb"))["changes"], [])
        self.assertEqual(self.plan(library=choose(ONE, "sda"))["changes"], ["- " + block[1]])

    def test_role_in_use(self):
        """Una aplicación en marcha impide cambiar su disco, pero no los demás."""
        library, backup = choose(ONE, "sda"), choose(TWO, "sdb")
        block = [line[2:] for line in self.plan(library=library)["changes"]]
        self.fstab.write_text("\n".join([self.fstab.read_text(), BEGIN, *block, END, ""]))

        def busy(**roles):
            return plan(roles, self.disks, self.fstab, self.base, {ROLES["library"]: "Samba"})

        self.assertEqual(busy(library=library)["errors"], [])
        self.assertEqual(busy(library=library, backup=backup)["errors"], [])
        for roles in ({}, {"library": choose(TWO, "sdb")}, {"library": library, "downloads": library}):
            self.assertIn("Detén antes Samba", " ".join(busy(**roles)["errors"]))

    def test_other_entries_stay_private(self):
        self.fstab.write_text("//nas/x /mnt/x cifs password=secreto 0 0\n")
        self.assertNotIn("secreto", json.dumps(self.plan(library=choose(ONE, "sda"))))

    def test_disk_changed(self):
        self.assertProblem("ha cambiado", library=choose(ONE, "sdb"))
        self.assertProblem("ha cambiado", library=choose(ONE.replace("1", "3"), "sda"))
        self.assertTrue(plan({}, None, self.fstab, self.base)["errors"])

    def test_unavailable_volumes(self):
        for change, text in (({"filesystem": "ntfs"}, "ext4"), ({"type": "crypt"}, "ext4"),
                             ({"uuid": None}, "UUID"), ({"mounts": ["/home"]}, "otra ruta")):
            item = disk("sda", **{"uuid": ONE, **change})
            self.assertIn(text, annotate([item])[0]["volumes"][0]["unavailable"])
        self.disks[0]["protected"] = True
        self.assertProblem("protegido", library=choose(ONE, "sda"))
        clones = annotate([disk("sda", ONE), disk("sdb", ONE)])
        self.assertTrue(all("repetido" in d["volumes"][0]["unavailable"] for d in clones))

    def write_block(self, changes):
        self.fstab.write_text("\n".join([BEGIN, *(c[2:] for c in changes if c[0] == "+"), END, ""]))

    def test_shared_volume(self):
        both = {"library": choose(ONE, "sda"), "downloads": choose(ONE, "sda")}
        result = self.plan(**both)
        self.assertEqual(result["errors"], [])
        self.assertEqual([m["path"] for m in result["mounts"]], [SHARED, ROLES["library"], ROLES["downloads"]])
        self.assertTrue(result["changes"][0].startswith(f"+ UUID={ONE} {SHARED} ext4 "))
        self.assertTrue(result["changes"][1].startswith(f"+ {SHARED}/Biblioteca /media/Biblioteca none bind,"))
        self.write_block(result["changes"])
        self.assertEqual(self.plan(**both)["changes"], [])
        self.assertEqual(assigned(self.disks, self.fstab), both)
        self.assertEqual(self.plan(library=both["library"])["changes"], ["- " + result["changes"][2][2:]])
        # Los tres montajes de Confitura no cuentan como uso ajeno.
        self.disks[0]["volumes"][0]["mounts"] = [SHARED, *list(ROLES.values())[:2]]
        self.assertTrue(all(m["mounted"] for m in self.plan(**both)["mounts"]))
        self.write_block(result["changes"][1:])
        self.assertProblem("ajenas", **both)
        self.fstab.write_text(f"{BEGIN}\nUUID={ONE} {SHARED} ext4 x 0 2\n/etc /media/Biblioteca none bind 0 0\n{END}\n")
        self.assertProblem("ajenas", **both)
        self.fstab.write_text(f"/dev/x {SHARED} ext4 defaults 0 2\n")
        self.disks[0]["volumes"][0]["mounts"] = []
        self.assertEqual(len(self.plan(**both)["errors"]), 1)
        self.assertProblem("ya usa", **both)

    def test_shared_volume_with_files(self):
        self.write_block(self.plan(library=choose(ONE, "sda"))["changes"])
        self.disks[0]["volumes"][0]["mounts"] = [ROLES["library"]]
        library = self.base / "media/Biblioteca"
        (library / "Peliculas").mkdir(parents=True)
        both = {"library": choose(ONE, "sda"), "downloads": choose(ONE, "sda")}
        self.assertProblem("Muévelos", **both)
        (library / "Peliculas").rename(library / "Biblioteca")
        self.assertEqual(self.plan(**both)["errors"], [])

    def test_backup_needs_another_disk(self):
        self.disks[0]["volumes"] += disk("sda-otra", TWO)["volumes"]
        del self.disks[1]
        self.assertProblem("distinto", library=choose(ONE, "sda"), backup=choose(TWO, "sda"))
        self.assertEqual(self.plan(library=choose(ONE, "sda"), downloads=choose(TWO, "sda"))["errors"], [])

    def test_one_volume_per_role(self):
        self.assertProblem("distinto", library=choose(ONE, "sda"), backup=choose(ONE, "sda"))
        for path in ("/media/Backup", "/media/Biblioteca"):
            self.disks[0]["volumes"][0]["mounts"] = [path]
            self.assertProblem("sin Confitura", library=choose(ONE, "sda"))

    def test_fstab_conflicts(self):
        for source in ("UUID=" + ONE, f'UUID="{ONE}"', "/dev/disk/by-uuid/" + ONE, "/dev/sda1",
                       "PARTUUID=part-sda", "LABEL=datos-sda"):
            self.fstab.write_text(source + " /mnt/x ext4 defaults 0 2\n")
            self.assertProblem("ya monta", library=choose(ONE, "sda"))
        self.fstab.write_text("/dev/x /media/Biblioteca/ ext4 defaults 0 2\n")
        self.assertProblem("ya usa", library=choose(ONE, "sda"))
        self.fstab.write_text("/dev/x /media/B\\151blioteca ext4 defaults 0 2\n")
        self.assertProblem("ya usa", library=choose(ONE, "sda"))
        for broken in (BEGIN, END, "\n".join([BEGIN, END, BEGIN, END])):
            self.fstab.write_text(broken + "\n")
            self.assertProblem("interpretar", library=choose(ONE, "sda"))

    def test_target(self):
        target = self.base / "media/Biblioteca"
        target.mkdir(parents=True)
        result = self.plan(library=choose(ONE, "sda"))
        self.assertFalse(result["mounts"][0]["create"])
        (target / "datos").touch()
        self.assertProblem("ocultos", library=choose(ONE, "sda"))
        (target / "datos").unlink()
        line = self.plan(library=choose(ONE, "sda"))["changes"][0][2:]
        before = self.fstab.read_text()
        self.fstab.write_text(before + "\n".join([BEGIN, line, END, ""]))
        self.disks[0]["volumes"][0]["mounts"] = ["/media/Biblioteca"]
        (target / "datos").touch()
        result = self.plan(library=choose(ONE, "sda"))
        self.assertEqual((result["errors"], result["changes"]), ([], []))
        self.assertTrue(result["mounts"][0]["mounted"])
        self.assertEqual(len(self.plan(library=choose(TWO, "sdb"))["changes"]), 2)
        self.fstab.write_text(before)
        self.disks[0]["volumes"][0]["mounts"] = []
        (target / "datos").unlink()
        target.rmdir()
        target.symlink_to(self.base)
        self.assertProblem("simbólico", library=choose(ONE, "sda"))

    def test_foreign_lines_in_block(self):
        for line in ("/dev/x /mnt/x ext4 defaults 0 2", "# nota", f"UUID={ONE} /media/Biblioteca ext4 x 0 2\n" * 2):
            self.fstab.write_text("\n".join([BEGIN, line, END, ""]))
            self.assertProblem("ajenas", backup=choose(TWO, "sdb"))
            self.assertEqual(assigned(self.disks, self.fstab), {})
        self.fstab.write_text(f"{BEGIN}\nUUID={ONE} /media/Biblioteca ext4 x 0 2\n{END}\n")
        self.assertEqual(assigned(self.disks[1:], self.fstab), {"library": {"uuid": ONE, "disk": None}})

    def test_plan_id(self):
        first = self.plan(library=choose(ONE, "sda"))["plan_id"]
        self.assertEqual(first, self.plan(library=choose(ONE, "sda"))["plan_id"])
        self.disks[0]["volumes"][0]["name"] = "sdc1"
        self.assertNotEqual(first, self.plan(library=choose(ONE, "sda"))["plan_id"])
        self.assertIsNone(self.plan(library=choose(ONE, "sdb"))["plan_id"])

    def test_request(self):
        good = {"roles": {"library": choose(ONE, "sda")}}
        self.assertEqual(parse_roles(good), good["roles"])
        for bad in ([], {}, {"roles": []}, {"roles": {}, "x": 1}, {"roles": {"root": choose(ONE, "sda")}},
                    {"roles": {"library": ONE}}, {"roles": {"library": {"uuid": ONE, "disk": None}}},
                    {"roles": {"library": choose(ONE + "\n/ x", "sda")}},
                    {"roles": {"library": choose(ONE + "\n", "sda")}}):
            with self.assertRaises(ValueError):
                parse_roles(bad)
