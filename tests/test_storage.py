import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from confitura.storage import UDISKS, _inventory, _smart, inventory


def disk(name, number, serial, **extra):
    return {"kname": name, "maj:min": number, "serial": serial, "size": 2**35,
            "type": "disk", "mountpoints": [None], **extra}


class StorageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.sys = Path(temp.name)
        self.sd = disk("mmcblk0", "179:0", None, children=[
            {"type": "part", "kname": "mmcblk0p2", "maj:min": "179:2",
             "mountpoints": ["/"], "size": 2**34, "partuuid": "test-02",
             "fstype": "ext4", "fsused": 123}])
        self.usb = disk("sda", "8:0", "case1", tran="usb")
        self.nvme = disk("nvme0n1", "259:0", "device1", wwn="eui.123")

    def test_inventory(self):
        device = self.sys / "class/block/mmcblk0/device"
        device.mkdir(parents=True)
        (device / "type").write_text("SD\n")
        (device / "cid").write_text("1234567\n")
        sd, usb, nvme = _inventory([self.sd, self.usb, self.nvme], "179:2", {}, self.sys)
        self.assertEqual([sd["transport"], usb["transport"], nvme["transport"]],
                         ["sd", "usb", "nvme"])
        self.assertEqual(sd["id"], "serial:1234567")
        self.assertEqual(sd["volumes"][0]["used_bytes"], 123)
        self.assertEqual(sd["volumes"][0]["partuuid"], "test-02")
        self.assertTrue(sd["protected"])
        self.assertFalse(usb["protected"])
        self.assertEqual(nvme["id"], "wwn:eui.123")
        self.assertEqual((sd["serial"], usb["serial"], usb["table"], usb["read_only"]), ("1234567", "case1", None, False))
        self.assertEqual(nvme["smart"], "unknown")
        self.assertEqual(nvme["size_bytes"], 2**35)

    def test_protect_unknown_root_and_ambiguous_serial(self):
        self.assertTrue(_inventory([self.usb], "0:1", {}, self.sys)[0]["protected"])
        other = disk("sdb", "8:16", "case1")
        disks = _inventory([self.sd, self.usb, other], "179:2", {}, self.sys)
        self.assertTrue(all(d["protected"] for d in disks))
        self.assertIsNone(disks[1]["id"])

    def test_nested_root(self):
        child = {"type": "crypt", "maj:min": "253:0", "kname": "dm-0",
                 "size": 2**34, "mountpoints": [None]}
        self.usb["children"] = [child]
        usb, = _inventory([self.usb], "253:0", {}, self.sys)
        self.assertTrue(usb["system"])
        self.assertTrue(usb["protected"])

    def test_boot_on_another_disk(self):
        self.sd["children"][0]["mountpoints"] = ["/boot/firmware"]
        self.usb["mountpoints"] = ["/"]
        sd, usb, nvme = _inventory([self.sd, self.usb, self.nvme], "8:0", {}, self.sys)
        self.assertTrue(sd["system"] and sd["protected"])
        self.assertTrue(usb["system"])
        self.assertFalse(nvme["protected"])
        # Encontrar el arranque no equivale a haber localizado la raíz.
        _, nvme = _inventory([self.sd, self.nvme], "8:0", {}, self.sys)
        self.assertTrue(nvme["protected"])

    @patch("confitura.storage._query", return_value=None)
    def test_failed_query_is_not_an_empty_list(self, _query):
        self.assertIsNone(inventory())

    def test_smart(self):
        number = os.makedev(8, 0)
        objects = {"block": {UDISKS + ".Block": {
            "DeviceNumber": {"data": number}, "Drive": {"data": "drive"}}}}
        for field, value, expected in (("SmartSupported", False, "unsupported"),
                                       ("SmartEnabled", False, "disabled"),
                                       ("SmartUpdated", 0, None),
                                       ("SmartUpdated", 100, "available")):
            objects["drive"] = {UDISKS + ".Drive.Ata": {field: {"data": value}}}
            self.assertEqual(_smart(objects).get(number), expected)
