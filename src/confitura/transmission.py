"""Lo propio de Transmission. El flujo de instalación, común a todas, está en apps.py."""

import hashlib
import json
import secrets

from .mounts import ROLES, source_check

PACKAGE = "transmission-daemon"
SERVICE = "transmission-daemon.service"
ACCOUNT = "debian-transmission"
PORT = 9091
SHARE = ROLES["downloads"]
USER = "familia"
CONF = "etc/transmission-daemon/settings.json"
DROPIN = "etc/systemd/system/transmission-daemon.service.d/confitura.conf"
# Las mismas carpetas que usa Confiraspa dentro de Descargas.
FOLDERS = ("torrents", "torrents/completos", "torrents/temp")
MARK = "# Generado por Confitura. Una nueva instalación sustituye este archivo."
# SECURITY: quien entra en la interfaz web puede cambiar las carpetas de descarga y hasta pedir
# que se ejecute un programa. El sistema queda de solo lectura para Transmission.
DEPENDENCY = f"""{MARK}
[Unit]
RequiresMountsFor={SHARE}
BindsTo=media-Descargas.mount
After=media-Descargas.mount
AssertPathIsMountPoint={SHARE}

[Service]
ExecStartPre=/bin/sh -c '{source_check(SHARE)}'
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths={SHARE} /var/lib/transmission-daemon /etc/transmission-daemon
# SECURITY: al arrancar reescribe sus ajustes, con el resumen de la contraseña. Sin permisos para otros.
UMask=0007

[Install]
WantedBy=media-Descargas.mount
"""
ACCOUNTS = f"""g confitura-datos -
m {ACCOUNT} confitura-datos
"""
# SECURITY: la interfaz pide contraseña y solo admite redes privadas. No se abren puertos en el
# router ni se permite ejecutar programas al terminar una descarga.
NETWORKS = ",".join(["127.0.0.1", "10.*.*.*", "192.168.*.*", *(f"172.{n}.*.*" for n in range(16, 32))])
SETTINGS = {
    "download-dir": f"{SHARE}/torrents/completos",
    "incomplete-dir": f"{SHARE}/torrents/temp",
    "incomplete-dir-enabled": True,
    "umask": "007",  # Descargas y ajustes: su cuenta y su grupo, nadie más.
    "encryption": 1,
    "peer-port": 51413,
    "peer-port-random-on-start": False,
    "port-forwarding-enabled": False,
    "lpd-enabled": False,
    "rpc-enabled": True,
    "rpc-bind-address": "0.0.0.0",
    "rpc-port": PORT,
    "rpc-authentication-required": True,
    "rpc-username": USER,
    "rpc-whitelist-enabled": True,
    "rpc-whitelist": NETWORKS,
    "anti-brute-force-enabled": True,
    "anti-brute-force-threshold": 100,
    "script-torrent-done-enabled": False,
}
SALT = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ./"


def hashed(password, salt=None):
    """El resumen que escribe el propio Transmission. Así la contraseña no queda en claro en el disco."""
    salt = salt or "".join(secrets.choice(SALT) for _ in range(8))
    # SECURITY: SHA-1 es lo que admite el programa. Solo lo puede leer su cuenta.
    return "{" + hashlib.sha1((password + salt).encode()).hexdigest() + salt


def settings(current, password):
    """Cambia lo que Confitura decide y conserva el resto, como los límites de velocidad.

    ValueError si los ajustes actuales no se entienden.
    """
    data = json.loads(current) if current else {}
    if not isinstance(data, dict):
        raise ValueError
    data.update(SETTINGS, **{"rpc-password": hashed(password)})
    return json.dumps(data, indent=4, sort_keys=True) + "\n"
