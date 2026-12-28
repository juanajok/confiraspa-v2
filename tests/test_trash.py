import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from confitura.mounts import ROLES, TRASH

UNIT = Path(__file__).parents[1] / "deploy/confitura-trash.service"


class TrashTest(unittest.TestCase):
    """La orden de la unidad, ejecutada sobre una carpeta de ensayo."""

    def setUp(self):
        text = UNIT.read_text()
        self.folder = f"{ROLES['library']}/{TRASH}"
        line, = [line for line in text.splitlines() if line.startswith("ExecStart=")]
        self.command = shlex.split(line.removeprefix("ExecStart="))
        self.assertIn(f"ConditionPathIsDirectory={self.folder}\n", text)
        self.assertEqual(self.command[:2], ["/usr/bin/find", self.folder])
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.trash = self.base / TRASH
        (self.trash / "Fotos/2026").mkdir(parents=True)
        (self.trash / "Fotos/2026/foto").write_text("x")
        (self.base / "fuera").mkdir()
        (self.base / "fuera/intacto").write_text("x")
        (self.trash / "enlace").symlink_to(self.base / "fuera")

    def empty(self, age):
        command = [str(self.trash) if part == self.folder else age if part == "+29" else part for part in self.command]
        subprocess.run(command, check=True)

    def test_recent_files_stay(self):
        self.empty("+29")
        self.assertTrue((self.trash / "Fotos/2026/foto").exists())

    def test_old_files_go_without_following_links(self):
        self.empty("-1")  # Como si todo llevara ya más de 30 días.
        self.assertEqual((os.listdir(self.trash), os.listdir(self.base / "fuera")), ([], ["intacto"]))


if __name__ == "__main__":
    unittest.main()
