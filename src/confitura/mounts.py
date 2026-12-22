"""Vista previa de montajes persistentes. Nunca escribe ni monta."""

import os
import re
from collections import Counter
from pathlib import Path

# Mismas rutas que forge/catalog.json. Una prueba comprueba que coinciden.
ROLES = {"library": "/media/Biblioteca", "downloads": "/media/Descargas", "backup": "/media/Backup"}
NAMES = {"library": "Biblioteca", "downloads": "Descargas", "backup": "Copias"}
BEGIN = "# BEGIN CONFITURA MOUNTS"
END = "# END CONFITURA MOUNTS"
# SECURITY: un disco de datos no necesita ejecutables setuid ni dispositivos.
# nofail permite arrancar aunque falte el disco.
OPTIONS = "defaults,noatime,nosuid,nodev,nofail,x-systemd.device-timeout=10s"
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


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
            elif set(volume["mounts"]) - set(ROLES.values()):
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
    for line in text.splitlines():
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


def _target_problem(path, mounted):
    """Montar encima de datos los ocultaría sin borrarlos."""
    if mounted:
        return None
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


def plan(roles, disks, fstab=Path("/etc/fstab"), base=Path("/")):
    """Calcula el bloque de fstab para la selección completa, sin aplicarlo."""
    errors, mounts = [], []
    if disks is None:
        return {"errors": ["No se han podido consultar los discos."], "mounts": [], "changes": []}
    try:
        managed, other = _split(fstab.read_text())
    except (OSError, ValueError):
        return {"errors": ["No se puede leer o interpretar /etc/fstab."], "mounts": [], "changes": []}
    entries = list(_entries(other))
    volumes = {v["uuid"]: (d, v) for d in annotate(disks) for v in d["volumes"] if v["uuid"]}
    repeated = Counter(choice["uuid"] for choice in roles.values())
    lines = []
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
        if repeated[choice["uuid"]] > 1:
            errors.append(f"{name}: cada función necesita un volumen distinto.")
        if set(volume["mounts"]) - {target}:
            errors.append(f"{name}: el volumen está montado para otra función.")
        if any(source in _sources(volume) for source, _ in entries):
            errors.append(f"{name}: /etc/fstab ya monta este volumen fuera de Confitura.")
        if any(path == target for _, path in entries):
            errors.append(f"{name}: /etc/fstab ya usa {target} fuera de Confitura.")
        path = base / target[1:]
        problem = _target_problem(path, target in volume["mounts"])
        if problem:
            errors.append(f"{name}: {target} {problem}.")
            continue
        lines.append(f"UUID={volume['uuid']} {target} ext4 {OPTIONS} 0 2")
        mounts.append({"role": role, "path": target, "uuid": volume["uuid"], "disk": disk["id"],
                       "device": volume["name"], "create": not path.exists()})
    if errors:
        return {"errors": errors, "mounts": [], "changes": []}
    # SECURITY: solo salen líneas del bloque propio. El resto de fstab puede
    # contener credenciales de recursos de red.
    changes = ["- " + line for line in managed if line not in lines]
    changes += ["+ " + line for line in lines if line not in managed]
    return {"errors": [], "mounts": mounts, "changes": changes}
