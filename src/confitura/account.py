"""Código de alta y cuenta de administración. Emitir códigos y restablecer es cosa de root."""

import fcntl
import hashlib
import json
import os
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

CONFIG = Path("/etc/confitura")
DATABASE = Path("/var/lib/confitura/admin.sqlite")
LOCK = "/run/lock/confitura_install.lock"  # El mismo que usan el instalador y el ejecutor.
SERVICE = "confitura.service"
PORT = 8443
CODE_LIFETIME = 900
START_SECONDS = 90

RUNS = ("0123456789" * 26, "abcdefghijklmnopqrstuvwxyz", "qwertyuiopasdfghjklzxcvbnm",
        "qwertyuiopasdfghjklñzxcvbnm")
COMMON = {"admin", "administrador", "confiraspa", "confitura", "contrasena", "contraseña",
          "password", "qwerty", "raspberry", "raspberrypi"}


def clean_code(code):
    """Admite el código copiado con espacios, guiones o mayúsculas."""
    return re.sub(r"[\W_]", "", code).lower()


def digest(code):
    return hashlib.sha256(clean_code(code).encode()).hexdigest()


def weak(password):
    """Descarta solo lo evidente: repeticiones, secuencias y palabras de siempre con un número."""
    text = password.casefold()
    letters = "".join(c for c in text if c.isalpha())
    return (len(set(text)) < 5 or text in (text + text)[1:-1]
            or any(text in run or text in run[::-1] for run in RUNS)
            or letters in COMMON and len(text) - len(letters) <= 6)


def issue(path):
    """Guarda el resumen de un código nuevo, que invalida el anterior, y lo devuelve en grupos."""
    code = secrets.token_hex(8)
    temporary = path.with_suffix(".tmp")
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as stream:
        json.dump({"expires": time.time() + CODE_LIFETIME, "digest": digest(code)}, stream)
    os.replace(temporary, path)
    return "-".join(re.findall("....", code))


def address():
    """Dirección para la que se emitió el certificado, o None si no había red."""
    try:
        entries = (CONFIG / "san").read_text().strip().split(",")
    except OSError:
        return None
    hosts = [entry[3:] for entry in entries if entry.startswith("IP:") and entry != "IP:127.0.0.1"]
    return f"https://{hosts[0]}:{PORT}/" if hosts else None


def ready():
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=5).close()
            return True
        except OSError:
            time.sleep(1)
    return False


def reset():
    """Quita la cuenta y devuelve un código nuevo. Lanza BlockingIOError si hay un cambio en curso."""
    # SECURITY: /run/lock admite archivos de cualquier usuario. No se siguen enlaces.
    with open(os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        subprocess.run(["systemctl", "stop", SERVICE], check=True)
        try:
            # RISK: se borra la cuenta. Primero se guarda el código: si algo falla antes de
            # borrar, la contraseña anterior sigue valiendo, y siempre se puede repetir.
            code = issue(CONFIG / "pair.json")
            if DATABASE.exists():  # Crearla aquí la dejaría a nombre de root.
                with closing(sqlite3.connect(DATABASE.as_uri() + "?mode=rw", uri=True)) as conn, conn:
                    conn.execute("DELETE FROM owner")
        finally:
            subprocess.run(["systemctl", "start", SERVICE], check=True)
    return code


if __name__ == "__main__":
    print(issue(Path(sys.argv[1])))
