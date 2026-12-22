"""Consulta local de solo lectura."""

import json

from .system import snapshot

if __name__ == "__main__":
    print(json.dumps(snapshot(), indent=2))
