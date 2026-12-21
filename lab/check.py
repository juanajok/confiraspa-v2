"""Se ejecuta únicamente dentro de la imagen de ensayo."""
import json
import os
import re
import secrets
import ssl
import subprocess
import sys
import time
from http.client import HTTPSConnection
from pathlib import Path

stage = sys.argv[1]
origin = "https://127.0.0.1:8443"
tls = ssl.create_default_context(cafile="/etc/confitura/cert.pem")
headers = {"Origin": origin, "X-Confitura": "1", "Content-Type": "application/json"}


def call(path, body=None, expected=200):
    con = HTTPSConnection("127.0.0.1", 8443, context=tls, timeout=60)
    con.request("GET" if body is None else "POST", path,
                None if body is None else json.dumps(body), headers)
    response = con.getresponse()
    content = response.read()
    con.close()
    assert response.status == expected, (path, response.status)
    if response.getheader("Set-Cookie"):
        headers["Cookie"] = response.getheader("Set-Cookie").split(";")[0]
    return content


for attempt in range(60):
    try:
        assert b"panel.js" in call("/")
        break
    except ConnectionRefusedError:
        if attempt == 59:
            raise
        time.sleep(1)
pid = subprocess.check_output(["systemctl", "show", "-p", "MainPID", "--value",
                               "confitura.service"], text=True).strip()
assert os.stat("/proc/" + pid).st_uid != 0
call("/api/v1/system", expected=401)
session = json.loads(call("/api/v1/auth/session"))
password = Path("/lab/password")
if stage == "setup":
    assert session["setup"]
    code = re.search(r"minutos: ([a-f0-9]+)", Path("/run/install.log").read_text())[1]
    password.write_text(secrets.token_hex(18))
    call("/api/v1/auth/setup", {"code": code, "password": password.read_text()})
    call("/api/v1/auth/setup", {"code": code, "password": password.read_text()}, 409)
else:
    assert not session["setup"]
    call("/api/v1/auth/login", {"password": password.read_text()})
data = json.loads(call("/api/v1/system"))
assert data["memory"]["total_bytes"] > 0 and data["root_disk"]["total_bytes"] > 0
assert data["uptime_seconds"] >= 0
assert data["model"].startswith("Raspberry Pi")
assert data["os"] and data["kernel"] == os.uname().release
assert data["cpu_times"]["total"] > 0
assert data["swap"] is not None and data["zram"] is not None
print("LAB_HARDWARE", data["model"], data["kernel"], data["temperature_c"])
print("LAB_OK", stage, data["memory"]["total_bytes"] // 1024, "KiB")
call("/api/v1/auth/logout", {})
call("/api/v1/system", expected=401)
