"""Formateo con discos simulados. Las firmas se leen también de archivos reales, sin root."""
import io
import re
import shutil
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from confitura import __main__ as terminal
from confitura.apply import ERRORS as COMMON, RECOVERY
from confitura.formatting import (ERRORS, LABEL, MARK, STEPS, TTL, Format, Formatter, annotate_format,
                                  ending, preview, problem, signatures)
from confitura.jobs import Failure

DISK = "serial:ABC123"


def disk(**extra):
    return {"id": DISK, "name": "sdb", "transport": "usb", "size_bytes": 2**31, "model": "WD", "serial": "ABC123",
            "table": None, "read_only": False, "protected": False, "volumes": [], **extra}


def part(**extra):
    return {"name": "sdb1", "type": "part", "partlabel": None, "filesystem": None, "mounts": [], **extra}


class Crash(BaseException):
    pass


class World:
    """Un disco, su unidad de systemd y las órdenes que lo cambian."""

    def __init__(self, base):
        self.state, self.dev = base / "state", base / "dev"
        self.state.mkdir()
        self.dev.mkdir()
        (self.dev / "sdb").touch()
        self.disk = disk()
        self.hidden, self.calls, self.fail_at, self.crash_at = set(), [], None, None
        self.time = 1000
        self.unit_works = True
        self.executor = Format(self.state, self.systemctl, self.inventory, lambda: self.time, lambda _: None)

    def inventory(self):
        return [self.disk] if self.disk else []

    def systemctl(self, *args, timeout=None):
        assert args == ("/usr/bin/systemctl", "start", "confitura-format.service")
        if self.unit_works:
            Formatter(self.state, self.execute, self.inventory, self.signatures, self.dev).main()
        return self.unit_works

    def signatures(self, device, size):
        found = {"gpt", "PMBR"} if self.disk["table"] == "gpt" else set()
        return found | self.hidden

    def execute(self, *args, text=None):
        self.calls.append(args)
        if self.crash_at == len(self.calls):
            raise Crash
        if self.fail_at == len(self.calls):
            return False
        if text:
            self.disk = disk(table="gpt", volumes=[part(partlabel=MARK)])
        elif "mkfs" in args[0]:
            assert args[-1] == str(self.dev / "sdb1"), args
            self.disk["volumes"][0]["filesystem"] = "ext4"
        elif "--part-label" in args:
            self.disk["volumes"][0]["partlabel"] = args[-1]
        return True


class FormatTests(unittest.TestCase):
    def setUp(self):
        self.reset()

    def reset(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.world = World(Path(directory.name))
        self.steps, self.jobs = [], 0

    def params(self, **change):
        result = preview(DISK, self.world.inventory(), lambda: self.world.time)
        self.assertEqual(result["errors"], [])
        return self.world.executor.parse({"disk": DISK, "issued": result["issued"], "format_id": result["format_id"],
                                          "confirm": "c123", **change})[0]

    def run_format(self, params=None):
        self.jobs += 1
        self.world.executor.run(params or self.params(), self.steps.append, f"job{self.jobs}")

    def assertFails(self, error, recovery, params=None):
        with self.assertRaises(Failure) as caught:
            self.run_format(params)
        self.assertEqual((caught.exception.error, caught.exception.recovery), (error, recovery))
        self.assertIn(error, {**COMMON, **ERRORS})
        self.assertFalse((self.world.state / "format/request.json").exists())

    def test_problem(self):
        self.assertIsNone(problem(disk()))
        self.assertIsNone(problem(disk(table="gpt", volumes=[part(partlabel=MARK)])))
        for change, text in (({"protected": True}, "protegido"), ({"size_bytes": 0}, "medio"),
                             ({"read_only": True}, "lectura"), ({"table": "dos"}, "contenido"),
                             ({"volumes": [part(mounts=["/x"])]}, "uso"),
                             ({"table": "gpt", "volumes": [part(filesystem="ntfs")]}, "gpt, ntfs"),
                             ({"table": "gpt", "volumes": [part(partlabel=LABEL)]}, "contenido"),
                             ({"table": "gpt", "volumes": [part(partlabel=MARK, filesystem="ext4")]}, "ext4"),
                             ({"table": "gpt", "volumes": [part(partlabel=MARK), part()]}, "contenido"),
                             ({"volumes": [part(type="disk", filesystem="crypto_LUKS")]}, "LUKS")):
            self.assertIn(text, annotate_format([disk(**change)])[0]["format_problem"])
            self.assertTrue(preview(DISK, [disk(**change)])["errors"])
        self.assertTrue(preview("serial:otro", [disk()])["errors"])
        self.assertTrue(preview(DISK, None)["errors"])
        self.assertEqual(ending(disk(serial=None, id="wwn:0x5000abcd")), "abcd")

    def test_format(self):
        self.run_format()
        self.assertEqual(self.steps, list(STEPS))
        volume, = self.world.disk["volumes"]
        self.assertEqual((volume["filesystem"], volume["partlabel"]), ("ext4", LABEL))
        # Una vez formateado, es un disco con contenido.
        self.assertIsNotNone(problem(self.world.disk))
        # La unidad no repite nada sin una petición nueva.
        calls = len(self.world.calls)
        self.world.systemctl("/usr/bin/systemctl", "start", "confitura-format.service")
        self.assertEqual(len(self.world.calls), calls)

    def test_rejections_write_nothing(self):
        world = self.world
        params = self.params()
        world.time += TTL + 1
        self.assertFails("format_expired", "not_needed", params)
        world.time -= 2 * TTL
        self.assertFails("format_expired", "not_needed", params)
        world.time = 1000
        self.assertFails("confirm_mismatch", "not_needed", self.params(confirm="x123"))
        self.assertFails("disk_changed", "not_needed", self.params(issued=999))
        for change in ({"name": "sdc"}, {"size_bytes": 5}, {"table": "gpt"}, {"protected": True}):
            world.disk = disk(**change)
            self.assertFails("disk_changed", "not_needed", params)
        world.disk = None
        self.assertFails("disk_changed", "not_needed", params)
        world.disk = disk()
        world.hidden = {"partition"}
        self.assertFails("disk_has_content", "not_needed")
        world.hidden = set()
        with patch.object(world, "signatures", side_effect=OSError):
            self.assertFails("disk_unreadable", "not_needed")
        (world.dev / "sdb").unlink()
        self.assertFails("disk_unreadable", "not_needed")
        world.unit_works = False
        self.assertFails("format_failed", "not_needed")
        self.assertEqual(world.calls, [])

    def test_disk_changes_before_the_unit_acts(self):
        world = self.world
        params, real = self.params(), world.systemctl

        def swap(*args, **options):
            world.disk = disk(size_bytes=2**40)
            return real(*args, **options)

        world.executor.command = swap
        self.assertFails("disk_changed", "not_needed", params)
        self.assertEqual(world.calls, [])

    def test_failure_and_repetition(self):
        for number in range(1, 6):
            self.reset()
            self.world.fail_at = number
            self.assertFails("format_failed", "repeat")
            self.world.fail_at = None
            # Hasta crear el sistema de archivos se puede repetir. Después hay contenido.
            if number <= 3:
                self.steps = []
                self.run_format()
            else:
                self.assertEqual(self.world.disk["volumes"][0]["filesystem"], "ext4")

    def test_interruptions(self):
        """El corte nunca repite el formateo. Informa de si el disco quedó a medias."""
        for number in range(1, 6):
            self.reset()
            self.world.crash_at = number
            with self.assertRaises(Crash):
                self.run_format()
            self.world.crash_at = None
            calls = len(self.world.calls)
            result = self.world.executor.recover({"id": "job1", "summary": {"disk": DISK}})
            self.assertEqual(result, ("succeeded", None, "not_needed") if number > 3 else
                             ("failed", "interrupted", "repeat"))
            self.assertEqual(len(self.world.calls), calls)
        # Corte entre guardar la petición y arrancar la unidad.
        self.reset()
        params = self.params()
        with patch.object(self.world.executor, "command", side_effect=Crash), self.assertRaises(Crash):
            self.run_format(params)
        result = self.world.executor.recover({"id": "job1", "summary": {"disk": DISK}})
        self.assertEqual(result, ("failed", "interrupted", "not_needed"))
        self.assertEqual(self.world.calls, [])

    def test_parse(self):
        good = {"disk": DISK, "issued": 1, "format_id": "a" * 64, "confirm": "c123"}
        self.assertNotIn("confirm", Format.parse(good)[1])
        for bad in ({}, {**good, "x": 1}, {**good, "issued": True}, {**good, "issued": "1"}, {**good, "disk": ""},
                    {**good, "format_id": "x"}, {**good, "confirm": ""}, {**good, "confirm": "12345"},
                    {**good, "confirm": None}, {**good, "password": "secreto"}):
            with self.assertRaises(ValueError):
                Format.parse(bad)

    def test_texts(self):
        panel = (Path(__file__).parents[1] / "web/panel.js").read_text()
        for code in [*ERRORS, *RECOVERY, *STEPS]:
            self.assertTrue(re.search(rf"\b{code}: '", panel), code)

    def test_terminal(self):
        world = self.world

        def call(op, args=None, request_id=None):
            if op == "job.list":
                return {"jobs": []}
            job = {"id": "x", "state": "succeeded", "error": None, "recovery": "not_needed"}
            try:
                self.run_format(world.executor.parse(args)[0])
            except Failure as error:
                job.update(state="failed", error=error.error, recovery=error.recovery)
            return {"job": job}

        def run(*arguments, reply=""):
            output = io.StringIO()
            with patch.multiple(terminal, call=call, inventory=world.inventory), \
                    patch("confitura.formatting.preview.__defaults__", (lambda: world.time,)), \
                    patch("builtins.input", return_value=reply), redirect_stdout(output), redirect_stderr(output):
                return terminal.main(["formatear", *arguments]), output.getvalue()

        self.assertIn("Se puede formatear", run()[1])
        self.assertEqual(run(DISK)[0], 1)
        self.assertEqual(run(DISK, reply="s")[0], 1)
        self.assertEqual(world.calls, [])
        world.fail_at = 1
        self.assertIn("a medias", run(DISK, reply="C123")[1])
        world.fail_at = None
        self.assertEqual(run(DISK, reply="C123")[0], 0)
        self.assertIn("contenido", run(DISK, reply="C123")[1])

    @unittest.skipUnless(all(map(shutil.which, ("/usr/sbin/wipefs", "/usr/sbin/blkid", "/usr/sbin/sfdisk",
                                                "/usr/sbin/mkfs.ext4"))), "Faltan herramientas de disco")
    def test_signatures(self):
        image, size = self.world.dev / "imagen", 64 * 2**20
        with open(image, "wb") as stream:
            stream.truncate(size)
        self.assertEqual(signatures(str(image), size), set())
        # Una partición cuya tabla se ha borrado.
        subprocess.run(["/usr/sbin/mkfs.ext4", "-q", "-E", "offset=1048576", image, "40M"], check=True,
                       stderr=subprocess.DEVNULL)
        self.assertEqual(signatures(str(image), size), {"partition"})
        with open(image, "wb") as stream:
            stream.truncate(size)
        subprocess.run(["/usr/sbin/sfdisk", "--quiet", image], check=True, text=True,
                       input=f'label: gpt\ntype=linux, name="{MARK}"\n')
        self.assertEqual(signatures(str(image), size), {"gpt", "PMBR"})
        subprocess.run(["/usr/sbin/mkfs.ext4", "-q", "-F", image], check=True, stderr=subprocess.DEVNULL)
        self.assertIn("ext4", signatures(str(image), size))
        with self.assertRaises(OSError):
            signatures(str(image) + "-no", size)


if __name__ == "__main__":
    unittest.main()
