"""Panel local sin privilegios. Los cambios del equipo se piden al ejecutor."""

import asyncio
import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import sqlite3
import ssl
import stat
import sys
import time
from collections import deque
from contextlib import closing
from ipaddress import ip_address, ip_network
from pathlib import Path

from aiohttp import web

from . import apps as applications
from . import catalog, settings, update, wizard
from .account import digest, weak
from .client import SOCKET, call
from .formatting import annotate_format, preview
from .mounts import annotate, assigned, parse_roles, plan
from .storage import inventory
from .system import snapshot

NETWORKS = tuple(map(ip_network, ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
COOKIE = "__Host-confitura"
LIFETIME = 12 * 3600
# SECURITY: intentos fallidos por minuto. El total acota el coste de scrypt (128 MiB por
# intento) y solo cuenta las direcciones desconocidas: un equipo puede usar varias, y no debe
# bloquear a quien ya ha entrado.
PEER_ATTEMPTS = 8
TOTAL_ATTEMPTS = 24
# SECURITY: sin estos límites, un equipo de la red agota los descriptores y la memoria sin entrar.
CONNECTIONS = 128
PEER_CONNECTIONS = 32
REQUEST_SECONDS = 15
RESPONSE_SECONDS = 60
# Bytes que se admiten en cada conexión, que atiende una sola petición. Con más, un cliente
# podría encadenar peticiones más deprisa de lo que se atienden y llenar la memoria.
RECEIVED = 64 * 1024
TRUSTED = 16


def derive(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**17, r=8, p=1,
                          maxmem=192 * 1024 * 1024)


def local_peer(address):
    return bool(address) and any(ip_address(address) in net for net in NETWORKS)


class Listener(socket.socket):
    """Puerto del panel. Limita las conexiones antes de TLS y cierra las que no completan una petición."""

    def __init__(self, port, host="0.0.0.0"):
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        self.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.bind((host, port))
        self.connections = {}  # Por dirección y puerto: [socket, hora límite o None mientras se atiende].
        self.trusted = deque(maxlen=TRUSTED)  # Direcciones que han entrado desde que arrancó el panel.

    def accept(self):
        conn, peer = super().accept()
        self.connections = {key: value for key, value in self.connections.items() if value[0].fileno() != -1}
        if (not local_peer(peer[0])
                or sum(address == peer[0] for address, _ in self.connections) >= PEER_CONNECTIONS):
            conn.close()
            raise BlockingIOError  # Para asyncio, no había ninguna conexión pendiente.
        # El propio equipo y quien ya ha entrado no compiten por sitio con los desconocidos. De estos,
        # el nuevo desplaza al que lleva más tiempo sin completar su petición.
        known = {"127.0.0.1", *self.trusted}
        others = [key for key in self.connections if key[0] not in known]
        if peer[0] not in known and len(others) >= CONNECTIONS:
            waiting = [key for key in others if self.connections[key][1] is not None]
            if not waiting:
                conn.close()
                raise BlockingIOError
            self._close(self.connections.pop(waiting[0])[0])
        self.connections[peer] = [conn, time.monotonic() + REQUEST_SECONDS]
        return conn, peer

    @staticmethod
    def _close(conn):
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # Ya se había cerrado.

    @web.middleware
    async def track(self, request, handler):
        entry = self.connections.get(request.transport and request.transport.get_extra_info("peername"))
        if entry:  # protect ya ha leído el cuerpo: hasta entonces se puede desplazar.
            entry[1] = None
        try:
            response = await handler(request)
            response.force_close()
            return response
        except web.HTTPException as answer:
            answer.force_close()
            raise
        finally:
            if entry:
                entry[1] = time.monotonic() + RESPONSE_SECONDS  # Para un móvil lento.

    async def expire(self):
        while True:
            await asyncio.sleep(REQUEST_SECONDS / 5)
            for conn, limit in list(self.connections.values()):
                if limit is not None and time.monotonic() > limit:
                    self._close(conn)


class Gate(asyncio.Protocol):
    """Pasa a aiohttp lo que llega y corta la conexión si envía demasiado."""

    def __init__(self, protocol):
        self.protocol, self.received = protocol, 0
        self.eof_received = protocol.eof_received
        self.connection_lost = protocol.connection_lost
        self.pause_writing, self.resume_writing = protocol.pause_writing, protocol.resume_writing

    def connection_made(self, transport):
        self.transport = transport
        self.protocol.connection_made(transport)

    def data_received(self, data):
        self.received += len(data)
        if self.received > RECEIVED:
            self.transport.abort()
        else:
            self.protocol.data_received(data)


@web.middleware
async def protect(request, handler):
    if not local_peer(request.remote):
        raise web.HTTPForbidden()
    if request.method == "POST":
        if (request.headers.get("Origin") != "https://" + request.host
                or request.headers.get("X-Confitura") != "1"
                or request.content_type != "application/json"):
            raise web.HTTPForbidden()
        try:
            await asyncio.wait_for(request.read(), REQUEST_SECONDS)
        except asyncio.TimeoutError:
            raise web.HTTPRequestTimeout()
    response = await handler(request)
    response.headers.update({
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    })
    return response


def forget_owner(state, reset):
    """Aplica una vez el restablecimiento que pide root. Conserva el avance del asistente.

    SECURITY: quien haya controlado el panel ha podido dejar cualquier cosa en esta carpeta, como
    un disparador que devuelva la cuenta. Se vacía y se crea otra base de datos.
    """
    mark, db, progress = state / "restablecido", state / "admin.sqlite", None

    def regular(path):
        info = path.lstat()
        return stat.S_ISREG(info.st_mode) and info.st_size <= 16 * 1024 * 1024

    try:
        if regular(mark) and mark.read_text() == reset:
            return
    except (OSError, ValueError):
        pass  # Todavía no se ha aplicado.
    try:
        if all(map(regular, state.glob("admin.sqlite*"))) and db.exists():
            with closing(sqlite3.connect(db)) as conn:
                conn.set_progress_handler(lambda: 1, 1_000_000)  # Corta una consulta sin fin.
                if hasattr(conn, "setlimit"):  # Y un valor enorme. Python 3.11 o posterior.
                    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
                if conn.execute("SELECT 1 FROM wizard").fetchone():
                    progress = wizard.parse(wizard.load(conn))
    except Exception as error:
        print("Se descarta el avance del asistente:", type(error).__name__, file=sys.stderr)
    for path in list(state.iterdir()):
        if path.name == "stopped-services" and regular(path):
            continue  # Lo mantiene el administrador.
        if path.is_dir() and not path.is_symlink():
            # Una carpeta sin permisos no se puede vaciar, pero sí apartar.
            aside = state / ("descartado-" + secrets.token_hex(8))
            path.rename(aside)
            try:
                shutil.rmtree(aside, ignore_errors=True)
            except RecursionError:
                pass  # Demasiado anidada. Ya está apartada y no estorba.
        else:
            path.unlink()
    with closing(sqlite3.connect(db)) as conn, conn:
        wizard.prepare(conn)
        if progress:
            wizard.save(conn, progress)
    mark.write_text(reset)


def create_app(state, assets, pairing, executor=SOCKET, port=None):
    app = web.Application(middlewares=[protect, *([port.track] if port else [])], client_max_size=4096)
    db = state / "admin.sqlite"
    if pairing.get("reset"):
        forget_owner(state, pairing["reset"])
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS owner (id INTEGER PRIMARY KEY CHECK(id=1), salt BLOB, verifier BLOB)")
        wizard.prepare(conn)
        owner = conn.execute("SELECT salt, verifier FROM owner").fetchone()
        if owner:
            wizard.skip(conn)
        conn.commit()

    sessions = {}
    attempts = deque()
    trusted = port.trusted if port else deque(maxlen=TRUSTED)
    lock = asyncio.Lock()

    def authenticated(request):
        now = time.monotonic()
        for key in list(sessions):
            if sessions[key] <= now:
                del sessions[key]
        return request.cookies.get(COOKIE) in sessions

    async def session(request):
        return web.json_response({"setup": owner is None, "authenticated": authenticated(request)})

    def limit_attempts(who, shared=False):
        now = time.monotonic()
        while attempts and attempts[0][0] <= now - 60:
            attempts.popleft()
        if (shared and sum(other for _, _, other in attempts) >= TOTAL_ATTEMPTS
                or sum(peer == who for _, peer, _ in attempts) >= PEER_ATTEMPTS):
            raise web.HTTPTooManyRequests()
        attempts.append((now, who, shared))

    async def login(request):
        nonlocal owner
        try:
            data = await request.json()
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        if not isinstance(data, dict):
            raise web.HTTPBadRequest()
        password = data.get("password")
        if not isinstance(password, str) or not 12 <= len(password) <= 256:
            raise web.HTTPBadRequest()
        try:
            password.encode()
        except UnicodeError:
            raise web.HTTPBadRequest()
        enrolling = request.path.endswith("/setup")
        async with lock:
            if enrolling != (owner is None):
                raise web.HTTPConflict()
            # Solo al crearla: una cuenta anterior a esta regla debe poder entrar.
            if enrolling and weak(password):
                raise web.HTTPUnprocessableEntity()
            # El alta no gasta el total: scrypt solo se calcula con el código correcto.
            limit_attempts(request.remote, shared=not enrolling and request.remote not in trusted)
            if enrolling:
                if time.time() >= pairing["expires"]:
                    raise web.HTTPGone()
                code = data.get("code")
                if (not isinstance(code, str) or not code.isascii()
                        or not secrets.compare_digest(digest(code), pairing["digest"])):
                    raise web.HTTPUnauthorized()
                salt = secrets.token_bytes(16)
                verifier = await asyncio.to_thread(derive, password, salt)
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute("INSERT INTO owner VALUES (1, ?, ?)", (salt, verifier))
                    wizard.begin(conn)
                owner = salt, verifier
            else:
                verifier = await asyncio.to_thread(derive, password, owner[0])
                if not secrets.compare_digest(verifier, owner[1]):
                    print("Contraseña incorrecta desde", request.remote, file=sys.stderr, flush=True)
                    raise web.HTTPUnauthorized()
            attempts.pop()
            if request.remote not in trusted:
                trusted.append(request.remote)
            token = secrets.token_urlsafe(32)
            sessions.pop(request.cookies.get(COOKIE), None)
            if len(sessions) >= 16:
                del sessions[next(iter(sessions))]
            sessions[token] = time.monotonic() + LIFETIME
        response = web.json_response({"authenticated": True})
        response.set_cookie(COOKIE, token, secure=True, httponly=True, samesite="Strict",
                            path="/", max_age=LIFETIME)
        return response

    async def logout(request):
        sessions.pop(request.cookies.get(COOKIE), None)
        response = web.json_response({"authenticated": False})
        response.set_cookie(COOKIE, "", secure=True, httponly=True, path="/", max_age=0)
        return response

    async def system(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()

        def read():
            data = snapshot()
            try:
                answer = call("backup.status", path=executor, timeout=2)
            except (OSError, ValueError):
                answer = {"error": "down"}
            return {**data, "backup": None if "error" in answer else answer}

        return web.json_response(await asyncio.to_thread(read))

    async def backup(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        try:
            answer = await asyncio.to_thread(call, "backup.list", path=executor)
        except (OSError, ValueError):
            raise web.HTTPServiceUnavailable()
        if "error" in answer:
            raise web.HTTPServiceUnavailable()
        return web.json_response(answer)

    async def backup_change(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        try:
            data = await request.json()
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        keys = {"configure": {"enabled", "keep"}, "run": set(), "check": {"copy"}}[request.match_info["action"]]
        if not isinstance(data, dict) or set(data) != {*keys, "request_id"}:
            raise web.HTTPBadRequest()
        return await submit("backup." + request.match_info["action"], data)

    async def storage(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        disks = await asyncio.to_thread(inventory)
        return web.json_response({"disks": disks and annotate_format(annotate(disks)),
                                  "assigned": await asyncio.to_thread(assigned, disks or [])})

    async def storage_plan(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        try:
            roles = parse_roles(await request.json())
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        # Se vuelve a leer: la selección puede proceder de una consulta antigua.
        return web.json_response(await asyncio.to_thread(lambda: plan(roles, inventory(), busy=applications.in_use())))

    async def storage_apply(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        try:
            data = await request.json()
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        if not isinstance(data, dict) or set(data) != {"roles", "plan_id", "request_id"}:
            raise web.HTTPBadRequest()
        return await submit("storage.apply", data)

    async def apps(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        return web.json_response(await asyncio.to_thread(catalog.describe))

    async def apps_plan(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        try:
            chosen, backup = catalog.parse(await request.json())
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()

        def preview_apps():
            disks = inventory()
            return catalog.plan(chosen, backup, disks, assigned(disks or []))

        return web.json_response(await asyncio.to_thread(preview_apps))

    async def install_plan(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        try:
            data = await request.json()
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        if not isinstance(data, dict) or set(data) != {"app"} or data["app"] not in list(applications.APPS):
            raise web.HTTPBadRequest()

        def preview_install():
            disks = inventory()
            return applications.preview(data["app"], disks, assigned(disks or []))

        return web.json_response(await asyncio.to_thread(preview_install))

    async def install(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        try:
            data = await request.json()
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        if not isinstance(data, dict) or set(data) != {"app", "plan_id", "password", "request_id"}:
            raise web.HTTPBadRequest()
        password = data["password"]
        if not applications.valid_password(password) or weak(password):
            raise web.HTTPUnprocessableEntity()
        # SECURITY: Samba guarda la contraseña con un resumen débil. Si fuera la misma,
        # quien lo leyera podría entrar en el panel. Cada comprobación cuenta como intento
        # de acceso: si no, serviría para adivinar la contraseña del panel.
        async with lock:
            limit_attempts(request.cookies[COOKIE])
            if secrets.compare_digest(await asyncio.to_thread(derive, password, owner[0]), owner[1]):
                raise web.HTTPUnprocessableEntity()
        return await submit("app.install", data)

    async def manage(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        try:
            data = await request.json()
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        if not isinstance(data, dict) or set(data) != {"app", "action", "request_id"}:
            raise web.HTTPBadRequest()
        return await submit("app.manage", data)

    async def read_settings(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        return web.json_response(await asyncio.to_thread(settings.describe))

    async def change_settings(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        try:
            data = await request.json()
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        if not isinstance(data, dict) or set(data) != {"hostname", "timezone", "request_id"}:
            raise web.HTTPBadRequest()
        return await submit("system.settings", data)

    async def read_update(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        return web.json_response(await asyncio.to_thread(update.describe))

    async def change_update(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        try:
            data = await request.json()
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        install = request.path.endswith("/install")
        if not isinstance(data, dict) or set(data) != ({"version", "request_id"} if install else {"request_id"}):
            raise web.HTTPBadRequest()
        return await submit("update.install" if install else "update.check", data)

    async def progress(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        if request.method == "GET":
            with closing(sqlite3.connect(db)) as conn:
                return web.json_response(wizard.load(conn))
        try:
            data = wizard.parse(await request.json())
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        with closing(sqlite3.connect(db)) as conn, conn:
            wizard.save(conn, data)
        return web.json_response(data)

    async def format_plan(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        try:
            data = await request.json()
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        if not isinstance(data, dict) or set(data) != {"disk"} or not isinstance(data["disk"], str):
            raise web.HTTPBadRequest()
        return web.json_response(await asyncio.to_thread(lambda: preview(data["disk"], inventory())))

    async def format_disk(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        try:
            data = await request.json()
        except (ValueError, LookupError, RecursionError):
            raise web.HTTPBadRequest()
        if not isinstance(data, dict) or set(data) != {"disk", "issued", "format_id", "confirm",
                                                       "password", "request_id"}:
            raise web.HTTPBadRequest()
        # SECURITY: una sesión abierta no basta para borrar un disco. La contraseña se
        # comprueba aquí, con el mismo límite de intentos, y no llega al ejecutor.
        password = data.pop("password")
        if not isinstance(password, str) or not 12 <= len(password) <= 256:
            raise web.HTTPForbidden()
        async with lock:
            limit_attempts(request.cookies[COOKIE])
            try:
                verifier = await asyncio.to_thread(derive, password, owner[0])
            except UnicodeError:
                raise web.HTTPForbidden()
            if not secrets.compare_digest(verifier, owner[1]):
                raise web.HTTPForbidden()
            attempts.pop()
        return await submit("storage.format", data)

    async def submit(operation, data):
        request_id = data.pop("request_id")
        try:
            answer = await asyncio.to_thread(call, operation, data, request_id, path=executor)
        except (OSError, ValueError):
            raise web.HTTPServiceUnavailable()
        # El ejecutor valida la petición. El panel solo traduce su respuesta.
        status = {None: 202, "invalid": 400, "busy": 409, "conflict": 409}.get(answer.get("error"), 503)
        return web.json_response(answer, status=status)

    async def jobs(request):
        if not authenticated(request):
            raise web.HTTPUnauthorized()
        job = request.match_info.get("job")
        query = ("job.get", {"id": job}) if job else ("job.list",)
        try:
            answer = await asyncio.to_thread(call, *query, path=executor)
        except (OSError, ValueError):
            raise web.HTTPServiceUnavailable()
        if answer.get("error") == "not_found":
            raise web.HTTPNotFound()
        if "error" in answer:
            raise web.HTTPServiceUnavailable()
        return web.json_response(answer)

    files = {"/": ("panel.html", "text/html"), "/panel.js": ("panel.js", "text/javascript"),
             "/horizonte.css": ("horizonte.css", "text/css"), "/panel.css": ("panel.css", "text/css")}
    resources = {url: ((assets / name).read_bytes(), mime) for url, (name, mime) in files.items()}

    async def static(request):
        body, mime = resources[request.path]
        return web.Response(body=body, content_type=mime, charset="utf-8")

    for path in files:
        app.router.add_get(path, static)
    app.router.add_get("/api/v1/auth/session", session)
    app.router.add_post("/api/v1/auth/setup", login)
    app.router.add_post("/api/v1/auth/login", login)
    app.router.add_post("/api/v1/auth/logout", logout)
    app.router.add_get("/api/v1/system", system)
    app.router.add_get("/api/v1/storage", storage)
    app.router.add_post("/api/v1/storage/plan", storage_plan)
    app.router.add_post("/api/v1/storage/apply", storage_apply)
    app.router.add_post("/api/v1/storage/format/plan", format_plan)
    app.router.add_post("/api/v1/storage/format", format_disk)
    app.router.add_get("/api/v1/backup", backup)
    app.router.add_post("/api/v1/backup/{action:configure|run|check}", backup_change)
    app.router.add_get("/api/v1/catalog", apps)
    app.router.add_post("/api/v1/catalog/plan", apps_plan)
    app.router.add_post("/api/v1/apps/plan", install_plan)
    app.router.add_post("/api/v1/apps/install", install)
    app.router.add_post("/api/v1/apps/manage", manage)
    app.router.add_get("/api/v1/settings", read_settings)
    app.router.add_post("/api/v1/settings", change_settings)
    app.router.add_get("/api/v1/update", read_update)
    app.router.add_post("/api/v1/update/check", change_update)
    app.router.add_post("/api/v1/update/install", change_update)
    app.router.add_get("/api/v1/wizard", progress)
    app.router.add_post("/api/v1/wizard", progress)
    app.router.add_get("/api/v1/jobs", jobs)
    app.router.add_get("/api/v1/jobs/{job:[0-9a-f]{16}}", jobs)
    return app


async def serve(app, listener, context):
    # Horizonte no envía nada comprimido. Descomprimir antes de comprobar la sesión permitiría
    # agotar la memoria con una petición pequeña.
    runner = web.AppRunner(app, access_log=None, auto_decompress=False, lingering_time=2)
    await runner.setup()
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(name, stop.set)
    server = await loop.create_server(lambda: Gate(runner.server()), sock=listener, ssl=context, ssl_handshake_timeout=10)
    expiring = asyncio.create_task(listener.expire())
    try:
        await stop.wait()
    finally:
        expiring.cancel()
        server.close()
        await runner.cleanup()


if __name__ == "__main__":
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(credentials / "cert", credentials / "key")
    port = Listener(8443)
    application = create_app(Path(os.environ["STATE_DIRECTORY"]), Path("web"),
                             json.loads((credentials / "pair").read_text()), port=port)
    asyncio.run(serve(application, port, context))
