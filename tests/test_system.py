import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from confitura.system import _patches, snapshot


class SystemTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.proc = Path(directory.name)
        (self.proc / "uptime").write_text("123.75 80.32\n")
        (self.proc / "meminfo").write_text(
            "MemTotal: 1024 kB\nMemFree: 2 kB\nMemAvailable: 256 kB\n"
        )

    def test_measurements(self):
        result = snapshot(self.proc, self.proc)
        self.assertEqual(result["uptime_seconds"], 123)
        self.assertEqual(result["memory"], {
            "total_bytes": 1048576, "available_bytes": 262144
        })
        self.assertGreater(result["root_disk"]["total_bytes"], 0)

    def test_patches(self):
        self.assertEqual(_patches(self.proc), {"enabled": False, "last": None, "late": False, "reboot": False})
        for path in ("usr/bin/unattended-upgrade", "var/lib/apt/periodic/upgrade-stamp", "run/reboot-required"):
            (self.proc / path).parent.mkdir(parents=True, exist_ok=True)
            (self.proc / path).write_text("")
        with patch("confitura.system._read_command", return_value="upgrade='1'\nlists='1'\n"):
            result = _patches(self.proc)
            self.assertEqual((result["enabled"], result["late"], result["reboot"]), (True, False, True))
            os.utime(self.proc / "var/lib/apt/periodic/upgrade-stamp", (0, 0))
            self.assertTrue(_patches(self.proc)["late"])
        for output, enabled in (("upgrade='0'\nlists='1'\n", False), ("lists='1'\n", False), ("", None)):
            with patch("confitura.system._read_command", return_value=output):
                self.assertIs(_patches(self.proc)["enabled"], enabled, output)

    @patch("confitura.system.socket.gethostname", side_effect=OSError)
    def test_unavailable_fields_are_independent(self, _hostname):
        missing = self.proc / "missing"
        result = snapshot(self.proc, missing)
        self.assertIsNone(result["hostname"])
        self.assertIsNone(result["root_disk"])
        self.assertIsNotNone(result["memory"])
        self.assertIsNone(snapshot(missing)["uptime_seconds"])

    def test_invalid_readings_are_unknown(self):
        for uptime, available in [("", "1 MB"), ("inf", "2048 kB"), ("-1", "-1 kB")]:
            with self.subTest(uptime=uptime):
                (self.proc / "uptime").write_text(uptime)
                (self.proc / "meminfo").write_text(
                    f"MemTotal: 1024 kB\nMemAvailable: {available}\n"
                )
                result = snapshot(self.proc)
                self.assertIsNone(result["uptime_seconds"])
                self.assertIsNone(result["memory"])

    def write(self, name, value):
        target = self.proc / name
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(value if isinstance(value, bytes) else value.encode())

    def test_hardware(self):
        self.write("device-tree/model", b"Raspberry Pi 4 Model B\x00")
        self.write("device-tree/system/linux,revision", bytes.fromhex("00c03111"))
        self.write("etc/os-release", 'PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\n')
        self.write("sys/kernel/osrelease", "6.18-test\n")
        self.write("stat", "cpu  15 2 3 40 10 5 1 4 11 2\ncpu0 77\n")
        self.write("sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", "1500000\n")
        self.write("sys/class/thermal/thermal_zone0/type", "wifi\n")
        self.write("sys/class/thermal/thermal_zone0/temp", "66000\n")
        self.write("sys/class/thermal/thermal_zone1/type", "cpu-thermal\n")
        self.write("sys/class/thermal/thermal_zone1/temp", "47312\n")
        result = snapshot(self.proc, self.proc)
        self.assertEqual(result["model"], "Raspberry Pi 4 Model B")
        self.assertEqual(result["revision"], "c03111")
        self.assertEqual(result["os"], "Debian GNU/Linux 13 (trixie)")
        self.assertEqual(result["kernel"], "6.18-test")
        self.assertEqual(result["cpu_times"], {"total": 80, "idle": 50})
        self.assertEqual(result["cpu_mhz"], 1500)
        self.assertEqual(result["temperature_c"], 47.3)

    def test_missing_and_invalid_sensors(self):
        self.write("cpuinfo", "Revision : a02082\nSerial : privado\n")
        self.write("stat", "cpu 1 2 bad 4 5")
        self.write("sys/class/thermal/thermal_zone0/type", "cpu-thermal")
        self.write("sys/class/thermal/thermal_zone0/temp", "9999999")
        result = snapshot(self.proc, self.proc)
        self.assertEqual(result["revision"], "a02082")
        self.assertNotIn("privado", str(result))
        for name in ("model", "temperature_c", "cpu_mhz", "cpu_times", "swap", "zram"):
            self.assertIsNone(result[name], name)

    def test_swap_and_zram(self):
        self.write("meminfo", "SwapTotal: 768 kB\nSwapFree: 512 kB\n")
        header = "Filename Type Size Used Priority\n"
        self.write("swaps", header + "/dev/zram0 partition 256 32 10\n"
                   "/swapfile file 256 96 -2\n/dev/zram1 partition 256 128 10\n")
        result = snapshot(self.proc, self.proc)
        self.assertEqual(result["swap"], {"total_bytes": 768*1024, "available_bytes": 512*1024})
        self.assertEqual(result["zram"], {"total_bytes": 512*1024, "used_bytes": 160*1024})
        self.write("swaps", header)
        self.write("meminfo", "SwapTotal: 0 kB\nSwapFree: 0 kB\n")
        result = snapshot(self.proc, self.proc)
        self.assertEqual(result["swap"]["total_bytes"], 0)
        self.assertEqual(result["zram"]["total_bytes"], 0)

    @patch("confitura.system._read_command")
    def test_network(self, command):
        from confitura.system import _interfaces
        command.return_value = """[{"flags":["LOOPBACK"]},
            {"ifname":"eth0","ifindex":2,"flags":["UP","LOWER_UP"],
             "addr_info":[{"family":"inet","local":"192.168.1.4"},
                          {"family":"inet6","local":"fe80::1"}],
             "stats64":{"rx":{"bytes":100},"tx":{"bytes":0}}},
            {"ifname":"wlan0","ifindex":3,"flags":["UP"],"addr_info":[]}]"""
        wired, wifi = _interfaces()
        self.assertEqual(wired, dict(name="eth0", index=2, up=True, rx=100, tx=0,
                                     addresses=["192.168.1.4", "fe80::1"]))
        self.assertFalse(wifi["up"])
        self.assertIsNone(wifi["rx"])
        command.return_value = ""
        self.assertIsNone(_interfaces())

    @patch("confitura.system._read_command")
    def test_services(self, command):
        from confitura.system import _services
        self.write("var/lib/confitura/stopped-services", "smbd.service\nsonarr.service\n")
        self.write("usr/lib/systemd/system/transmission-daemon.service", "[Unit]")
        self.write("run/systemd/generator.late/amule-daemon.service", "[Unit]")
        command.return_value = json.dumps([
            {"unit": unit + ".service", "active": active, "load": load}
            for unit, active, load in [
                ("smbd", "inactive", "loaded"), ("sonarr", "failed", "loaded"),
                ("confitura", "active", "loaded"), ("ssh", "inactive", "loaded"),
                ("plexmediaserver", "activating", "loaded"),
                ("radarr", "inactive", "not-found")]])
        result = _services(self.proc)
        self.assertEqual(result["smbd.service"], "stopped")
        self.assertEqual(result["ssh.service"], "inactive")
        self.assertEqual(result["sonarr.service"], "failed")
        self.assertEqual(result["confitura.service"], "active")
        self.assertEqual(result["plexmediaserver.service"], "unknown")
        self.assertNotIn("radarr.service", result)
        self.assertEqual(result["transmission-daemon.service"], "inactive")
        self.assertEqual(result["amule-daemon.service"], "inactive")
        command.assert_called_once()

    @patch("confitura.system._read_command")
    def test_unavailable_systemd(self, command):
        from confitura.system import _services
        self.write("usr/lib/systemd/system/ssh.service", "[Unit]")
        for output in ("", "[]", "invalid", "[{}]"):
            command.return_value = output
            self.assertEqual(_services(self.proc)["ssh.service"], "unknown")

    def test_alerts(self):
        from confitura.system import _alerts
        sys = self.proc / "sys"
        self.assertEqual(_alerts(sys), dict(undervoltage=None, thermal_limit=None))
        self.write("sys/class/hwmon/hwmon1/name", "rpi_volt")
        self.write("sys/class/thermal/cooling_device2/type", "cpufreq-cpu0")
        for value in (0, 1):
            self.write("sys/class/hwmon/hwmon1/in0_lcrit_alarm", str(value))
            self.write("sys/class/thermal/cooling_device2/cur_state", str(value))
            self.assertEqual(_alerts(sys), dict(undervoltage=bool(value), thermal_limit=bool(value)))
