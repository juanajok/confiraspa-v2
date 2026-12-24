#!/usr/bin/env python3
"""Compilador del manifiesto Forge v1 (DESIGN_FORGE.md, F0).

No toca el host: lee el manifiesto y el catálogo de la release, valida, resuelve
perfiles y escribe las salidas en un directorio vacío y privado que crea quien
lo invoca (lib/forge.sh). El estado del sistema lo aplica Bash con execute_cmd.

Salidas (modo 0600):
  normalized.json  documento normalizado (valores resueltos materializados)
  fingerprint      sha256 del documento normalizado canónico
  env              asignaciones Bash literales para .env
  plan.json        ajustes base + trabajo pendiente (apps, roles, backup)
  projections/     JSON del núcleo con listas vacías (mounts, backups, retención)

Códigos de salida: 0 correcto, 2 manifiesto inválido, 1 error interno/uso.
Los mensajes de error nombran campos del esquema, nunca valores de entrada.

Uso: python3 -I compile_manifest.py --manifest F --catalog F --out DIR [--zoneinfo DIR]
"""
import argparse
import hashlib
import json
import os
import re
import sys

import yaml
from yaml.composer import Composer
from yaml.constructor import SafeConstructor
from yaml.events import AliasEvent, MappingStartEvent, ScalarEvent, SequenceStartEvent
from yaml.nodes import MappingNode
from yaml.parser import Parser
from yaml.reader import Reader
from yaml.resolver import Resolver
from yaml.scanner import Scanner

EXIT_OK = 0
EXIT_INTERNAL = 1
EXIT_INVALID = 2

MAX_BYTES = 64 * 1024
MAX_DEPTH = 16

ROLE_ORDER = ("library", "downloads", "backup")
SCHEMA_KEYS = {
    "schema_version", "profile", "system", "hostname", "timezone", "storage",
    "roles", "apps", "enabled", "backup", "schedule", "retention",
    "destinations", "type", "role",
}

HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
TIMEZONE_RE = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*$")
# Rangos de cron: minuto, hora, día del mes, mes, día de la semana (0 y 7 = domingo).
CRON_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
CRON_ITEM_RE = re.compile(r"^(\*|(\d+)(?:-(\d+))?)(?:/(\d+))?$")


class ManifestError(Exception):
    """Error de validación. `field` y `reason` no contienen valores de entrada."""

    def __init__(self, field, reason):
        super().__init__(f"{field}: {reason}")
        self.field = field
        self.reason = reason


# --- Loader YAML restringido -------------------------------------------------

class StrictResolver(Resolver):
    """Sin los tipos implícitos de YAML 1.1 (`no`/`on` → bool, floats, fechas,
    `~` → null, `<<` → merge). Solo `true`/`false` son booleanos y los enteros
    decimales sin signo ni ceros a la izquierda son int; todo lo demás es str."""

    yaml_implicit_resolvers = {}


StrictResolver.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$"), list("tf"))
StrictResolver.add_implicit_resolver(
    "tag:yaml.org,2002:int", re.compile(r"^(?:0|[1-9][0-9]*)$"), list("0123456789"))


class StrictLoader(Reader, Scanner, Parser, Composer, SafeConstructor, StrictResolver):
    def __init__(self, stream):
        Reader.__init__(self, stream)
        Scanner.__init__(self)
        Parser.__init__(self)
        Composer.__init__(self)
        SafeConstructor.__init__(self)
        StrictResolver.__init__(self)
        self._depth = 0

    def compose_node(self, parent, index):
        event = self.peek_event()
        line = event.start_mark.line + 1
        if isinstance(event, AliasEvent):
            raise ManifestError(f"línea {line}", "no se admiten alias YAML")
        if getattr(event, "anchor", None) is not None:
            raise ManifestError(f"línea {line}", "no se admiten anclas YAML")
        if isinstance(event, (ScalarEvent, SequenceStartEvent, MappingStartEvent)):
            # Un escalar sin etiqueta tiene tag None; las colecciones también.
            # Cualquier etiqueta explícita (`!!str`, `!x`, `!`) se rechaza.
            if event.tag is not None:
                raise ManifestError(f"línea {line}", "no se admiten etiquetas YAML")
        collection = isinstance(event, (SequenceStartEvent, MappingStartEvent))
        if collection:
            self._depth += 1
            if self._depth > MAX_DEPTH:
                raise ManifestError(f"línea {line}", f"anidación superior a {MAX_DEPTH} niveles")
        node = super().compose_node(parent, index)
        if collection:
            self._depth -= 1
        return node

    def construct_mapping(self, node, deep=False):
        if not isinstance(node, MappingNode):
            return super().construct_mapping(node, deep=deep)
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            line = key_node.start_mark.line + 1
            if not isinstance(key, str):
                raise ManifestError(f"línea {line}", "las claves deben ser cadenas")
            if key == "<<":
                raise ManifestError(f"línea {line}", "no se admiten claves de fusión (<<)")
            if key in seen:
                name = key if key in SCHEMA_KEYS else "(clave no reconocida)"
                raise ManifestError(f"línea {line}", f"clave duplicada {name}")
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def load_manifest(raw):
    if len(raw) > MAX_BYTES:
        raise ManifestError("manifiesto", f"supera {MAX_BYTES // 1024} KiB")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ManifestError("manifiesto", "no es UTF-8 válido") from None
    loader = StrictLoader(text)
    try:
        data = loader.get_single_data()
    except ManifestError:
        raise
    except yaml.MarkedYAMLError as exc:
        # El mensaje de PyYAML cita el contenido de la línea: solo se usa el número.
        mark = exc.problem_mark or exc.context_mark
        where = f"línea {mark.line + 1}" if mark else "manifiesto"
        raise ManifestError(where, "sintaxis YAML no válida o más de un documento") from None
    except yaml.YAMLError:
        raise ManifestError("manifiesto", "sintaxis YAML no válida") from None
    finally:
        loader.dispose()
    if data is None:
        raise ManifestError("manifiesto", "está vacío")
    return data


# --- Validación de esquema ---------------------------------------------------

def expect_mapping(value, field, allowed):
    if not isinstance(value, dict):
        raise ManifestError(field, "debe ser un objeto")
    unknown = [k for k in value if k not in allowed]
    if unknown:
        raise ManifestError(field, f"contiene {len(unknown)} clave(s) no reconocida(s) en el esquema v1")
    return value


def expect_str(value, field):
    if not isinstance(value, str):
        raise ManifestError(field, "debe ser una cadena")
    return value


def expect_int(value, field, low, high):
    # bool es subclase de int en Python: se excluye explícitamente.
    if type(value) is not int:
        raise ManifestError(field, "debe ser un entero")
    if not low <= value <= high:
        raise ManifestError(field, f"debe estar entre {low} y {high}")
    return value


def expect_unique_list(value, field, allowed=None, allowed_desc=""):
    if not isinstance(value, list):
        raise ManifestError(field, "debe ser una lista")
    seen = set()
    for i, item in enumerate(value):
        expect_str(item, f"{field}[{i}]")
        if allowed is not None and item not in allowed:
            raise ManifestError(f"{field}[{i}]", f"no es un valor admitido ({allowed_desc})")
        if item in seen:
            raise ManifestError(f"{field}[{i}]", "valor duplicado")
        seen.add(item)
    return value


def validate_hostname(value, field):
    expect_str(value, field)
    if not HOSTNAME_RE.match(value):
        raise ManifestError(field, "debe ser una etiqueta DNS ASCII de 1-63 caracteres en minúsculas, "
                                   "con guiones solo en el interior")
    return value


def validate_timezone(value, field, zoneinfo):
    expect_str(value, field)
    if not TIMEZONE_RE.match(value) or ".." in value.split("/"):
        raise ManifestError(field, "no es un identificador IANA válido")
    root = os.path.realpath(zoneinfo)
    path = os.path.realpath(os.path.join(root, value))
    if not path.startswith(root + os.sep) or not os.path.isfile(path):
        raise ManifestError(field, "no existe en la base IANA instalada")
    return value


def validate_cron(value, field):
    expect_str(value, field)
    parts = value.split(" ")
    if len(parts) != 5:
        raise ManifestError(field, "debe tener cinco campos separados por un espacio")
    for part, (low, high), name in zip(parts, CRON_RANGES,
                                       ("minuto", "hora", "día", "mes", "día de la semana")):
        if not part:
            raise ManifestError(field, f"campo {name} vacío")
        for item in part.split(","):
            m = CRON_ITEM_RE.match(item)
            if not m:
                raise ManifestError(field, f"campo {name} con formato no admitido")
            _, start, end, step = m.groups()
            if start is not None:
                a = int(start)
                b = int(end) if end is not None else a
                if not (low <= a <= high and low <= b <= high and a <= b):
                    raise ManifestError(field, f"campo {name} fuera de rango ({low}-{high})")
            if step is not None and not 1 <= int(step) <= high:
                raise ManifestError(field, f"paso del campo {name} fuera de rango")
    return value


def validate_destinations(value, field):
    if not isinstance(value, list):
        raise ManifestError(field, "debe ser una lista")
    if len(value) > 1:
        raise ManifestError(field, "v1 admite un único destino")
    for i, dest in enumerate(value):
        f = f"{field}[{i}]"
        expect_mapping(dest, f, {"type", "role"})
        if dest.get("type") != "local":
            raise ManifestError(f"{f}.type", "v1 solo admite 'local'")
        if dest.get("role") != "backup":
            raise ManifestError(f"{f}.role", "v1 solo admite 'backup'")
    return value


def validate_manifest(doc, catalog, zoneinfo):
    expect_mapping(doc, "manifiesto", {"schema_version", "profile", "system", "storage", "apps", "backup"})
    if "schema_version" not in doc:
        raise ManifestError("schema_version", "es obligatorio")
    if type(doc["schema_version"]) is not int or doc["schema_version"] != 1:
        raise ManifestError("schema_version", "solo se admite el valor 1")
    if "profile" not in doc:
        raise ManifestError("profile", "es obligatorio")
    expect_str(doc["profile"], "profile")
    if doc["profile"] not in catalog["profiles"]:
        raise ManifestError("profile", "no es un perfil del catálogo (" + ", ".join(sorted(catalog["profiles"])) + ")")

    if "system" in doc:
        system = expect_mapping(doc["system"], "system", {"hostname", "timezone"})
        if "hostname" in system:
            validate_hostname(system["hostname"], "system.hostname")
        if "timezone" in system:
            validate_timezone(system["timezone"], "system.timezone", zoneinfo)
    if "storage" in doc:
        storage = expect_mapping(doc["storage"], "storage", {"roles"})
        if "roles" in storage:
            expect_unique_list(storage["roles"], "storage.roles", set(ROLE_ORDER), ", ".join(ROLE_ORDER))
    if "apps" in doc:
        apps = expect_mapping(doc["apps"], "apps", {"enabled"})
        if "enabled" in apps:
            expect_unique_list(apps["enabled"], "apps.enabled", set(catalog["apps"]) | set(catalog["aliases"]),
                               "IDs del catálogo")
    if "backup" in doc:
        backup = expect_mapping(doc["backup"], "backup", {"schedule", "retention", "destinations"})
        if "schedule" in backup:
            validate_cron(backup["schedule"], "backup.schedule")
        if "retention" in backup:
            expect_int(backup["retention"], "backup.retention", 1, 365)
        if "destinations" in backup:
            validate_destinations(backup["destinations"], "backup.destinations")


# --- Resolución de perfiles --------------------------------------------------

def pick(explicit, profile, common, section, key):
    for source in (explicit, profile, common):
        value = source.get(section, {}).get(key)
        if value is not None:
            return value
    raise ManifestError(f"{section}.{key}", "sin valor en el manifiesto, el perfil ni el catálogo")


def resolve(doc, catalog):
    """Precedencia: campo explícito → perfil → valor común. Las listas se
    sustituyen completas."""
    profile = catalog["profiles"][doc["profile"]]
    common = catalog["common"]

    roles_in = pick(doc, profile, common, "storage", "roles")
    roles = [r for r in ROLE_ORDER if r in roles_in]
    # Un alias agrupa varias apps: arr_suite es anterior a su separación en el catálogo.
    apps_in = {app for item in pick(doc, profile, common, "apps", "enabled")
               for app in catalog["aliases"].get(item, [item])}
    apps = [a for a in catalog["apps"] if a in apps_in]

    backup = None
    if "backup" in doc or "backup" in profile:
        merged = dict(common["backup_defaults"])
        merged.update(profile.get("backup", {}))
        merged.update(doc.get("backup", {}))
        if merged["destinations"]:
            # Los valores del perfil y los comunes también pasan la validación.
            validate_cron(merged["schedule"], "backup.schedule")
            expect_int(merged["retention"], "backup.retention", 1, 365)
            validate_destinations(merged["destinations"], "backup.destinations")
            backup = {
                "schedule": merged["schedule"],
                "retention": merged["retention"],
                "destinations": merged["destinations"],
            }

    for app in apps:
        for role in catalog["apps"][app]["roles"]:
            if role not in roles:
                raise ManifestError("apps.enabled",
                                    f"la app {app} requiere el rol {role}, que no está en storage.roles")
        # El manifiesto debe estar completo: aquí no se añade nada que no figure en él.
        for group in catalog["apps"][app]["requires"]:
            if not any(other in apps for other in group):
                raise ManifestError("apps.enabled", f"la app {app} requiere {' o '.join(group)}")
    if backup:
        for i, dest in enumerate(backup["destinations"]):
            if dest["role"] not in roles:
                raise ManifestError(f"backup.destinations[{i}].role",
                                    "requiere que ese rol esté en storage.roles")

    return {
        "schema_version": 1,
        "profile": doc["profile"],
        "system": {
            "hostname": pick(doc, profile, common, "system", "hostname"),
            "timezone": pick(doc, profile, common, "system", "timezone"),
        },
        "storage": {"roles": roles},
        "apps": {"enabled": apps},
        "backup": backup,
    }


# --- Salidas -----------------------------------------------------------------

def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def bash_literal(value):
    # Los valores salen de tablas internas o de campos validados con listas
    # blancas de caracteres; aun así se exige que no rompan la comilla simple.
    if "'" in value or "\n" in value:
        raise RuntimeError("valor no serializable como literal Bash")
    return f"'{value}'"


def render_env(normalized, catalog):
    roles = catalog["roles"]
    lines = [
        "# Generado por Confiraspa Forge (install.sh --manifest). No editar a mano:",
        "# la fuente de verdad es el manifiesto normalizado del estado de Forge.",
        f"HOSTNAME={bash_literal(normalized['system']['hostname'])}",
        f"TIMEZONE={bash_literal(normalized['system']['timezone'])}",
        # v1 no admite ssh_port: valor fijo de la release que consume firewall.sh.
        "SSH_PORT='22'",
    ]
    for role in normalized["storage"]["roles"]:
        lines.append(f"{roles[role]['env']}={bash_literal(roles[role]['path'])}")
    for var, spec in catalog["derived_dirs"].items():
        if spec["role"] in normalized["storage"]["roles"]:
            path = roles[spec["role"]]["path"] + "/" + spec["subpath"]
            lines.append(f"{var}={bash_literal(path)}")
    return "\n".join(lines) + "\n"


def build_plan(normalized, catalog, fingerprint):
    return {
        "fingerprint": fingerprint,
        "base": dict(normalized["system"]),
        "pending": {
            "storage_roles": [
                {"role": r, "path": catalog["roles"][r]["path"], "status": "pendiente_de_vincular"}
                for r in normalized["storage"]["roles"]
            ],
            "apps": [
                {
                    "id": a,
                    "requires_roles": catalog["apps"][a]["roles"],
                    "requires_credentials": catalog["apps"][a]["credentials"],
                    "status": "pendiente",
                }
                for a in normalized["apps"]["enabled"]
            ],
            "backup": (dict(normalized["backup"], status="pendiente") if normalized["backup"] else None),
        },
    }


PROJECTIONS = {
    "mounts.json": {"puntos_de_montaje": []},
    "backup_rsync.json": {"jobs": []},
    "cloud_backups.json": {"jobs": []},
    "retention.json": {"policies": []},
}


def write_private(path, content):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--zoneinfo", default="/usr/share/zoneinfo")
    args = parser.parse_args(argv)

    if not os.path.isdir(args.out) or os.listdir(args.out):
        print("ERROR interno: --out debe ser un directorio existente y vacío", file=sys.stderr)
        return EXIT_INTERNAL
    with open(args.catalog, encoding="utf-8") as fh:
        catalog = json.load(fh)

    try:
        if not os.path.isfile(args.manifest):
            raise ManifestError("manifiesto", "no es un fichero regular")
        with open(args.manifest, "rb") as fh:
            raw = fh.read(MAX_BYTES + 1)
        doc = load_manifest(raw)
        validate_manifest(doc, catalog, args.zoneinfo)
        normalized = resolve(doc, catalog)
    except ManifestError as exc:
        print(f"ERROR manifiesto: {exc.field}: {exc.reason}", file=sys.stderr)
        return EXIT_INVALID

    fingerprint = hashlib.sha256(canonical(normalized).encode("utf-8")).hexdigest()
    write_private(os.path.join(args.out, "normalized.json"),
                  json.dumps(normalized, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    write_private(os.path.join(args.out, "fingerprint"), fingerprint + "\n")
    write_private(os.path.join(args.out, "env"), render_env(normalized, catalog))
    write_private(os.path.join(args.out, "plan.json"),
                  json.dumps(build_plan(normalized, catalog, fingerprint), indent=2, ensure_ascii=False) + "\n")
    os.mkdir(os.path.join(args.out, "projections"), 0o700)
    for name, content in PROJECTIONS.items():
        write_private(os.path.join(args.out, "projections", name), json.dumps(content, indent=2) + "\n")
    print(fingerprint)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
