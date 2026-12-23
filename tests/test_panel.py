"""Prueba HTTPS sobre loopback, sin root ni estado de producción."""
import asyncio
import hashlib
import secrets
import ssl
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import ClientSession, CookieJar, TCPConnector, web

from confitura.server import COOKIE, create_app, local_peer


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
        self.runner = web.AppRunner(create_app(self.state, assets, self.pair))
        await self.runner.setup()
        self.addAsyncCleanup(self.runner.cleanup)
        site = web.TCPSite(self.runner, "127.0.0.1", 0, ssl_context=self.tls)
        await site.start()
        self.url = "https://127.0.0.1:" + str(self.runner.addresses[0][1])

    async def get(self, path):
        return await self.client.get(self.url + path, ssl=self.client_tls)

    async def post(self, action, origin=None, **data):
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
        args = dict(code=self.code, password=self.password)
        self.assertEqual((await self.post("setup", origin="https://otro.local", **args)).status, 403)
        self.assertEqual((await self.post("setup", code="x", password=self.password)).status, 401)
        self.pair["expires"] = 0
        self.assertEqual((await self.post("setup", **args)).status, 410)
        for _ in range(6):
            await self.post("setup", **args)
        self.assertEqual((await self.post("setup", **args)).status, 429)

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
        # El límite total acota el coste aunque cambie la dirección.
        self.assertEqual(await attempt("127.0.0.3", self.password), 429)

    async def test_lifecycle(self):
        args = dict(code=self.code, password=self.password)
        results = await asyncio.gather(self.post("setup", **args), self.post("setup", **args))
        self.assertEqual(sorted(r.status for r in results), [200, 409])
        cookie = next(r for r in results if r.status == 200).cookies[COOKIE]
        self.assertTrue(cookie["secure"] and cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Strict")
        self.assertIn("memory", await (await self.get("/api/v1/system")).json())
        await self.runner.cleanup()
        await self.start()
        self.assertEqual((await self.get("/api/v1/system")).status, 401)
        self.assertEqual((await self.post("setup", **args)).status, 409)
        self.assertEqual((await self.post("login", password=self.password+"x")).status, 401)
        self.assertEqual((await self.post("login", password=self.password)).status, 200)
        self.assertEqual((await self.get("/api/v1/system")).status, 200)
        self.assertEqual((await self.post("logout")).status, 200)
        self.assertEqual((await self.get("/api/v1/system")).status, 401)
        self.assertNotIn(self.password.encode(), (self.state / "admin.sqlite").read_bytes())
