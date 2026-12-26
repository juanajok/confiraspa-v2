"""Actualiza Confitura en el invitado con un GitHub simulado. Solo existe en la imagen de ensayo."""
import json
import os
import shutil
import ssl
import subprocess
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

LAB = Path("/lab")
WWW = LAB / "www"
HOSTS = Path("/etc/hosts")
LINE = "127.0.0.1 api.github.com github.com # ensayo\n"
REPOSITORY = "/juanajok/confiraspa-v2/releases"
FOLDER = Path("/opt/confitura/confitura")
VERSION = FOLDER / "VERSION"
TIMER = "confitura-backup-daily.timer"
BASE = Path("/var/lib/confitura-update")
OLD, NEW, BROKEN, CUT = ("0.1.0-beta." + n for n in ("1", "2", "3", "4"))


class GitHub(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        # Solo se responde con los archivos publicados, nunca con rutas de la petición.
        file = next((file for file in WWW.iterdir() if path.endswith("/" + file.name)), None)
        if path == "/repos" + REPOSITORY:
            body = json.dumps([{"tag_name": "v1.1.0", "draft": False, "assets": []}, *(
                {"tag_name": "confitura-v" + package.name[10:-7], "draft": False, "assets": [
                    {"name": asset.name, "size": asset.stat().st_size} for asset in (package, Path(f"{package}.sig"))]}
                for package in WWW.glob("*.tar.gz"))]).encode()
        elif not file:
            return self.send_error(404)
        elif path.startswith(REPOSITORY + "/download/confitura-v"):
            self.send_response(302)  # GitHub también redirige a otro servidor.
            self.send_header("Location", "https://github.com/archivos/" + file.name)
            self.end_headers()
            return
        else:
            body = file.read_bytes()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def serve():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(LAB / "github.crt", LAB / "github.key")
    server = HTTPServer(("127.0.0.1", 443), GitHub)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


class Updates:
    def __init__(self, call, answer, login):
        self.call, self.answer, self.login = call, answer, login

    def start(self):
        if not (LAB / "github.crt").exists():
            subprocess.run(["openssl", "req", "-new", "-x509", "-nodes", "-newkey", "ec", "-pkeyopt",
                            "ec_paramgen_curve:prime256v1", "-days", "3650", "-keyout", LAB / "github.key",
                            "-out", LAB / "github.crt", "-subj", "/CN=github.com", "-addext",
                            "subjectAltName=DNS:github.com,DNS:api.github.com"], check=True, stderr=subprocess.DEVNULL)
            trusted = Path("/usr/local/share/ca-certificates/lab.crt")
            shutil.copy(LAB / "github.crt", trusted)
            trusted.chmod(0o644)
            subprocess.run(["update-ca-certificates"], check=True, stdout=subprocess.DEVNULL)
        WWW.mkdir(exist_ok=True)
        HOSTS.write_text(HOSTS.read_text() + LINE)
        self.server = subprocess.Popen([sys.executable, __file__])
        time.sleep(5)

    def stop(self):
        self.server.kill()
        HOSTS.write_text(HOSTS.read_text().replace(LINE, ""))

    def publish(self, version, change=None):
        for old in WWW.iterdir():
            old.unlink()
        tree = LAB / "next"
        shutil.rmtree(tree, ignore_errors=True)
        for name in ("deploy", "web", "forge", "src"):
            shutil.copytree(LAB / name, tree / name)
        shutil.copy(LAB / "LICENSE", tree)
        (tree / "src/confitura/VERSION").write_text(version + "\n")
        if change:
            change(tree)
        subprocess.run(["bash", tree / "deploy/package.sh", LAB / "release.key", WWW], check=True)

    def request(self, action, **data):
        body = {"request_id": str(uuid.uuid4()), **data}
        return json.loads(self.call("/api/v1/update/" + action, body, 202))["job"]["id"]

    def wait(self, job):
        """El ejecutor desaparece a mitad y el siguiente espera a que termine la unidad."""
        deadline = time.monotonic() + 1200
        while time.monotonic() < deadline:
            current = self.answer("job.get", {"id": job})["job"]
            if current["state"] != "running":
                return current["state"], current["error"], current["recovery"]
            time.sleep(1)
        raise AssertionError(current)

    def check(self, version):
        assert self.wait(self.request("check")) == ("succeeded", None, "not_needed")
        offer = json.loads(self.call("/api/v1/update"))
        assert offer["available"] == version and offer["enabled"], offer

    def clean(self):
        left = {path.name for path in BASE.iterdir()} - {"available.json", "recover.py"}
        assert not left and not list(Path("/etc/systemd/system").glob("**/confitura-recover.service")), left

    @staticmethod
    def timer(running=True):
        """Activado para los próximos arranques y, salvo tras reparar a mano, en marcha."""
        subprocess.run(["systemctl", "is-enabled", "--quiet", TIMER], check=True)
        if running:
            subprocess.run(["systemctl", "is-active", "--quiet", TIMER], check=True)

    @staticmethod
    def locks():
        """Desde el arranque los bloqueos son de root y otro usuario no puede sustituirlos ni abrirlos."""
        for name in ("confitura", "confiraspa"):
            path = f"/run/lock/{name}_install.lock"
            info = os.lstat(path)
            assert (info.st_uid, info.st_mode & 0o7777) == (0, 0o600) and not os.path.islink(path), info
            for action in (["ln", "-sfn", "/x", path], ["flock", "-n", path, "true"], ["rm", "-f", path]):
                assert subprocess.run(["setpriv", "--reuid=65534", "--regid=65534", "--clear-groups", *action],
                                      stderr=subprocess.DEVNULL).returncode, action

    def same(self, before):
        """La cuenta, la sesión nueva y los datos del panel siguen ahí."""
        self.login()
        assert self.state() == before, (self.state(), before)

    def state(self):
        return [Path("/etc/confitura/" + name).read_bytes() for name in ("key.pem", "cert.pem")] + [
            json.loads(self.call("/api/v1/" + path)) for path in ("wizard", "settings")]

    def run(self):
        self.start()
        before = self.state()
        self.locks()
        # Como si la copia diaria estuviera activada. Debe seguir en marcha después de cada cambio.
        subprocess.run(["systemctl", "enable", "--now", TIMER], check=True, stderr=subprocess.DEVNULL)
        assert VERSION.read_text().strip() == OLD
        self.publish(NEW)
        signature = WWW / f"confitura-{NEW}.tar.gz.sig"
        good = signature.read_bytes()
        subprocess.run(["openssl", "dgst", "-sha256", "-sign", LAB / "github.key", "-out", signature,
                        WWW / f"confitura-{NEW}.tar.gz"], check=True)
        self.check(NEW)
        assert self.wait(self.request("install", version=NEW)) == ("failed", "untrusted", "not_needed")
        assert self.state() == before  # Con la misma sesión: no se ha reiniciado nada.
        print("LAB_UPDATE untrusted rejected", flush=True)
        signature.write_bytes(good)
        job = self.request("install", version=NEW)
        while not (BASE / "pending.json").exists():
            time.sleep(0.2)
        busy = subprocess.run(["bash", LAB / "deploy/install.sh"], capture_output=True, text=True)
        assert busy.returncode == 1 and "en curso" in busy.stderr, busy
        assert self.wait(job) == ("succeeded", None, "not_needed")
        assert VERSION.read_text().strip() == NEW
        self.same(before)
        self.clean()
        self.timer()
        assert NEW in subprocess.check_output(["/usr/local/bin/confitura", "version"], text=True)
        assert self.wait(self.request("install", version=OLD)) == ("failed", "not_newer", "not_needed")
        print("LAB_UPDATE installed", flush=True)

        def broken(tree):
            (tree / "src/confitura/executor.py").write_text("raise SystemExit(1)\n")
            (tree / "deploy/confitura-nueva.service").write_text("[Service]\nExecStart=/bin/true\n")
            script = tree / "deploy/install.sh"
            script.write_text(script.read_text().replace(
                "systemctl daemon-reload\n", 'cp deploy/confitura-nueva.service "$units/"\nsystemctl daemon-reload\n', 1))

        self.publish(BROKEN, broken)
        # Desde la terminal, que sigue el trabajo aunque el ejecutor se reinicie.
        result = subprocess.run(["/usr/local/bin/confitura", "actualizar", "confitura"], input="s\n",
                                capture_output=True, text=True)
        assert result.returncode == 1 and "recuperado la versión anterior" in result.stderr, result
        assert VERSION.read_text().strip() == NEW and not Path("/etc/systemd/system/confitura-nueva.service").exists()
        self.same(before)
        self.clean()
        self.timer()
        print("LAB_UPDATE broken version restored", flush=True)
        self.stop()

    def cut(self):
        """Corta la máquina con el programa y la unidad del panel vacíos."""
        self.start()

        def power(tree):
            script = tree / "deploy/install.sh"
            text = script.read_text()
            assert text.count('install -m 0755 deploy/confitura "$command"\n') == 1
            script.write_text(text.replace('install -m 0755 deploy/confitura "$command"\n',
                ': >"$dest/confitura/release.py"; : >"$dest/confitura/server.py"; : >"$units/confitura.service"\n'
                "systemctl is-enabled confitura-recover.service || exit 1\n"
                "sync; echo 1 >/proc/sys/kernel/sysrq; echo b >/proc/sysrq-trigger; sleep 60\n"))

        self.publish(CUT, power)
        self.check(CUT)
        print("LAB_CUT update", flush=True)
        self.wait(self.request("install", version=CUT))
        raise AssertionError("La máquina no se ha cortado")

    def recovered(self):
        HOSTS.write_text(HOSTS.read_text().replace(LINE, ""))
        assert VERSION.read_text().strip() == NEW and (FOLDER / "release.py").stat().st_size
        job = json.loads(self.call("/api/v1/jobs"))["jobs"][0]
        assert job["operation"] == "update.install", job
        assert self.wait(job["id"]) == ("failed", "interrupted", "restored"), job
        self.clean()
        self.timer()
        self.locks()
        print("LAB_UPDATE power cut restored", flush=True)
        self.rescue()

    def rescue(self):
        """Con un cambio a medias y el panel roto, repetir el instalador lo arregla."""
        from confitura.release import Release
        half = Release()
        half.result = {"job": "0" * 16}
        half._prepare()
        half._save()
        half._mark(["confitura.service", "confitura-executor.socket", "confitura-executor.service"], saved=True)
        (FOLDER / "server.py").write_text("")
        Path("/etc/confitura/managed").unlink()
        result = subprocess.run(["bash", LAB / "deploy/install.sh"], capture_output=True, text=True)
        assert result.returncode == 0 and "a medias" in result.stdout, result.stderr
        assert VERSION.read_text().strip() == OLD and (FOLDER / "server.py").stat().st_size
        self.clean()
        self.login()
        # Tras el corte no hay timers.target en el ensayo: basta con que arranque la próxima vez.
        self.timer(running=False)
        print("LAB_UPDATE rescued by hand", flush=True)


if __name__ == "__main__":
    serve()
