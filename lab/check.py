"""Se ejecuta únicamente dentro de la imagen de ensayo."""
import json
import os
import re
import secrets
import ssl
import subprocess
import sys
import time
import uuid
from http.client import HTTPSConnection
from pathlib import Path

sys.path.insert(0, "/opt/confitura")
from confitura.client import call as execute  # noqa: E402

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


EXECUTOR = "confitura-executor.service"


def outsider(group):
    """Consulta los trabajos con la identidad de nobody y el grupo indicado."""
    code = "from confitura.client import call; print(call('job.list'))"
    return subprocess.run(["setpriv", "--reuid=nobody", "--regid=" + group, "--clear-groups",
                           "python3", "-BsE", "-c", code], cwd="/opt/confitura", capture_output=True, text=True)


def answer(op, args=None, request_id=None):
    for attempt in range(60):
        try:
            return execute(op, args, request_id, timeout=60)
        except (OSError, ValueError):  # systemd puede estar reiniciando el ejecutor.
            if attempt == 59:
                raise
            time.sleep(1)


def finished(job):
    for _ in range(120):
        current = answer("job.get", {"id": job})["job"]
        if current["state"] != "running":
            return current
        time.sleep(1)
    raise AssertionError(current)


def probe(mode):
    for _ in range(30):
        result = answer("lab.probe", {"mode": mode}, str(uuid.uuid4()))
        if result.get("error") != "busy":  # El trabajo anterior puede estar soltando los bloqueos.
            return result["job"]["id"]
        time.sleep(1)
    raise AssertionError(result)


def check_sandbox():
    """Usa operaciones de prueba con los permisos previstos para aplicar montajes."""
    units = Path("/run/systemd/system")
    script = Path("/run/lab-probe.py")
    script.write_text(Path("/lab/probe.py").read_text())
    (units / "media-Prueba.mount").write_text(
        "[Mount]\nWhat=tmpfs\nWhere=/media/Prueba\nType=tmpfs\nOptions=nosuid,nodev\n")
    drop = units / (EXECUTOR + ".d") / "lab.conf"
    drop.parent.mkdir()
    drop.write_text("[Service]\nExecStart=\nExecStart=/usr/bin/python3 -BsE /run/lab-probe.py\n"
                    "ReadWritePaths=/etc /media\n"
                    "CapabilityBoundingSet=CAP_LINUX_IMMUTABLE CAP_DAC_READ_SEARCH\n")
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "restart", EXECUTOR], check=True)
    folder = Path("/media/Prueba")
    job = finished(probe("mount"))
    assert job["state"] == "succeeded", job
    assert os.path.ismount(folder) and Path("/etc/lab-probe").exists()
    (folder / "en-el-disco").touch()
    job = finished(probe("unmount"))
    assert job["state"] == "succeeded" and not os.path.ismount(folder), job
    try:
        (folder / "en-la-sd").touch()
        raise AssertionError("La carpeta admite archivos sin el disco")
    except PermissionError:
        pass
    job = probe("hang")
    assert answer("lab.probe", {"mode": "hang"}, str(uuid.uuid4())) == {"error": "busy"}
    busy = subprocess.run(["bash", "/lab/deploy/install.sh"], capture_output=True, text=True)
    assert busy.returncode == 1 and "en curso" in busy.stderr, busy
    subprocess.run(["systemctl", "kill", "--signal=KILL", EXECUTOR], check=True)
    job = finished(job)
    assert (job["state"], job["error"], job["step"]) == ("failed", "interrupted", "esperar"), job
    subprocess.run(["chattr", "-i", folder], check=True)
    folder.rmdir()
    Path("/etc/lab-probe").unlink()
    drop.unlink()
    drop.parent.rmdir()
    (units / "media-Prueba.mount").unlink()
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "restart", EXECUTOR], check=True)
    print("LAB_SANDBOX immutable etc mount interrupted")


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
call("/api/v1/jobs", expected=401)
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
result = outsider("nogroup")
assert result.returncode and "PermissionError" in result.stderr, result
result = outsider("confitura-panel")
assert "forbidden" in result.stdout, result
if stage == "setup":
    assert json.loads(call("/api/v1/jobs")) == {"jobs": []}
    check_sandbox()
# El panel lee el historial con su propia identidad y este sobrevive a la reinstalación y al reinicio.
jobs = json.loads(call("/api/v1/jobs"))["jobs"]
assert [job["state"] for job in jobs] == ["failed", "succeeded", "succeeded"], jobs
assert all(job["origin"] == "terminal" for job in jobs)
assert json.loads(call("/api/v1/jobs/" + jobs[0]["id"]))["job"] == jobs[0]
assert answer("lab.probe", {"mode": "mount"}, str(uuid.uuid4())) == {"error": "unknown_operation"}
assert jobs[0]["id"] in subprocess.check_output(["/usr/local/bin/confitura", "trabajos"], text=True)
print("LAB_EXECUTOR", len(jobs), "jobs")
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
