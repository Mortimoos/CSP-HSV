"""End-to-end UI-thread bridge smoke test against a harmless local target."""

from pathlib import Path
import subprocess
import sys
import time

import win32con
import win32gui

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from csp_direct import (
    DirectIntegrationError,
    NativeBridgeTransport,
    inspect_pe,
    pack_pw_rgb_color,
    read_image_rva,
    serialize_profile,
)


TARGET = ROOT / "native" / "bin" / "direct_bridge_test_target.exe"
BRIDGE = ROOT / "native" / "bin" / "csp_direct_bridge.dll"


def main():
    if not TARGET.exists() or not BRIDGE.exists():
        raise SystemExit("Build first with: .\\native\\build_native.ps1 -WithTestTarget")

    process = subprocess.Popen(
        [str(TARGET)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    transport = None
    try:
        line = process.stdout.readline().strip()
        if not line:
            raise RuntimeError(process.stderr.read() or "test target did not publish its window")
        hwnd, module_base, setter_address = (int(value) for value in line.split())
        setter_rva = setter_address - module_base
        identity = inspect_pe(TARGET)
        signature = read_image_rva(TARGET, setter_rva, 16)
        profile = {
            "id": "native-bridge-test-target",
            "machine": identity.machine,
            "pe_timestamp": identity.timestamp,
            "image_size": identity.image_size,
            "setter_rva": setter_rva,
            "signature": signature,
            "signature_mask": b"\xFF" * len(signature),
        }

        transport = NativeBridgeTransport(BRIDGE)
        profile_blob = serialize_profile(profile)
        # The target publishes its HWND immediately before entering GetMessage.
        # On a busy machine the first hook message can therefore beat the test
        # window's message pump by a few milliseconds. Treat that startup race
        # as test-harness timing, while still failing if the bridge cannot attach
        # after several bounded attempts.
        attach_error = None
        for _ in range(4):
            try:
                transport.attach(hwnd, profile_blob, timeout_ms=500)
                attach_error = None
                break
            except DirectIntegrationError as exc:
                attach_error = exc
                time.sleep(0.05)
        if attach_error is not None:
            raise attach_error
        transport.set_color(pack_pw_rgb_color((0x12, 0xAB, 0xEF)))

        deadline = time.perf_counter() + 1.0
        title = ""
        while time.perf_counter() < deadline:
            title = win32gui.GetWindowText(hwnd)
            if title != "CSPHSV_TEST:READY":
                break
            time.sleep(0.01)
        if title != "CSPHSV_TEST:12ABEF:UI":
            raise AssertionError(f"unexpected target result: {title!r}")
        print("PASS: #12ABEF setter ran inside the target window's UI thread")
    finally:
        if transport is not None:
            transport.detach()
        try:
            if 'hwnd' in locals() and win32gui.IsWindow(hwnd):
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        except Exception:
            pass
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=2.0)


if __name__ == "__main__":
    main()
