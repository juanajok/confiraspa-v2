"""Terminal de Confitura. Sin argumentos muestra las lecturas del equipo."""

import argparse
import json
import sys
import time
import uuid

from .apply import ERRORS, RECOVERY
from .client import call
from .mounts import NAMES, ROLES, SHARED, annotate, assigned, plan
from .storage import inventory
from .system import snapshot

STATES = {"running": "En marcha", "succeeded": "Terminado", "failed": "Fallido"}
OPTIONS = {"biblioteca": "library", "descargas": "downloads", "copias": "backup"}
DOWN = "El ejecutor no responde. Revisa sudo journalctl -u confitura-executor.service -n 50"


def warn(text):
    print(text, file=sys.stderr)
    return 1


def show_jobs():
    jobs = call("job.list")["jobs"]
    if not jobs:
        print("Todavía no hay trabajos.")
    for job in jobs:
        created = time.strftime("%Y-%m-%d %H:%M", time.localtime(job["created_at"]))
        detail = job["error"] or job["step"] if job["state"] != "succeeded" else None
        print(created, job["id"], job["operation"], STATES[job["state"]] + (f" ({detail})" if detail else ""))
    return 0


def show_mounts(disks, current):
    for role, name in NAMES.items():
        choice = current.get(role)
        state = "sin asignar" if not choice else choice["uuid"] + ("" if choice["disk"] else " (no conectado)")
        print(f"{name}: {state}")
    if current.get("library") and current["library"] == current.get("downloads"):
        print(f"Biblioteca y Descargas comparten el disco, montado en {SHARED}")
    print("Volúmenes que se pueden asignar:")
    volumes = [(d, v) for d in annotate(disks) for v in d["volumes"] if not v["unavailable"]]
    for disk, volume in volumes:
        print(" ", volume["uuid"], volume["name"], volume["label"] or "sin etiqueta", disk["id"])
    if not volumes:
        print("  Ninguno. Hace falta un volumen ext4 en un disco sin proteger.")
    return 0


def mounts(options):
    call("job.list")  # Comprueba el permiso antes de preguntar nada.
    disks = inventory()
    if disks is None:
        return warn("No se han podido consultar los discos.")
    roles = assigned(disks)
    changes = {role: getattr(options, name) for name, role in OPTIONS.items() if getattr(options, name)}
    removed = {OPTIONS[name] for name in options.quitar}
    if not changes and not removed:
        return show_mounts(disks, roles)
    where = {v["uuid"]: d["id"] for d in disks for v in d["volumes"]}
    for role, volume in changes.items():
        roles[role] = {"uuid": volume, "disk": where.get(volume)}
    roles = {role: choice for role, choice in roles.items() if role not in removed}
    preview = plan(roles, disks)
    if preview["errors"]:
        return warn("\n".join(preview["errors"]))
    if not preview["changes"] and all(m["mounted"] for m in preview["mounts"]):
        print("Sin cambios.")
        return 0
    print("Cambios en /etc/fstab:")
    print("\n".join(preview["changes"]) or "Ninguno. Se montarán los discos ya configurados.")
    try:
        if input("¿Aplicar? [s/N] ").strip().lower() not in ("s", "si", "sí"):
            print("No se ha cambiado nada.")
            return 0
    except EOFError:
        return warn("\nNo se ha cambiado nada.")
    answer = call("storage.apply", {"roles": roles, "plan_id": preview["plan_id"]}, str(uuid.uuid4()))
    if answer.get("error") == "busy":
        return warn("Hay otro trabajo o una instalación en curso. No se ha cambiado nada.")
    job = answer["job"]
    while job["state"] == "running":
        time.sleep(1)
        job = call("job.get", {"id": job["id"]})["job"]
    if job["state"] == "succeeded":
        print("Cambios aplicados.")
        return 0
    return warn(ERRORS.get(job["error"], job["error"]) + " " + RECOVERY[job["recovery"]])


def main(arguments=None):
    parser = argparse.ArgumentParser(prog="confitura")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("trabajos", help="muestra los últimos trabajos del ejecutor")
    command = commands.add_parser("montajes", help="muestra o cambia los discos de cada función",
                                  description="Sin opciones muestra la asignación actual y los volúmenes.")
    for name, role in OPTIONS.items():
        command.add_argument("--" + name, metavar="UUID", help="volumen para " + ROLES[role])
    command.add_argument("--quitar", choices=OPTIONS, action="append", default=[],
                         help="deja la función sin asignar. No borra datos")
    options = parser.parse_args(arguments)
    if options.command is None:
        print(json.dumps(snapshot(), indent=2))
        return 0
    try:
        return show_jobs() if options.command == "trabajos" else mounts(options)
    except PermissionError:
        return warn("Hace falta permiso de administración. Usa sudo confitura " + options.command)
    except (OSError, ValueError, KeyError):
        return warn(DOWN)


if __name__ == "__main__":
    sys.exit(main())
