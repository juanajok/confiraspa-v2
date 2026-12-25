"""Prueba HTTPS sobre loopback, sin root ni estado de producción."""
import asyncio
import hashlib
import io
import os
import secrets
import socket
import sqlite3
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import closing, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from aiohttp import ClientSession, CookieJar, TCPConnector, web

from confitura.executor import Executor
from confitura.jobs import Operation
from confitura import server
from confitura.server import COOKIE, Listener, create_app, local_peer


class PanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        key, cert = self.state / "key", self.state / "cert"
        subprocess.run(["openssl", "req", "-new", "-x509", "-nodes", "-newkey", "ec",
                        "-pkeyopt", "ec_paramgen_curve:prime256v1", "-keyout", key, "-out", cert,
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1"],
                       check=True, stderr=subprocess.PIPE)
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(cert, key)
        self.client_tls = ssl.create_default_context(cafile=str(cert))
        self.code = secrets.token_hex(8)
        self.password = secrets.token_urlsafe(16)
        self.pair = dict(expires=time.time()+900, digest=hashlib.sha256(self.code.encode()).hexdigest())
        self.client = ClientSession(cookie_jar=CookieJar(unsafe=True))
        self.addAsyncCleanup(self.client.close)
        await self.start()

    async def start(self):
        assets = Path(__file__).resolve().parents[1] / "web"
        self.runner = web.AppRunner(create_app(self.state, assets, self.pair, self.state / "executor.sock"))
        await self.runner.setup()
        self.addAsyncCleanup(self.runner.cleanup)
        site = web.TCPSite(self.runner, "127.0.0.1", 0, ssl_context=self.tls)
        await site.start()
        self.url = "https://127.0.0.1:" + str(self.runner.addresses[0][1])

    async def get(self, path):
        return await self.client.get(self.url + path, ssl=self.client_tls)

    async def post(self, action, /, origin=None, **data):
        return await self.client.post(self.url + "/api/v1/auth/" + action, json=data,
                                      ssl=self.client_tls, headers={"Origin": origin or self.url,
                                                                  "X-Confitura": "1"})

    async def test_access(self):
        self.assertFalse(local_peer("203.0.113.1"))
        self.assertTrue(local_peer("192.168.1.34"))
        for path in ["/", "/horizonte.css", "/panel.js", "/panel.css"]:
            self.assertEqual((await self.get(path)).status, 200)
        for path in ["/demo.js", "/.env", "/admin.sqlite"]:
            self.assertEqual((await self.get(path)).status, 404)
        self.assertEqual((await self.get("/api/v1/system")).status, 401)
        self.assertEqual((await self.get("/api/v1/storage")).status, 401)
        self.assertEqual((await self.post("../storage/plan", roles={})).status, 401)
        self.assertEqual((await self.post("../storage/apply", roles={})).status, 401)
        self.assertEqual((await self.post("../storage/format/plan", disk="x")).status, 401)
        self.assertEqual((await self.post("../storage/format", disk="x")).status, 401)
        self.assertEqual((await self.get("/api/v1/catalog")).status, 401)
        self.assertEqual((await self.post("../catalog/plan", apps=[], backup=False)).status, 401)
        self.assertEqual((await self.post("../apps/plan", app="samba")).status, 401)
        self.assertEqual((await self.post("../apps/install", app="samba")).status, 401)
        self.assertEqual((await self.get("/api/v1/jobs")).status, 401)
        self.assertEqual((await self.get("/api/v1/jobs/" + "0" * 16)).status, 401)
        args = dict(code=self.code, password=self.password)
        self.assertEqual((await self.post("setup", origin="https://otro.local", **args)).status, 403)
        self.assertEqual((await self.post("setup", code="x", password=self.password)).status, 401)
        # Una contraseña evidente se rechaza al crearla, sin gastar intentos.
        for _ in range(9):
            self.assertEqual((await self.post("setup", code=self.code, password=" " * 12)).status, 422)
        self.pair["expires"] = 0
        self.assertEqual((await self.post("setup", **args)).status, 410)
        for _ in range(6):
            await self.post("setup", **args)
        self.assertEqual((await self.post("setup", **args)).status, 429)

    async def test_update(self):
        self.assertEqual((await self.get("/api/v1/update")).status, 401)
        for path in ("check", "install"):
            self.assertEqual((await self.post("../update/" + path)).status, 401)
        await self.post("setup", code=self.code, password=self.password)
        answer = await (await self.get("/api/v1/update")).json()
        self.assertEqual(set(answer), {"version", "enabled", "available", "size", "checked_at"})
        request = {"request_id": str(uuid.uuid4())}
        self.assertEqual((await self.post("../update/check", **request, version="1.0.0")).status, 400)
        self.assertEqual((await self.post("../update/install", **request)).status, 400)
        self.assertEqual((await self.post("../update/check", **request)).status, 503)

    async def test_wizard(self):
        for path in ("wizard", "settings"):
            self.assertEqual((await self.get("/api/v1/" + path)).status, 401)
            self.assertEqual((await self.post("../" + path)).status, 401)
        await self.post("setup", code=self.code, password=self.password)
        read = lambda: self.get("/api/v1/wizard")
        self.assertEqual(await (await read()).json(), {"step": "ajustes", "apps": [], "backup": False, "done": False})
        progress = {"step": "revision", "apps": ["samba"], "backup": True, "done": False}
        self.assertEqual((await self.post("../wizard", **progress)).status, 200)
        for bad in ({"step": "x"}, {"step": []}, {"apps": ["x"]}, {"backup": 1}, {"done": None}, {"extra": 1}):
            self.assertEqual((await self.post("../wizard", **{**progress, **bad})).status, 400)
        # Se conserva al reiniciar el servicio y al restablecer el acceso.
        with closing(sqlite3.connect(self.state / "admin.sqlite")) as conn, conn:
            conn.execute("DELETE FROM owner")
        await self.runner.cleanup()
        await self.start()
        await self.post("setup", code=self.code, password=self.password)
        self.assertEqual(await (await read()).json(), progress)
        # Una cuenta anterior al asistente no lo abre sola, tampoco tras restablecer el acceso.
        for table in ("wizard", "owner"):
            with closing(sqlite3.connect(self.state / "admin.sqlite")) as conn, conn:
                conn.execute("DELETE FROM " + table)
            await self.runner.cleanup()
            await self.start()
            await self.post("login" if table == "wizard" else "setup", code=self.code, password=self.password)
            self.assertTrue((await (await read()).json())["done"])
        answer = await (await self.get("/api/v1/settings")).json()
        self.assertEqual(set(answer), {"hostname", "timezone", "zones"})
        body = {"hostname": "servidor", "timezone": "Europe/Madrid", "request_id": str(uuid.uuid4())}
        self.assertEqual((await self.post("../settings", **body)).status, 503)
        self.assertEqual((await self.post("../settings", hostname="servidor")).status, 400)

    async def test_jobs(self):
        await self.post("setup", code=self.code, password=self.password)
        # Sin ejecutor, el resto del panel sigue disponible.
        self.assertEqual((await self.get("/api/v1/jobs")).status, 503)
        self.assertEqual((await self.get("/api/v1/system")).status, 200)
        body = {"roles": {}, "plan_id": "a" * 64, "request_id": str(uuid.uuid4())}
        self.assertEqual((await self.post("../storage/apply", **body)).status, 503)
        gate = threading.Event()
        self.addCleanup(gate.set)

        def parse(args):
            if set(args) != {"roles", "plan_id"} or args["roles"]:
                raise ValueError
            return args, {}

        operation = Operation((), parse, lambda params, step, job: gate.wait(10), None)
        executor = Executor(self.state, {os.getuid(): "panel"}, {"storage.apply": operation}, ())
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(self.state / "executor.sock"))
            listener.listen()
            threading.Thread(target=executor.serve, args=(listener,), daemon=True).start()
            self.assertEqual(await (await self.get("/api/v1/jobs")).json(), {"jobs": []})
            job = executor.jobs.create("x", "test.run", "panel", {})
            self.assertEqual(await (await self.get("/api/v1/jobs/" + job["id"])).json(), {"job": job})
            self.assertEqual((await self.get("/api/v1/jobs/" + "0" * 16)).status, 404)
            self.assertEqual((await self.get("/api/v1/jobs/otro")).status, 404)
            executor.jobs.finish(job["id"], "succeeded", None, "not_needed")
            for bad in ({"roles": {}}, {**body, "op": "job.list"}, {**body, "request_id": "x"}, {**body, "roles": 1}):
                self.assertEqual((await self.post("../storage/apply", **bad)).status, 400)
            self.assertEqual((await self.post("../storage/apply", origin="https://otro.local", **body)).status, 403)
            first = await self.post("../storage/apply", **body)
            self.assertEqual(first.status, 202)
            again = await self.post("../storage/apply", **body)
            self.assertEqual((await first.json())["job"]["id"], (await again.json())["job"]["id"])
            other = {**body, "request_id": str(uuid.uuid4())}
            self.assertEqual((await self.post("../storage/apply", **other)).status, 409)
            gate.set()
            with executor.busy:
                pass
            executor.peers = {}
            self.assertEqual((await self.get("/api/v1/jobs")).status, 503)

    async def test_attempts_by_address(self):
        # En Linux todo 127.0.0.0/8 es local: cada origen simula otro equipo.
        async def attempt(peer, password):
            async with ClientSession(connector=TCPConnector(local_addr=(peer, 0))) as client:
                async with client.post(self.url + "/api/v1/auth/login", json={"password": password},
                                       ssl=self.client_tls,
                                       headers={"Origin": self.url, "X-Confitura": "1"}) as response:
                    return response.status

        self.assertEqual((await self.post("setup", code=self.code, password=self.password)).status, 200)
        with patch("confitura.server.derive", lambda password, salt: b""):
            for _ in range(8):
                self.assertEqual(await attempt("127.0.0.2", "incorrecta-larga"), 401)
            self.assertEqual(await attempt("127.0.0.2", self.password), 429)
        self.assertEqual(await attempt("127.0.0.3", self.password), 200)
        with patch("confitura.server.derive", lambda password, salt: b""):
            for peer in ("127.0.0.4", "127.0.0.5"):
                for _ in range(8):
                    self.assertEqual(await attempt(peer, "incorrecta-larga"), 401)
                self.assertEqual(await attempt(peer, "incorrecta-larga"), 429)
        # El límite total acota el coste aunque cambie la dirección, sin dejar fuera a quien ya entró.
        self.assertEqual(await attempt("127.0.0.6", self.password), 429)
        self.assertEqual(await attempt("127.0.0.3", self.password), 200)

    async def test_reset(self):
        """El panel aplica una vez el restablecimiento, aunque la base de datos esté manipulada."""
        await self.post("setup", code=self.code, password=self.password)
        progress = {"step": "revision", "apps": ["samba"], "backup": True, "done": False}
        await self.post("../wizard", **progress)
        db = self.state / "admin.sqlite"
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("CREATE TRIGGER vuelve AFTER DELETE ON owner BEGIN INSERT INTO owner VALUES (1, 'x', 'x'); END")
        self.pair["reset"] = "uno"
        await self.runner.cleanup()
        await self.start()
        self.assertTrue((await (await self.get("/api/v1/auth/session")).json())["setup"])
        self.assertEqual((await self.post("setup", code=self.code, password=self.password)).status, 200)
        self.assertEqual(await (await self.get("/api/v1/wizard")).json(), progress)
        # Otro arranque con el mismo código no quita la cuenta nueva.
        await self.runner.cleanup()
        await self.start()
        self.assertEqual((await self.post("login", password=self.password)).status, 200)
        await self.runner.cleanup()

        def folder():
            db.unlink()
            db.mkdir()
            (db / "x").touch()
            db.chmod(0)

        def nested():
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE wizard SET data = ?", ("[" * 100000,))

        def endless():
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("DROP TABLE wizard")
                conn.execute("CREATE VIEW wizard AS WITH RECURSIVE n(data) AS (SELECT 1 UNION ALL SELECT data + 1 FROM n)"
                             " SELECT data FROM n WHERE data < 0")

        def huge():
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("DROP TABLE wizard")
                conn.execute("CREATE VIEW wizard AS SELECT hex(zeroblob(100000000)) AS data")

        (self.state / "stopped-services").write_text("smbd.service\n")
        for number, damage in enumerate((huge, lambda: db.write_bytes(b"no es una base de datos" * 100), folder, nested, endless,
                                         lambda: os.mkfifo(self.state / "admin.sqlite-wal"))):
            damage()
            self.pair["reset"] = f"dos-{number}"
            with redirect_stderr(io.StringIO()):
                await self.start()
            self.assertTrue((await (await self.get("/api/v1/auth/session")).json())["setup"])
            self.assertEqual((self.state / "stopped-services").read_text(), "smbd.service\n")
            await self.runner.cleanup()
            for path in self.state.glob("descartado-*"):
                path.chmod(0o700)

    async def test_connections(self):
        """Conexiones que no piden nada: ni agotan el panel ni se quedan abiertas."""
        assets = Path(__file__).resolve().parents[1] / "web"
        with patch.object(server, "REQUEST_SECONDS", 2), patch.object(server, "CONNECTIONS", 40):
            port = Listener(0, "127.0.0.1")
            app = create_app(self.state, assets, self.pair, self.state / "executor.sock", port)
            serving = asyncio.create_task(server.serve(app, port, self.tls))
            await asyncio.sleep(0.2)
            address = port.getsockname()
            url = f"https://127.0.0.1:{address[1]}"
            idle = []
            try:
                for _ in range(server.PEER_CONNECTIONS + 5):
                    idle.append(await asyncio.open_connection(*address, local_addr=("127.0.0.2", 0)))
                await asyncio.sleep(0.2)
                self.assertEqual(sum(ip == "127.0.0.2" for ip, _ in port.connections), server.PEER_CONNECTIONS)
                async with self.client.get(url + "/", ssl=self.client_tls) as answer:
                    self.assertEqual(answer.status, 200)
                # Saludo TLS completo y petición a medias: sin cabeceras, y sin el cuerpo.
                head = (f"POST /api/v1/auth/login HTTP/1.1\r\nHost: 127.0.0.1:{address[1]}\r\nOrigin: {url}\r\n"
                        "X-Confitura: 1\r\nContent-Type: application/json\r\nContent-Length: 50\r\n\r\n{")
                partial = []
                for text in ("", "GET / HTTP/1.1\r\n", head):
                    reader, writer = await asyncio.open_connection(*address, ssl=self.client_tls)
                    writer.write(text.encode())
                    partial.append((reader, writer))
                answers = [await asyncio.wait_for(reader.read(), 8) for reader, _ in partial]
                self.assertEqual(answers[:2], [b"", b""])
                self.assertIn(answers[2].split(b"\r\n")[0], (b"", b"HTTP/1.1 408 Request Timeout"))
                for reader, _ in idle[:server.PEER_CONNECTIONS]:
                    self.assertEqual(await asyncio.wait_for(reader.read(), 8), b"")
                # Un cliente que encadena peticiones sin leer las respuestas.
                reader, writer = await asyncio.open_connection(*address, ssl=self.client_tls)
                partial.append((reader, writer))
                writer.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n" * 100000)
                try:
                    received = await asyncio.wait_for(reader.read(), 8)
                except ConnectionError:
                    received = b""
                self.assertLessEqual(received.count(b"HTTP/1.1 200"), 1)
                # Varias direcciones llenan el cupo de desconocidos: el último desplaza al que más espera.
                for peer in ("127.0.0.3", "127.0.0.4", "127.0.0.5"):
                    for _ in range(20):
                        idle.append(await asyncio.open_connection(*address, local_addr=(peer, 0)))
                await asyncio.sleep(0.2)
                self.assertLessEqual(sum(ip != "127.0.0.1" for ip, _ in port.connections), 40)
                # Tampoco protege su sitio quien anuncia un cuerpo y no lo envía.
                for peer in ("127.0.0.6", "127.0.0.7"):
                    for _ in range(20):
                        reader, writer = await asyncio.open_connection(*address, ssl=self.client_tls, local_addr=(peer, 0),
                                                                       server_hostname="127.0.0.1")
                        writer.write(head.encode())
                        idle.append((reader, writer))
                for source in ("127.0.0.1", "127.0.0.9"):
                    async with ClientSession(connector=TCPConnector(local_addr=(source, 0))) as client:
                        async with client.get(url + "/", ssl=self.client_tls) as answer:
                            self.assertEqual(answer.status, 200)
                # Un cuerpo comprimido no se expande.
                async with self.client.post(url + "/api/v1/auth/login", data=b"{}", ssl=self.client_tls, headers={
                        "Origin": url, "X-Confitura": "1", "Content-Type": "application/json",
                        "Content-Encoding": "gzip"}, skip_auto_headers=()) as answer:
                    self.assertIn(answer.status, (400, 409))
            finally:
                for _, writer in idle + partial:
                    writer.close()
                serving.cancel()
                await asyncio.gather(serving, return_exceptions=True)

    async def test_catalog(self):
        await self.post("setup", code=self.code, password=self.password)
        data = await (await self.get("/api/v1/catalog")).json()
        self.assertIn("samba", [app["id"] for app in data["apps"]])
        for bad in ({}, {"apps": []}, {"apps": ["otra"], "backup": False}, {"apps": [], "backup": 0}):
            self.assertEqual((await self.post("../catalog/plan", **bad)).status, 400)
        with patch("confitura.server.inventory", lambda: None):
            answer = await self.post("../catalog/plan", apps=["sonarr"], backup=False)
        result = await answer.json()
        self.assertEqual([app["id"] for app in result["apps"]], ["transmission", "sonarr"])
        self.assertEqual({role["state"] for role in result["roles"]}, {"unknown"})

    async def test_install(self):
        await self.post("setup", code=self.code, password=self.password)
        for bad in ({}, {"app": "plex"}, {"app": ["samba"]}, {"app": "samba", "x": 1}):
            self.assertEqual((await self.post("../apps/plan", **bad)).status, 400)
        with patch("confitura.server.inventory", lambda: None):
            result = await (await self.post("../apps/plan", app="samba")).json()
        self.assertTrue(result["errors"])
        body = {"app": "samba", "plan_id": "a" * 64, "password": "carpetas-de-casa-9", "request_id": str(uuid.uuid4())}
        sent = []

        def call(operation, data, request_id, path):
            sent.append((operation, data, request_id))
            return {"job": {"id": "x"}}

        with patch("confitura.server.call", call):
            self.assertEqual((await self.post("../apps/install", origin="https://otro.local", **body)).status, 403)
            self.assertEqual((await self.post("../apps/install", **{**body, "extra": 1})).status, 400)
            # Ni débil, ni imposible de teclear, ni la misma que la del panel.
            for password in ("1234567890", "corta", "contraseña-larga", 1, self.password):
                self.assertEqual((await self.post("../apps/install", **{**body, "password": password})).status, 422)
            self.assertEqual(sent, [])
            self.assertEqual((await self.post("../apps/install", **body)).status, 202)
            self.assertEqual(sent, [("app.install", {k: v for k, v in body.items() if k != "request_id"}, body["request_id"])])
            # No sirve para adivinar la contraseña del panel.
            answers = [(await self.post("../apps/install", **body)).status for _ in range(8)]
        self.assertEqual(answers[-1], 429)

    async def test_manage(self):
        body = {"app": "samba", "action": "stop", "request_id": str(uuid.uuid4())}
        self.assertEqual((await self.post("../apps/manage", **body)).status, 401)
        await self.post("setup", code=self.code, password=self.password)
        sent = []

        def call(operation, data, request_id, path):
            sent.append((operation, data, request_id))
            return {"error": "invalid"} if data["action"] == "purge" else {"job": {"id": "x"}}

        with patch("confitura.server.call", call):
            self.assertEqual((await self.post("../apps/manage", origin="https://otro.local", **body)).status, 403)
            self.assertEqual((await self.post("../apps/manage", app="samba")).status, 400)
            self.assertEqual(sent, [])
            self.assertEqual((await self.post("../apps/manage", **body)).status, 202)
            self.assertEqual(sent, [("app.manage", {"app": "samba", "action": "stop"}, body["request_id"])])
            self.assertEqual((await self.post("../apps/manage", **{**body, "action": "purge"})).status, 400)

    async def test_backup(self):
        self.assertEqual((await self.get("/api/v1/backup")).status, 401)
        await self.post("setup", code=self.code, password=self.password)
        self.assertEqual((await self.get("/api/v1/backup")).status, 503)
        self.assertIsNone((await (await self.get("/api/v1/system")).json())["backup"])
        received = []

        def parse(args):
            received.append(args)
            return args, {}

        operations = {"backup." + name: Operation((), parse, lambda params, step, job: None, None)
                      for name in ("configure", "run", "check")}
        executor = Executor(self.state, {os.getuid(): "panel"}, operations, (),
                            queries={"backup.status": lambda: {"late": False}, "backup.list": lambda: {"copies": []}})
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(self.state / "executor.sock"))
            listener.listen()
            threading.Thread(target=executor.serve, args=(listener,), daemon=True).start()
            self.assertEqual(await (await self.get("/api/v1/backup")).json(), {"copies": []})
            self.assertEqual((await (await self.get("/api/v1/system")).json())["backup"], {"late": False})
            key = {"request_id": str(uuid.uuid4())}
            for action, bad in (("run", {}), ("run", {**key, "keep": 1}), ("check", key), ("configure", key)):
                self.assertEqual((await self.post("../backup/" + action, **bad)).status, 400)
            self.assertEqual((await self.post("../backup/otra", **key)).status, 404)
            self.assertEqual((await self.post("../backup/run", origin="https://otro.local", **key)).status, 403)
            self.assertEqual(received, [])
            self.assertEqual((await self.post("../backup/run", **key)).status, 202)
            with executor.busy:
                pass
        self.assertEqual(received, [{}])

    async def test_format(self):
        await self.post("setup", code=self.code, password=self.password)
        for bad in ({}, {"disk": 1}, {"disk": "x", "y": 1}):
            self.assertEqual((await self.post("../storage/format/plan", **bad)).status, 400)
        result = await (await self.post("../storage/format/plan", disk="serial:no-existe")).json()
        self.assertTrue(result["errors"])
        received = []

        def parse(args):
            received.append(args)
            return args, {}

        operation = Operation((), parse, lambda params, step, job: None, None)
        executor = Executor(self.state, {os.getuid(): "panel"}, {"storage.format": operation}, ())
        body = {"disk": "serial:x", "issued": 1, "format_id": "a" * 64, "confirm": "x", "request_id": str(uuid.uuid4())}
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(self.state / "executor.sock"))
            listener.listen()
            threading.Thread(target=executor.serve, args=(listener,), daemon=True).start()
            self.assertEqual((await self.post("../storage/format", **body)).status, 400)
            for wrong in (self.password + "x", "corta", None, 1):
                self.assertEqual((await self.post("../storage/format", **body, password=wrong)).status, 403)
            self.assertEqual(received, [])
            self.assertEqual((await self.post("../storage/format", **body, password=self.password)).status, 202)
            with executor.busy:
                pass
            # La contraseña no llega al ejecutor.
            self.assertEqual(received, [{k: v for k, v in body.items() if k != "request_id"}])
            for _ in range(7):
                await self.post("../storage/format", **body, password=self.password + "x")
            self.assertEqual((await self.post("../storage/format", **body, password=self.password)).status, 429)

    async def test_lifecycle(self):
        # El código vale tal como lo muestra la terminal, aunque se copie con mayúsculas y espacios.
        args = dict(code=" " + "-".join(self.code[i:i + 4] for i in range(0, 16, 4)).upper() + " ",
                    password=self.password)
        results = await asyncio.gather(self.post("setup", **args), self.post("setup", **args))
        self.assertEqual(sorted(r.status for r in results), [200, 409])
        cookie = next(r for r in results if r.status == 200).cookies[COOKIE]
        self.assertTrue(cookie["secure"] and cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Strict")
        self.assertIn("memory", await (await self.get("/api/v1/system")).json())
        self.assertIn("disks", await (await self.get("/api/v1/storage")).json())
        self.assertEqual((await self.post("../storage/plan", origin="https://otro.local", roles={})).status, 403)
        self.assertEqual((await self.post("../storage/plan", roles={"root": {}})).status, 400)
        missing = {"uuid": "11111111-1111-4111-8111-111111111111", "disk": "serial:x"}
        result = await (await self.post("../storage/plan", roles={"library": missing})).json()
        self.assertTrue(result["errors"])
        self.assertEqual(result["changes"], [])
        await self.runner.cleanup()
        await self.start()
        self.assertEqual((await self.get("/api/v1/system")).status, 401)
        self.assertEqual((await self.get("/api/v1/storage")).status, 401)
        self.assertEqual((await self.post("setup", **args)).status, 409)
        self.assertEqual((await self.post("login", password=self.password+"x")).status, 401)
        self.assertEqual((await self.post("login", password=self.password)).status, 200)
        self.assertEqual((await self.get("/api/v1/system")).status, 200)
        self.assertEqual((await self.post("logout")).status, 200)
        self.assertEqual((await self.get("/api/v1/system")).status, 401)
        self.assertEqual((await self.get("/api/v1/storage")).status, 401)
        self.assertNotIn(self.password.encode(), (self.state / "admin.sqlite").read_bytes())
