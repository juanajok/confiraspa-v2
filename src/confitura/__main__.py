"""Terminal de Confitura. Sin argumentos muestra las lecturas del equipo."""

import argparse
import json
import sys
import time

from .client import call
from .system import snapshot

STATES = {"running": "En marcha", "succeeded": "Terminado", "failed": "Fallido"}


def main(arguments=None):
    parser = argparse.ArgumentParser(prog="confitura")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("trabajos", help="muestra los últimos trabajos del ejecutor")
    if parser.parse_args(arguments).command is None:
        print(json.dumps(snapshot(), indent=2))
        return 0
    try:
        jobs = call("job.list")["jobs"]
    except PermissionError:
        print("Hace falta permiso de administración. Usa sudo confitura trabajos", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError):
        print("El ejecutor no responde. Revisa sudo journalctl -u confitura-executor.service -n 50",
              file=sys.stderr)
        return 1
    if not jobs:
        print("Todavía no hay trabajos.")
    for job in jobs:
        created = time.strftime("%Y-%m-%d %H:%M", time.localtime(job["created_at"]))
        detail = job["error"] or job["step"] if job["state"] != "succeeded" else None
        print(created, job["id"], job["operation"], STATES[job["state"]] + (f" ({detail})" if detail else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
