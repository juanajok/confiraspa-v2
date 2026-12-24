"""Ciclo de Samba con un cliente SMB real. Se ejecuta únicamente dentro de la imagen de ensayo."""
import grp
import json
import os
import secrets
import socket
import subprocess
import time
import uuid
from pathlib import Path

SECRET = Path("/lab/samba")
LIBRARY = Path("/media/Biblioteca")
SOURCES = Path("/etc/apt/sources.list")
WORK = Path("/run/lab-samba")


class Samba:
    def __init__(self, call, follow, outcome, request_change):
        self.call, self.follow, self.outcome, self.request_change = call, follow, outcome, request_change

    def request(self, password, expected=202):
        plan = json.loads(self.call("/api/v1/apps/plan", {"app": "samba"}))
        assert not plan["errors"], plan
        body = {"app": "samba", "plan_id": plan["plan_id"], "password": password, "request_id": str(uuid.uuid4())}
        content = self.call("/api/v1/apps/install", body, expected)
        return json.loads(content)["job"]["id"] if expected == 202 else None

    def client(self, command, user="familia", password=None, share="Biblioteca"):
        WORK.mkdir(exist_ok=True)
        login = ["-N"] if user is None else ["-U", user]
        return subprocess.run(["smbclient", "//127.0.0.1/" + share, *login, "-c", command], cwd=WORK, text=True,
                              env={**os.environ, "PASSWD": password or SECRET.read_text()}, capture_output=True)

    @staticmethod
    def active():
        return subprocess.run(["systemctl", "is-active", "--quiet", "smbd.service"]).returncode == 0

    def works(self):
        """Sube, lee y borra un archivo como lo haría otro equipo."""
        text = secrets.token_hex(8)
        WORK.mkdir(exist_ok=True)
        (WORK / "sube").write_text(text)
        result = self.client("put sube prueba; get prueba baja; del prueba")
        assert result.returncode == 0 and (WORK / "baja").read_text() == text, result
        assert not (LIBRARY / "prueba").exists()

    def setup(self):
        subprocess.run(["apt-get", "install", "-y", "-q", "--no-install-recommends", "smbclient"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert not Path("/usr/sbin/smbd").exists()
        SECRET.write_text(secrets.token_hex(12))
        panel = Path("/lab/password").read_text()
        for bad in ("1234567890", panel):
            self.request(bad, 422)
        # Sin paquetes disponibles no cambia nada.
        sources = SOURCES.read_text()
        config = Path("/etc/samba/smb.conf").read_text()
        SOURCES.write_text("")
        job = self.follow(self.request(SECRET.read_text()))
        SOURCES.write_text(sources)
        assert self.outcome(job) == ("failed", "packages_unavailable", "not_needed"), job
        assert Path("/etc/samba/smb.conf").read_text() == config
        print("LAB_SAMBA unavailable packages rejected")
        # Con el puerto ocupado por otro programa, tampoco.
        with socket.create_server(("0.0.0.0", 445)):
            job = self.follow(self.request(SECRET.read_text()))
        assert self.outcome(job) == ("failed", "port_busy", "not_needed"), job
        # Se corta mientras instala los paquetes.
        job = self.request(SECRET.read_text())
        assert self.follow(job, "install")["step"] == "install"
        for _ in range(600):
            state = subprocess.run(["dpkg-query", "-W", "-f", "${db:Status-Status}", "samba-common"],
                                   capture_output=True, text=True).stdout
            if state not in ("", "not-installed"):
                break
            time.sleep(0.2)
        subprocess.run(["systemctl", "kill", "--signal=KILL", "confitura-app.service"], check=True)
        job = self.follow(job)
        assert self.outcome(job)[:2] == ("failed", "install_failed") and job["recovery"] in ("repeat", "restored"), job
        assert not self.active()
        print("LAB_SAMBA interrupted and stopped:", job["recovery"])
        job = self.follow(self.request(SECRET.read_text()))
        assert self.outcome(job) == ("succeeded", None, "not_needed"), job
        assert self.active() and not list(Path("/run/confitura-app").iterdir())
        self.works()
        print("LAB_SAMBA installed")
        self.access()
        self.disk()
        self.password()

    def access(self):
        for user, password in (("familia", "otra-clave-1"), ("root", "x"), (None, None)):
            result = self.client("ls", user, password)
            assert result.returncode, (user, result)
        assert self.client("ls", share="Backup").returncode
        listing = subprocess.run(["smbclient", "-L", "127.0.0.1", "-N"], capture_output=True, text=True)
        assert "Biblioteca" not in listing.stdout, listing
        self.client("mkdir Fotos; put sube Fotos/foto")
        folder, photo = (LIBRARY / "Fotos").stat(), (LIBRARY / "Fotos/foto").stat()
        group = grp.getgrnam("confitura-datos").gr_gid
        assert (folder.st_gid, photo.st_gid) == (group, group) and folder.st_mode & 0o2070 == 0o2070, (folder, photo)
        assert photo.st_mode & 0o060 == 0o060 and photo.st_uid != 0, photo
        for name in ("netbios", "nmbd"):
            assert subprocess.run(["pgrep", name], stdout=subprocess.DEVNULL).returncode, name
        ports = subprocess.check_output(["ss", "-Hltn"], text=True)
        assert ":445 " in ports and ":139 " not in ports, ports
        # SECURITY: la contraseña no queda en los registros ni en el historial.
        journal = subprocess.check_output(["journalctl", "--no-pager", "-o", "cat"], text=True, errors="replace")
        assert SECRET.read_text() not in journal
        assert SECRET.read_text() not in self.call("/api/v1/jobs").decode()
        for path in Path("/var/lib/confitura-executor").rglob("*"):
            assert not path.is_file() or SECRET.read_text().encode() not in path.read_bytes(), path
        print("LAB_SAMBA access restricted")

    def disk(self):
        """No se puede retirar su disco en marcha, y sin disco no escribe en la SD."""
        errors = json.loads(self.call("/api/v1/storage/plan", {"roles": {}}))["errors"]
        assert "Detén antes Samba" in " ".join(errors), errors
        # Como un disco recién formateado: vuelve a tener permisos solo de root.
        os.chown(LIBRARY, 0, 0)
        LIBRARY.chmod(0o755)
        subprocess.run(["systemctl", "stop", "media-Biblioteca.mount"], check=True)
        assert not self.active() and not os.path.ismount(LIBRARY)
        subprocess.run(["systemctl", "start", "media-Biblioteca.mount"], check=True)
        self.returns()
        print("LAB_SAMBA follows its disk")

    def password(self):
        old = SECRET.read_text()
        SECRET.write_text(secrets.token_hex(12))
        job = self.follow(self.request(SECRET.read_text()))
        assert self.outcome(job) == ("succeeded", None, "not_needed"), job
        self.works()
        assert self.client("ls", password=old).returncode
        assert (LIBRARY / "Fotos/foto").exists()
        print("LAB_SAMBA password changed")

    def returns(self):
        """Al montar su disco vuelve sin ayuda."""
        for _ in range(180):
            if self.active():
                break
            time.sleep(1)
        assert os.path.ismount(LIBRARY)
        self.works()

    def boot(self):
        """Tras el corte arranca solo, aunque el disco tarde en montarse."""
        self.returns()
        print("LAB_SAMBA started at boot")

    def reconnected(self):
        """Vuelve cuando el disco se conecta y se monta otra vez."""
        self.returns()
        print("LAB_SAMBA started after reconnecting")
