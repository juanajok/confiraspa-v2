"""Código de alta y restablecimiento, sin root ni systemd."""
import fcntl
import io
import json
import sqlite3
import subprocess
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from confitura import __main__ as terminal
from confitura import account


class AccountTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        (self.dir / "managed").touch()
        (self.dir / "san").write_text("IP:127.0.0.1,IP:192.168.1.40\n")
        self.db = self.dir / "admin.sqlite"
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE owner (id INTEGER)")
            conn.execute("INSERT INTO owner VALUES (1)")
        self.calls = []
        values = {"CONFIG": self.dir, "DATABASE": self.db, "LOCK": str(self.dir / "lock"), "ready": lambda: True}
        for name, value in values.items():
            self.patch(patch.object(account, name, value))
        self.patch(patch.object(account.subprocess, "run", lambda args, check: self.calls.append(args[1])))
        self.patch(patch("os.geteuid", lambda: 0))

    def patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_reset(self, answer="s"):
        out, err = io.StringIO(), io.StringIO()
        with patch("builtins.input", side_effect=[answer]), redirect_stdout(out), redirect_stderr(err):
            status = terminal.main(["restablecer"])
        return status, out.getvalue(), err.getvalue()

    def owners(self):
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute("SELECT count(*) FROM owner").fetchone()[0]

    def test_code(self):
        path = self.dir / "pair.json"
        code = account.issue(path)
        self.assertRegex(code, r"^([0-9a-f]{4}-){3}[0-9a-f]{4}$")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(code.replace("-", ""), path.read_text())
        for typed in (code, code.upper(), " " + code.replace("-", " ") + "\n", code.replace("-", "")):
            self.assertEqual(account.digest(typed), json.loads(path.read_text())["digest"])
        self.assertNotEqual(account.digest(account.issue(path)), account.digest(code))

    def test_weak_passwords(self):
        for password in (" " * 12, "a" * 20, "123456789012", "210987654321", "abcdefghijkl", "qwertyuiopas",
                         "sandiasandia", "Contraseña12", "raspberrypi2026", "Confitura2026!"):
            self.assertTrue(account.weak(password), password)
        for password in ("caballo farola nube", "micasa-micasa-2026", "Nq7xGk2LpZ4w", "confitura de higos"):
            self.assertFalse(account.weak(password), password)

    def test_reset(self):
        status, out, _ = self.run_reset()
        self.assertEqual(status, 0)
        self.assertEqual((self.calls, self.owners()), (["stop", "start"], 0))
        self.assertIn("https://192.168.1.40:8443/", out)
        code = out.split("minutos: ")[1]
        self.assertEqual(account.digest(code), json.loads((self.dir / "pair.json").read_text())["digest"])
        # Repetirlo, incluso sin base de datos, no crea un archivo a nombre de root.
        self.db.unlink()
        self.assertEqual(self.run_reset()[0], 0)
        self.assertFalse(self.db.exists())

    def test_nothing_changes(self):
        self.assertEqual(self.run_reset("n")[0], 0)
        with open(self.dir / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            status, _, err = self.run_reset()
            self.assertEqual(status, 1)
            self.assertIn("en curso", err)
        with patch("os.geteuid", lambda: 1000):
            status, _, err = self.run_reset()
            self.assertEqual(status, 1)
            self.assertIn("sudo confitura restablecer", err)
        self.assertEqual((self.calls, self.owners()), ([], 1))

    def test_failures(self):
        # Si no se puede guardar el código, la cuenta sigue y el panel vuelve a arrancar.
        with patch.object(account, "issue", side_effect=OSError):
            self.assertEqual(self.run_reset()[0], 1)
        self.assertEqual((self.calls, self.owners()), (["stop", "start"], 1))
        with patch.object(account.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "systemctl")):
            self.assertEqual(self.run_reset()[0], 1)
        self.assertEqual(self.owners(), 1)
        with patch.object(account, "ready", lambda: False):
            status, out, err = self.run_reset()
        self.assertEqual(status, 1)
        self.assertNotIn("minutos:", out)
        self.assertIn("no responde", err)


if __name__ == "__main__":
    unittest.main()
