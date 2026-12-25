"""Terminal de Confitura. Sin argumentos muestra las lecturas del equipo."""

import argparse
import getpass
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid

from . import account, apps, catalog, formatting, settings, update
from .apply import ERRORS, RECOVERY
from .client import call
from .mounts import NAMES, ROLES, SHARED, annotate, assigned, plan
from .storage import inventory
from .system import snapshot

STATES = {"running": "En marcha", "succeeded": "Terminado", "failed": "Fallido"}
OPTIONS = {"biblioteca": "library", "descargas": "downloads", "copias": "backup"}
ROLE_STATES = {"ready": "asignado", "missing": "sin asignar", "disconnected": "no conectado",
               "unknown": "sin datos"}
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


def finish(answer, done, errors, recovery=RECOVERY, patience=0):
    """Espera al trabajo y muestra el resultado. patience son los segundos que puede no responder."""
    if answer.get("error") == "busy":
        return warn("Hay otro trabajo o una instalación en curso. No se ha cambiado nada.")
    job, silent = answer["job"], 0
    while job["state"] == "running":
        time.sleep(1)
        try:
            job = call("job.get", {"id": job["id"]})["job"]
            silent = 0
        except (OSError, ValueError):
            silent += 1
            if silent > patience:
                raise
            if silent == 60:
                print("Sigue en marcha. Confitura todavía no responde.")
    if job["state"] == "succeeded":
        print(done)
        return 0
    return warn({**ERRORS, **errors}.get(job["error"], job["error"]) + " " + recovery[job["recovery"]])


def format_disk(options):
    call("job.list")  # Comprueba el permiso antes de preguntar nada.
    disks = inventory()
    if disks is None:
        return warn("No se han podido consultar los discos.")
    if not options.disco:
        for disk in disks:
            reason = formatting.problem(disk)
            print(disk["name"], disk["id"] or "sin identificar", disk["model"] or "modelo sin datos",
                  "· " + (reason or "Se puede formatear"))
        return 0
    result = formatting.preview(options.disco, disks)
    if result["errors"]:
        return warn("\n".join(result["errors"]))
    disk = result["disk"]
    print(f"Disco {disk['name']} · {disk['model'] or 'modelo sin datos'} · {disk['size_bytes'] / 1e9:.1f} GB")
    print("Número de serie:", disk["serial"])
    print("Quedó a medias en un formateo anterior." if disk["interrupted"] else
          "No se reconoce su contenido. Eso no garantiza que no tenga datos.")
    print("Se borrará todo y no se podrá recuperar.")
    try:
        typed = input("Escribe los 4 últimos caracteres del número de serie: ").strip()
    except EOFError:
        typed = ""
    if not typed or typed.upper() != disk["serial"][-4:].upper():
        return warn("No coinciden. No se ha cambiado nada.")
    answer = call("storage.format", {"disk": disk["id"], "issued": result["issued"],
                                     "format_id": result["format_id"], "confirm": typed}, str(uuid.uuid4()))
    return finish(answer, "Disco formateado. Asígnalo con sudo confitura montajes", formatting.ERRORS)


def install(options):
    call("job.list")  # Comprueba el permiso antes de preguntar nada.
    disks = inventory()
    result = apps.preview(options.app, disks, assigned(disks or []))
    if result["errors"]:
        return warn("\n".join(result["errors"]))
    if result["installed"]:
        print(f"{result['name']} ya está instalado. Se repetirá la configuración con la contraseña nueva.")
    else:
        print(f"Se instalará {result['name']} desde los repositorios de este equipo.")
    print(f"Compartirá {result['path']} con el usuario {result['user']}, solo en tu red.")
    for text in result["warnings"]:
        print("Aviso:", text)
    print("Elige una contraseña para las carpetas, distinta de la de Confitura.")
    print("De 10 a 64 caracteres, sin tildes ni eñes.")
    try:
        password = getpass.getpass("Contraseña: ")
        repeated = getpass.getpass("Repítela: ")
    except EOFError:
        return warn("\nNo se ha cambiado nada.")
    if password != repeated:
        return warn("No coinciden. No se ha cambiado nada.")
    if not apps.valid_password(password) or account.weak(password):
        return warn("La contraseña no vale o es demasiado fácil. No se ha cambiado nada.")
    print("Instalando. Puede tardar varios minutos.")
    answer = call("app.install", {"app": options.app, "plan_id": result["plan_id"], "password": password},
                  str(uuid.uuid4()))
    return finish(answer, f"{result['name']} está listo. Abre \\\\IP-DE-LA-RASPBERRY\\{result['share']} en Windows o "
                  f"smb://IP-DE-LA-RASPBERRY/{result['share']} en Mac, con el usuario {result['user']}.",
                  apps.ERRORS, {**RECOVERY, **apps.RECOVERY})


DONE = {"start": "Samba está en marcha.",
        "stop": "Samba está detenido y seguirá así al reiniciar. Para volver a usarlo: sudo confitura iniciar samba",
        "update": "Samba está actualizado.",
        "remove": "Samba está desinstalado. Tus archivos, la configuración y la cuenta familia se conservan."}
MANAGE = {"iniciar": "start", "detener": "stop", "actualizar": "update", "desinstalar": "remove"}


def manage(options):
    if options.app == "confitura":
        return update_confitura()
    call("job.list")  # Comprueba el permiso antes de preguntar nada.
    action = MANAGE[options.command]
    current = apps.status()
    if current != "managed":
        return warn(apps.ERRORS["app_absent" if current == "absent" else "app_foreign"])
    if action == "remove":
        print("Se desinstalará Samba. Tus archivos, la configuración y la cuenta familia se conservan.")
        try:
            if input("¿Continuar? [s/N] ").strip().lower() not in ("s", "si", "sí"):
                print("No se ha cambiado nada.")
                return 0
        except EOFError:
            return warn("\nNo se ha cambiado nada.")
    if action in ("update", "remove"):
        print("Puede tardar varios minutos.")
    answer = call("app.manage", {"app": options.app, "action": action}, str(uuid.uuid4()))
    return finish(answer, DONE[action], apps.ERRORS, {**RECOVERY, **apps.RECOVERY})


def show_version(options):
    """Solo lee: no hace falta permiso de administración."""
    current = update.describe()
    print("Confitura", current["version"] or "sin datos")
    if current["available"]:
        print(f"Hay una versión nueva: {current['available']}. Instálala con sudo confitura actualizar confitura")
    return 0


def update_confitura():
    call("job.list")  # Comprueba el permiso antes de preguntar nada.
    current = update.describe()
    if not current["enabled"]:
        return warn(update.ERRORS["no_key"])
    print("Consultando las versiones publicadas en GitHub.")
    code = finish(call("update.check", {}, str(uuid.uuid4())), "Consulta terminada.", update.ERRORS, update.RECOVERY)
    if code:
        return code
    current = update.describe()
    if not current["available"]:
        print(f"Confitura {current['version']} es la última versión.")
        return 0
    print(f"Se actualizará de {current['version']} a {current['available']}. "
          "El panel dejará de responder un momento y habrá que volver a entrar.")
    print("Tus ajustes, discos y aplicaciones no cambian. Si algo falla, vuelve la versión anterior.")
    try:
        if input("¿Continuar? [s/N] ").strip().lower() not in ("s", "si", "sí"):
            print("No se ha cambiado nada.")
            return 0
    except EOFError:
        return warn("\nNo se ha cambiado nada.")
    answer = call("update.install", {"version": current["available"]}, str(uuid.uuid4()))
    return finish(answer, f"Confitura {current['available']} está en marcha.", update.ERRORS, update.RECOVERY, 1800)


def applications(options):
    """Solo lee: no hace falta permiso de administración."""
    if not options.apps and not options.copias:
        for app in catalog.describe()["apps"]:
            print(f"{app['id']:<13}{app['name']}: {app['summary']}" + (" (instalada)" if app["installed"] else ""))
        print("\nPerfiles:")
        for profile in catalog.describe()["profiles"]:
            print(f"  {profile['name']}: {' '.join(profile['apps']) or 'ninguna'}"
                  + (" --copias" if profile["backup"] else ""))
        return 0
    disks = inventory()
    result = catalog.plan(list(dict.fromkeys(options.apps)), options.copias, disks, assigned(disks or []))
    print("Vista previa. Por ahora Confitura solo instala Samba, con sudo confitura instalar samba")
    for app in result["apps"]:
        print(f"{app['name']}: " + ("ya está instalada" if app["installed"] else f"se instalaría desde {app['source']}")
              + (f". Hace falta para {', '.join(app['required_by'])}" if app["required_by"] else ""))
        if app["credentials"]:
            print("  Pedirá: " + ", ".join(app["credentials"]))
    for role in result["roles"]:
        print(f"Disco para {role['name']}: {ROLE_STATES[role['state']]}")
    if result["backup"]:
        print("Copia local: diaria. Todavía no se programa desde Confitura.")
    if result["kept"]:
        print("Se conservan sin cambios: " + ", ".join(result["kept"]))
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
    preview = plan(roles, disks, busy=apps.in_use())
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
    return finish(answer, "Cambios aplicados.", {})


def change_settings(options):
    call("job.list")  # Comprueba el permiso antes de preguntar nada.
    current = settings.current()
    wanted = {"hostname": options.nombre or current["hostname"], "timezone": options.zona or current["timezone"]}
    if not options.nombre and not options.zona:  # Repetir el valor actual sirve para completar un cambio.
        print("Nombre:", current["hostname"] or "sin datos")
        print("Zona horaria:", current["timezone"] or "sin datos")
        return 0
    if not settings.valid_name(wanted["hostname"]):
        return warn("El nombre debe tener de 1 a 63 letras sin tilde, números o guiones, y no solo números.")
    if wanted["timezone"] not in settings.describe()["zones"]:
        return warn("Zona horaria desconocida. Un ejemplo es Europe/Madrid.")
    answer = call("system.settings", wanted, str(uuid.uuid4()))
    return finish(answer, f"El equipo se llama {wanted['hostname']} y usa la hora de {wanted['timezone']}.",
                  settings.ERRORS, {**RECOVERY, **settings.RECOVERY})


def restore_access():
    if os.geteuid():
        raise PermissionError
    if not (account.CONFIG / "managed").exists():
        return warn("Confitura no está instalado en este equipo.")
    print("Se quitará la contraseña del panel y tendrás que crear otra con un código nuevo.")
    print("Tus archivos, los discos y el historial de trabajos no cambian.")
    try:
        if input("¿Continuar? [s/N] ").strip().lower() not in ("s", "si", "sí"):
            print("No se ha cambiado nada.")
            return 0
    except EOFError:
        return warn("\nNo se ha cambiado nada.")
    try:
        code = account.reset()
    except BlockingIOError:
        return warn("Hay un trabajo o una instalación en curso. No se ha cambiado nada.")
    except (OSError, sqlite3.Error, subprocess.SubprocessError):
        return warn("No se ha podido completar. Puedes repetir la orden sin riesgo. "
                    "Si vuelve a fallar, revisa sudo journalctl -u confitura.service -n 50")
    if not account.ready():
        return warn("La cuenta se ha quitado, pero el panel no responde. "
                    "Revisa sudo journalctl -u confitura.service -n 50 y repite esta orden.")
    url = account.address()
    print("Abre " + (url or "la dirección del panel") + " en el navegador, o recarga la página si ya la tenías abierta.")
    print("Código válido 15 minutos: " + code)
    return 0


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
    command = commands.add_parser("formatear", help="borra un disco sin contenido reconocible y lo prepara",
                                  description="Sin disco muestra cuáles se pueden formatear.")
    command.add_argument("disco", nargs="?", metavar="IDENTIFICADOR", help="por ejemplo serial:1234")
    command = commands.add_parser("ajustes", help="muestra o cambia el nombre del equipo y la zona horaria",
                                  description="Sin opciones muestra los ajustes actuales.")
    command.add_argument("--nombre", help="por ejemplo servidor")
    command.add_argument("--zona", help="por ejemplo Europe/Madrid")
    commands.add_parser("restablecer", help="crea un código nuevo si has olvidado la contraseña o ha caducado",
                        description="Quita la contraseña del panel y da un código para crear otra. No borra datos.")
    command = commands.add_parser("aplicaciones", help="muestra el catálogo o qué haría falta para instalar",
                                  description="Sin aplicaciones muestra el catálogo. No instala nada.")
    command.add_argument("apps", nargs="*", metavar="APLICACIÓN", help="por ejemplo sonarr")
    command.add_argument("--copias", action="store_true", help="incluye la copia local diaria")
    command = commands.add_parser("instalar", help="instala una aplicación o cambia su contraseña",
                                  description="Pide la contraseña de las carpetas compartidas.")
    command.add_argument("app", choices=list(apps.APPS), help="por ahora, solo samba")
    commands.add_parser("version", help="muestra la versión de Confitura")
    for name, text in (("iniciar", "inicia una aplicación detenida"), ("detener", "la detiene, también al reiniciar"),
                       ("actualizar", "instala su última versión"),
                       ("desinstalar", "la quita y conserva tus archivos y su configuración")):
        own = ["confitura"] if name == "actualizar" else []
        commands.add_parser(name, help=text).add_argument(
            "app", choices=[*apps.APPS, *own], help="samba o confitura" if own else "por ahora, solo samba")
    options = parser.parse_args(arguments)
    if options.command == "aplicaciones" and not set(options.apps) <= set(catalog.APPS):
        parser.error("aplicación desconocida. Consulta confitura aplicaciones")
    if options.command is None:
        print(json.dumps(snapshot(), indent=2))
        return 0
    try:
        return {"trabajos": lambda options: show_jobs(), "montajes": mounts,
                "formatear": format_disk, "aplicaciones": applications, "instalar": install,
                "ajustes": change_settings, "version": show_version,
                **dict.fromkeys(MANAGE, manage),
                "restablecer": lambda options: restore_access()}[options.command](options)
    except PermissionError:
        return warn("Hace falta permiso de administración. Usa sudo confitura " + options.command)
    except (OSError, ValueError, KeyError):
        return warn(DOWN)


if __name__ == "__main__":
    sys.exit(main())
