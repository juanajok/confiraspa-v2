"""Inventario de solo lectura. No abre dispositivos ni ejecuta pruebas SMART."""

import json
import os
import subprocess
from collections import Counter
from pathlib import Path

UDISKS = "org.freedesktop.UDisks2"
# En una Pi el arranque puede estar en la SD y la raíz en otro disco.
BOOT = {"/boot", "/boot/firmware"}
COLUMNS = "NAME,KNAME,TYPE,SIZE,TRAN,SERIAL,WWN,PARTUUID,UUID,LABEL,FSTYPE,MOUNTPOINTS,MAJ:MIN,FSUSED,MODEL,PTTYPE,PARTLABEL,RO"


def _query(*args):
    try:
        result = subprocess.run(args, capture_output=True, timeout=4, check=True)
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _smart(objects):
    """Solo interpreta las propiedades ya publicadas en el bus del sistema."""
    states = {}
    for interfaces in objects.values():
        block = interfaces.get(UDISKS + ".Block")
        if not block:
            continue
        number = block["DeviceNumber"]["data"]
        drive = objects.get(block["Drive"]["data"], {})
        ata = drive.get(UDISKS + ".Drive.Ata", {})
        nvme = drive.get(UDISKS + ".NVMe.Controller", {})
        if ata.get("SmartSupported", {}).get("data") is False:
            states[number] = "unsupported"
        elif ata.get("SmartEnabled", {}).get("data") is False:
            states[number] = "disabled"
        elif (ata or nvme).get("SmartUpdated", {}).get("data", 0) > 0:
            states[number] = "available"
    return states


def _smart_states():
    response = _query("/usr/bin/busctl", "--auto-start=no", "--json=short", "call",
                      UDISKS, "/org/freedesktop/UDisks2",
                      "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
    try:
        return _smart(response["data"][0])
    except (AttributeError, IndexError, KeyError, TypeError):
        return {}


def _tree(node):
    yield node
    for child in node.get("children", []):
        yield from _tree(child)


def _identity(disk, sys):
    name = disk["kname"]
    kind = disk.get("tran") or "other"
    serial, model = disk.get("serial"), disk.get("model")
    if name.startswith("mmcblk"):
        device = sys / "class/block" / name / "device"
        kind = "mmc"
        try:
            if (device / "type").read_text().strip() == "SD":
                kind = "sd"
            serial = (device / "cid").read_text().strip() or serial
            model = (device / "name").read_text().strip() or model
        except OSError:
            pass
    elif name.startswith("nvme"):
        kind = "nvme"
    wwn = disk.get("wwn")
    identity = "wwn:" + wwn if wwn else "serial:" + serial if serial else None
    return kind, identity, serial, model


def _inventory(nodes, root, smart, sys):
    disks = []
    found_root = False
    for disk in nodes:
        if disk["type"] != "disk" or disk["kname"].startswith("zram"):
            continue
        kind, identity, serial, model = _identity(disk, sys)
        major, minor = map(int, disk["maj:min"].split(":"))
        volumes = []
        system = False
        for node in _tree(disk):
            mounts = [path for path in node["mountpoints"] if path]
            if node["maj:min"] == root or "/" in mounts:
                system = found_root = True
            elif BOOT.intersection(mounts):
                system = True
            if node is disk and not mounts and not node.get("fstype"):
                continue
            volumes.append({"name": node["kname"], "type": node["type"],
                            "partuuid": node.get("partuuid"), "uuid": node.get("uuid"),
                            "label": node.get("label"), "partlabel": node.get("partlabel"),
                            "filesystem": node.get("fstype"), "mounts": mounts,
                            "size_bytes": node["size"], "used_bytes": node.get("fsused")})
        disks.append({"name": disk["kname"], "transport": kind, "id": identity,
                      "serial": serial, "model": model, "table": disk.get("pttype"),
                      "read_only": bool(disk.get("ro")),
                      "size_bytes": disk["size"], "volumes": volumes, "system": system,
                      "smart": smart.get(os.makedev(major, minor), "unknown")})
    counts = Counter(d["id"] for d in disks)
    for disk in disks:
        if counts[disk["id"]] > 1:
            disk["id"] = None
        disk["protected"] = disk["system"] or not found_root or not disk["id"]
    return disks


def inventory():
    data = _query("/usr/bin/lsblk", "--json", "--bytes", "--tree", "--output", COLUMNS)
    try:
        disks = data["blockdevices"]
        device = os.stat("/").st_dev
        root = f"{os.major(device)}:{os.minor(device)}"
        return _inventory(disks, root, _smart_states(), Path("/sys"))
    except (OSError, ValueError, AttributeError, KeyError, TypeError, OverflowError):
        return None
