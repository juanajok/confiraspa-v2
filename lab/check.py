"""Se ejecuta únicamente dentro de la imagen de ensayo."""
import errno
import json
import os
import re
import secrets
import ssl
import socket
import subprocess
import sys
import time
import uuid
from http.client import HTTPSConnection
from pathlib import Path

sys.path.insert(0, "/opt/confitura")
from confitura.client import call as execute  # noqa: E402
from samba import Samba  # noqa: E402
from transmission import Transmission  # noqa: E402
from update import Updates  # noqa: E402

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
    """Usa operaciones de prueba con los permisos de la unidad instalada."""
    units = Path("/run/systemd/system")
    script = Path("/run/lab-probe.py")
    script.write_text(Path("/lab/probe.py").read_text())
    (units / "media-Prueba.mount").write_text(
        "[Mount]\nWhat=tmpfs\nWhere=/media/Prueba\nType=tmpfs\nOptions=nosuid,nodev\n")
    drop = units / (EXECUTOR + ".d") / "lab.conf"
    drop.parent.mkdir()
    drop.write_text("[Service]\nExecStart=\nExecStart=/usr/bin/python3 -BsE /run/lab-probe.py\n")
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


LIBRARY, DOWNLOADS = Path("/media/Biblioteca"), Path("/media/Descargas")
SHARED = Path("/srv/confitura/datos")
RUN_UNITS = Path("/run/systemd/system")
OVERRIDE = RUN_UNITS / "media-Biblioteca.mount.d" / "lab.conf"


def request_change(roles):
    result = json.loads(call("/api/v1/storage/plan", {"roles": roles}))
    assert not result["errors"], result
    body = {"roles": roles, "plan_id": result["plan_id"], "request_id": str(uuid.uuid4())}
    return json.loads(call("/api/v1/storage/apply", body, 202))["job"]["id"]


def follow(job, step=None):
    """Espera al final del trabajo o a que llegue a un paso. Instalar Samba emulado tarda minutos."""
    for _ in range(4000):
        try:
            current = json.loads(call("/api/v1/jobs/" + job))["job"]
        except AssertionError:  # 503 mientras systemd reinicia el ejecutor.
            time.sleep(1)
            continue
        if current["state"] != "running" or step and current["step"] == step:
            return current
        time.sleep(0.2)
    raise AssertionError(current)


def outcome(job):
    return job["state"], job["error"], job["recovery"]


def override(text=None):
    """Altera el montaje solo en memoria, para provocar fallos y esperas."""
    if text:
        OVERRIDE.parent.mkdir(exist_ok=True)
        OVERRIDE.write_text(text)
    else:
        OVERRIDE.unlink()
    subprocess.run(["systemctl", "daemon-reload"], check=True)


def slow_mount():
    (RUN_UNITS / "lab-slow.service").write_text(
        "[Unit]\nDefaultDependencies=no\n[Service]\nType=oneshot\nExecStart=/bin/sleep 20\n")
    override("[Unit]\nRequires=lab-slow.service\nAfter=lab-slow.service\n")


def assert_protected(*folders):
    for folder in folders or [LIBRARY]:
        assert not os.path.ismount(folder), folder
        try:
            (folder / "en-la-sd").touch()
            raise AssertionError("La carpeta admite archivos sin el disco")
        except PermissionError:
            pass


def check_apply(roles):
    fstab = Path("/etc/fstab")
    before = fstab.read_text()
    job = follow(request_change(roles))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    assert os.path.ismount(LIBRARY) and fstab.read_text().startswith(before)
    flags = os.statvfs(LIBRARY).f_flag
    assert flags & os.ST_NOSUID and flags & os.ST_NODEV
    applied = fstab.read_text()
    print("LAB_APPLY mounted")
    with open(LIBRARY / "dato", "w") as stream:
        job = follow(request_change({}))
        assert outcome(job) == ("failed", "disk_busy", "restored"), job
        assert os.path.ismount(LIBRARY) and fstab.read_text() == applied
        stream.write("dato")
    print("LAB_APPLY busy disk restored")
    job = follow(request_change({}))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    assert fstab.read_text() == before
    assert_protected()
    print("LAB_APPLY removed and protected")
    override("[Mount]\nOptions=opcion-inexistente\n")
    job = follow(request_change(roles))
    assert outcome(job) == ("failed", "mount_failed", "restored"), job
    assert fstab.read_text() == before
    assert_protected()
    print("LAB_APPLY mount failure restored")
    slow_mount()
    job = request_change(roles)
    assert follow(job, "mount")["step"] == "mount"
    subprocess.run(["systemctl", "kill", "--signal=KILL", EXECUTOR], check=True)
    job = follow(job)
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    assert fstab.read_text() == applied and (LIBRARY / "dato").read_text() == "dato"
    override()
    print("LAB_APPLY killed and completed")


def check_shared(library, roles):
    """Pasa el disco de Biblioteca a compartido. Debe quedar así para el resto del ensayo."""
    fstab = Path("/etc/fstab")
    before = fstab.read_text()
    result = json.loads(call("/api/v1/storage/plan", {"roles": roles}))
    assert "Muévelos" in " ".join(result["errors"]), result
    (LIBRARY / "Biblioteca").mkdir()
    (LIBRARY / "dato").rename(LIBRARY / "Biblioteca/dato")
    job = follow(request_change(roles))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    folders = [SHARED, LIBRARY, DOWNLOADS]
    for folder in folders:
        flags = os.statvfs(folder).f_flag
        assert os.path.ismount(folder) and flags & os.ST_NOSUID and flags & os.ST_NODEV, folder
    assert (LIBRARY / "dato").read_text() == "dato"
    print("LAB_SHARED mounted")
    (DOWNLOADS / "descarga").write_text("x")
    os.link(SHARED / "Descargas/descarga", SHARED / "Biblioteca/enlace")
    assert (LIBRARY / "enlace").stat().st_nlink == 2
    try:
        os.link(DOWNLOADS / "descarga", LIBRARY / "otro")
        raise AssertionError("El enlace entre las rutas de /media debía fallar")
    except OSError as error:
        assert error.errno == errno.EXDEV, error
    print("LAB_SHARED hard links")
    applied = fstab.read_text()
    with open(LIBRARY / "enlace"):
        job = follow(request_change({}))
        assert outcome(job) == ("failed", "disk_busy", "restored"), job
    assert fstab.read_text() == applied and all(map(os.path.ismount, folders))
    print("LAB_SHARED busy disk restored")
    job = follow(request_change(library))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    assert (LIBRARY / "dato").exists() and os.path.ismount(SHARED)
    assert_protected(DOWNLOADS)
    job = follow(request_change({}))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    assert_protected(*folders)
    assert fstab.read_text() != before
    job = follow(request_change(roles))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    print("LAB_SHARED one role removed, all removed and mounted again")


FORMAT = "confitura-format.service"
BLANK = "serial:lab-blank"


def blank():
    """Disco de ensayo tal como lo ve el panel."""
    return next(d for d in json.loads(call("/api/v1/storage"))["disks"] if d["id"] == BLANK)


def request_format(confirm="lank", secret=None, expected=202):
    result = json.loads(call("/api/v1/storage/format/plan", {"disk": BLANK}))
    assert not result["errors"], result
    body = {"disk": BLANK, "issued": result["issued"], "format_id": result["format_id"], "confirm": confirm,
            "password": secret or Path("/lab/password").read_text(), "request_id": str(uuid.uuid4())}
    content = call("/api/v1/storage/format", body, expected)
    return json.loads(content)["job"]["id"] if expected == 202 else None


def slow_format(seconds):
    drop = RUN_UNITS / (FORMAT + ".d") / "lab.conf"
    if seconds:
        drop.parent.mkdir(exist_ok=True)
        drop.write_text("[Service]\nBindReadOnlyPaths=/lab/slow.py:/run/lab-slow.py\nExecStart=\n"
                        f"ExecStart=/usr/bin/python3 -BsE /run/lab-slow.py /var/lib/confitura-executor {seconds}\n")
    else:
        drop.unlink()
    subprocess.run(["systemctl", "daemon-reload"], check=True)


def wait_pause(count):
    """Espera a que la unidad haya escrito la tabla y esté a punto de crear el sistema de archivos."""
    for _ in range(120):
        journal = subprocess.check_output(["journalctl", "-u", FORMAT, "-o", "cat", "--no-pager"], text=True)
        if journal.count("Pausa de ensayo") == count:
            return
        time.sleep(1)
    raise AssertionError("La unidad no llega a mkfs")


def check_format(roles):
    device = "/dev/" + blank()["name"]
    problems = {d["id"]: d["format_problem"] for d in json.loads(call("/api/v1/storage"))["disks"]}
    assert problems.pop(BLANK) is None and all(problems.values()), problems
    assert json.loads(call("/api/v1/storage/format/plan", {"disk": "serial:lab-data"}))["errors"]
    # Sin petición la unidad no hace nada.
    subprocess.run(["systemctl", "start", FORMAT], check=True)
    assert blank()["table"] is None
    request_format(secret="contraseña incorrecta", expected=403)
    job = follow(request_format("nada"))
    assert outcome(job) == ("failed", "confirm_mismatch", "not_needed"), job
    # Partición cuya tabla se ha borrado: udev no la ve, la lectura directa sí.
    subprocess.run(["mkfs.ext4", "-q", "-E", "offset=1048576", device, "100M"], check=True)
    subprocess.run(["udevadm", "settle"], check=True)
    assert blank()["format_problem"] is None
    job = follow(request_format())
    assert outcome(job) == ("failed", "disk_has_content", "not_needed"), job
    subprocess.run(["dd", "if=/dev/zero", "of=" + device, "bs=1M", "count=110", "conv=fsync", "status=none"], check=True)
    subprocess.run(["udevadm", "settle"], check=True)
    print("LAB_FORMAT rejected and untouched")
    held = os.open(device, os.O_RDONLY | os.O_EXCL)
    job = follow(request_format())
    os.close(held)
    assert outcome(job) == ("failed", "disk_busy", "not_needed"), job
    print("LAB_FORMAT busy disk rejected")
    slow_format(600)
    job = request_format()
    wait_pause(1)
    subprocess.run(["systemctl", "kill", "--signal=KILL", FORMAT], check=True)
    job = follow(job)
    assert outcome(job) == ("failed", "format_failed", "repeat"), job
    subprocess.run(["udevadm", "settle"], check=True)
    plan = json.loads(call("/api/v1/storage/format/plan", {"disk": BLANK}))
    assert plan["disk"]["interrupted"], (plan, blank())
    print("LAB_FORMAT interrupted and offered again")
    slow_format(20)
    job = request_format()
    wait_pause(2)
    subprocess.run(["systemctl", "kill", "--signal=KILL", EXECUTOR], check=True)
    job = follow(job)
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    slow_format(None)
    disk = blank()
    volume, = disk["volumes"]
    assert (volume["filesystem"], volume["label"], volume["partlabel"]) == ("ext4", "confitura", "confitura"), disk
    assert volume["unavailable"] is None and "ext4" in disk["format_problem"], disk
    assert json.loads(call("/api/v1/storage/format/plan", {"disk": BLANK}))["errors"]
    print("LAB_FORMAT executor killed and format completed")
    backup = {"backup": {"uuid": volume["uuid"], "disk": BLANK}}
    job = follow(request_change({**roles, **backup}))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    Path("/media/Backup/copia").write_text("x")
    job = follow(request_change(roles))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    print("LAB_FORMAT mounted as backup")


BACKUP = "confitura-backup.service"
DAILY = "confitura-backup-daily"
COPIES = Path("/media/Backup/Confitura")


def backup(action, **body):
    return json.loads(call("/api/v1/backup/" + action, {**body, "request_id": str(uuid.uuid4())}, 202))["job"]["id"]


def backup_unit(text):
    drop = RUN_UNITS / (BACKUP + ".d") / "lab.conf"
    drop.parent.mkdir(exist_ok=True)
    drop.write_text("[Service]\n" + text)
    subprocess.run(["systemctl", "daemon-reload"], check=True)


def timer_state():
    return subprocess.run(["systemctl", "is-enabled", DAILY + ".timer"], capture_output=True, text=True).stdout.strip()


def kill_backup(name):
    """Mata una unidad cuando la copia ya está en marcha."""
    for _ in range(120):
        state = subprocess.run(["systemctl", "is-active", BACKUP], capture_output=True, text=True).stdout.strip()
        if state == "activating":
            break
        time.sleep(0.2)
    else:
        raise AssertionError("La unidad de copias no arranca")
    subprocess.run(["systemctl", "kill", "--signal=KILL", name], check=True)


def check_backup(roles):
    job = follow(backup("run"))
    assert outcome(job) == ("failed", "backup_not_ready", "not_needed"), job
    assert json.loads(call("/api/v1/backup"))["problem"] == "backup_not_ready"
    volume, = blank()["volumes"]
    job = follow(request_change({**roles, "backup": {"uuid": volume["uuid"], "disk": BLANK}}))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    # Sin petición la unidad no hace nada.
    subprocess.run(["systemctl", "start", BACKUP], check=True)
    assert not COPIES.exists()
    # Con sus permisos reales no puede escribir en la Biblioteca ni en el sistema.
    backup_unit("ExecStart=\nExecStart=/bin/sh -c 'touch /media/Backup/prueba && ! touch /media/Biblioteca/no "
                "&& ! touch /etc/no'\n")
    subprocess.run(["systemctl", "start", BACKUP], check=True)
    assert Path("/media/Backup/prueba").exists() and not (LIBRARY / "no").exists()
    print("LAB_BACKUP sandbox")
    backup_unit("")
    ours = LIBRARY / "ajeno"
    ours.write_text("de otra cuenta")
    os.chown(ours, 65534, 65534)
    ours.chmod(0o600)
    job = follow(backup("configure", enabled=True, keep=2))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    assert timer_state() == "enabled"
    subprocess.run(["systemctl", "is-active", "--quiet", DAILY + ".timer"], check=True)
    job = follow(backup("run"))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    first, = json.loads(call("/api/v1/backup"))["copies"]
    assert first["checked"]["files"] == first["files"] >= 2, first
    saved = (COPIES / first["id"] / "Biblioteca/ajeno").stat()
    assert (saved.st_uid, saved.st_gid, saved.st_mode & 0o777) == (65534, 65534, 0o600), saved
    assert COPIES.stat().st_mode & 0o777 == 0o700
    print("LAB_BACKUP copied and checked", first["files"], "files")
    before = len(json.loads(call("/api/v1/jobs"))["jobs"])
    subprocess.run(["systemctl", "start", DAILY + ".service"], check=True)
    jobs = json.loads(call("/api/v1/jobs"))["jobs"]
    assert len(jobs) == before + 1 and jobs[0]["operation"] == "backup.run", jobs[0]
    job = follow(jobs[0]["id"])
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    second = json.loads(call("/api/v1/backup"))["copies"][0]["id"]
    assert (COPIES / second / "Biblioteca/ajeno").stat().st_ino == saved.st_ino
    print("LAB_BACKUP scheduled, unchanged files linked")
    backup_unit("ExecStartPre=/bin/sleep 60\n")
    job = backup("run")
    assert follow(job, "copy")["step"] == "copy"
    kill_backup(BACKUP)
    job = follow(job)
    assert outcome(job) == ("failed", "copy_failed", "kept"), job
    job = backup("run")
    assert follow(job, "copy")["step"] == "copy"
    kill_backup(EXECUTOR)
    job = follow(job)
    assert outcome(job) == ("failed", "interrupted", "kept"), job
    assert json.loads(call("/api/v1/system"))["backup"]["last"]["error"] == "interrupted"
    backup_unit("")
    print("LAB_BACKUP unit and executor killed")
    job = follow(backup("run"))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    # Con un límite de dos queda además la primera del día. La segunda sobra tras la cuarta.
    job = follow(backup("run"))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    copies = json.loads(call("/api/v1/backup"))["copies"]
    ids = [copy["id"] for copy in copies]
    assert (first["id"] in ids and second not in ids or second[:8] != first["id"][:8]) and len(ids) == 3, ids
    listed = subprocess.check_output(["/usr/local/bin/confitura", "copias"], text=True)
    assert copies[0]["id"] in listed and "comprobada" in listed, listed
    job = follow(backup("configure", enabled=False, keep=2))
    assert outcome(job) == ("succeeded", None, "not_needed") and timer_state() == "disabled", job
    job = follow(request_change(roles))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    print("LAB_BACKUP retention and disabled")


def cut_power(roles):
    """Deja un cambio a medias y corta la máquina sin sincronizar los discos."""
    job = follow(request_change({}))
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    slow_mount()
    assert follow(request_change(roles), "mount")["step"] == "mount"
    print("LAB_CUT", flush=True)
    time.sleep(2)
    Path("/proc/sys/kernel/sysrq").write_text("1")
    Path("/proc/sysrq-trigger").write_text("b")
    time.sleep(60)


def check_after_cut(roles):
    job = json.loads(call("/api/v1/jobs"))["jobs"][0]
    job = follow(job["id"])
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    assert (LIBRARY / "dato").read_text() == "dato"
    assert all(map(os.path.ismount, (SHARED, LIBRARY, DOWNLOADS)))
    print("LAB_APPLY power cut completed")
    # Desconecta el disco. La carpeta de la SD debe seguir protegida.
    device = Path("/sys/block/" + extra["name"] + "/device").resolve().name
    driver = Path("/sys/bus/virtio/drivers/virtio_blk")
    (driver / "unbind").write_text(device)
    for _ in range(60):
        if not any(map(os.path.ismount, (SHARED, LIBRARY, DOWNLOADS))):
            break
        time.sleep(1)
    assert_protected(SHARED, LIBRARY, DOWNLOADS)
    assert not Samba.active()
    data = json.loads(call("/api/v1/storage"))
    assert data["assigned"]["library"]["disk"] is None, data
    print("LAB_APPLY missing disk protected")
    (driver / "bind").write_text(device)
    subprocess.run(["udevadm", "settle"], check=True)
    print("LAB_SHARED after reconnecting:", [os.path.ismount(p) for p in (SHARED, LIBRARY, DOWNLOADS)])
    if not all(map(os.path.ismount, (SHARED, LIBRARY, DOWNLOADS))):
        job = follow(request_change(roles))
        assert outcome(job) == ("succeeded", None, "not_needed"), job
    assert (LIBRARY / "dato").exists() and os.path.ismount(DOWNLOADS)
    print("LAB_APPLY reconnected")


NAME, ZONE = "servidor-lab", "Europe/Madrid"


def check_settings():
    """El ejecutor cambia el nombre y la zona con los permisos de su unidad."""
    before = json.loads(call("/api/v1/settings"))
    assert before["hostname"] == "raspberrypi" and ZONE in before["zones"], before
    for bad in ({"hostname": "a b"}, {"timezone": "Europe/Nada"}):
        call("/api/v1/settings", {"hostname": NAME, "timezone": ZONE, "request_id": str(uuid.uuid4()), **bad}, 400)
    body = {"hostname": NAME, "timezone": ZONE, "request_id": str(uuid.uuid4())}
    job = follow(json.loads(call("/api/v1/settings", body, 202))["job"]["id"])
    assert outcome(job) == ("succeeded", None, "not_needed"), job
    # Repetirlo desde la terminal repara lo que falte. Sin opciones solo consulta.
    hosts = Path("/etc/hosts")
    hosts.write_text(hosts.read_text().replace(NAME, "otro"))
    subprocess.run(["/usr/local/bin/confitura", "ajustes", "--nombre", NAME], check=True)
    assert "otro" in hosts.read_text()
    hosts.write_text(hosts.read_text().replace(" otro", ""))
    count = len(json.loads(call("/api/v1/jobs"))["jobs"])
    assert ZONE in subprocess.check_output(["/usr/local/bin/confitura", "ajustes"], text=True)
    assert len(json.loads(call("/api/v1/jobs"))["jobs"]) == count
    print("LAB_SETTINGS changed")


def check_named():
    hosts = Path("/etc/hosts")
    assert hosts.read_text().count(NAME) == 1 and "raspberrypi" not in hosts.read_text(), hosts.read_text()
    assert hosts.stat().st_mode & 0o777 == 0o644 and hosts.stat().st_uid == 0
    # ahostsv4 no sirve: descarta IPv4 cuando solo está la interfaz de bucle, como aquí.
    assert "127.0.1.1" in subprocess.check_output(["getent", "hosts", NAME], text=True)
    assert os.uname().nodename == NAME == json.loads(call("/api/v1/system"))["hostname"]
    assert os.readlink("/etc/localtime").endswith("/" + ZONE)
    assert {key: value for key, value in json.loads(call("/api/v1/settings")).items() if key != "zones"} == {
        "hostname": NAME, "timezone": ZONE}


NEW_WIZARD = {"step": "ajustes", "apps": [], "backup": False, "done": False}
HALF_WIZARD = {"step": "revision", "apps": ["samba"], "backup": False, "done": False}
DONE_WIZARD = {**HALF_WIZARD, "done": True}


def wizard(expected, save=None):
    assert json.loads(call("/api/v1/wizard")) == expected
    if save:
        assert json.loads(call("/api/v1/wizard", save)) == save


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
call("/api/v1/storage/apply", {"roles": {}}, 401)
call("/api/v1/storage/format", {"disk": "x"}, 401)
call("/api/v1/catalog", expected=401)
call("/api/v1/catalog/plan", {"apps": [], "backup": False}, 401)
call("/api/v1/apps/plan", {"app": "samba"}, 401)
call("/api/v1/apps/install", {"app": "samba"}, 401)
call("/api/v1/apps/manage", {"app": "samba"}, 401)
call("/api/v1/update", expected=401)
for path in ("wizard", "settings", "update/check", "update/install"):
    if not path.startswith("update/"):
        call("/api/v1/" + path, expected=401)
    call("/api/v1/" + path, {}, 401)
if stage != "repeat":
    # El arranque de ensayo omite el disparo inicial de udev, que publica los UUID.
    subprocess.run(["udevadm", "trigger", "--subsystem-match=block", "--action=add"], check=True)
    subprocess.run(["udevadm", "settle"], check=True)
session = json.loads(call("/api/v1/auth/session"))
password = Path("/lab/password")
if stage in ("update", "recovered"):
    # Solo la actualización: el resto lo prueba el ensayo completo.
    updates = Updates(call, answer, lambda: call("/api/v1/auth/login", {"password": password.read_text()}))
    if stage == "update":
        code = re.search(r"minutos: ([a-f0-9-]+)", Path("/run/install.log").read_text())[1]
        password.write_text(secrets.token_hex(18))
        call("/api/v1/auth/setup", {"code": code, "password": password.read_text()})
        wizard(NEW_WIZARD, HALF_WIZARD)
        updates.run()
    else:
        updates.login()
        updates.recovered()
        wizard(HALF_WIZARD)
    print("LAB_OK", stage, json.loads(call("/api/v1/system"))["memory"]["total_bytes"] // 1024, "KiB")
    if stage == "update":
        updates.cut()
    sys.exit()
if stage == "setup":
    assert session["setup"]
    code = re.search(r"minutos: ([a-f0-9-]+)", Path("/run/install.log").read_text())[1]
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
if len(jobs) < 50:  # Solo se devuelven los 50 últimos.
    assert [job["state"] for job in jobs[-3:]] == ["failed", "succeeded", "succeeded"], jobs
    assert all(job["origin"] == "terminal" for job in jobs[-3:])
assert json.loads(call("/api/v1/jobs/" + jobs[0]["id"]))["job"] == jobs[0]
assert answer("lab.probe", {"mode": "mount"}, str(uuid.uuid4())) == {"error": "unknown_operation"}
assert jobs[0]["id"] in subprocess.check_output(["/usr/local/bin/confitura", "trabajos"], text=True)
print("LAB_EXECUTOR", len(jobs), "jobs")
data = json.loads(call("/api/v1/system"))
disks = json.loads(call("/api/v1/storage"))["disks"]
assert disks and any(d["system"] and d["protected"] for d in disks), disks
print("LAB_STORAGE", [(d["name"], d["transport"], d["system"]) for d in disks])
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
    single = {"library": {"uuid": volume["uuid"], "disk": extra["id"]}}
    choice = {**single, "downloads": single["library"]}
    if stage == "setup":
        check_apply(single)
        check_shared(single, choice)
        check_format(choice)
        check_backup(choice)
    elif stage == "cut":
        subprocess.run(["systemctl", "stop", "smbd.service"], check=True)  # Sigue habilitado.
        cut_power(choice)
    elif stage == "reboot":
        samba = Samba(call, follow, outcome, request_change)
        samba.boot()
        check_after_cut(choice)
        samba.reconnected()
    # La asignación y el montaje sobreviven a la reinstalación y al corte.
    assigned = json.loads(call("/api/v1/storage"))["assigned"]
    assert assigned == choice and os.path.ismount(LIBRARY), assigned
    assert volume["uuid"] in subprocess.check_output(["/usr/local/bin/confitura", "montajes"], text=True)
else:
    print("LAB_APPLY skipped (no data disk)")
offer = json.loads(call("/api/v1/catalog"))
assert [app["id"] for app in offer["apps"] if app["installed"]] == (["samba"] if extra and stage != "setup" else []), offer
empty = json.loads(call("/api/v1/catalog/plan", {"apps": [], "backup": False}))
assert empty == {"apps": [], "roles": [], "kept": ["Samba"] if extra and stage != "setup" else [], "backup": None}, empty
needed = json.loads(call("/api/v1/catalog/plan", {"apps": ["sonarr"], "backup": False}))
assert [app["id"] for app in needed["apps"]] == ["transmission", "sonarr"], needed
expected = "ready" if extra else "missing"
assert [role["state"] for role in needed["roles"]] == [expected] * 2, needed
assert "Transmission" in subprocess.check_output(["/usr/local/bin/confitura", "aplicaciones", "sonarr"], text=True)
print("LAB_CATALOG", len(offer["apps"]), "apps")
# El asistente empieza con la cuenta y conserva el avance al reinstalar y al reiniciar.
if stage == "setup":
    wizard(NEW_WIZARD, HALF_WIZARD)
    check_settings()
elif stage == "repeat":
    wizard(HALF_WIZARD)
elif stage == "reboot":
    wizard(DONE_WIZARD)
check_named()
print("LAB_WIZARD", stage)
if extra and stage == "setup":
    Samba(call, follow, outcome, request_change).setup()
    Transmission(call, follow, outcome).run()
elif extra and stage == "repeat":
    Samba(call, follow, outcome, request_change).works()
assert data["memory"]["total_bytes"] > 0 and data["root_disk"]["total_bytes"] > 0
assert data["uptime_seconds"] >= 0
assert data["model"].startswith("Raspberry Pi")
assert data["os"] and data["kernel"] == os.uname().release
assert data["cpu_times"]["total"] > 0
assert data["swap"] is not None and data["zram"] is not None
assert isinstance(data["interfaces"], list), data["interfaces"]
assert data["services"].get("confitura.service") == "active", data["services"]
# Parches automáticos: activados, con el origen de seguridad de Debian y sin reinicios.
assert data["patches"]["enabled"] is True, data["patches"]
trial = subprocess.run(["unattended-upgrade", "--dry-run", "--debug"], capture_output=True, text=True)
assert trial.returncode == 0 and "label=Debian-Security" in trial.stdout + trial.stderr, trial
subprocess.run(["/usr/lib/apt/apt.systemd.daily", "install"], check=True, stdout=subprocess.DEVNULL)
assert json.loads(call("/api/v1/system"))["patches"]["last"] is not None
print("LAB_PATCHES", data["patches"])
print("LAB_MONITOR", data["services"], data["alerts"])
if stage == "setup" and "systemd.unit=lab-confitura.service" in Path("/proc/cmdline").read_text():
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
if stage == "repeat":
    # Un equipo que abre conexiones sin pedir nada no deja fuera a los demás.
    idle = []
    for _ in range(300):
        conn = socket.socket()
        conn.bind(("127.0.0.2", 0))
        conn.connect(("127.0.0.1", 8443))
        idle.append(conn)
    call("/api/v1/system")
    pid = subprocess.check_output(["systemctl", "show", "-p", "MainPID", "--value", "confitura.service"], text=True).strip()
    assert len(os.listdir(f"/proc/{pid}/fd")) < 100
    for conn in idle:
        conn.close()
    print("LAB_PORT idle connections limited")
    # Con la contraseña olvidada, root obtiene un código nuevo. La cuenta y las sesiones anteriores dejan de valer.
    reset = ["/usr/local/bin/confitura", "restablecer"]
    assert "No se ha cambiado nada" in subprocess.run(reset, input="n\n", capture_output=True, text=True).stdout
    assert not json.loads(call("/api/v1/auth/session"))["setup"]
    result = subprocess.run(reset, input="s\n", capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    call("/api/v1/system", expected=401)
    assert json.loads(call("/api/v1/auth/session"))["setup"]
    code = re.search(r"minutos: ([a-f0-9-]+)", result.stdout)[1]
    call("/api/v1/auth/login", {"password": password.read_text()}, 409)
    password.write_text(secrets.token_hex(18))
    call("/api/v1/auth/setup", {"code": code, "password": password.read_text()})
    wizard(HALF_WIZARD, DONE_WIZARD)
    print("LAB_RESET")
call("/api/v1/auth/logout", {})
call("/api/v1/system", expected=401)
call("/api/v1/storage", expected=401)
