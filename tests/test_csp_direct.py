import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import csp_direct
from csp_direct import (
    DirectColorBackend,
    DirectIntegrationError,
    INTEGRATION_AUTO,
    INTEGRATION_DIRECT,
    INTEGRATION_LEGACY,
    LatestValueSlot,
    NativeBridgeTransport,
    ProcessTarget,
    pack_pw_rgb_color,
    parse_hex_color,
    serialize_profile,
    should_fallback_to_legacy,
    validate_profile_for_image,
)


TEST_SIGNATURE = bytes.fromhex("48 89 5C 24 08 57 48 81")
TEST_PROFILE = {
    "id": "synthetic-csp",
    "product_version": "test",
    "machine": 0x8664,
    "pe_timestamp": 0x12345678,
    "image_size": 0x3000,
    "setter_rva": 0x1010,
    "signature": TEST_SIGNATURE,
    "signature_mask": b"\xFF" * len(TEST_SIGNATURE),
}


def make_test_pe(path: Path, *, signature=TEST_SIGNATURE, timestamp=0x12345678):
    data = bytearray(0x400)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x80)
    data[0x80:0x84] = b"PE\0\0"
    struct.pack_into(
        "<HHIIIHH",
        data,
        0x84,
        0x8664,
        1,
        timestamp,
        0,
        0,
        0xF0,
        0x0022,
    )
    optional = 0x98
    struct.pack_into("<H", data, optional, 0x20B)
    struct.pack_into("<Q", data, optional + 24, 0x140000000)
    struct.pack_into("<I", data, optional + 56, 0x3000)
    struct.pack_into("<I", data, optional + 60, 0x200)
    section = optional + 0xF0
    data[section:section + 8] = b".text\0\0\0"
    struct.pack_into("<IIII", data, section + 8, 0x1000, 0x1000, 0x200, 0x200)
    data[0x210:0x210 + len(signature)] = signature
    path.write_bytes(data)


class ColorSerializationTests(unittest.TestCase):
    def test_hex_parsing(self):
        self.assertEqual(parse_hex_color("#12ABEF"), (0x12, 0xAB, 0xEF))
        self.assertEqual(parse_hex_color("12abef"), (0x12, 0xAB, 0xEF))
        for invalid in ("#123", "#GG0000", "1234567", ""):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    parse_hex_color(invalid)

    def test_pw_rgb_repeats_each_channel_byte(self):
        self.assertEqual(
            pack_pw_rgb_color((0x12, 0xAB, 0xEF)),
            bytes.fromhex("12 12 12 12 AB AB AB AB EF EF EF EF"),
        )

    def test_profile_ipc_blob_layout(self):
        blob = serialize_profile(TEST_PROFILE)
        self.assertEqual(len(blob), csp_direct.PROFILE_BLOB.size)
        unpacked = csp_direct.PROFILE_BLOB.unpack(blob)
        self.assertEqual(unpacked[0], csp_direct.PROFILE_MAGIC)
        self.assertEqual(unpacked[1], csp_direct.PROFILE_PROTOCOL_VERSION)
        self.assertEqual(unpacked[2], 0x8664)
        self.assertEqual(unpacked[3], 0x12345678)
        self.assertEqual(unpacked[4], 0x3000)
        self.assertEqual(unpacked[5], 0x1010)
        self.assertEqual(unpacked[6], len(TEST_SIGNATURE))
        self.assertEqual(unpacked[7][:len(TEST_SIGNATURE)], TEST_SIGNATURE)


class ProfileValidationTests(unittest.TestCase):
    def test_matching_pe_profile_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "CLIPStudioPaint.exe"
            make_test_pe(executable)
            matched = validate_profile_for_image(executable, (TEST_PROFILE,))
            self.assertEqual(matched["id"], "synthetic-csp")

    def test_signature_or_timestamp_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "CLIPStudioPaint.exe"
            make_test_pe(executable, signature=b"\x90" * len(TEST_SIGNATURE))
            with self.assertRaisesRegex(DirectIntegrationError, "setter signature"):
                validate_profile_for_image(executable, (TEST_PROFILE,))
            make_test_pe(executable, timestamp=0x87654321)
            with self.assertRaisesRegex(DirectIntegrationError, "PE timestamp"):
                validate_profile_for_image(executable, (TEST_PROFILE,))


class RoutingAndCoalescingTests(unittest.TestCase):
    def test_latest_value_slot_discards_stale_updates(self):
        slot = LatestValueSlot()
        for value in range(1000):
            slot.push(value)
        self.assertEqual(slot.pop(), 999)
        self.assertIsNone(slot.pop())

    def test_fallback_only_occurs_in_auto_mode(self):
        self.assertTrue(should_fallback_to_legacy(INTEGRATION_AUTO, False))
        self.assertFalse(should_fallback_to_legacy(INTEGRATION_AUTO, True))
        self.assertFalse(should_fallback_to_legacy(INTEGRATION_DIRECT, False))
        self.assertFalse(should_fallback_to_legacy(INTEGRATION_LEGACY, False))

    def test_worker_coalesces_updates_sent_during_rate_limit(self):
        results = []
        sent = []
        sent_event = threading.Event()

        class FakeTransport:
            def attach(self, hwnd, profile_blob, timeout_ms=250):
                return None
            def set_color(self, payload, timeout_ms=60):
                sent.append(payload)
                sent_event.set()
            def detach(self):
                return None

        target = ProcessTarget(100, 200, 300, Path("CLIPStudioPaint.exe"))
        with mock.patch.object(csp_direct, "query_window_target", return_value=target), mock.patch.object(
            csp_direct,
            "query_window_process_ids",
            return_value=(target.thread_id, target.process_id),
        ), mock.patch.object(
            csp_direct,
            "validate_profile_for_image",
            return_value=TEST_PROFILE,
        ):
            backend = DirectColorBackend(
                results.append,
                transport_factory=FakeTransport,
                profiles=(TEST_PROFILE,),
                min_interval=0.05,
            )
            try:
                backend.submit(100, (1, 2, 3), 1)
                self.assertTrue(sent_event.wait(0.5))
                sent_event.clear()
                backend.submit(100, (10, 20, 30), 2)
                backend.submit(100, (40, 50, 60), 3)
                backend.submit(100, (70, 80, 90), 4)
                self.assertTrue(sent_event.wait(0.5))
                time.sleep(0.02)
            finally:
                backend.close()

        self.assertEqual(sent[0], pack_pw_rgb_color((1, 2, 3)))
        self.assertEqual(sent[-1], pack_pw_rgb_color((70, 80, 90)))
        self.assertNotIn(pack_pw_rgb_color((10, 20, 30)), sent[1:])
        self.assertNotIn(pack_pw_rgb_color((40, 50, 60)), sent[1:])


class NativeBoundaryTests(unittest.TestCase):
    def test_unattached_bridge_rejects_set_color_safely(self):
        bridge_path = csp_direct.default_bridge_path()
        if not bridge_path.exists():
            self.skipTest("native bridge has not been built")
        transport = NativeBridgeTransport(bridge_path)
        with self.assertRaisesRegex(DirectIntegrationError, "not attached"):
            transport.set_color(pack_pw_rgb_color((1, 2, 3)))


if __name__ == "__main__":
    unittest.main()
