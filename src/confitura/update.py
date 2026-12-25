"""Actualización de Confitura desde el ejecutor. El trabajo lo hace release.py en su unidad."""

import json
import threading
from pathlib import Path

from .apply import command
from .formatting import store
from .jobs import Failure, Operation
from .release import order

UNIT = "confitura-update.service"
# La unidad se detiene a los 30 minutos. El ejecutor espera algo más.
TIMEOUT = 1860
STEPS = ("check", "download", "verify", "save", "install", "start", "restore")
PROGRAM = Path("opt/confitura/confitura")
OFFER = Path("var/lib/confitura-update/available.json")
PENDING = Path("var/lib/confitura-update/pending.json")

ERRORS = {
    "offline": "No se ha podido consultar si hay versiones nuevas. Comprueba la conexión a internet.",
    "no_key": "Esta copia de Confitura no lleva la clave con la que se comprueban las versiones.",
    "not_newer": "Esa versión no es más nueva que la instalada.",
    "unfinished": "La actualización anterior quedó a medias.",
    "no_space": "No hay espacio suficiente en el disco del sistema. Hacen falta 200 MB libres.",
    "download_failed": "No se ha podido descargar la versión nueva.",
    "untrusted": "La firma del paquete no es válida. No se ha instalado.",
    "bad_package": "El paquete está incompleto o no corresponde a esa versión.",
    "busy": "Hay otra instalación en curso.",
    "stop_failed": "No se ha podido detener Confitura para actualizarla.",
    "save_failed": "No se ha podido guardar una copia de la versión instalada.",
    "install_failed": "La versión nueva no se ha podido instalar.",
    "unhealthy": "La versión nueva no responde.",
    "interrupted": "La actualización se interrumpió.",
}
RECOVERY = {
    "not_needed": "No se ha cambiado nada.",
    "restored": "Se ha recuperado la versión anterior, con tu configuración.",
    "manual": "Reinicia la Raspberry. Si sigue sin responder, repite sudo bash deploy/install.sh",
}


def describe(root=Path("/")):
    """Versión instalada y última consulta. No necesita permisos."""
    try:
        version = (root / PROGRAM / "VERSION").read_text().strip()
    except OSError:
        version = None
    result = {"version": version, "enabled": (root / PROGRAM / "release.pem").exists(),
              "available": None, "size": None, "checked_at": None}
    try:
        offer = json.loads((root / OFFER).read_text())
        result["checked_at"] = offer["checked_at"]
        # La consulta puede ser anterior a una instalación hecha a mano.
        if offer["version"] and order(offer["version"]) > order(version):
            result.update(available=offer["version"], size=offer["size"])
    except (OSError, ValueError, KeyError, TypeError):
        pass  # Todavía no se ha consultado.
    return result


class Update:
    def __init__(self, state, command=command, root=Path("/")):
        self.state, self.command, self.root = Path(state) / "update", command, root

    def check(self):
        return Operation(STEPS, self.parse_check, self.run_check, self.recover)

    def install(self):
        return Operation(STEPS, self.parse_install, self.run_install, self.recover)

    @staticmethod
    def parse_check(args):
        if args:
            raise ValueError
        return {}, {}

    @staticmethod
    def parse_install(args):
        if set(args) != {"version"}:
            raise ValueError
        order(args["version"])
        return dict(args), dict(args)

    def run_check(self, params, step, job):
        self._perform(job, step, {"action": "check"})

    def run_install(self, params, step, job):
        self._perform(job, step, {"action": "install", "version": params["version"]})

    def _perform(self, job, step, request):
        """Al instalar, la unidad detiene este proceso a mitad. El siguiente sigue en recover."""
        step("check")
        if not (self.root / PROGRAM / "release.pem").exists():
            raise Failure("no_key")
        try:
            self.state.mkdir(mode=0o700, exist_ok=True)
            store(self.state / "request.json", {"job": job, **request})
        except OSError:
            self._withdraw()
            raise Failure("save_failed")
        self._wait(job, step)
        state, error, recovery = self._outcome(job)
        if state != "succeeded":
            raise Failure(error, recovery)

    def recover(self, job):
        self._withdraw()
        self._wait(job["id"])  # Si la unidad sigue en marcha, espera a que termine.
        return self._outcome(job["id"])

    def _wait(self, job, step=None):
        worker = threading.Thread(target=self.command, args=("/usr/bin/systemctl", "start", UNIT),
                                  kwargs={"timeout": TIMEOUT})
        worker.start()
        shown = "check"
        while worker.is_alive():
            worker.join(0.5)
            current = self._result(job).get("step")
            if step and current in STEPS and current != shown:
                try:
                    step(current)
                    shown = current
                except Exception:
                    pass  # Solo es informativo. Un fallo del historial no debe abandonar la actualización.
        self._withdraw()

    def _withdraw(self):
        for name in ("request.json", "request.tmp"):  # store escribe antes el segundo.
            (self.state / name).unlink(missing_ok=True)

    def _result(self, job):
        try:
            result = json.loads((self.state / "result.json").read_text())
            return result if result["job"] == job else {}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    def _outcome(self, job):
        result = self._result(job)
        if result.get("state") == "done":
            return "succeeded", None, "not_needed"
        if result.get("state") == "failed":
            return "failed", result["error"], result["recovery"]
        # Se cortó. Con la marca puesta, la versión anterior no se ha llegado a recuperar.
        return "failed", "interrupted", "manual" if (self.root / PENDING).exists() else "not_needed"
