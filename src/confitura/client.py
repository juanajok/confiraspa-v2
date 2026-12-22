"""Cliente del ejecutor para el panel y la terminal."""

import json
import socket

SOCKET = "/run/confitura-executor.sock"
LIMIT = 1024 * 1024


def call(op, args=None, request_id=None, path=SOCKET, timeout=10):
    """Envía una petición. OSError o ValueError si el ejecutor no responde bien."""
    request = {"op": op, "args": args or {}}
    if request_id is not None:
        request["request_id"] = request_id
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(timeout)
        conn.connect(str(path))
        conn.sendall(json.dumps(request).encode() + b"\n")
        data = b""
        while not data.endswith(b"\n"):
            chunk = conn.recv(65536)
            if not chunk or len(data) > LIMIT:
                raise ValueError("Respuesta incompleta del ejecutor")
            data += chunk
    answer = json.loads(data)
    if not isinstance(answer, dict):
        raise ValueError("Respuesta no válida del ejecutor")
    return answer
