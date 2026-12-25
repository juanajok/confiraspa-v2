"""Ejecutor con privilegios. Solo admite las operaciones que declara main.

Usa únicamente la biblioteca estándar. Diseño en docs/ejecutor.md.
"""

import fcntl
import json
import os
import pwd
import re
import socket
import struct
import sys
import threading
import time
from pathlib import Path

from .apply import Storage
from .apps import Install, Manage, in_use
from .backup import Backup
from .formatting import Format
from .jobs import Failure, Jobs
from .settings import Settings
from .update import Update

LIMIT = 16 * 1024
TIMEOUT = 5
CONNECTIONS = 16
REQUEST_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
JOB_ID = re.compile(r"[0-9a-f]{16}")
# El instalador de Confitura y el install.sh de Confiraspa toman estos mismos bloqueos.
LOCKS = ("/run/lock/confitura_install.lock", "/run/lock/confiraspa_install.lock")


class Rejected(Exception):
    """Petición que no crea ningún trabajo."""


def _log(event, error):
    # SECURITY: el mensaje de una excepción puede contener argumentos. Solo se
    # registra su tipo y la línea donde se produjo.
    trace = error.__traceback__
    while trace and trace.tb_next:
        trace = trace.tb_next
    where = f"{Path(trace.tb_frame.f_code.co_filename).name}:{trace.tb_lineno}" if trace else "?"
    print(f"{event}: {type(error).__name__} en {where}", file=sys.stderr, flush=True)


class Executor:
    def __init__(self, state, peers, operations, locks=LOCKS, timeout=TIMEOUT, queries=None):
        self.jobs = Jobs(Path(state) / "jobs.sqlite")
        self.peers = peers
        self.operations = operations
        self.queries = queries or {}  # Solo leen y no crean trabajos.
        self.locks = locks
        self.timeout = timeout
        self.admission = threading.Lock()
        self.busy = threading.Lock()
        self.slots = threading.BoundedSemaphore(CONNECTIONS)

    # Trabajos

    def _lock(self, wait):
        """Toma los bloqueos compartidos. None si otro proceso los tiene."""
        held = []
        try:
            for path in self.locks:
                # SECURITY: /run/lock admite archivos de cualquier usuario. No se siguen enlaces.
                held.append(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
                fcntl.flock(held[-1], fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            self._unlock(held)
            return None
        except BaseException:
            self._unlock(held)
            raise
        return held

    @staticmethod
    def _unlock(held):
        for descriptor in held:
            os.close(descriptor)

    def submit(self, name, args, request_id, origin):
        operation = self.operations[name]
        try:
            params, summary = operation.parse(args)
        except ValueError:
            raise Rejected("invalid")
        with self.admission:
            previous = self.jobs.by_request(request_id)
            if previous:
                if (previous["operation"], previous["summary"]) != (name, summary):
                    raise Rejected("conflict")
                return previous
            if not self.busy.acquire(blocking=False):
                raise Rejected("busy")
            held = None
            try:
                held = self._lock(wait=False)
                if held is None:
                    raise Rejected("busy")
                job = self.jobs.create(request_id, name, origin, summary)
                threading.Thread(target=self._run, args=(job["id"], operation, params, held)).start()
            except BaseException:
                self._unlock(held or [])
                self.busy.release()
                raise
        return job

    def _run(self, job, operation, params, held):
        def step(name):
            if name not in operation.steps:
                raise ValueError("Paso no declarado")
            self.jobs.step(job, name)

        try:
            try:
                operation.run(params, step, job)
                result = "succeeded", None, "not_needed"
            except Failure as error:
                result = "failed", error.error, error.recovery
            except Exception as error:
                _log("Trabajo fallido", error)
                result = "failed", "internal", "manual"
            self.jobs.finish(job, *result)
        finally:
            self._unlock(held)
            self.busy.release()

    def recover(self):
        """Resuelve lo que quedó a medias. No admite trabajos nuevos hasta terminar."""
        interrupted = self.jobs.running()
        if not interrupted:
            return
        self.busy.acquire()
        threading.Thread(target=self._recover, args=(interrupted,)).start()

    def _recover(self, interrupted):
        held = []
        try:
            try:
                held = self._lock(wait=True)
            except OSError as error:
                # Sin exclusión no se toca nada, pero el trabajo no puede quedar en marcha para siempre.
                _log("Bloqueo no disponible", error)
                for job in interrupted:
                    self.jobs.finish(job["id"], "failed", "interrupted", "manual")
                return
            for job in interrupted:
                try:
                    result = self.operations[job["operation"]].recover(job)
                except Exception as error:
                    _log("Recuperación fallida", error)
                    result = "failed", "interrupted", "manual"
                self.jobs.finish(job["id"], *result)
        finally:
            self._unlock(held)
            self.busy.release()

    # Protocolo

    def answer(self, data, origin):
        try:
            request = json.loads(data)
        except (ValueError, RecursionError):
            raise Rejected("invalid")
        if not isinstance(request, dict):
            raise Rejected("invalid")
        name, args = request.get("op"), request.get("args")
        if not isinstance(name, str) or not isinstance(args, dict):
            raise Rejected("invalid")
        request_id = request.get("request_id")
        if name in ("job.list", "job.get"):
            if set(request) != {"op", "args"}:
                raise Rejected("invalid")
            if name == "job.list":
                if args:
                    raise Rejected("invalid")
                return {"jobs": self.jobs.latest()}
            if set(args) != {"id"} or not isinstance(args["id"], str) or not JOB_ID.fullmatch(args["id"]):
                raise Rejected("invalid")
            job = self.jobs.get(args["id"])
            if not job:
                raise Rejected("not_found")
            return {"job": job}
        if name in self.queries:
            if set(request) != {"op", "args"} or args:
                raise Rejected("invalid")
            return self.queries[name]()
        if name not in self.operations:
            raise Rejected("unknown_operation")
        if (set(request) != {"op", "args", "request_id"} or not isinstance(request_id, str)
                or not REQUEST_ID.fullmatch(request_id)):
            raise Rejected("invalid")
        return {"job": self.submit(name, args, request_id, origin)}

    def _receive(self, conn):
        """Lee una línea o None. El plazo es para la petición completa, no para cada fragmento."""
        deadline = time.monotonic() + self.timeout
        data = b""
        while b"\n" not in data:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            conn.settimeout(remaining)
            chunk = conn.recv(4096)
            data += chunk
            if not chunk or len(data) > LIMIT:
                return None
        return data if data.index(b"\n") == len(data) - 1 else None

    def _serve(self, conn):
        try:
            with conn:
                data = self._receive(conn)
                try:
                    # SECURITY: segunda comprobación, además de los permisos del socket.
                    credentials = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
                    origin = self.peers.get(struct.unpack("3i", credentials)[1])
                    if not origin:
                        raise Rejected("forbidden")
                    if data is None:
                        raise Rejected("invalid")
                    result = self.answer(data, origin)
                except Rejected as error:
                    result = {"error": str(error)}
                except Exception as error:
                    _log("Petición fallida", error)
                    result = {"error": "internal"}
                conn.settimeout(self.timeout)
                conn.sendall(json.dumps(result).encode() + b"\n")
        except OSError as error:
            _log("Conexión interrumpida", error)
        finally:
            self.slots.release()

    def serve(self, listener):
        while True:
            self.slots.acquire()
            try:
                conn, _ = listener.accept()
            except BaseException:
                self.slots.release()
                raise
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()


def main(operations=None):
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise SystemExit("El ejecutor se inicia con confitura-executor.socket")
    peers = {0: "terminal", pwd.getpwnam("confitura-panel").pw_uid: "panel"}
    state = Path(os.environ["STATE_DIRECTORY"])
    queries = None
    if operations is None:
        backup = Backup(state)
        queries = backup.queries()
        operations = {"storage.apply": Storage(state, in_use=in_use).operation(),
                      "storage.format": Format(state).operation(), "app.install": Install(state).operation(),
                      "app.manage": Manage(state).operation(), "system.settings": Settings(state).operation(),
                      "update.check": Update(state).check(), "update.install": Update(state).install(),
                      **backup.operations()}
    executor = Executor(state, peers, operations, queries=queries)
    executor.recover()
    executor.serve(socket.socket(fileno=3))


if __name__ == "__main__":
    main()
