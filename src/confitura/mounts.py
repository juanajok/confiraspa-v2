"""Cálculo de los montajes persistentes. Nunca escribe ni monta."""

import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path

# Mismas rutas que forge/catalog.json. Una prueba comprueba que coinciden.
ROLES = {"library": "/media/Biblioteca", "downloads": "/media/Descargas", "backup": "/media/Backup"}
# Papelera de la Biblioteca compartida. Se vacía sola y no entra en las copias.
TRASH = "Papelera de Confitura"
NAMES = {"library": "Biblioteca", "downloads": "Descargas", "backup": "Copias"}
# Biblioteca y Descargas en un mismo volumen: se monta una vez y /media queda como bind.
# Los enlaces duros solo funcionan dentro de SHARED, no entre las dos rutas de /media.
SHARED = "/srv/confitura/datos"
BINDS = {ROLES[role]: f"{SHARED}/{NAMES[role]}" for role in ("library", "downloads")}
BEGIN = "# BEGIN CONFITURA MOUNTS"
END = "# END CONFITURA MOUNTS"
# SECURITY: un disco de datos no necesita ejecutables setuid ni dispositivos.
# nofail permite arrancar aunque falte el disco.
OPTIONS = "defaults,noatime,nosuid,nodev,nofail,x-systemd.device-timeout=10s"
BIND_OPTIONS = "bind,noatime,nosuid,nodev,nofail"
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def source_check(path):
    """Orden de systemd que comprueba que el montaje muestra la carpeta que debe."""
    # SECURITY: un enlace dentro del volumen compartido haría que el montaje mostrara otra carpeta del
    # equipo, como /etc. Se comprueba en cada arranque, antes de tocar permisos y de compartir nada.
    return f"""root=$$(findmnt -nro FSROOT -M {path}); \
case $$(findmnt -snro SOURCE -M {path}) in \
/*) [ "$$root" = {BINDS[path][len(SHARED):]} ] && \
[ "$$(findmnt -nro MAJ:MIN -M {path})" = "$$(findmnt -nro MAJ:MIN -M {SHARED})" ] ;; \
*) [ "$$root" = / ] ;; esac"""


def annotate(disks):
    """Añade a cada volumen el motivo por el que no se puede asignar, o None."""
    counts = Counter(v["uuid"] for d in disks for v in d["volumes"])
    for disk in disks:
        for volume in disk["volumes"]:
            uuid = volume["uuid"]
            reason = None
            if disk["protected"]:
                reason = "Disco protegido"
            elif volume["type"] not in ("part", "disk") or volume["filesystem"] != "ext4":
                reason = "Solo se admiten volúmenes ext4"
            elif not uuid or not UUID.fullmatch(uuid):
                reason = "Sin UUID válido"
            elif counts[uuid] > 1:
                reason = "UUID repetido en otro volumen"
            elif set(volume["mounts"]) - {*ROLES.values(), SHARED}:
                reason = "En uso en otra ruta"
            volume["unavailable"] = reason
    return disks


def parse_roles(data):
    """Valida la petición. ValueError si no tiene la forma esperada."""
    if not isinstance(data, dict) or set(data) != {"roles"} or not isinstance(data["roles"], dict):
        raise ValueError
    roles = data["roles"]
    for role, choice in roles.items():
        if role not in ROLES or not isinstance(choice, dict) or set(choice) != {"uuid", "disk"}:
            raise ValueError
        if not isinstance(choice["uuid"], str) or not UUID.fullmatch(choice["uuid"]):
            raise ValueError
        if not isinstance(choice["disk"], str) or not choice["disk"]:
            raise ValueError
    return roles


def _split(text):
    """Separa el bloque de Confitura del resto de fstab."""
    managed, other = [], []
    inside = False
    blocks = 0
    for line in text.split("\n"):
        if line == BEGIN:
            if inside or blocks:
                raise ValueError
            inside = True
            blocks += 1
        elif line == END:
            if not inside:
                raise ValueError
            inside = False
        else:
            (managed if inside else other).append(line)
    if inside:
        raise ValueError
    return managed, other


def _entries(lines):
    for line in lines:
        fields = line.split()
        if len(fields) < 2 or fields[0].startswith("#"):
            continue
        source, target = (re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), f) for f in fields[:2])
        yield source.replace('"', ""), os.path.normpath(target)


def _sources(volume):
    names = {"/dev/" + volume["name"]}
    for tag, key in (("UUID", "uuid"), ("PARTUUID", "partuuid"), ("LABEL", "label")):
        if volume.get(key):
            names |= {tag + "=" + volume[key], "/dev/disk/by-" + tag.lower() + "/" + volume[key]}
    return names


def read(fstab):
    """Conserva los finales de línea para que el resto del archivo no cambie."""
    return fstab.read_bytes().decode()


def _managed(lines):
    """Líneas propias por ruta. ValueError si el bloque contiene algo ajeno."""
    found = {}
    for line in filter(None, lines):
        source, target = next(_entries([line]), (None, None))
        if target in found:
            raise ValueError
        if source is None or source != BINDS.get(target):
            if target not in (*ROLES.values(), SHARED) or not re.fullmatch("UUID=" + UUID.pattern, source):
                raise ValueError
        found[target] = line
    if SHARED not in found and any(map(is_bind, found.values())):
        raise ValueError
    return found


def is_bind(line):
    return line.startswith(SHARED + "/")


def volume_of(lines, path):
    """UUID del volumen que se ve en una ruta, directamente o a través del compartido."""
    line = lines.get(path)
    if line and is_bind(line):
        line = lines[SHARED]
    return next(_entries([line]))[0][5:] if line else None


def stray(folder):
    """Archivos del volumen que no se verían en /media si pasa a ser compartido."""
    return set(os.listdir(folder)) - {"lost+found", *(Path(source).name for source in BINDS.values())}


def render(text, lines):
    """Sustituye el bloque propio y deja igual el resto de fstab."""
    block = [BEGIN, *lines, END] if lines else []
    parts = text.split("\n")
    if BEGIN in parts:
        first, last = parts.index(BEGIN), parts.index(END)
        return "\n".join(parts[:first] + block + parts[last + 1:])
    if not block:
        return text
    return text + ("\n" if text and not text.endswith("\n") else "") + "\n".join(block) + "\n"


def assigned(disks, fstab=Path("/etc/fstab")):
    """Asignación guardada en fstab. disk vale None si el volumen no está conectado."""
    try:
        managed = _managed(_split(read(fstab))[0])
    except (OSError, ValueError):
        return {}
    where = {v["uuid"]: d["id"] for d in disks for v in d["volumes"]}
    return {role: {"uuid": volume_of(managed, path), "disk": where.get(volume_of(managed, path))}
            for role, path in ROLES.items() if path in managed}


def _target_problem(path):
    """Montar encima de datos los ocultaría sin borrarlos."""
    try:
        if path.is_symlink():
            return "es un enlace simbólico"
        if not path.exists():
            return None
        if path.is_mount():
            return "ya tiene otro volumen montado"
        if not path.is_dir():
            return "no es una carpeta"
        with os.scandir(path) as content:
            return "contiene archivos que quedarían ocultos" if next(content, None) else None
    except OSError:
        return "no se puede comprobar"


def _failed(*errors):
    return {"errors": list(errors), "mounts": [], "changes": [], "plan_id": None}


def plan(roles, disks, fstab=Path("/etc/fstab"), base=Path("/"), busy=None):
    """Calcula el bloque de fstab para la selección completa, sin aplicarlo."""
    try:
        text = read(fstab)
    except (OSError, ValueError):
        return _failed("No se puede leer o interpretar /etc/fstab.")
    preview, before, after = prepare(roles, disks, text, base, busy)
    uuid = volume_of(after, SHARED)
    if uuid and uuid != volume_of(before, SHARED):
        for path in before:
            try:
                if volume_of(before, path) == uuid and stray(base / path[1:]):
                    return _failed("Biblioteca y Descargas: el disco ya tiene archivos que no se verían en /media. "
                                   f"Muévelos a las carpetas Biblioteca o Descargas dentro de {path}.")
            except OSError:
                pass  # El panel puede no tener permiso de lectura. El ejecutor lo comprueba al montar.
    return preview


def prepare(roles, disks, text, base=Path("/"), busy=None):
    """Devuelve la vista previa y las líneas propias, por ruta, de antes y de después.

    busy indica qué aplicación en marcha usa cada ruta. Cambiarla la detendría.
    """
    errors, mounts = [], []
    if disks is None:
        return _failed("No se han podido consultar los discos."), {}, {}
    try:
        block, other = _split(text)
    except ValueError:
        return _failed("No se puede leer o interpretar /etc/fstab."), {}, {}
    try:
        managed = _managed(block)
    except ValueError:
        return _failed("El bloque de Confitura en /etc/fstab contiene líneas ajenas."), {}, {}
    entries = list(_entries(other))
    volumes = {v["uuid"]: (d, v) for d in annotate(disks) for v in d["volumes"] if v["uuid"]}
    lines = {}

    def add(role, target, line, disk, volume):
        name = NAMES.get(role, "Biblioteca y Descargas")
        if any(path == target for _, path in entries):
            errors.append(f"{name}: /etc/fstab ya usa {target} fuera de Confitura.")
        path = base / target[1:]
        # Si lo montó Confitura, el ejecutor revisa la carpeta después de desmontar.
        current = volumes.get(volume_of(managed, target), (None, {"mounts": []}))[1]
        problem = None if target in current["mounts"] else _target_problem(path)
        if problem:
            errors.append(f"{name}: {target} {problem}.")
            return
        lines[target] = line
        mounts.append({"role": role, "path": target, "uuid": volume["uuid"], "disk": disk["id"],
                       "device": volume["name"], "create": not path.exists(),
                       "mounted": target in volume["mounts"]})

    # Un volumen compartido lo sigue siendo aunque se retire una de las dos funciones.
    # Montarlo de otra forma mostraría sus carpetas en vez del contenido de la función.
    pair = [roles[role]["uuid"] for role in ("library", "downloads") if role in roles]
    shared = volume_of(managed, SHARED)
    if len(pair) == 2 and pair[0] == pair[1]:
        shared = pair[0]
    elif shared not in pair:
        shared = None
    for role, target in ROLES.items():
        if role not in roles:
            continue
        name, choice = NAMES[role], roles[role]
        disk, volume = volumes.get(choice["uuid"], (None, None))
        if not disk or disk["id"] != choice["disk"]:
            errors.append(f"{name}: el disco elegido ya no está o ha cambiado. Vuelve a consultar los discos.")
            continue
        if volume["unavailable"]:
            errors.append(f"{name}: {volume['unavailable']}.")
            continue
        if role == "backup" and any(roles[other]["disk"] == disk["id"] for other in roles if other != role):
            errors.append(f"{name}: necesita un disco distinto. Una avería se llevaría los originales y las copias.")
        if any(volume_of(managed, path) != volume["uuid"] for path in volume["mounts"]):
            errors.append(f"{name}: el volumen está montado sin Confitura. Desmóntalo antes de asignarlo.")
        if any(source in _sources(volume) for source, _ in entries):
            errors.append(f"{name}: /etc/fstab ya monta este volumen fuera de Confitura.")
        if role != "backup" and volume["uuid"] == shared:
            if not any(m["role"] == "shared" for m in mounts):
                add("shared", SHARED, f"UUID={shared} {SHARED} ext4 {OPTIONS} 0 2", disk, volume)
            line = f"{BINDS[target]} {target} none {BIND_OPTIONS} 0 0"
        else:
            line = f"UUID={volume['uuid']} {target} ext4 {OPTIONS} 0 2"
        add(role, target, line, disk, volume)
    for path, app in (busy or {}).items():
        if managed.get(path) != lines.get(path) or volume_of(managed, path) != volume_of(lines, path):
            name = next(NAMES[role] for role, target in ROLES.items() if target == path)
            errors.append(f"{name}: {app} la está usando. Detén antes {app}.")
    if errors:
        return _failed(*dict.fromkeys(errors)), {}, {}
    # SECURITY: solo salen líneas del bloque propio. El resto de fstab puede
    # contener credenciales de recursos de red.
    changes = ["- " + line for path, line in managed.items() if line != lines.get(path)]
    changes += ["+ " + line for path, line in lines.items() if line != managed.get(path)]
    # El ejecutor repite el cálculo. Otro resultado da otro identificador y no se aplica.
    content = json.dumps([roles, mounts, changes], sort_keys=True).encode()
    return ({"errors": [], "mounts": mounts, "changes": changes,
             "plan_id": hashlib.sha256(content).hexdigest()}, managed, lines)
