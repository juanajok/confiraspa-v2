"""Formateo con una pausa antes de mkfs. Solo existe dentro de la imagen de ensayo."""
import sys
import time

sys.path.insert(0, "/opt/confitura")
from confitura.formatting import Formatter, execute  # noqa: E402


def slow(*args, **options):
    if "mkfs" in args[0]:
        print("Pausa de ensayo", flush=True)
        time.sleep(float(sys.argv[2]))
    return execute(*args, **options)


Formatter(sys.argv[1], execute=slow).main()
