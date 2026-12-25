"""Avance del asistente de primer arranque. Lo guarda el panel, en su propia base de datos."""

import json

from . import catalog

STEPS = ("ajustes", "discos", "aplicaciones", "revision")
NEW = {"step": STEPS[0], "apps": [], "backup": False, "done": False}
# Para una cuenta anterior al asistente: no se abre solo.
NONE = {**NEW, "done": True}


def prepare(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS wizard (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL)")


def begin(conn):
    """Al crear la cuenta. Restablecer el acceso no repite un asistente ya empezado."""
    conn.execute("INSERT OR IGNORE INTO wizard VALUES (1, ?)", (json.dumps(NEW),))


def skip(conn):
    """Al arrancar con una cuenta. No cambia un avance existente."""
    conn.execute("INSERT OR IGNORE INTO wizard VALUES (1, ?)", (json.dumps(NONE),))


def load(conn):
    row = conn.execute("SELECT data FROM wizard").fetchone()
    if not row:
        return NONE
    data = json.loads(row[0])
    # El catálogo puede haber cambiado al actualizar Confitura.
    return {**data, "apps": [app for app in data["apps"] if app in catalog.APPS]}


def save(conn, data):
    conn.execute("INSERT OR REPLACE INTO wizard VALUES (1, ?)", (json.dumps(data),))


def parse(data):
    """Valida la petición. ValueError si no tiene la forma esperada."""
    if not isinstance(data, dict) or set(data) != set(NEW) or not isinstance(data["done"], bool):
        raise ValueError
    if not isinstance(data["step"], str) or data["step"] not in STEPS:
        raise ValueError
    apps, backup = catalog.parse({"apps": data["apps"], "backup": data["backup"]})
    return {"step": data["step"], "apps": apps, "backup": backup, "done": data["done"]}
