import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from confitura.system import snapshot


class SystemTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.proc = Path(directory.name)
        (self.proc / "uptime").write_text("123.75 80.32\n")
        (self.proc / "meminfo").write_text(
            "MemTotal: 1024 kB\nMemFree: 2 kB\nMemAvailable: 256 kB\n"
        )

    def test_measurements(self):
        result = snapshot(self.proc, self.proc)
        self.assertEqual(result["uptime_seconds"], 123)
        self.assertEqual(result["memory"], {
            "total_bytes": 1048576, "available_bytes": 262144
        })
        self.assertGreater(result["root_disk"]["total_bytes"], 0)

    @patch("confitura.system.socket.gethostname", side_effect=OSError)
    def test_unavailable_fields_are_independent(self, _hostname):
        missing = self.proc / "missing"
        result = snapshot(self.proc, missing)
        self.assertIsNone(result["hostname"])
        self.assertIsNone(result["root_disk"])
        self.assertIsNotNone(result["memory"])
        self.assertIsNone(snapshot(missing)["uptime_seconds"])

    def test_invalid_readings_are_unknown(self):
        for uptime, available in [("", "1 MB"), ("inf", "2048 kB"), ("-1", "-1 kB")]:
            with self.subTest(uptime=uptime):
                (self.proc / "uptime").write_text(uptime)
                (self.proc / "meminfo").write_text(
                    f"MemTotal: 1024 kB\nMemAvailable: {available}\n"
                )
                result = snapshot(self.proc)
                self.assertIsNone(result["uptime_seconds"])
                self.assertIsNone(result["memory"])
