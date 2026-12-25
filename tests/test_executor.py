"""Ejecutor sobre un socket temporal, sin root. Las operaciones de prueba solo existen aquí."""
import fcntl
import io
import json
import os
import socket
import threading
import time
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from confitura import __main__ as terminal
from confitura.client import call
from confitura.executor import Executor
from confitura.jobs import KEEP, Failure, Jobs, Operation

SECRET = "contraseña-de-prueba"


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.locks = (self.dir / "a.lock", self.dir / "b.lock")
        self.gate = threading.Event()
        self.addCleanup(self.finish)
        self.runs = []
        self.operations = {"test.run": Operation(("primero",), self.parse, self.run_test, self.recover_test)}
        self.path = self.start()

    def finish(self):
        """Espera al trabajo en marcha antes de borrar su carpeta."""
        self.gate.set()
        with self.executor.busy:
            pass

    @staticmethod
    def parse(args):
        if set(args) != {"mode", "password"} or args["mode"] not in ("ok", "wait", "fail", "crash", "step"):
            raise ValueError
        return args, {"mode": args["mode"]}

    def run_test(self, params, step, job):
        self.runs.append(params["mode"])
        step("primero")
        if params["mode"] == "wait":
            self.gate.wait(10)
        elif params["mode"] == "fail":
            raise Failure("disk_busy", "restored")
        elif params["mode"] == "crash":
            raise RuntimeError(params["password"])
        elif params["mode"] == "step":
            step(params["password"])

    @staticmethod
    def recover_test(job):
        if job["summary"]["mode"] == "crash":
            raise RuntimeError(SECRET)
        return "failed", "interrupted", "restored"

    def start(self, peers=None, operations=None, **options):
        self.executor = Executor(self.dir, {os.getuid(): "panel"} if peers is None else peers,
                                 self.operations if operations is None else operations,
                                 self.locks, **options)
        path = self.dir / (uuid.uuid4().hex[:8] + ".sock")
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        listener.bind(str(path))
        listener.listen()
        self.executor.recover()
        threading.Thread(target=self.executor.serve, args=(listener,), daemon=True).start()
        return path

    def request(self, mode="ok", request_id=None, **extra):
        return call("test.run", {"mode": mode, "password": SECRET, **extra},
                    request_id or str(uuid.uuid4()), path=self.path)

    def wait(self, job):
        for _ in range(500):
            current = call("job.get", {"id": job}, path=self.path)["job"]
            if current["state"] != "running":
                # El trabajo termina antes de soltar los bloqueos.
                with self.executor.busy:
                    return current
            time.sleep(0.01)
        self.fail("El trabajo no termina")

    def raw(self, data):
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(5)
            conn.connect(str(self.path))
            conn.sendall(data)
            return json.loads(conn.recv(65536))

    def test_results(self):
        expected = {"ok": ("succeeded", None, "not_needed"), "fail": ("failed", "disk_busy", "restored"),
                    "crash": ("failed", "internal", "manual"), "step": ("failed", "internal", "manual")}
        log = io.StringIO()
        with redirect_stderr(log):
            for mode, result in expected.items():
                job = self.wait(self.request(mode)["job"]["id"])
                self.assertEqual((job["state"], job["error"], job["recovery"]), result)
                self.assertEqual((job["step"], job["origin"]), ("primero", "panel"))
                self.assertGreaterEqual(job["finished_at"], job["created_at"])
        self.assertEqual(len(call("job.list", path=self.path)["jobs"]), 4)
        self.assertIn("RuntimeError", log.getvalue())
        self.assertNotIn(SECRET, log.getvalue())
        self.assertNotIn(SECRET.encode(), (self.dir / "jobs.sqlite").read_bytes())
        self.assertNotIn(SECRET, json.dumps(call("job.list", path=self.path), ensure_ascii=False))

    def test_invalid_requests(self):
        valid = {"op": "test.run", "args": {"mode": "ok", "password": ""}, "request_id": str(uuid.uuid4())}
        cases = [b"\n", b"[]\n", b"\xff\n", b"[" * 9000 + b"\n", b"{}\n{}\n", b"x" * 20000]
        cases += [json.dumps({**valid, **change}).encode() + b"\n" for change in (
            {"op": 1}, {"args": []}, {"request_id": "x"}, {"request_id": None}, {"extra": 1},
            {"args": {"mode": "ok"}}, {"args": {"mode": "rm", "password": ""}},
            {"op": "job.list", "args": {}}, {"op": "job.get", "args": {"id": "x"}})]
        cases += [b'{"op": "job.list", "args": {"x": 1}}\n', b'{"op": "job.get", "args": {"id": "../../x"}}\n']
        for data in cases:
            with self.subTest(data=data[:60]):
                self.assertEqual(self.raw(data), {"error": "invalid"})
        self.assertEqual(self.raw(b'{"op": "sh", "args": {}}\n'), {"error": "unknown_operation"})
        self.assertEqual(call("job.get", {"id": "0" * 16}, path=self.path), {"error": "not_found"})
        self.assertEqual(self.runs, [])

    def test_other_identity(self):
        self.path = self.start(peers={os.getuid() + 1: "panel"})
        self.assertEqual(self.request(), {"error": "forbidden"})
        self.assertEqual(call("job.list", path=self.path), {"error": "forbidden"})
        self.assertEqual(self.runs, [])

    def test_slow_request(self):
        self.path = self.start(timeout=0.2)
        started = time.monotonic()
        with socket.socket(socket.AF_UNIX) as conn, redirect_stderr(io.StringIO()):
            conn.settimeout(5)
            conn.connect(str(self.path))
            try:
                for _ in range(20):
                    conn.sendall(b" ")
                    time.sleep(0.05)
            except OSError:
                pass  # El ejecutor corta la conexión al agotar el plazo.
            self.assertLess(time.monotonic() - started, 0.9)
        self.assertEqual(call("job.list", path=self.path), {"jobs": []})

    def test_exclusion_and_repetition(self):
        request_id = str(uuid.uuid4())
        job = self.request("wait", request_id)["job"]
        self.assertEqual(self.request(), {"error": "busy"})
        self.assertEqual(self.request("wait", request_id)["job"]["id"], job["id"])
        self.assertEqual(self.request("ok", request_id), {"error": "conflict"})
        with open(self.locks[1]) as lock, self.assertRaises(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.gate.set()
        self.assertEqual(self.wait(job["id"])["state"], "succeeded")
        self.assertEqual(self.request("wait", request_id)["job"]["state"], "succeeded")
        self.assertEqual(self.runs, ["wait"])
        with open(self.locks[1]) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.request(), {"error": "busy"})
        self.assertEqual(self.wait(self.request()["job"]["id"])["state"], "succeeded")

    def test_concurrent_repetition(self):
        request_id, answers = str(uuid.uuid4()), []
        threads = [threading.Thread(target=lambda: answers.append(self.request("wait", request_id)))
                   for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len({answer["job"]["id"] for answer in answers}), 1)
        self.assertEqual(self.runs, ["wait"])

    def test_lock_links_are_not_followed(self):
        self.locks[0].symlink_to(self.dir / "otro")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.request(), {"error": "internal"})
        self.assertFalse((self.dir / "otro").exists())
        self.locks[0].unlink()
        self.assertIn("job", self.request())

    def test_recovery_without_lock(self):
        """Si el bloqueo no se puede abrir, el trabajo interrumpido termina y no queda en marcha."""
        jobs = Jobs(self.dir / "jobs.sqlite")
        job = jobs.create(str(uuid.uuid4()), "test.run", "panel", {})
        self.locks[0].unlink(missing_ok=True)
        self.locks[0].symlink_to("/x")
        with redirect_stderr(io.StringIO()):
            self.executor.recover()
            with self.executor.busy:
                pass
        self.assertEqual({k: jobs.get(job["id"])[k] for k in ("state", "error", "recovery")},
                         {"state": "failed", "error": "interrupted", "recovery": "manual"})

    def test_interrupted_jobs(self):
        jobs = Jobs(self.dir / "jobs.sqlite")
        created = [jobs.create(str(uuid.uuid4()), name, "panel", {"mode": mode})["id"]
                   for name, mode in (("test.run", "wait"), ("test.run", "crash"), ("retirada", "ok"))]
        self.locks[0].touch()
        with open(self.locks[0]) as installer, redirect_stderr(io.StringIO()) as log:
            fcntl.flock(installer, fcntl.LOCK_EX)
            self.path = self.start()
            # Con el instalador en marcha se puede consultar, pero no cambiar nada.
            self.assertEqual(call("job.get", {"id": created[0]}, path=self.path)["job"]["state"], "running")
            self.assertEqual(self.request(), {"error": "busy"})
            fcntl.flock(installer, fcntl.LOCK_UN)
            results = [self.wait(job) for job in created]
        self.assertEqual([(r["state"], r["error"], r["recovery"]) for r in results],
                         [("failed", "interrupted", "restored")] + [("failed", "interrupted", "manual")] * 2)
        self.assertNotIn(SECRET, log.getvalue())
        self.assertEqual(self.runs, [])
        self.assertEqual(self.wait(self.request()["job"]["id"])["state"], "succeeded")

    def test_retention(self):
        jobs = Jobs(self.dir / "otro.sqlite")
        pending = jobs.create("pendiente", "test.run", "panel", {})["id"]
        with patch("confitura.jobs.KEEP", 5):
            for number in range(8):
                jobs.finish(jobs.create(str(number), "test.run", "panel", {})["id"], "succeeded", None, None)
        self.assertEqual([job["request_id"] for job in jobs.latest()], ["7", "6", "5", "4", "3", "pendiente"])
        self.assertEqual(jobs.running()[0]["id"], pending)
        self.assertGreaterEqual(KEEP, 50)

    def test_terminal(self):
        def run(**options):
            output, errors = io.StringIO(), io.StringIO()
            with patch.object(terminal, "call", **options), redirect_stdout(output), redirect_stderr(errors):
                return terminal.main(["trabajos"]), output.getvalue(), errors.getvalue()

        with redirect_stderr(io.StringIO()):
            job = self.wait(self.request("fail")["job"]["id"])
        self.assertEqual(run(return_value={"jobs": []})[:2], (0, "Todavía no hay trabajos.\n"))
        code, output, _ = run(return_value={"jobs": [job]})
        self.assertEqual(code, 0)
        self.assertIn(job["id"] + " test.run Fallido (disk_busy)", output)
        self.assertIn("sudo", run(side_effect=PermissionError)[2])
        self.assertEqual(run(side_effect=FileNotFoundError)[0], 1)
        self.assertEqual(run(return_value={"error": "forbidden"})[0], 1)


if __name__ == "__main__":
    unittest.main()
