"""Ciclo de Transmission con su interfaz real. Se ejecuta únicamente dentro de la imagen de ensayo."""
import base64
import json
import os
import pwd
import secrets
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

DOWNLOADS = Path("/media/Descargas")
SETTINGS = Path("/etc/transmission-daemon/settings.json")
UNIT = "transmission-daemon.service"
RPC = "http://127.0.0.1:9091/transmission/rpc"


class Transmission:
    def __init__(self, call, follow, outcome):
        self.call, self.follow, self.outcome = call, follow, outcome

    def request(self, password):
        plan = json.loads(self.call("/api/v1/apps/plan", {"app": "transmission"}))
        assert not plan["errors"], plan
        body = {"app": "transmission", "plan_id": plan["plan_id"], "password": password,
                "request_id": str(uuid.uuid4())}
        job = self.follow(json.loads(self.call("/api/v1/apps/install", body, 202))["job"]["id"])
        assert self.outcome(job) == ("succeeded", None, "not_needed"), job

    def act(self, action):
        body = {"app": "transmission", "action": action, "request_id": str(uuid.uuid4())}
        job = self.follow(json.loads(self.call("/api/v1/apps/manage", body, 202))["job"]["id"])
        assert self.outcome(job) == ("succeeded", None, "not_needed"), job

    @staticmethod
    def active():
        return subprocess.run(["systemctl", "is-active", "--quiet", UNIT]).returncode == 0

    @staticmethod
    def session(password):
        """Los ajustes en marcha, o el código HTTP con el que se rechaza."""
        headers = {}
        if password:
            headers["Authorization"] = "Basic " + base64.b64encode(("familia:" + password).encode()).decode()
        for _ in range(3):
            request = urllib.request.Request(RPC, json.dumps({"method": "session-get"}).encode(), headers)
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return json.load(response)["arguments"]
            except urllib.error.HTTPError as error:
                if error.code != 409:
                    return error.code
                headers["X-Transmission-Session-Id"] = error.headers["X-Transmission-Session-Id"]
        raise AssertionError("La interfaz no entrega una sesión")

    def works(self, password):
        data = self.session(password)
        assert data["download-dir"] == str(DOWNLOADS / "torrents/completos"), data
        assert data["incomplete-dir"] == str(DOWNLOADS / "torrents/temp"), data
        assert self.session(None) == 401 and self.session("otra-clave-mala") == 401

    def run(self):
        assert not Path("/usr/bin/transmission-daemon").exists()
        password = secrets.token_hex(12)
        self.request(password)
        assert self.active()
        self.works(password)
        # SECURITY: la contraseña no queda en claro ni los ajustes legibles para otros.
        info = SETTINGS.stat()
        assert not info.st_mode & 0o007 and info.st_uid == pwd.getpwnam("debian-transmission").pw_uid, info
        assert password not in SETTINGS.read_text()
        journal = subprocess.check_output(["journalctl", "--no-pager", "-o", "cat"], text=True, errors="replace")
        assert password not in journal
        print("LAB_TRANSMISSION installed")
        # Con los permisos de su unidad escribe en sus descargas y no en el sistema.
        pid = subprocess.check_output(["systemctl", "show", "-p", "MainPID", "--value", UNIT], text=True).strip()
        inside = ["nsenter", "-t", pid, "-m", "setpriv", "--reuid=debian-transmission",
                  "--regid=debian-transmission", "--init-groups"]
        for folder in ("torrents/completos", "torrents/temp"):
            subprocess.run([*inside, "touch", str(DOWNLOADS / folder / "prueba")], check=True)
            (DOWNLOADS / folder / "prueba").unlink()
        assert subprocess.run([*inside, "touch", "/etc/transmission-ajeno"], stderr=subprocess.DEVNULL).returncode
        assert subprocess.run([*inside, "touch", "/usr/local/transmission-ajeno"], stderr=subprocess.DEVNULL).returncode
        print("LAB_TRANSMISSION confined")
        errors = json.loads(self.call("/api/v1/storage/plan", {"roles": {}}))["errors"]
        assert "Transmission" in " ".join(errors), errors
        # Sin disco se detiene y al montarlo vuelve.
        subprocess.run(["systemctl", "stop", "media-Descargas.mount"], check=True)
        assert not self.active()
        subprocess.run(["systemctl", "start", "media-Descargas.mount"], check=True)
        self.returns(password)
        print("LAB_TRANSMISSION follows its disk")
        old, password = password, secrets.token_hex(12)
        self.request(password)
        self.works(password)
        assert self.session(old) == 401
        self.act("stop")
        assert not self.active()
        self.act("start")
        self.works(password)
        self.act("update")
        self.works(password)
        print("LAB_TRANSMISSION password changed, stopped, started and updated")
        kept = DOWNLOADS / "torrents/completos/conservado"
        kept.write_text("x")
        self.act("remove")
        assert not Path("/usr/bin/transmission-daemon").exists() and kept.read_text() == "x"
        self.request(password)
        self.works(password)
        self.act("remove")  # El resto del ensayo continúa solo con Samba.
        kept.unlink()
        print("LAB_TRANSMISSION removed and reinstalled")

    def returns(self, password):
        for _ in range(180):
            if self.active():
                break
            time.sleep(1)
        assert os.path.ismount(DOWNLOADS)
        for _ in range(60):
            try:
                return self.works(password)
            except urllib.error.URLError:
                time.sleep(1)
        self.works(password)
