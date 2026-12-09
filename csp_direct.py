"""Optional, version-gated direct color integration for Clip Studio Paint.

The Python side never writes remote memory and never creates a thread in CSP.
It validates the installed image, loads the narrowly-scoped native bridge, and
coalesces requests on a local worker.  The native bridge uses a thread-specific
Windows message hook so the internal setter runs only while CSP's own UI thread
is dispatching a private message.
"""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
from ctypes import wintypes
from pathlib import Path
import struct
import sys
import threading
import time
from typing import Callable, Iterable

from csp_direct_profiles import DIRECT_CSP_PROFILES


IMAGE_FILE_MACHINE_AMD64 = 0x8664
PROFILE_MAGIC = 0x31504643  # "CFP1" in little endian
PROFILE_PROTOCOL_VERSION = 1
PROFILE_BLOB = struct.Struct("<IHHIIIB3x32s32s")
MAX_SIGNATURE_BYTES = 32

INTEGRATION_AUTO = "auto"
INTEGRATION_DIRECT = "direct"
INTEGRATION_LEGACY = "legacy"
INTEGRATION_MODES = (INTEGRATION_AUTO, INTEGRATION_DIRECT, INTEGRATION_LEGACY)


class DirectIntegrationError(RuntimeError):
    """A safe, user-displayable direct integration failure."""


@dataclass(frozen=True)
class PeIdentity:
    machine: int
    timestamp: int
    image_size: int
    image_base: int
    sections: tuple[tuple[str, int, int, int, int], ...]


@dataclass(frozen=True)
class ProcessTarget:
    hwnd: int
    thread_id: int
    process_id: int
    executable: Path


@dataclass(frozen=True)
class DirectResult:
    token: int
    rgb8: tuple[int, int, int]
    success: bool
    diagnostic: str


def parse_hex_color(value: str) -> tuple[int, int, int]:
    text = str(value).strip()
    if text.startswith("#"):
        text = text[1:]
    if len(text) != 6:
        raise ValueError("Expected a six-digit RGB hex color")
    try:
        return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError as exc:
        raise ValueError("Expected a six-digit RGB hex color") from exc


def normalize_rgb8(rgb: Iterable[int]) -> tuple[int, int, int]:
    values = tuple(int(value) for value in rgb)
    if len(values) != 3 or any(value < 0 or value > 255 for value in values):
        raise ValueError("RGB channels must be three integers from 0 to 255")
    return values


def pack_pw_rgb_color(rgb: Iterable[int]) -> bytes:
    """Serialize CSP's 12-byte PWRGBColor with each channel byte repeated."""
    r, g, b = normalize_rgb8(rgb)
    repeated = tuple(channel * 0x01010101 for channel in (r, g, b))
    return struct.pack("<III", *repeated)


def serialize_profile(profile: dict) -> bytes:
    signature = bytes(profile["signature"])
    mask = bytes(profile["signature_mask"])
    if not signature or len(signature) > MAX_SIGNATURE_BYTES:
        raise ValueError("Profile signature must contain 1..32 bytes")
    if len(mask) != len(signature):
        raise ValueError("Profile signature and mask lengths differ")
    return PROFILE_BLOB.pack(
        PROFILE_MAGIC,
        PROFILE_PROTOCOL_VERSION,
        int(profile["machine"]),
        int(profile["pe_timestamp"]),
        int(profile["image_size"]),
        int(profile["setter_rva"]),
        len(signature),
        signature.ljust(MAX_SIGNATURE_BYTES, b"\0"),
        mask.ljust(MAX_SIGNATURE_BYTES, b"\0"),
    )


def _read_pe(path: Path) -> tuple[bytes, PeIdentity, int]:
    data = Path(path).read_bytes()
    if len(data) < 0x100 or data[:2] != b"MZ":
        raise DirectIntegrationError("CSP executable is not a valid PE image")
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_offset + 24 > len(data) or data[pe_offset:pe_offset + 4] != b"PE\0\0":
        raise DirectIntegrationError("CSP executable has an invalid PE header")

    machine, section_count, timestamp, _, _, optional_size, _ = struct.unpack_from(
        "<HHIIIHH", data, pe_offset + 4
    )
    optional = pe_offset + 24
    if optional + optional_size > len(data):
        raise DirectIntegrationError("CSP executable has a truncated PE header")
    magic = struct.unpack_from("<H", data, optional)[0]
    if magic != 0x20B:
        raise DirectIntegrationError("Direct integration requires 64-bit CSP")
    image_base = struct.unpack_from("<Q", data, optional + 24)[0]
    image_size = struct.unpack_from("<I", data, optional + 56)[0]
    headers_size = struct.unpack_from("<I", data, optional + 60)[0]

    sections = []
    section_offset = optional + optional_size
    for index in range(section_count):
        offset = section_offset + index * 40
        if offset + 40 > len(data):
            raise DirectIntegrationError("CSP executable has a truncated section table")
        name = data[offset:offset + 8].split(b"\0", 1)[0].decode(
            "ascii", "replace"
        )
        virtual_size, virtual_address, raw_size, raw_offset = struct.unpack_from(
            "<IIII", data, offset + 8
        )
        sections.append((name, virtual_address, virtual_size, raw_offset, raw_size))

    return data, PeIdentity(
        machine=machine,
        timestamp=timestamp,
        image_size=image_size,
        image_base=image_base,
        sections=tuple(sections),
    ), headers_size


def _rva_to_file_offset(identity: PeIdentity, headers_size: int, rva: int) -> int:
    if 0 <= rva < headers_size:
        return rva
    for _, address, virtual_size, raw_offset, raw_size in identity.sections:
        if address <= rva < address + max(virtual_size, raw_size):
            delta = rva - address
            if delta >= raw_size:
                break
            return raw_offset + delta
    raise DirectIntegrationError(f"RVA 0x{rva:08X} is not backed by file data")


def inspect_pe(path: Path) -> PeIdentity:
    return _read_pe(Path(path))[1]


def read_image_rva(path: Path, rva: int, length: int) -> bytes:
    if length < 0:
        raise ValueError("length must be non-negative")
    data, identity, headers_size = _read_pe(Path(path))
    offset = _rva_to_file_offset(identity, headers_size, int(rva))
    payload = data[offset:offset + int(length)]
    if len(payload) != length:
        raise DirectIntegrationError("Requested RVA bytes extend beyond the image file")
    return payload


def validate_profile_for_image(
    path: Path,
    profiles: Iterable[dict] = DIRECT_CSP_PROFILES,
) -> dict:
    data, identity, headers_size = _read_pe(Path(path))
    reasons = []
    for profile in profiles:
        if identity.machine != int(profile["machine"]):
            reasons.append("machine")
            continue
        if identity.timestamp != int(profile["pe_timestamp"]):
            reasons.append("PE timestamp")
            continue
        if identity.image_size != int(profile["image_size"]):
            reasons.append("image size")
            continue

        signature = bytes(profile["signature"])
        mask = bytes(profile["signature_mask"])
        if len(signature) != len(mask) or not signature:
            raise DirectIntegrationError(f"Profile {profile['id']} has an invalid signature")
        offset = _rva_to_file_offset(
            identity,
            headers_size,
            int(profile["setter_rva"]),
        )
        actual = data[offset:offset + len(signature)]
        if len(actual) != len(signature) or any(
            (observed & wanted_mask) != (wanted & wanted_mask)
            for observed, wanted, wanted_mask in zip(actual, signature, mask)
        ):
            reasons.append("setter signature")
            continue
        return profile

    summary = ", ".join(dict.fromkeys(reasons)) or "no profiles configured"
    raise DirectIntegrationError(
        "No direct-integration profile matches this CSP build "
        f"(machine=0x{identity.machine:04X}, timestamp=0x{identity.timestamp:08X}, "
        f"SizeOfImage=0x{identity.image_size:08X}; mismatch: {summary})"
    )


def query_window_process_ids(hwnd: int) -> tuple[int, int]:
    if sys.platform != "win32":
        raise DirectIntegrationError("Direct integration is Windows-only")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    process_id = wintypes.DWORD()
    thread_id = user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(process_id))
    if not thread_id or not process_id.value:
        raise DirectIntegrationError("Could not resolve the CSP window process")
    return int(thread_id), int(process_id.value)


def query_window_target(hwnd: int) -> ProcessTarget:
    thread_id, process_id = query_window_process_ids(hwnd)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    process = kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION,
        False,
        process_id,
    )
    if not process:
        raise DirectIntegrationError("Could not open CSP for build validation")
    try:
        capacity = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(capacity.value)
        if not kernel32.QueryFullProcessImageNameW(
            process,
            0,
            buffer,
            ctypes.byref(capacity),
        ):
            raise DirectIntegrationError("Could not locate the running CSP executable")
        executable = Path(buffer.value)
    finally:
        kernel32.CloseHandle(process)

    if executable.name.lower() != "clipstudiopaint.exe":
        raise DirectIntegrationError(
            f"Refusing direct integration with unexpected process {executable.name!r}"
        )
    return ProcessTarget(
        hwnd=int(hwnd),
        thread_id=int(thread_id),
        process_id=int(process_id),
        executable=executable,
    )


def default_bridge_path() -> Path:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    packaged = root / "csp_direct_bridge.dll"
    if packaged.exists():
        return packaged
    return Path(__file__).resolve().parent / "native" / "bin" / "csp_direct_bridge.dll"


class NativeBridgeTransport:
    """ctypes wrapper around the narrow native bridge API."""

    def __init__(self, library_path: Path | None = None):
        self.library_path = Path(library_path or default_bridge_path())
        if not self.library_path.exists():
            raise DirectIntegrationError(
                f"Direct bridge is not built: {self.library_path}"
            )
        self._dll = ctypes.WinDLL(str(self.library_path), use_last_error=True)
        self._dll.CspDirect_Attach.argtypes = [
            wintypes.HWND,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        self._dll.CspDirect_Attach.restype = ctypes.c_int
        self._dll.CspDirect_SetColor.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        self._dll.CspDirect_SetColor.restype = ctypes.c_int
        self._dll.CspDirect_Detach.argtypes = []
        self._dll.CspDirect_Detach.restype = None

    @staticmethod
    def _buffer(payload: bytes):
        return (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)

    def attach(self, hwnd: int, profile_blob: bytes, timeout_ms: int = 250) -> None:
        diagnostic = ctypes.create_unicode_buffer(512)
        payload = self._buffer(profile_blob)
        ok = self._dll.CspDirect_Attach(
            int(hwnd),
            payload,
            len(profile_blob),
            int(timeout_ms),
            diagnostic,
            len(diagnostic),
        )
        if not ok:
            raise DirectIntegrationError(diagnostic.value or "Direct bridge attach failed")

    def set_color(self, packed_rgb: bytes, timeout_ms: int = 60) -> None:
        if len(packed_rgb) != 12:
            raise ValueError("PWRGBColor payload must contain exactly 12 bytes")
        diagnostic = ctypes.create_unicode_buffer(512)
        payload = self._buffer(packed_rgb)
        ok = self._dll.CspDirect_SetColor(
            payload,
            len(packed_rgb),
            int(timeout_ms),
            diagnostic,
            len(diagnostic),
        )
        if not ok:
            raise DirectIntegrationError(diagnostic.value or "Direct color update failed")

    def detach(self) -> None:
        self._dll.CspDirect_Detach()


class LatestValueSlot:
    """A one-element queue: producers overwrite stale, unsent pen updates."""

    def __init__(self):
        self._value = None

    def push(self, value) -> None:
        self._value = value

    def pop(self):
        value = self._value
        self._value = None
        return value

    def clear(self) -> None:
        self._value = None

    def __bool__(self) -> bool:
        return self._value is not None


def should_fallback_to_legacy(mode: str, direct_succeeded: bool) -> bool:
    return str(mode).lower() == INTEGRATION_AUTO and not direct_succeeded


class DirectColorBackend:
    """Lifecycle owner and 60 Hz latest-value worker for the native bridge."""

    def __init__(
        self,
        result_callback: Callable[[DirectResult], None],
        *,
        transport_factory: Callable[[], NativeBridgeTransport] = NativeBridgeTransport,
        profiles: Iterable[dict] = DIRECT_CSP_PROFILES,
        min_interval: float = 1.0 / 60.0,
    ):
        self._result_callback = result_callback
        self._transport_factory = transport_factory
        self._profiles = tuple(profiles)
        self._min_interval = max(0.0, float(min_interval))
        self._condition = threading.Condition()
        self._latest = LatestValueSlot()
        self._stop = False
        self._reset_requested = False
        self._generation = 0
        self._transport = None
        self._attached_pid = None
        self._attached_target = None
        self._attached_profile = None
        self._attached_profile_id = None
        self._last_send = 0.0
        self._retry_not_before = 0.0
        self._diagnostic = "Direct integration has not connected yet"
        self._thread = threading.Thread(
            target=self._worker,
            name="CSP direct color bridge",
            daemon=True,
        )
        self._thread.start()

    @property
    def diagnostic(self) -> str:
        with self._condition:
            return self._diagnostic

    def submit(self, hwnd: int, rgb8: Iterable[int], token: int) -> None:
        with self._condition:
            item = (
                int(hwnd),
                normalize_rgb8(rgb8),
                int(token),
                self._generation,
            )
            self._latest.push(item)
            self._condition.notify()

    def reset(self) -> None:
        with self._condition:
            self._latest.clear()
            self._reset_requested = True
            self._generation += 1
            self._retry_not_before = 0.0
            self._condition.notify_all()

    def close(self) -> None:
        with self._condition:
            self._stop = True
            self._latest.clear()
            self._condition.notify_all()
        self._thread.join(timeout=1.0)
        self._detach()

    def _set_diagnostic(self, text: str) -> None:
        with self._condition:
            self._diagnostic = str(text)

    def _detach(self) -> None:
        transport = self._transport
        self._transport = None
        self._attached_pid = None
        self._attached_target = None
        self._attached_profile = None
        self._attached_profile_id = None
        if transport is not None:
            try:
                transport.detach()
            except Exception:
                pass

    def _ensure_attached(self, hwnd: int) -> tuple[ProcessTarget, dict]:
        if self._transport is not None and self._attached_target is not None:
            thread_id, process_id = query_window_process_ids(hwnd)
            if (
                process_id == self._attached_pid
                and thread_id == self._attached_target.thread_id
            ):
                return self._attached_target, self._attached_profile
            self._detach()

        target = query_window_target(hwnd)
        profile = validate_profile_for_image(target.executable, self._profiles)
        profile_id = str(profile["id"])
        if (
            self._transport is not None
            and self._attached_pid == target.process_id
            and self._attached_profile_id == profile_id
        ):
            return target, profile

        self._detach()
        transport = self._transport_factory()
        transport.attach(target.hwnd, serialize_profile(profile))
        self._transport = transport
        self._attached_pid = target.process_id
        self._attached_target = target
        self._attached_profile = profile
        self._attached_profile_id = profile_id
        self._set_diagnostic(
            f"Direct linked: CSP {profile.get('product_version', profile_id)}"
        )
        return target, profile

    def _worker(self) -> None:
        while True:
            with self._condition:
                while (
                    not self._stop
                    and not self._latest
                    and not self._reset_requested
                ):
                    self._condition.wait()
                if self._stop:
                    return
                if self._reset_requested:
                    self._reset_requested = False
                    item = None
                else:
                    item = self._latest.pop()

            if item is None:
                self._detach()
                continue

            wait_for = self._min_interval - (time.perf_counter() - self._last_send)
            if wait_for > 0:
                time.sleep(wait_for)
                with self._condition:
                    newer = self._latest.pop()
                if newer is not None:
                    item = newer

            hwnd, rgb8, token, generation = item
            with self._condition:
                if generation != self._generation or self._reset_requested:
                    continue
            if time.perf_counter() < self._retry_not_before:
                result = DirectResult(token, rgb8, False, self.diagnostic)
                try:
                    self._result_callback(result)
                except Exception:
                    pass
                continue
            try:
                self._ensure_attached(hwnd)
                self._transport.set_color(pack_pw_rgb_color(rgb8))
                self._last_send = time.perf_counter()
                self._retry_not_before = 0.0
                result = DirectResult(token, rgb8, True, self.diagnostic)
            except Exception as exc:
                self._detach()
                diagnostic = str(exc) or exc.__class__.__name__
                self._set_diagnostic(diagnostic)
                self._retry_not_before = time.perf_counter() + 2.0
                result = DirectResult(token, rgb8, False, diagnostic)

            try:
                self._result_callback(result)
            except Exception:
                pass
