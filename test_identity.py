import importlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import remote_agent


class DeviceIdentityTests(unittest.TestCase):
    def test_host_identity_uses_network_card_mac(self):
        with patch("remote_agent.uuid.getnode", return_value=0x001122334455):
            self.assertEqual(remote_agent.host_identity(), "mac:00:11:22:33:44:55")

    def test_random_or_invalid_mac_is_rejected(self):
        for node in (0, 0xffffffffffff, 0x011122334455):
            with self.subTest(node=node), patch("remote_agent.uuid.getnode", return_value=node):
                with self.assertRaises(RuntimeError):
                    remote_agent.host_identity()

    def test_different_sensors_on_same_mac_are_distinct(self):
        first = remote_agent.device_identity({"path": b"usb-one"}, "mac:00:11:22:33:44:55")
        second = remote_agent.device_identity({"path": b"usb-two"}, "mac:00:11:22:33:44:55")
        self.assertNotEqual(first["sensor_id"], second["sensor_id"])

    def setUp(self):
        self.info = {"path": b"usb-one", "vendor_id": 0x04d9,
                     "product_id": 0xa052, "interface_number": 0}

    def test_stable_across_readings_and_restart(self):
        first = remote_agent.device_identity(self.info, "machine-one")
        second = remote_agent.device_identity({**self.info, "temp": 26, "co2": 900}, "machine-one")
        self.assertEqual(first, second)
        self.assertEqual(len(first["device_number"]), 64)

    def test_same_usb_path_on_different_hosts_is_distinct(self):
        self.assertNotEqual(remote_agent.device_identity(self.info, "one"),
                            remote_agent.device_identity(self.info, "two"))

    def test_devices_without_serial_and_non_utf8_paths_are_distinct(self):
        first = remote_agent.device_identity({**self.info, "path": b"\xff"}, "host")
        second = remote_agent.device_identity({**self.info, "path": b"\xfe"}, "host")
        self.assertNotEqual(first["sensor_id"], second["sensor_id"])

    def test_serial_survives_port_change(self):
        info = {**self.info, "serial_number": "ABC123"}
        first = remote_agent.device_identity(info, "host")
        second = remote_agent.device_identity({**info, "path": b"usb-two"}, "host")
        self.assertEqual(first, second)
        self.assertEqual(first["identity_source"], "usb-serial")

    def test_duplicate_serial_uses_usb_path(self):
        info = {**self.info, "serial_number": "ABC123", "duplicate_serial": True}
        first = remote_agent.device_identity(info, "host")
        second = remote_agent.device_identity({**info, "path": b"usb-two"}, "host")
        self.assertNotEqual(first["sensor_id"], second["sensor_id"])


class ServerIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        connect = sqlite3.connect
        cls.connection = connect(Path(cls.directory.name) / "test.sqlite3", check_same_thread=False)
        with patch("sqlite3.connect", return_value=cls.connection), \
                patch("hid.enumerate", return_value=[]), \
                patch("threading.Thread.start"):
            cls.server = importlib.import_module("server")

    @classmethod
    def tearDownClass(cls):
        cls.connection.close()
        cls.directory.cleanup()

    def test_temperature_never_splits_v2_and_names_do_not_merge_devices(self):
        server = self.server
        server.remote_readings.clear()
        identities = [remote_agent.device_identity({"path": b"same"}, host)
                      for host in ("one", "two")]
        for identity in identities:
            for temp in (20, 25, 26):
                server.remote_reading(server.RemoteReading(
                    sensor_id=identity["sensor_id"], identity_version=2,
                    meta={"name": "Same name"}, co2=500, temp=temp))
        snapshot = server.api_state()
        self.assertEqual(snapshot["count"], 2)
        self.assertEqual(snapshot["online"], 2)
        self.assertEqual(snapshot["stream_count"], 2)
        self.assertTrue(all("#t" not in s["id"] for s in snapshot["sensors"]))
        self.assertTrue(all(s["temp"] == 26 for s in snapshot["sensors"]))

    def test_invalid_v2_id_is_rejected(self):
        with self.assertRaises(self.server.HTTPException):
            self.server.remote_reading(self.server.RemoteReading(
                sensor_id="old-id", identity_version=2, co2=500))

    def test_restart_with_unchanged_saved_reading(self):
        server = self.server
        identity = remote_agent.device_identity({"path": b"restart"}, "host")
        reading = server.RemoteReading(sensor_id=identity["sensor_id"],
                                       identity_version=2, co2=500, temp=25)
        server.remote_reading(reading)
        server.remote_readings.clear()
        self.assertEqual(server.remote_reading(reading), {"ok": True})


if __name__ == "__main__":
    unittest.main()
