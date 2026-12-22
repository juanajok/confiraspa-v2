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
call("/api/v1/storage", expected=401)
call("/api/v1/storage/plan", {"roles": {}}, 401)
if stage != "repeat":
    # El arranque de ensayo omite el disparo inicial de udev, que publica los UUID.
    subprocess.run(["udevadm", "trigger", "--subsystem-match=block", "--action=add"], check=True)
    subprocess.run(["udevadm", "settle"], check=True)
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
disks = json.loads(call("/api/v1/storage"))["disks"]
assert disks and any(d["system"] and d["protected"] for d in disks), disks
print("LAB_STORAGE", [(d["name"], d["transport"], d["system"]) for d in disks])
before = Path("/etc/fstab").read_text()
system = next(d for d in disks if d["system"])
root = next(v for v in system["volumes"] if "/" in v["mounts"])
assert root["unavailable"], root
if root["uuid"]:
    choice = {"uuid": root["uuid"], "disk": system["id"] or "?"}
    assert json.loads(call("/api/v1/storage/plan", {"roles": {"library": choice}}))["errors"]
extra = next((d for d in disks if d["id"] == "serial:lab-data"), None)
if extra:
    volume, = extra["volumes"]
    assert volume["unavailable"] is None, extra
    choice = {"uuid": volume["uuid"], "disk": extra["id"]}
    result = json.loads(call("/api/v1/storage/plan", {"roles": {"library": choice}}))
    assert not result["errors"] and len(result["changes"]) == 1, result
    # Comprueba que mount acepta la línea propuesta. fstab real no cambia.
    tab = Path("/run/lab-fstab")
    tab.write_text(result["changes"][0][2:] + "\n")
    os.makedirs("/media/Biblioteca", exist_ok=True)
    os.chmod("/media/Biblioteca", 0o755)  # El panel debe poder comprobar que está vacía.
    subprocess.run(["mount", "-T", str(tab), "/media/Biblioteca"], check=True)
    mounted = json.loads(call("/api/v1/storage/plan", {"roles": {"library": choice}}))
    subprocess.run(["umount", "/media/Biblioteca"], check=True)
    assert not mounted["errors"], mounted
    print("LAB_PLAN", result["changes"][0])
else:
    print("LAB_PLAN skipped (no data disk)")
assert Path("/etc/fstab").read_text() == before
assert data["memory"]["total_bytes"] > 0 and data["root_disk"]["total_bytes"] > 0
assert data["uptime_seconds"] >= 0
assert data["model"].startswith("Raspberry Pi")
assert data["os"] and data["kernel"] == os.uname().release
assert data["cpu_times"]["total"] > 0
assert data["swap"] is not None and data["zram"] is not None
assert isinstance(data["interfaces"], list), data["interfaces"]
assert data["services"].get("confitura.service") == "active", data["services"]
print("LAB_MONITOR", data["services"], data["alerts"])
if stage == "setup" and "systemd.unit=confitura-lab.service" in Path("/proc/cmdline").read_text():
    # La interfaz solo existe en el invitado y carece de salida al exterior.
    if subprocess.run(["ip", "link", "add", "lab0", "type", "dummy"]).returncode == 0:
        subprocess.run(["ip", "addr", "add", "192.0.2.1/24", "dev", "lab0"], check=True)
        for state in ("up", "down"):
            subprocess.run(["ip", "link", "set", "lab0", state], check=True)
            links = json.loads(call("/api/v1/system"))["interfaces"]
            link = next(item for item in links if item["name"] == "lab0")
            assert link["up"] == (state == "up"), link
            if state == "up":
                assert "192.0.2.1" in link["addresses"]
                assert link["rx"] is not None and link["tx"] is not None
        subprocess.run(["ip", "link", "delete", "lab0"], check=True)
        print("LAB_LINK up down")
    else:
        print("LAB_LINK skipped (dummy unavailable)")
print("LAB_HARDWARE", data["model"], data["kernel"], data["temperature_c"])
print("LAB_OK", stage, data["memory"]["total_bytes"] // 1024, "KiB")
call("/api/v1/auth/logout", {})
call("/api/v1/system", expected=401)
call("/api/v1/storage", expected=401)
