"""Operaciones e historial de trabajos. Nunca guarda argumentos ni salidas de comandos."""

import json
import secrets
import sqlite3
import time
from contextlib import closing
from typing import Callable, NamedTuple

KEEP = 200
LISTED = 50
FIELDS = ("id", "request_id", "operation", "origin", "state", "step", "error", "recovery",
          "summary", "created_at", "finished_at")
SELECT = "SELECT " + ", ".join(FIELDS) + " FROM jobs "


class Operation(NamedTuple):
    """Operación permitida.

    parse(args) devuelve (parámetros, resumen) o lanza ValueError. El resumen se guarda
    y se muestra: no puede contener secretos.
    run(parámetros, step, id) aplica el cambio y lanza Failure si no lo consigue.
    recover(job) resuelve un trabajo interrumpido y devuelve (state, error, recovery).
    """
    steps: tuple
    parse: Callable
    run: Callable
    recover: Callable


class Failure(Exception):
    """Fallo previsto. error es un código fijo, nunca la salida de un comando."""

    def __init__(self, error, recovery="not_needed"):
        super().__init__(error)
        self.error, self.recovery = error, recovery


def _job(row):
    job = dict(zip(FIELDS, row))
    job["summary"] = json.loads(job["summary"])
    return job


class Jobs:
    def __init__(self, path):
        self.path = path
        self._write("""CREATE TABLE IF NOT EXISTS jobs (
            number INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
            request_id TEXT UNIQUE NOT NULL, operation TEXT NOT NULL, origin TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('running', 'succeeded', 'failed')),
            step TEXT, error TEXT, recovery TEXT, summary TEXT NOT NULL,
            created_at INTEGER NOT NULL, finished_at INTEGER)""")

    def _write(self, *statement):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(*statement)

    def _read(self, where, *values):
        with closing(sqlite3.connect(self.path)) as conn:
            return [_job(row) for row in conn.execute(SELECT + where, values)]

    def create(self, request_id, operation, origin, summary):
        job = secrets.token_hex(8)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("INSERT INTO jobs (id, request_id, operation, origin, state, summary, created_at)"
                         " VALUES (?, ?, ?, ?, 'running', ?, ?)",
                         (job, request_id, operation, origin, json.dumps(summary), int(time.time())))
            conn.execute("DELETE FROM jobs WHERE state != 'running' AND number <= "
                         "(SELECT MAX(number) FROM jobs) - ?", (KEEP,))
        return self.get(job)

    def step(self, job, step):
        self._write("UPDATE jobs SET step = ? WHERE id = ?", (step, job))

    def finish(self, job, state, error, recovery):
        self._write("UPDATE jobs SET state = ?, error = ?, recovery = ?, finished_at = ? WHERE id = ?",
                    (state, error, recovery, int(time.time()), job))

    def get(self, job):
        return next(iter(self._read("WHERE id = ?", job)), None)

    def by_request(self, request_id):
        return next(iter(self._read("WHERE request_id = ?", request_id)), None)

    def running(self):
        return self._read("WHERE state = 'running' ORDER BY number")

    def latest(self):
        return self._read("ORDER BY number DESC LIMIT ?", LISTED)
