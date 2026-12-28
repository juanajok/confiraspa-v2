"""Catálogo compartido con Forge. Calcula qué haría falta instalar, sin cambiar nada."""

import json
import os
from pathlib import Path

from . import apps as applications
from .mounts import NAMES, ROLES
from .system import unit_installed

HERE = Path(__file__).resolve()


def load():
    """El instalador copia el catálogo junto a este módulo. En el repositorio es el de Forge."""
    installed = HERE.with_name("catalog.json")
    return json.loads((installed if installed.exists() else HERE.parents[2] / "forge/catalog.json").read_text())


CATALOG = load()
APPS = CATALOG["apps"]


def installed(app, root=Path("/")):
    mark = APPS[app]["detect"]
    return os.path.exists(root / mark[1:]) if mark.startswith("/") else unit_installed(root, mark)


def status(app, root=Path("/")):
    """Situación de las que instala Confitura. None en las demás."""
    return applications.status(root, app) if app in applications.APPS else None


def describe(root=Path("/")):
    """Lo que el panel necesita para ofrecer la selección."""
    keys = ("name", "category", "summary", "note")
    return {
        "categories": CATALOG["categories"],
        "apps": [{"id": app, "installed": installed(app, root), **{key: spec.get(key) for key in keys}}
                 for app, spec in APPS.items()],
        "profiles": [{"id": profile, "name": spec["name"], "summary": spec["summary"],
                      "apps": spec["apps"]["enabled"], "backup": "backup" in spec}
                     for profile, spec in CATALOG["profiles"].items()],
    }


def parse(data):
    """Valida la petición. ValueError si no tiene la forma esperada."""
    if not isinstance(data, dict) or set(data) != {"apps", "backup"} or not isinstance(data["backup"], bool):
        raise ValueError
    apps = data["apps"]
    if not isinstance(apps, list) or not all(isinstance(app, str) and app in APPS for app in apps):
        raise ValueError
    if len(set(apps)) != len(apps):
        raise ValueError
    return apps, data["backup"]


def resolve(chosen):
    """Selección efectiva en el orden del catálogo: lo elegido y lo que necesita."""
    selected = set(chosen)
    while True:
        # Cada requisito es una lista de alternativas. Si no hay ninguna se añade la primera.
        missing = {group[0] for app in selected for group in APPS[app]["requires"] if not selected & set(group)}
        if not missing:
            return [app for app in APPS if app in selected]
        # De una en una y en orden: añadir una puede cubrir otro requisito.
        selected.add(next(app for app in APPS if app in missing))


def plan(chosen, backup, disks, assigned, root=Path("/")):
    """Vista previa. disks vale None si no se han podido consultar."""
    selected = resolve(chosen)
    apps = []
    for app in selected:
        spec = APPS[app]
        ready = installed(app, root)
        apps.append({
            "id": app, "name": spec["name"], "installed": ready, "status": status(app, root),
            "running": applications.running(root, app=app) if app in applications.APPS else None,
            # Solo se explica lo que no ha elegido la persona.
            "required_by": [] if app in chosen else [
                APPS[other]["name"] for other in selected if any(app in group for group in APPS[other]["requires"])],
            "source": spec["source"], "port": spec["port"], "note": spec.get("note"),
            "roles": [NAMES[role] for role in spec["roles"]],
            "credentials": [] if ready else [CATALOG["credentials"][key] for key in spec["credentials"]],
            "data": spec["data"],
        })
    roles = []
    for role, path in ROLES.items():
        users = [APPS[app]["name"] for app in selected if role in APPS[app]["roles"]]
        if backup and role == "backup":
            users.append("Copia local")
        if not users:
            continue
        choice = assigned.get(role)
        if disks is None:
            state = "unknown"
        elif not choice:
            state = "missing"
        else:
            state = "ready" if choice["disk"] else "disconnected"
        roles.append({"name": NAMES[role], "path": path, "needed_by": users, "state": state})
    defaults = CATALOG["common"]["backup_defaults"]
    return {
        "apps": apps,
        "roles": roles,
        # Quitar una aplicación de la selección no la desinstala.
        "kept": [spec["name"] for app, spec in APPS.items() if app not in selected and installed(app, root)],
        "backup": {"schedule": defaults["schedule"], "retention": defaults["retention"]} if backup else None,
    }
