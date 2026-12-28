"""Terminal de Confitura. Sin argumentos muestra las lecturas del equipo."""

import argparse
import getpass
import json
import os
import subprocess
import sys
import time
import uuid

from . import account, apps, backup, catalog, formatting, settings, update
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


def safe(text):
    """SECURITY: un disco ajeno puede llevar en su etiqueta órdenes para la terminal."""
    return "".join(c if c.isprintable() else "?" for c in str(text))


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
        print(" ", volume["uuid"], volume["name"], safe(volume["label"] or "sin etiqueta"), safe(disk["id"]))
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
            print(disk["name"], safe(disk["id"] or "sin identificar"), safe(disk["model"] or "modelo sin datos"),
                  "· " + (reason or "Se puede formatear"))
        return 0
    result = formatting.preview(options.disco, disks)
    if result["errors"]:
        return warn("\n".join(result["errors"]))
    disk = result["disk"]
    print(f"Disco {disk['name']} · {safe(disk['model'] or 'modelo sin datos')} · {disk['size_bytes'] / 1e9:.1f} GB")
    print("Número de serie:", safe(disk["serial"]))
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
    if options.app == "samba":
        print(f"Compartirá {result['path']} con el usuario {result['user']}, solo en tu red.")
    else:
        print(f"Descargará en {result['path']}. La interfaz web pedirá el usuario {result['user']} y solo admite tu red.")
    for text in result["warnings"]:
        print("Aviso:", text)
    print("Elige una contraseña, distinta de la de Confitura.")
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
    if options.app == "samba":
        ready = (f"{result['name']} está listo. Abre \\\\IP-DE-LA-RASPBERRY\\{result['share']} en Windows o "
                 f"smb://IP-DE-LA-RASPBERRY/{result['share']} en Mac, con el usuario {result['user']}. "
                 "Lo que se borre desde la red se guarda 30 días en «Papelera de Confitura».")
    else:
        ready = (f"{result['name']} está listo. Abre http://IP-DE-LA-RASPBERRY:{result['port']}/ en tu navegador, "
                 f"con el usuario {result['user']}.")
    return finish(answer, ready, apps.errors(options.app), {**RECOVERY, **apps.recoveries(options.app)})


def done(app, action):
    name = apps.APPS[app]
    return {"start": f"{name} está en marcha.",
            "stop": f"{name} está detenido y seguirá así al reiniciar. Para volver a usarlo: sudo confitura iniciar {app}",
            "update": f"{name} está actualizado.",
            "remove": f"{name} está desinstalado. {KEPT[app]}"}[action]


KEPT = {"samba": "Tus archivos, la configuración y la cuenta familia se conservan.",
        "transmission": "Tus descargas y la configuración se conservan."}
MANAGE = {"iniciar": "start", "detener": "stop", "actualizar": "update", "desinstalar": "remove"}


def manage(options):
    if options.app == "confitura":
        return update_confitura()
    call("job.list")  # Comprueba el permiso antes de preguntar nada.
    action = MANAGE[options.command]
    current = apps.status(app=options.app)
    if current != "managed":
        return warn(apps.errors(options.app)["app_absent" if current == "absent" else "app_foreign"])
    if action == "remove":
        print(f"Se desinstalará {apps.APPS[options.app]}. {KEPT[options.app]}")
        try:
            if input("¿Continuar? [s/N] ").strip().lower() not in ("s", "si", "sí"):
                print("No se ha cambiado nada.")
                return 0
        except EOFError:
            return warn("\nNo se ha cambiado nada.")
    if action in ("update", "remove"):
        print("Puede tardar varios minutos.")
    answer = call("app.manage", {"app": options.app, "action": action}, str(uuid.uuid4()))
    return finish(answer, done(options.app, action), apps.errors(options.app),
                  {**RECOVERY, **apps.recoveries(options.app)})


def moment(value):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(value))


def show_copies(data):
    print(f"Copia diaria: {'a las ' + data['hour'] if data['enabled'] else 'desactivada'}")
    print(f"Destino: {data['path']}. Se conservan {data['keep']} copias.")
    if data["free_bytes"] is not None:
        print(f"Espacio libre: {data['free_bytes'] / 1e9:.1f} GB")
    if data["problem"]:
        warn(backup.ERRORS[data["problem"]])
    if data["late"]:
        warn("Hace más de dos días que no se completa ninguna copia.")
    last = data["last"]
    if last["error"]:
        warn(f"El último intento falló ({moment(last['at'])}): " + {**ERRORS, **backup.ERRORS}[last["error"]])
    for copy in data["copies"]:
        state = ("no coincide con los originales" if copy["differs"] else
                 f"comprobada con {copy['checked']['files']} archivos ({moment(copy['checked']['at'])})"
                 if copy["checked"] else "sin comprobar")
        size = f", {copy['files']} archivos, {copy['bytes'] / 1e9:.1f} GB" if copy["files"] is not None else ""
        print(f"  {copy['id']} ({moment(copy['finished']) if copy['finished'] else 'sin fecha'}){size}: {state}")
    if not data["copies"] and not data["problem"]:
        print("Todavía no hay copias.")
    return 0


def scheduled_copy():
    """La llama el temporizador. Si hay otro trabajo en marcha o faltan los discos, espera."""
    missing = 0
    for _ in range(180):
        try:
            answer = call("backup.run", {}, str(uuid.uuid4()))
        except PermissionError:
            raise
        except (OSError, ValueError):
            answer = {"error": "down"}
        if answer.get("error") not in ("busy", "down"):
            if "job" not in answer:
                return warn(DOWN)
            # Al encender, un disco grande puede tardar en montarse.
            job = answer["job"]
            while job["state"] == "running" and job["step"] in (None, "check"):
                time.sleep(1)
                job = call("job.get", {"id": job["id"]})["job"]
            if job["error"] != "backup_not_ready":
                return 0
            missing += 1
            if missing == 4:
                return warn(backup.ERRORS["backup_not_ready"])
            time.sleep(540)
        time.sleep(60)
    return warn("No se ha podido empezar la copia en tres horas.")


def copies(options):
    if options.programada:
        return scheduled_copy()
    data = call("backup.list")
    if options.activar or options.desactivar or options.conservar is not None:
        enabled = options.activar or (data["enabled"] and not options.desactivar)
        keep = data["keep"] if options.conservar is None else options.conservar
        answer = call("backup.configure", {"enabled": enabled, "keep": keep}, str(uuid.uuid4()))
        return finish(answer, "Copia diaria " + (f"a las {data['hour']}" if enabled else "desactivada")
                      + f". Se conservarán {keep} copias.", backup.ERRORS)
    if options.ahora:
        print("Copiando y comprobando. La primera vez puede tardar horas. Puedes cerrar esta terminal.", flush=True)
        return finish(call("backup.run", {}, str(uuid.uuid4())), "Copia terminada y comprobada.", backup.ERRORS)
    if options.comprobar:
        if not data["copies"]:
            return warn(backup.ERRORS[data["problem"]] if data["problem"] else "Todavía no hay copias.")
        answer = call("backup.check", {"copy": data["copies"][0]["id"]}, str(uuid.uuid4()))
        return finish(answer, "Los archivos restaurados coinciden con los originales.", backup.ERRORS)
    return show_copies(data)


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
    print("Vista previa. Confitura instala Samba y Transmission, con sudo confitura instalar samba o transmission")
    for app in result["apps"]:
        print(f"{app['name']}: " + ("ya está instalada" if app["installed"] else f"se instalaría desde {app['source']}")
              + (f". Hace falta para {', '.join(app['required_by'])}" if app["required_by"] else ""))
        if app["credentials"]:
            print("  Pedirá: " + ", ".join(app["credentials"]))
    for role in result["roles"]:
        print(f"Disco para {role['name']}: {ROLE_STATES[role['state']]}")
    if result["backup"]:
        print("Copia local: diaria. Se activa con sudo confitura copias --activar")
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
    except (OSError, subprocess.SubprocessError):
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
                                  description="Pide la contraseña de la aplicación.")
    command.add_argument("app", choices=list(apps.APPS), help="samba o transmission")
    commands.add_parser("version", help="muestra la versión de Confitura")
    for name, text in (("iniciar", "inicia una aplicación detenida"), ("detener", "la detiene, también al reiniciar"),
                       ("actualizar", "instala su última versión"),
                       ("desinstalar", "la quita y conserva tus archivos y su configuración")):
        own = ["confitura"] if name == "actualizar" else []
        commands.add_parser(name, help=text).add_argument(
            "app", choices=[*apps.APPS, *own], help="samba, transmission o confitura" if own else "samba o transmission")
    command = commands.add_parser("copias", help="muestra, programa o hace copias de la Biblioteca",
                                  description="Sin opciones muestra las copias y su estado.")
    group = command.add_mutually_exclusive_group()
    group.add_argument("--activar", action="store_true", help=f"copia cada día a las {backup.HOUR}")
    group.add_argument("--desactivar", action="store_true", help="deja de copiar cada día. Conserva las copias")
    group.add_argument("--ahora", action="store_true", help="hace una copia y la comprueba")
    group.add_argument("--comprobar", action="store_true", help="restaura una muestra de la última copia y la compara")
    group.add_argument("--programada", action="store_true", help=argparse.SUPPRESS)
    command.add_argument("--conservar", type=int, metavar="N", choices=range(1, backup.KEEP_MAX + 1),
                         help=f"número de copias que se conservan, de 1 a {backup.KEEP_MAX}")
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
                **dict.fromkeys(MANAGE, manage), "copias": copies,
                "restablecer": lambda options: restore_access()}[options.command](options)
    except PermissionError:
        return warn("Hace falta permiso de administración. Usa sudo confitura " + options.command)
    except (OSError, ValueError, KeyError):
        return warn(DOWN)


if __name__ == "__main__":
    sys.exit(main())
