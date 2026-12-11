#!/usr/bin/env python3
"""
CSP Color Picker v8.7.1 — HSV + OKLCH
===================================

Windows companion picker for Clip Studio Paint.

This optimized, square resizable CSP-style variant:
- switches live between HSV (H/S disc + V slider) and OKLCH (H/C disc + L slider),
- uses a square, resizable Clip Studio Paint-style floating palette with a compact hamburger menu,
- restores Settings, remembered positioning, opacity, startup and configurable hotkeys,
- preserves the currently selected RGB color when switching color models,
- keeps OKLCH L constant while hue/chroma change,
- gamut-maps OKLCH by reducing chroma rather than changing lightness,
- directly sets RGB on a strictly profiled CSP build with automatic CV fallback,
- automatically detects CSP's docked Color Wheel from CSP's own pixels,
- syncs CSP's foreground color back into the currently active picker mode in real time,
- prevents CSP round-trip quantization from drifting OKLCH L,
- never opens the modal Color Settings dialog,
- never types into CSP's Color Slider,
- never moves the physical cursor,
- adds cached gamut limits, idle OKLCH pre-rendering, mouse-wheel fine adjustment,
- adds an optional numeric editor and visible gamut-limit feedback,
- keeps bottom-right controls permanently reserved/visible at every UI scale,
- provides a system-tray menu for opening, closing, or quitting the app,
- needs no manual calibration.

Requirements:
    pip install Pillow pywin32 opencv-python numpy

Hotkeys:
    Ctrl+Alt+Shift+C  open/close picker
    Ctrl+Alt+Shift+K  force re-detect CSP Color Wheel

Detection:
- captures only CSP's client area,
- finds the connected high-saturation rainbow annulus,
- mathematically fits the hue-angle relationship,
- finds the centered S/V square from straight edges,
- caches the geometry,
- automatically re-detects if the CSP client size changes.

If detection is uncertain, it fails safely instead of clicking arbitrary UI.
"""

from __future__ import annotations

import colorsys
from collections import OrderedDict
import ctypes
import ctypes.wintypes as wintypes
import json
import math
import os
import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser
import winreg
from pathlib import Path
from tkinter import messagebox

# Keep Win32 coordinates and screenshots in the same physical-pixel space.
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

import cv2
import numpy as np
import win32api
import win32con
import win32gui
import win32ui
from PIL import Image, ImageGrab, ImageTk

from csp_direct import (
    DirectColorBackend,
    INTEGRATION_AUTO,
    INTEGRATION_DIRECT,
    INTEGRATION_LEGACY,
    INTEGRATION_MODES,
    should_fallback_to_legacy,
)


APP_NAME = "CSP Color Picker"
# Reuse the existing OKLCH config directory so upgrading keeps the last color.
APP_DIR = Path(os.environ.get("APPDATA", Path.home())) / "CSP OKLCH Picker"
CONFIG_FILE = APP_DIR / "config.json"
KOFI_URL = "https://ko-fi.com/mortimyr"
APP_VERSION = "8.7.1"
# PyInstaller sets _MEIPASS to the unpacked application resources.
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
APP_ICON = RESOURCE_DIR / "assets" / "csp-color-picker.ico"

CSP_CLASS = "742DEA58-ED6B-4402-BC11-20DFC6D08040"

HOTKEY_PICKER_ID = 0xC541
HOTKEY_DETECT_ID = 0xC542
HOTKEY_MODS = win32con.MOD_CONTROL | win32con.MOD_ALT | win32con.MOD_SHIFT
HOTKEY_PICKER_VK = ord("C")
HOTKEY_DETECT_VK = ord("K")

# Square CSP-style palette geometry. The picker itself uses almost the whole
# body area instead of sitting as a small fixed widget inside a wide panel.
# At the default 140% UI scale this produces a ~588 x 588 px palette and a
# ~428 px color disc.
POPUP_W = 420
POPUP_H = 420
BASE_CANVAS_H = 314
HEADER_H = 30
MODEL_BAR_H = 30
BOTTOM_H = 44

DISC_SIZE = 306
DISC_X = 22
DISC_Y = 5
DISC_R = DISC_SIZE / 2
DISC_CX = DISC_X + DISC_R
DISC_CY = DISC_Y + DISC_R

# The value/lightness slider is deliberately wider than before, matching the
# visual weight of CSP's own palette controls and making pen input easier.
VALUE_X = 344
VALUE_Y = 5
VALUE_W = 52
VALUE_H = 306

MIN_UI_SCALE = 0.90
MAX_UI_SCALE = 2.20
DEFAULT_UI_SCALE = 1.40

# CSP-inspired neutral dark palette. The accent is kept restrained so the
# actual selected color remains the visual focus.
UI_BG = "#202020"
UI_PANEL = "#2B2B2B"
UI_PANEL_2 = "#232323"
UI_PANEL_3 = "#303030"
UI_BORDER = "#474747"
UI_TEXT = "#E7E7E7"
UI_MUTED = "#A7A7A7"
UI_ACCENT = "#7FAAD0"
UI_ACTIVE = "#414141"
UI_HOVER = "#383838"
UI_GOOD = "#64C989"
UI_WARN = "#E8B75C"
UI_BAD = "#E36D78"

LIVE_UPDATE_MS = 16  # ~60 Hz coalescing
SYNC_SAMPLE_SEC = 1 / 120.0  # GDI swatch sampling thread
SYNC_UI_MS = 16              # Tk repaint cadence, ~60 Hz
CLIENT_SIZE_TOLERANCE = 6

# When the picker writes a color into CSP, CSP's HSV wheel is addressed in
# integer screen pixels. The round-trip RGB can therefore differ slightly from
# the exact OKLCH request. Do not feed that tiny quantization error back into L
# or repeated hue/chroma clicks will slowly walk the lightness slider.
SELF_ECHO_RGB_DISTANCE = 18.0
SELF_INJECT_SYNC_GUARD_SEC = 0.12

# sRGB reaches roughly C=0.322 in OKLCH.
OKLCH_C_MAX = 0.33
OKLCH_NEUTRAL_C = 0.0025

# HSV raster refreshes are light enough to follow the 60 Hz interaction loop.
# The substantially heavier OKLCH disc is rendered by a coalescing worker, so
# it no longer blocks Tk while the marker and slider track the pointer.
HEAVY_RENDER_INTERVAL = 1.0 / 60.0
DISC_CACHE_SIZE = 18
DISC_L_STEPS = 200  # visual disc quantization: 0.5% L
GAMUT_RING_CACHE_SIZE = 24
GAMUT_RING_HUES = 360


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _srgb_channel_to_linear(c):
    c = float(c)
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def _linear_channel_to_srgb(c):
    c = float(c)
    if c <= 0.0031308:
        return 12.92 * c
    return 1.055 * (max(c, 0.0) ** (1.0 / 2.4)) - 0.055


def srgb_to_oklch(rgb, previous_hue=0.0):
    """Encoded sRGB tuple [0..1] -> OKLCH."""
    r = _srgb_channel_to_linear(rgb[0])
    g = _srgb_channel_to_linear(rgb[1])
    b = _srgb_channel_to_linear(rgb[2])

    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b

    l_ = np.cbrt(l)
    m_ = np.cbrt(m)
    s_ = np.cbrt(s)

    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_

    C = math.hypot(a, bb)
    if C < OKLCH_NEUTRAL_C:
        H = previous_hue % 360.0
    else:
        H = math.degrees(math.atan2(bb, a)) % 360.0

    return clamp(float(L), 0.0, 1.0), max(0.0, float(C)), H


def _oklab_to_linear_rgb(L, a, b):
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b

    l = l_ ** 3
    m = m_ ** 3
    s = s_ ** 3

    r = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    bb = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return r, g, bb


def _oklab_to_linear_rgb_np(L, a, b):
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b

    l = l_ ** 3
    m = m_ ** 3
    s = s_ ** 3

    r = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    bb = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return np.stack((r, g, bb), axis=-1)


def _linear_rgb_to_srgb_np(linear):
    linear = np.asarray(linear, dtype=np.float64)
    return np.where(
        linear <= 0.0031308,
        12.92 * linear,
        1.055 * np.power(np.maximum(linear, 0.0), 1.0 / 2.4) - 0.055,
    )


def _linear_rgb_in_gamut(rgb, eps=1e-7):
    return all(-eps <= c <= 1.0 + eps for c in rgb)


def max_chroma_for_lh(L, H, upper=OKLCH_C_MAX, iterations=13):
    """Largest in-gamut chroma at this exact L/H."""
    L = clamp(float(L), 0.0, 1.0)
    H = float(H) % 360.0

    if L <= 1e-6 or L >= 1.0 - 1e-6:
        return 0.0

    hr = math.radians(H)
    ca = math.cos(hr)
    cb = math.sin(hr)

    low = 0.0
    high = float(upper)

    for _ in range(iterations):
        mid = (low + high) * 0.5
        rgb = _oklab_to_linear_rgb(L, mid * ca, mid * cb)
        if _linear_rgb_in_gamut(rgb):
            low = mid
        else:
            high = mid

    return low


def oklch_to_srgb_gamut_mapped(L, C, H):
    """
    Preserve L and H. Fast path for already-in-gamut colors; binary-search C
    only when the requested OKLCH color is actually outside sRGB.
    """
    L = clamp(float(L), 0.0, 1.0)
    H = float(H) % 360.0
    C = max(0.0, float(C))

    hr = math.radians(H)
    ca = math.cos(hr)
    cb = math.sin(hr)

    requested_linear = _oklab_to_linear_rgb(
        L,
        C * ca,
        C * cb,
    )

    if _linear_rgb_in_gamut(requested_linear):
        C_eff = C
        linear = requested_linear
    else:
        C_eff = min(C, max_chroma_for_lh(L, H))
        linear = _oklab_to_linear_rgb(
            L,
            C_eff * ca,
            C_eff * cb,
        )

    rgb = tuple(
        clamp(_linear_channel_to_srgb(channel), 0.0, 1.0)
        for channel in linear
    )
    return rgb, C_eff


def rgb_to_hex(rgb):
    return "#{:02X}{:02X}{:02X}".format(
        int(round(clamp(rgb[0], 0.0, 1.0) * 255)),
        int(round(clamp(rgb[1], 0.0, 1.0) * 255)),
        int(round(clamp(rgb[2], 0.0, 1.0) * 255)),
    )


def load_config():
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(cfg):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


DEFAULT_SETTINGS = {
    "spawn_mode": "cursor",          # cursor | remembered
    "opacity": 1.0,                  # 0.65 .. 1.0
    "verify_on_open": True,
    "picker_hotkey_key": "C",        # Ctrl+Alt+Shift+<key>
    "detect_hotkey_key": "K",
    "start_with_windows": False,
    "integration_mode": INTEGRATION_AUTO,
    "popup_pos": None,
    "ui_scale": DEFAULT_UI_SCALE,
}


def merged_settings(cfg):
    settings = dict(DEFAULT_SETTINGS)
    configured = cfg.get("settings") or {}
    if isinstance(configured, dict):
        for name in settings:
            if name in configured:
                settings[name] = configured[name]
    settings["opacity"] = clamp(float(settings.get("opacity", 1.0)), 0.65, 1.0)
    settings["ui_scale"] = clamp(
        float(settings.get("ui_scale", DEFAULT_UI_SCALE)),
        MIN_UI_SCALE,
        MAX_UI_SCALE,
    )

    for name, default in (
        ("picker_hotkey_key", "C"),
        ("detect_hotkey_key", "K"),
    ):
        value = str(settings.get(name, default)).strip().upper()
        if len(value) != 1 or not value.isalnum():
            value = default
        settings[name] = value

    if settings.get("spawn_mode") not in ("cursor", "remembered"):
        settings["spawn_mode"] = "cursor"
    if settings.get("integration_mode") not in INTEGRATION_MODES:
        settings["integration_mode"] = INTEGRATION_AUTO

    return settings


def _startup_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'

    script = str(Path(__file__).resolve())
    python_exe = Path(sys.executable)
    pythonw = python_exe.with_name("pythonw.exe")
    runner = pythonw if pythonw.exists() else python_exe
    return f'"{runner}" "{script}"'


def set_start_with_windows(enabled):
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    value_name = "CSP Color Picker"

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        key_path,
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        if enabled:
            winreg.SetValueEx(
                key,
                value_name,
                0,
                winreg.REG_SZ,
                _startup_command(),
            )
        else:
            try:
                winreg.DeleteValue(key, value_name)
            except FileNotFoundError:
                pass


def find_csp_window():
    candidates = []

    def cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        try:
            title = win32gui.GetWindowText(hwnd).strip()
            cls = win32gui.GetClassName(hwnd)
        except Exception:
            return True

        if title == "CLIP STUDIO PAINT":
            candidates.insert(0, hwnd)
        elif "CLIP STUDIO PAINT" in title.upper():
            candidates.append(hwnd)
        elif cls == CSP_CLASS:
            candidates.append(hwnd)
        return True

    win32gui.EnumWindows(cb, None)
    return candidates[0] if candidates else None


def client_size(hwnd):
    l, t, r, b = win32gui.GetClientRect(hwnd)
    return r - l, b - t


def _capture_csp_client_window_dc(hwnd):
    """
    Capture CSP's client surface directly from its window DC.

    Unlike a desktop screenshot, this continues to expose CSP's rendered UI
    while another app or this picker is in front. That lets detection remain
    reliable without activating or raising CSP.
    """
    width, height = client_size(hwnd)
    if width <= 0 or height <= 0:
        raise RuntimeError("CSP has no capturable client area.")

    user32 = ctypes.windll.user32
    source_hdc = user32.GetDC(hwnd)
    if not source_hdc:
        raise RuntimeError("Could not acquire CSP's window surface.")

    source_dc = None
    memory_dc = None
    bitmap = None
    bitmap_handle = None

    try:
        source_dc = win32ui.CreateDCFromHandle(source_hdc)
        memory_dc = source_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(source_dc, width, height)
        bitmap_handle = bitmap.GetHandle()
        memory_dc.SelectObject(bitmap)
        memory_dc.BitBlt(
            (0, 0),
            (width, height),
            source_dc,
            (0, 0),
            win32con.SRCCOPY,
        )

        info = bitmap.GetInfo()
        bits = bitmap.GetBitmapBits(True)
        image = Image.frombuffer(
            "RGB",
            (info["bmWidth"], info["bmHeight"]),
            bits,
            "raw",
            "BGRX",
            0,
            1,
        ).copy()

        rgb = np.asarray(image)
        if rgb.size == 0 or float(np.std(rgb)) < 1.0:
            raise RuntimeError("CSP's window surface returned an empty image.")
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    finally:
        if memory_dc is not None:
            try:
                memory_dc.DeleteDC()
            except Exception:
                pass
        if source_dc is not None:
            try:
                source_dc.DeleteDC()
            except Exception:
                pass
        if bitmap_handle:
            try:
                win32gui.DeleteObject(bitmap_handle)
            except Exception:
                pass
        user32.ReleaseDC(hwnd, source_hdc)


def _capture_csp_client_screen(hwnd):
    """Fallback capture for Windows configurations without a usable HWND DC."""
    l, t, r, b = win32gui.GetClientRect(hwnd)
    tl = win32gui.ClientToScreen(hwnd, (l, t))
    br = win32gui.ClientToScreen(hwnd, (r, b))

    img = ImageGrab.grab(
        bbox=(tl[0], tl[1], br[0], br[1]),
        all_screens=True,
    )

    rgb = np.asarray(img.convert("RGB"))
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def capture_csp_client(hwnd):
    """Capture CSP without focusing it, falling back to the visible desktop."""
    try:
        return _capture_csp_client_window_dc(hwnd)
    except Exception:
        return _capture_csp_client_screen(hwnd)


def circular_mean_deg(values_deg):
    vals = np.radians(values_deg)
    vec = np.mean(np.exp(1j * vals))
    return float(np.degrees(np.angle(vec)) % 360.0), float(abs(vec))


def find_hue_ring(bgr):
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]

    mask = ((sat >= 100) & (val >= 70)).astype(np.uint8) * 255
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)

    candidates = []

    for idx in range(1, count):
        x, y, w, h, area = map(int, stats[idx])

        if area < 500 or w < 50 or h < 50:
            continue

        aspect = w / max(1.0, h)
        if not 0.85 <= aspect <= 1.15:
            continue

        fill = area / float(w * h)
        if not 0.08 <= fill <= 0.50:
            continue

        component = labels == idx
        hues_deg = hsv[:, :, 0][component].astype(np.float64) * 2.0

        hue_sectors = len(np.unique((hues_deg // 30).astype(int)))
        if hue_sectors < 10:
            continue

        ys, xs = np.where(component)

        cx = x + (w - 1) / 2.0
        cy = y + (h - 1) / 2.0
        outer_r = (w + h) / 4.0

        radii = np.hypot(xs - cx, ys - cy)
        annulus_ratio = float(
            np.mean((radii > outer_r * 0.78) & (radii < outer_r * 1.03))
        )
        if annulus_ratio < 0.90:
            continue

        ring_r = float(np.median(radii))

        screen_angles = np.degrees(np.arctan2(ys - cy, xs - cx)) % 360.0
        differences = (screen_angles - hues_deg) % 360.0
        hue_offset, coherence = circular_mean_deg(differences)

        if coherence < 0.95:
            continue

        score = hue_sectors + annulus_ratio * 5.0 + coherence * 5.0

        candidates.append({
            "score": score,
            "cx": cx,
            "cy": cy,
            "outer_r": outer_r,
            "ring_r": ring_r,
            "hue_offset": hue_offset,
            "coherence": coherence,
            "annulus_ratio": annulus_ratio,
            "hue_sectors": hue_sectors,
        })

    if not candidates:
        return None

    candidates.sort(key=lambda c: c["score"], reverse=True)
    return candidates[0]


def pair_symmetric_lines(lines, center, radius):
    low = [line for line in lines if line[1] < center]
    high = [line for line in lines if line[1] > center]
    best = None

    for a in low:
        for b in high:
            da = center - a[1]
            db = b[1] - center
            symmetry_error = abs(da - db)

            if symmetry_error > radius * 0.12:
                continue

            side = b[1] - a[1]
            if not radius * 0.75 <= side <= radius * 1.40:
                continue

            score = a[0] + b[0] - symmetry_error * 5.0
            if best is None or score > best[0]:
                best = (score, a, b)

    return best


def find_sv_square(bgr, ring):
    cx = ring["cx"]
    cy = ring["cy"]
    outer_r = ring["outer_r"]

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0.8)
    edges = cv2.Canny(gray, 30, 105)

    crop_r = int(round(outer_r))
    x0 = max(0, int(round(cx - crop_r)))
    y0 = max(0, int(round(cy - crop_r)))
    x1 = min(bgr.shape[1], int(round(cx + crop_r + 1)))
    y1 = min(bgr.shape[0], int(round(cy + crop_r + 1)))

    crop = edges[y0:y1, x0:x1]

    lines = cv2.HoughLinesP(
        crop,
        1,
        np.pi / 180.0,
        threshold=max(20, int(outer_r * 0.30)),
        minLineLength=max(30, int(outer_r * 0.55)),
        maxLineGap=5,
    )

    horizontal = []
    vertical = []

    if lines is not None:
        for raw in np.asarray(lines).reshape(-1, 4):
            xa, ya, xb, yb = map(int, raw)
            dx = abs(xb - xa)
            dy = abs(yb - ya)

            if dy <= 3 and dx >= outer_r * 0.55:
                yy = y0 + (ya + yb) / 2.0
                xx0 = x0 + min(xa, xb)
                xx1 = x0 + max(xa, xb)
                dist = abs(yy - cy)

                if outer_r * 0.25 <= dist <= outer_r * 0.75:
                    horizontal.append((dx, yy, xx0, xx1))

            if dx <= 3 and dy >= outer_r * 0.55:
                xx = x0 + (xa + xb) / 2.0
                yy0 = y0 + min(ya, yb)
                yy1 = y0 + max(ya, yb)
                dist = abs(xx - cx)

                if outer_r * 0.25 <= dist <= outer_r * 0.75:
                    vertical.append((dy, xx, yy0, yy1))

    hpair = pair_symmetric_lines(horizontal, cy, outer_r)
    vpair = pair_symmetric_lines(vertical, cx, outer_r)

    estimates = []

    if hpair:
        _, top_line, bottom_line = hpair
        estimates.append({
            "left": float(np.median([top_line[2], bottom_line[2]])),
            "top": float(top_line[1]),
            "right": float(np.median([top_line[3], bottom_line[3]])),
            "bottom": float(bottom_line[1]),
        })

    if vpair:
        _, left_line, right_line = vpair
        estimates.append({
            "left": float(left_line[1]),
            "top": float(np.median([left_line[2], right_line[2]])),
            "right": float(right_line[1]),
            "bottom": float(np.median([left_line[3], right_line[3]])),
        })

    if not estimates:
        return None

    left = float(np.median([e["left"] for e in estimates]))
    top = float(np.median([e["top"] for e in estimates]))
    right = float(np.median([e["right"] for e in estimates]))
    bottom = float(np.median([e["bottom"] for e in estimates]))

    width = right - left
    height = bottom - top

    if width <= 0 or height <= 0:
        return None

    ratio = width / height
    if not 0.88 <= ratio <= 1.12:
        side = float(np.median([width, height]))
        left = cx - side / 2.0
        right = cx + side / 2.0
        top = cy - side / 2.0
        bottom = cy + side / 2.0

    scx = (left + right) / 2.0
    scy = (top + bottom) / 2.0

    if math.hypot(scx - cx, scy - cy) > outer_r * 0.12:
        return None

    side = ((right - left) + (bottom - top)) / 2.0
    if not outer_r * 0.75 <= side <= outer_r * 1.40:
        return None

    return {
        "left": left,
        "top": top,
        "right": right,
        "bottom": bottom,
    }


def find_foreground_swatch_in_capture(bgr, ring):
    """
    Locate CSP's foreground color swatch once, relative to the already
    auto-detected Color Wheel.

    Returns client-space center coordinates and the RGB sampled at detection
    time. The expensive contour work happens only during wheel detection,
    never during live synchronization.
    """
    cx = float(ring["cx"])
    cy = float(ring["cy"])
    r = float(ring["outer_r"])

    img_h, img_w = bgr.shape[:2]

    x0 = max(0, int(round(cx - 1.55 * r)))
    y0 = max(0, int(round(cy + 0.38 * r)))
    x1 = min(img_w, int(round(cx - 0.18 * r)))
    y1 = min(img_h, int(round(cy + 1.34 * r)))

    if x1 - x0 < 20 or y1 - y0 < 20:
        return None

    crop = bgr[y0:y1, x0:x1]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 45, 145)

    contours, _ = cv2.findContours(
        edges,
        cv2.RETR_LIST,
        cv2.CHAIN_APPROX_SIMPLE,
    )

    expected_side = max(18.0, r * 0.26)

    # Approximate location of CSP's top-left foreground swatch.
    target_x = (cx - 0.92 * r) - x0
    target_y = (cy + 0.64 * r) - y0

    candidates = []

    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)

        if not (
            r * 0.16 <= w <= r * 0.42
            and r * 0.16 <= h <= r * 0.42
        ):
            continue

        ratio = w / max(1.0, h)
        if not 0.76 <= ratio <= 1.28:
            continue

        center_x = x + w / 2.0
        center_y = y + h / 2.0

        distance = math.hypot(
            center_x - target_x,
            center_y - target_y,
        )

        side = (w + h) / 2.0

        score = (
            abs(1.0 - ratio) * 3.0
            + abs(side - expected_side) / expected_side
            + distance / max(1.0, r)
        )

        candidates.append((score, x, y, w, h))

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0])
    _, x, y, w, h = candidates[0]

    client_x = x0 + x + w / 2.0
    client_y = y0 + y + h / 2.0

    # Sample a small center patch while we already have the CSP screenshot.
    half = max(2, int(round(min(w, h) * 0.10)))
    mx = int(round(client_x))
    my = int(round(client_y))

    px0 = max(0, mx - half)
    py0 = max(0, my - half)
    px1 = min(img_w, mx + half + 1)
    py1 = min(img_h, my + half + 1)

    patch = bgr[py0:py1, px0:px1]
    if patch.size == 0:
        return None

    # BGR -> RGB
    bgr_med = np.median(
        patch.reshape(-1, 3),
        axis=0,
    )
    rgb = (
        int(round(bgr_med[2])),
        int(round(bgr_med[1])),
        int(round(bgr_med[0])),
    )

    return {
        "x": float(client_x),
        "y": float(client_y),
        "rgb_at_detection": rgb,
    }


def _colorref_to_rgb(colorref):
    if colorref == 0xFFFFFFFF:
        return None

    return (
        colorref & 0xFF,
        (colorref >> 8) & 0xFF,
        (colorref >> 16) & 0xFF,
    )


def _sample_window_dc_rgb(hwnd, client_x, client_y):
    """
    Very fast single-pixel read directly from CSP's HWND DC.
    Works without screen capture and even when polling frequently.
    """
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    hdc = user32.GetDC(hwnd)
    if not hdc:
        return None

    try:
        colorref = gdi32.GetPixel(
            hdc,
            int(round(client_x)),
            int(round(client_y)),
        )
        return _colorref_to_rgb(int(colorref))
    finally:
        user32.ReleaseDC(hwnd, hdc)


def _sample_screen_dc_rgb(hwnd, client_x, client_y):
    """
    Fast fallback: read the physical screen pixel corresponding to the CSP
    swatch. This is still much cheaper than ImageGrab/OpenCV every poll.
    """
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    sx, sy = win32gui.ClientToScreen(
        hwnd,
        (int(round(client_x)), int(round(client_y))),
    )

    hdc = user32.GetDC(0)
    if not hdc:
        return None

    try:
        colorref = gdi32.GetPixel(
            hdc,
            int(sx),
            int(sy),
        )
        return _colorref_to_rgb(int(colorref))
    finally:
        user32.ReleaseDC(0, hdc)


def _rgb_distance(a, b):
    if a is None or b is None:
        return float("inf")

    return math.sqrt(
        sum((int(x) - int(y)) ** 2 for x, y in zip(a, b))
    )


def choose_fast_swatch_sampler(hwnd, swatch):
    """
    Decide once whether CSP's own HWND DC exposes the rendered swatch.
    If it doesn't, use the desktop DC instead.

    We compare both against the RGB observed in the trusted CSP screenshot
    taken during auto-detection.
    """
    ref = tuple(swatch["rgb_at_detection"])

    window_rgb = _sample_window_dc_rgb(
        hwnd,
        swatch["x"],
        swatch["y"],
    )

    screen_rgb = _sample_screen_dc_rgb(
        hwnd,
        swatch["x"],
        swatch["y"],
    )

    window_dist = _rgb_distance(window_rgb, ref)
    screen_dist = _rgb_distance(screen_rgb, ref)

    # Be conservative: prefer HWND DC only when it reasonably matches the
    # actual captured swatch. Otherwise screen DC is the reliable fallback.
    if window_dist <= 24.0 and window_dist <= screen_dist + 8.0:
        return "window"

    return "screen"


def fast_read_csp_foreground_rgb8(hwnd, geom):
    """Read CSP's foreground swatch as an encoded 8-bit RGB tuple."""
    swatch = geom.get("swatch")
    if not swatch:
        return None

    mode = swatch.get("sample_mode", "screen")

    if mode == "window":
        return _sample_window_dc_rgb(hwnd, swatch["x"], swatch["y"])
    return _sample_screen_dc_rgb(hwnd, swatch["x"], swatch["y"])


def fast_read_csp_foreground_oklch(hwnd, geom, previous_hue=0.0):
    """Read CSP foreground swatch and convert it directly to OKLCH."""
    rgb8 = fast_read_csp_foreground_rgb8(hwnd, geom)
    if rgb8 is None:
        return None

    rgb = tuple(c / 255.0 for c in rgb8)
    return srgb_to_oklch(rgb, previous_hue=previous_hue)


def detect_color_wheel(hwnd):
    """
    Detect CSP's native docked Color Wheel and foreground swatch.

    This geometry is independent of whether our floating picker uses HSV or
    OKLCH; OKLCH only changes the color math at the UI layer.
    """
    bgr = capture_csp_client(hwnd)

    ring = find_hue_ring(bgr)
    if ring is None:
        raise RuntimeError(
            "Could not confidently detect CSP's rainbow Color Wheel.\n"
            "Make sure Window > Color Wheel is visible."
        )

    square = find_sv_square(bgr, ring)
    if square is None:
        raise RuntimeError(
            "The CSP hue ring was found, but the inner S/V square could "
            "not be detected confidently."
        )

    swatch = find_foreground_swatch_in_capture(bgr, ring)
    if swatch is None:
        raise RuntimeError(
            "CSP Color Wheel was found, but the foreground color swatch "
            "could not be detected."
        )

    # Pick the fastest reliable live CSP -> picker sampling path.
    swatch["sample_mode"] = choose_fast_swatch_sampler(hwnd, swatch)

    w, h = client_size(hwnd)

    return {
        "client_size": (w, h),
        "cx": ring["cx"],
        "cy": ring["cy"],
        "ring_r": ring["ring_r"],
        "outer_r": ring["outer_r"],
        "hue_offset": ring["hue_offset"],
        "coherence": ring["coherence"],
        "left": square["left"],
        "top": square["top"],
        "right": square["right"],
        "bottom": square["bottom"],
        "swatch": swatch,
        "detected_at": time.time(),
    }


def geometry_is_still_usable(hwnd, geom):
    if geom is None:
        return False

    now_w, now_h = client_size(hwnd)
    old_w, old_h = geom["client_size"]

    return (
        abs(now_w - old_w) <= CLIENT_SIZE_TOLERANCE
        and abs(now_h - old_h) <= CLIENT_SIZE_TOLERANCE
    )


def _circular_hue_error(observed, expected):
    d = abs(float(observed) - float(expected)) % 360.0
    return min(d, 360.0 - d)


def verify_cached_wheel(hwnd, geom):
    """Cheap visual verification that cached wheel geometry still points at CSP's hue ring."""
    if not geometry_is_still_usable(hwnd, geom):
        return False

    try:
        cx = float(geom["cx"])
        cy = float(geom["cy"])
        ring_r = float(geom["ring_r"])
        hue_offset = float(geom["hue_offset"])
    except Exception:
        return False

    pad = 8
    x0 = int(math.floor(cx - ring_r - pad))
    y0 = int(math.floor(cy - ring_r - pad))
    x1 = int(math.ceil(cx + ring_r + pad))
    y1 = int(math.ceil(cy + ring_r + pad))

    cw, ch = client_size(hwnd)
    x0 = int(clamp(x0, 0, max(0, cw - 1)))
    y0 = int(clamp(y0, 0, max(0, ch - 1)))
    x1 = int(clamp(x1, x0 + 1, max(x0 + 1, cw)))
    y1 = int(clamp(y1, y0 + 1, max(y0 + 1, ch)))

    tl = win32gui.ClientToScreen(hwnd, (x0, y0))
    br = win32gui.ClientToScreen(hwnd, (x1, y1))

    try:
        grab = ImageGrab.grab(
            bbox=(tl[0], tl[1], br[0], br[1]),
            all_screens=True,
        )
    except Exception:
        return False

    rgb = np.asarray(grab.convert("RGB"))
    if rgb.size == 0:
        return False

    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    local_cx = cx - x0
    local_cy = cy - y0
    vivid = 0
    matched = 0
    total = 16

    for i in range(total):
        angle_deg = i * (360.0 / total)
        angle = math.radians(angle_deg)
        best = None
        best_quality = -1.0

        for dr in (-2.5, -1.0, 0.0, 1.0, 2.5):
            rr = ring_r + dr
            px = int(round(local_cx + math.cos(angle) * rr))
            py = int(round(local_cy + math.sin(angle) * rr))
            if not (0 <= px < hsv.shape[1] and 0 <= py < hsv.shape[0]):
                continue
            h_cv, sat, val = map(int, hsv[py, px])
            quality = sat * (0.35 + 0.65 * (val / 255.0))
            if quality > best_quality:
                best_quality = quality
                best = (h_cv, sat, val)

        if best is None:
            continue
        h_cv, sat, val = best
        if sat < 85 or val < 55:
            continue

        vivid += 1
        observed_hue = h_cv * 2.0
        expected_hue = (angle_deg - hue_offset) % 360.0
        if _circular_hue_error(observed_hue, expected_hue) <= 24.0:
            matched += 1

    return vivid >= 12 and matched >= 11


def pack_lparam(x, y):
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def post_client_click(hwnd, x, y):
    lp = pack_lparam(round(x), round(y))

    win32gui.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, lp)
    win32gui.PostMessage(
        hwnd,
        win32con.WM_LBUTTONDOWN,
        win32con.MK_LBUTTON,
        lp,
    )
    win32gui.PostMessage(
        hwnd,
        win32con.WM_LBUTTONUP,
        0,
        lp,
    )


def make_toplevel_companion(toplevel):
    """
    Make the picker a non-activating palette with its own taskbar entry.

    Keeping CSP foreground avoids a Windows Ink / Huion activation round-trip:
    otherwise the first pen tap can be consumed activating this window and the
    following canvas stroke must activate CSP again. APPWINDOW preserves normal
    minimize/taskbar behavior without reintroducing that focus switch.
    """
    toplevel.update_idletasks()

    hwnd = win32gui.GetAncestor(
        int(toplevel.winfo_id()),
        win32con.GA_ROOT,
    )

    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_NOACTIVATE = 0x08000000
    WS_EX_APPWINDOW = 0x00040000

    try:
        exstyle = win32gui.GetWindowLong(hwnd, GWL_EXSTYLE)
        win32gui.SetWindowLong(
            hwnd,
            GWL_EXSTYLE,
            (exstyle & ~WS_EX_TOOLWINDOW)
            | WS_EX_APPWINDOW
            | WS_EX_NOACTIVATE,
        )
        win32gui.SetWindowPos(
            hwnd,
            None,
            0, 0, 0, 0,
            win32con.SWP_NOMOVE
            | win32con.SWP_NOSIZE
            | win32con.SWP_NOZORDER
            | win32con.SWP_NOACTIVATE
            | win32con.SWP_FRAMECHANGED,
        )
    except Exception:
        pass

    return hwnd


def hue_point(geom, hue):
    # Detection fitted:
    #   screen_angle = hue + hue_offset
    angle = math.radians((hue + geom["hue_offset"]) % 360.0)

    x = geom["cx"] + math.cos(angle) * geom["ring_r"]
    y = geom["cy"] + math.sin(angle) * geom["ring_r"]
    return x, y


def sv_point(geom, saturation, value):
    s = clamp(saturation, 0.0, 1.0)
    v = clamp(value, 0.0, 1.0)

    x = geom["left"] + s * (geom["right"] - geom["left"])
    y = geom["top"] + (1.0 - v) * (geom["bottom"] - geom["top"])
    return x, y


def predict_csp_rgb8_after_hsv_clicks(geom, hue_xy, sv_xy, fallback_hue):
    """
    Predict the color CSP will land on after our integer-pixel wheel clicks.

    The target OKLCH color is converted to HSV, but the native wheel/square are
    clicked at rounded pixel coordinates. Reverse those rounded coordinates so
    bidirectional sync can recognize the resulting swatch as our own echo.
    """
    hx, hy = hue_xy
    sx, sy = sv_xy

    qhx = int(round(hx))
    qhy = int(round(hy))
    qsx = int(round(sx))
    qsy = int(round(sy))

    dx = qhx - float(geom["cx"])
    dy = qhy - float(geom["cy"])
    if abs(dx) + abs(dy) > 1e-9:
        screen_angle = math.degrees(math.atan2(dy, dx)) % 360.0
        hue = (screen_angle - float(geom["hue_offset"])) % 360.0
    else:
        hue = float(fallback_hue) % 360.0

    width = max(1e-9, float(geom["right"] - geom["left"]))
    height = max(1e-9, float(geom["bottom"] - geom["top"]))
    sat = clamp((qsx - float(geom["left"])) / width, 0.0, 1.0)
    val = clamp(1.0 - ((qsy - float(geom["top"])) / height), 0.0, 1.0)

    rgb = colorsys.hsv_to_rgb(hue / 360.0, sat, val)
    return tuple(int(round(clamp(c, 0.0, 1.0) * 255.0)) for c in rgb)


class PickerApp:
    def __init__(self):
        self.cfg = load_config()
        self.settings = merged_settings(self.cfg)
        self.cfg["settings"] = dict(self.settings)

        self.ui_scale = float(self.settings["ui_scale"])
        self.picker_hotkey_vk = ord(self.settings["picker_hotkey_key"])
        self.detect_hotkey_vk = ord(self.settings["detect_hotkey_key"])
        self.settings_window = None
        self.numeric_window = None
        self._display_scale_dirty = True
        self._resize_drag_origin = None

        self.mode = str(self.cfg.get("picker_mode", "oklch")).lower()
        if self.mode not in ("hsv", "oklch"):
            self.mode = "oklch"

        last_ok = self.cfg.get("last_oklch") or {}
        self.L = clamp(float(last_ok.get("L", 0.72)), 0.0, 1.0)
        self.C = clamp(float(last_ok.get("C", 0.14)), 0.0, OKLCH_C_MAX)
        self.H = float(last_ok.get("H", 35.0)) % 360.0
        _, self.C = oklch_to_srgb_gamut_mapped(self.L, self.C, self.H)
        self.desired_C = self.C

        last_hsv = self.cfg.get("last_hsv") or {}
        self.h = float(last_hsv.get("h", 35.0)) % 360.0
        self.s = clamp(float(last_hsv.get("s", 0.50)), 0.0, 1.0)
        self.v = clamp(float(last_hsv.get("v", 0.80)), 0.0, 1.0)

        # Whichever mode was active last owns the startup color. The inactive
        # representation is derived from that exact sRGB color so switching
        # modes does not make the color jump.
        if self.mode == "hsv":
            startup_rgb = colorsys.hsv_to_rgb(self.h / 360.0, self.s, self.v)
            self.L, self.C, self.H = srgb_to_oklch(
                startup_rgb, previous_hue=self.H
            )
            self.desired_C = self.C
        else:
            startup_rgb, self.C = oklch_to_srgb_gamut_mapped(
                self.L, self.C, self.H
            )
            hh, self.s, self.v = colorsys.rgb_to_hsv(*startup_rgb)
            if self.s > 0.0015:
                self.h = hh * 360.0

        self.geom = None
        self.detecting = False
        self.last_error = None

        self.root = tk.Tk()
        self.root.withdraw()
        if APP_ICON.is_file():
            # Apply to this root and all subsequently created Toplevel windows.
            self.root.iconbitmap(default=str(APP_ICON))

        # The direct backend owns its native bridge on a local worker so CSP's
        # bounded UI-thread acknowledgement can never stall Tk or pen input.
        self.direct_result_queue = queue.SimpleQueue()
        self.direct_request_serial = 0
        self.direct_linked = False
        self.last_direct_diagnostic = None
        self.pending_legacy_fallback = None
        self.direct_backend = DirectColorBackend(self.direct_result_queue.put)
        self.root.after(SYNC_UI_MS, self._poll_direct_results)

        self.popup = tk.Toplevel(self.root)
        self.popup.withdraw()
        self.popup.title(APP_NAME)
        self.popup.overrideredirect(True)
        self.popup.attributes("-topmost", True)
        self.popup.configure(bg=UI_BG)

        self.shell = tk.Frame(
            self.popup,
            bg=UI_PANEL,
            highlightbackground=UI_BORDER,
            highlightthickness=1,
        )
        self.shell.pack(fill="both", expand=True)

        # CSP-like palette title row: title/status on the left, only menu + close
        # on the right. Less-used actions live in the hamburger menu.
        self.header = tk.Frame(self.shell, bg=UI_PANEL)
        self.header.pack(fill="x")
        self.header.pack_propagate(False)

        self.title_label = tk.Label(
            self.header,
            text="Color",
            bg=UI_PANEL,
            fg=UI_TEXT,
            anchor="w",
        )
        self.title_label.pack(side="left")

        self.link_text = tk.StringVar(value="detecting")
        self.link_label = tk.Label(
            self.header,
            textvariable=self.link_text,
            bg=UI_PANEL,
            fg=UI_WARN,
            anchor="w",
        )
        self.link_label.pack(side="left")

        self.close_label = tk.Label(
            self.header,
            text="×",
            bg=UI_PANEL,
            fg=UI_MUTED,
            activebackground=UI_HOVER,
            activeforeground=UI_TEXT,
            cursor="hand2",
        )
        self.close_label.pack(side="right")
        self.close_label.bind("<Button-1>", lambda _e: self.close_picker())

        self.minimize_label = tk.Label(
            self.header,
            text="—",
            bg=UI_PANEL,
            fg=UI_MUTED,
            activebackground=UI_HOVER,
            activeforeground=UI_TEXT,
            cursor="hand2",
        )
        self.minimize_label.pack(side="right")
        self.minimize_label.bind(
            "<Button-1>",
            lambda _e: self.minimize_picker(),
        )

        self.menu_label = tk.Label(
            self.header,
            text="☰",
            bg=UI_PANEL,
            fg=UI_MUTED,
            activebackground=UI_HOVER,
            activeforeground=UI_TEXT,
            cursor="hand2",
        )
        self.menu_label.pack(side="right")
        self.menu_label.bind("<Button-1>", self.open_hamburger_menu)

        # Large model tabs below the title row. This keeps HSV/OKLCH obvious even
        # when the rest of the toolbar is hidden in the hamburger menu.
        self.model_bar = tk.Frame(
            self.shell,
            bg=UI_PANEL_3,
            highlightbackground=UI_BORDER,
            highlightthickness=1,
        )
        self.model_bar.pack(fill="x")
        self.model_bar.pack_propagate(False)

        self.hsv_mode_label = tk.Label(
            self.model_bar,
            text="HSV",
            bg=UI_PANEL_3,
            fg=UI_MUTED,
            activebackground=UI_ACTIVE,
            activeforeground=UI_TEXT,
            cursor="hand2",
            anchor="center",
        )
        self.hsv_mode_label.pack(side="left", fill="both", expand=True)
        self.hsv_mode_label.bind("<Button-1>", lambda _e: self.switch_mode("hsv"))

        self.oklch_mode_label = tk.Label(
            self.model_bar,
            text="OKLCH",
            bg=UI_PANEL_3,
            fg=UI_MUTED,
            activebackground=UI_ACTIVE,
            activeforeground=UI_TEXT,
            cursor="hand2",
            anchor="center",
        )
        self.oklch_mode_label.pack(side="left", fill="both", expand=True)
        self.oklch_mode_label.bind(
            "<Button-1>",
            lambda _e: self.switch_mode("oklch"),
        )

        self.canvas = tk.Canvas(
            self.shell,
            bg=UI_PANEL_2,
            highlightthickness=0,
            cursor="crosshair",
        )
        self.canvas.pack(fill="x")

        self.bottom = tk.Frame(self.shell, bg=UI_PANEL, height=1)
        self.bottom.pack(fill="x")
        self.bottom.pack_propagate(False)

        # Reserve the bottom-right controls BEFORE the expanding status area.
        # In v8 the status text was packed first with expand=True, so at smaller
        # UI scales Tk could starve the numeric-values button of horizontal
        # space and effectively hide it. This fixed-width action cluster always
        # keeps the 123 button and resize grip reachable.
        self.bottom_actions = tk.Frame(self.bottom, bg=UI_PANEL)
        self.bottom_actions.pack(side="right", fill="y")

        # Bottom-right resize grip. The palette scales uniformly, including the
        # color plane, slider, markers, text and hit targets.
        self.resize_grip = tk.Label(
            self.bottom_actions,
            text="◢",
            bg=UI_PANEL,
            fg=UI_MUTED,
            cursor="size_nw_se",
            anchor="se",
        )
        self.resize_grip.pack(side="right", fill="y")
        self.resize_grip.bind("<ButtonPress-1>", self.start_window_resize)
        self.resize_grip.bind("<B1-Motion>", self.drag_window_resize)
        self.resize_grip.bind("<ButtonRelease-1>", self.end_window_resize)

        # Numeric color values/settings button. Give it a real button-like
        # background and reserve its space so it remains visible even at 90%.
        self.details_label = tk.Label(
            self.bottom_actions,
            text="123",
            bg=UI_ACTIVE,
            fg=UI_TEXT,
            activebackground=UI_HOVER,
            activeforeground=UI_TEXT,
            cursor="hand2",
            anchor="center",
            relief="flat",
            bd=0,
        )
        self.details_label.pack(side="right", fill="y")
        self.details_label.bind("<Button-1>", lambda _e: self.open_numeric_editor())

        self.gamut_text = tk.StringVar(value="")
        self.gamut_label = tk.Label(
            self.bottom_actions,
            textvariable=self.gamut_text,
            bg=UI_PANEL,
            fg=UI_WARN,
            anchor="e",
        )
        self.gamut_label.pack(side="right", fill="y")

        self.swatch_box = tk.Frame(
            self.bottom,
            bg=UI_BORDER,
            highlightbackground=UI_BORDER,
            highlightthickness=1,
        )
        self.swatch_box.pack(side="left")
        self.swatch_box.pack_propagate(False)
        self.color_swatch = tk.Label(
            self.swatch_box,
            relief="flat",
            bd=0,
            bg="#ffffff",
        )
        self.color_swatch.pack(fill="both", expand=True)

        # The status area takes only whatever space remains after the controls.
        # Long values may clip gracefully, but interactive buttons never do.
        self.text_stack = tk.Frame(self.bottom, bg=UI_PANEL)
        self.text_stack.pack(side="left", fill="x", expand=True)

        self.status_text = tk.StringVar()
        self.status_label = tk.Label(
            self.text_stack,
            textvariable=self.status_text,
            bg=UI_PANEL,
            fg=UI_TEXT,
            anchor="w",
        )
        self.status_label.pack(anchor="w", fill="x")

        self.help_text = tk.StringVar()
        self.help_label = tk.Label(
            self.text_stack,
            textvariable=self.help_text,
            bg=UI_PANEL,
            fg=UI_MUTED,
            anchor="w",
        )
        # Keep the help StringVar for internal/status compatibility, but do not
        # spend a second text row on it. The hamburger menu carries these actions.
        # self.help_label.pack(...)

        # Expose the borderless palette as an ordinary activatable companion
        # window, including a taskbar button and normal minimize/restore state.
        self.popup.update_idletasks()
        self.popup_hwnd = make_toplevel_companion(self.popup)
        self.apply_popup_opacity()

        self.disc_tk = None
        self.disc_id = self.canvas.create_image(0, 0, anchor="nw")
        self.value_tk = None
        self.value_id = self.canvas.create_image(0, 0, anchor="nw")
        self.value_border = self.canvas.create_rectangle(
            0, 0, 0, 0,
            outline="#B8B8B8",
        )

        self.marker_shadow = self.canvas.create_oval(
            0, 0, 0, 0, outline="#000000", width=3,
        )
        self.marker = self.canvas.create_oval(
            0, 0, 0, 0, outline="#FFFFFF", width=2,
        )
        self.v_marker_shadow = self.canvas.create_rectangle(
            0, 0, 0, 0, outline="#000000", width=3,
        )
        self.v_marker = self.canvas.create_rectangle(
            0, 0, 0, 0, outline="#FFFFFF", width=2,
        )

        self._apply_ui_scale_layout(refresh=False)
        self.cfg["settings"] = dict(self.settings)
        save_config(self.cfg)

        self.active = None
        self.inject_pending = False
        self.pending_hue = False
        self.pending_sv = False

        # Bidirectional CSP -> picker synchronization.
        # Sampling is done outside Tk's main thread so a slow redraw can never
        # delay reading the next CSP color.
        self.sync_suppressed_until = 0.0
        self.popup_open = False
        self.sync_latest = None
        self.sync_latest_serial = 0
        self.sync_applied_serial = -1
        self.sync_stop = threading.Event()

        # RGB fingerprints of the most recent color written by this picker.
        # CSP -> picker sync ignores matching samples so integer-pixel HSV wheel
        # quantization cannot feed back into and slowly drift self.L.
        self.last_injected_rgb8 = None
        self.last_injected_target_rgb8 = None

        # Cache the CSP HWND instead of enumerating all desktop windows on every
        # color sample.
        self.csp_hwnd = None

        # Fast UI caches.
        self._last_disc_L = None
        self._last_gradient_H = None
        self._last_gradient_C = None
        self._last_disc_render_time = 0.0
        self._last_gradient_render_time = 0.0
        self._heavy_refresh_after_id = None
        self._disc_cache = OrderedDict()
        self._disc_cache_lock = threading.Lock()
        self._disc_render_lock = threading.Lock()
        self._disc_render_request = None
        self._disc_render_running = False
        self._gamut_ring_cache = OrderedDict()
        self._gamut_ring_cache_lock = threading.Lock()
        self._prefetch_token = 0

        # HSV keeps a full-Value H/S base disc and derives small cached
        # brightness variants from it as V changes.
        self._hsv_disc_image = None
        self._hsv_disc_value_cache = OrderedDict()
        self._hsv_disc_render_lock = threading.Lock()
        self._hsv_disc_render_request = None
        self._hsv_disc_render_running = False
        self._hsv_disc_tk = None
        self._last_hsv_disc_value_key = None
        self._last_hsv_disc_render_time = 0.0
        self._last_hsv_gradient_h = None
        self._last_hsv_gradient_s = None

        # Precompute all geometry that does not depend on the chosen color.
        # Display rasters only need 8-bit output precision. Keeping their
        # geometry in float32 halves memory bandwidth in the live renderer.
        yy, xx = np.mgrid[0:DISC_SIZE, 0:DISC_SIZE].astype(np.float32)
        dx = xx + 0.5 - DISC_R
        dy = yy + 0.5 - DISC_R
        self._disc_radius = np.hypot(dx, dy)
        self._disc_inside = self._disc_radius <= DISC_R
        self._disc_sat = np.clip(self._disc_radius / DISC_R, 0.0, 1.0)

        disc_C = self._disc_sat * OKLCH_C_MAX
        screen_angle = np.degrees(np.arctan2(dy, dx)) % 360.0
        self._disc_screen_angle = screen_angle
        disc_H = (screen_angle - 180.0) % 360.0
        disc_hr = np.radians(disc_H)

        # a/b coordinates are independent of L, so don't recompute trig on
        # every Lightness change.
        self._disc_a = (disc_C * np.cos(disc_hr)).astype(np.float32)
        self._disc_b = (disc_C * np.sin(disc_hr)).astype(np.float32)

        # Precompute the L-independent parts of OKLab -> linear RGB. A live L
        # frame now needs only three additions, cubes and the final RGB matrix.
        self._disc_l_offset = (
            0.3963377774 * self._disc_a
            + 0.2158037573 * self._disc_b
        ).astype(np.float32)
        self._disc_m_offset = (
            -0.1055613458 * self._disc_a
            - 0.0638541728 * self._disc_b
        ).astype(np.float32)
        self._disc_s_offset = (
            -0.0894841775 * self._disc_a
            - 1.2914855480 * self._disc_b
        ).astype(np.float32)

        # Direct linear-light -> 8-bit sRGB lookup. The 4096-entry table is
        # visually exact at display precision (maximum difference: one code
        # value) and avoids three expensive power arrays per preview frame.
        linear_lut = np.linspace(0.0, 1.0, 4096, dtype=np.float32)
        encoded_lut = np.where(
            linear_lut <= 0.0031308,
            12.92 * linear_lut,
            1.055 * np.power(linear_lut, 1.0 / 2.4) - 0.055,
        )
        self._linear_to_srgb8_lut = np.rint(
            encoded_lut * 255.0
        ).astype(np.uint8)

        self._disc_edge = (
            (self._disc_radius > DISC_R - 1.25)
            & self._disc_inside
        )
        self._disc_edge_alpha = np.clip(
            (DISC_R - self._disc_radius[self._disc_edge]) / 1.25,
            0.0,
            1.0,
        )

        self._slider_Ls = np.linspace(
            1.0,
            0.0,
            VALUE_H,
            dtype=np.float64,
        )

        # Middle-mouse popup dragging.
        self.window_drag_origin = None

        self.canvas.bind("<Button-1>", self.mouse_down)
        self.canvas.bind("<B1-Motion>", self.mouse_drag)
        self.canvas.bind("<ButtonRelease-1>", self.mouse_up)
        self.canvas.bind("<MouseWheel>", self.mouse_wheel)
        self.popup.bind("<Escape>", lambda _e: self.close_picker())
        self.popup.bind("<Return>", lambda _e: self.close_picker())
        self.popup.bind("<Button-3>", lambda _e: self.close_picker())
        self.popup.bind("<Map>", self._on_popup_map)
        self.popup.bind("<Unmap>", self._on_popup_unmap)

        # Hold MMB anywhere on the picker to move the floating palette.
        self.popup.bind("<ButtonPress-2>", self.start_window_drag)
        self.popup.bind("<B2-Motion>", self.drag_window)
        self.popup.bind("<ButtonRelease-2>", self.end_window_drag)

        self.update_visuals()
        self.root.after(120, self._prefetch_neighbor_discs)

        self.hotkey_thread = threading.Thread(
            target=self.hotkey_loop,
            daemon=True,
        )
        self.hotkey_thread.start()

        # Keep a permanent notification-area entry so the otherwise hidden
        # background process is always reachable and can be quit explicitly.
        self.tray_hwnd = None
        self.tray_icon_added = False
        self.tray_thread = threading.Thread(
            target=self.tray_loop,
            daemon=True,
        )
        self.tray_thread.start()

        self.sync_thread = threading.Thread(
            target=self.sync_worker_loop,
            daemon=True,
        )
        self.sync_thread.start()

        # Tk only consumes the newest available sample. Intermediate CSP colors
        # are intentionally dropped if the UI is busy, preventing a backlog.
        self.root.after(SYNC_UI_MS, self.apply_latest_sync_to_ui)

        # Detect once at startup, in the background.
        self.root.after(350, self.ensure_detected_async)

    # ---------- CSP-style UI / settings ----------

    def _sc(self, value):
        return int(round(float(value) * self.ui_scale))

    def _logical_xy(self, x, y):
        scale = max(0.001, float(self.ui_scale))
        return float(x) / scale, float(y) / scale

    def _font(self, family, size, weight=None):
        px = max(7, int(round(float(size) * self.ui_scale)))
        if weight:
            return (family, px, weight)
        return (family, px)

    def _scaled_image(self, image, width, height, resample=Image.Resampling.LANCZOS):
        size = (max(1, self._sc(width)), max(1, self._sc(height)))
        if image.size == size:
            return image
        return image.resize(size, resample)

    def _popup_requested_size(self):
        # The floating palette is intentionally square at every UI scale.
        # Do not let long status text or Tk requested sizes stretch one axis.
        side = max(1, self._sc(POPUP_W))
        return side, side

    def _apply_ui_scale_layout(self, refresh=True):
        self.ui_scale = clamp(float(self.ui_scale), MIN_UI_SCALE, MAX_UI_SCALE)
        self._display_scale_dirty = True

        self.header.configure(
            height=self._sc(HEADER_H),
            padx=self._sc(9),
            pady=self._sc(3),
        )
        self.model_bar.configure(height=self._sc(MODEL_BAR_H))
        self.bottom.configure(
            height=self._sc(BOTTOM_H),
            padx=self._sc(8),
            pady=self._sc(5),
        )
        # Two shell-border pixels live outside the logical canvas; subtract a
        # tiny amount so the canvas never forces the square window wider.
        self.canvas.configure(
            width=max(1, self._sc(POPUP_W) - 2),
            height=self._sc(BASE_CANVAS_H),
        )

        self.title_label.configure(
            font=self._font("Segoe UI Semibold", 10),
            padx=self._sc(2),
        )
        self.link_label.configure(
            font=self._font("Segoe UI", 8),
            padx=self._sc(8),
        )
        self.menu_label.configure(
            font=self._font("Segoe UI Symbol", 12),
            padx=self._sc(8),
        )
        self.close_label.configure(
            font=self._font("Segoe UI", 15),
            padx=self._sc(7),
        )
        self.minimize_label.configure(
            font=self._font("Segoe UI", 12),
            padx=self._sc(7),
        )
        self.hsv_mode_label.configure(font=self._font("Segoe UI Semibold", 10))
        self.oklch_mode_label.configure(font=self._font("Segoe UI Semibold", 10))
        self.status_label.configure(font=self._font("Consolas", 8.5))
        self.help_label.configure(font=self._font("Segoe UI", 7))
        self.resize_grip.configure(
            font=self._font("Segoe UI Symbol", 11),
            padx=self._sc(4),
            pady=self._sc(2),
        )
        self.details_label.configure(
            font=self._font("Segoe UI Semibold", 8.5),
            padx=max(self._sc(6), 5),
            pady=self._sc(2),
        )
        self.gamut_label.configure(
            font=self._font("Segoe UI Semibold", 7),
            padx=self._sc(4),
        )

        swatch = self._sc(30)
        self.swatch_box.configure(width=swatch, height=swatch)
        self.swatch_box.pack_configure(padx=(0, self._sc(10)))

        # Keep the top-left fixed when scaling so the grip feels predictable.
        try:
            x = int(self.popup.winfo_x())
            y = int(self.popup.winfo_y())
        except Exception:
            x = y = 0

        self.popup.update_idletasks()
        req_w, req_h = self._popup_requested_size()
        try:
            self.popup.geometry(f"{req_w}x{req_h}+{x}+{y}")
        except Exception:
            pass

        if refresh:
            self._hsv_disc_tk = None
            self.disc_tk = None
            self.value_tk = None
            self.update_visuals(force_heavy=True)

    def set_ui_scale(self, scale, persist=True):
        scale = clamp(float(scale), MIN_UI_SCALE, MAX_UI_SCALE)
        if abs(scale - self.ui_scale) < 0.005:
            return
        self.ui_scale = scale
        self._apply_ui_scale_layout(refresh=True)
        if persist:
            self.settings["ui_scale"] = round(self.ui_scale, 3)
            self.cfg["settings"] = dict(self.settings)
            save_config(self.cfg)

    def start_window_resize(self, event):
        self._resize_drag_origin = (
            int(event.x_root),
            int(event.y_root),
            float(self.ui_scale),
        )
        return "break"

    def drag_window_resize(self, event):
        if self._resize_drag_origin is None:
            return "break"
        sx, sy, start_scale = self._resize_drag_origin
        dx = int(event.x_root) - sx
        dy = int(event.y_root) - sy
        delta = max(dx / float(POPUP_W), dy / float(POPUP_W))
        target = clamp(start_scale + delta, MIN_UI_SCALE, MAX_UI_SCALE)
        # Tiny changes make expensive raster resampling feel jittery; quantize to
        # 2% steps while dragging, then persist the final result on release.
        target = round(target / 0.02) * 0.02
        if abs(target - self.ui_scale) >= 0.015:
            self.set_ui_scale(target, persist=False)
        return "break"

    def end_window_resize(self, _event):
        self._resize_drag_origin = None
        self._display_scale_dirty = True
        self._hsv_disc_tk = None
        self.disc_tk = None
        self.value_tk = None
        self.update_visuals(force_heavy=True)
        self.settings["ui_scale"] = round(self.ui_scale, 3)
        self.cfg["settings"] = dict(self.settings)
        save_config(self.cfg)
        return "break"

    def apply_popup_opacity(self):
        try:
            self.popup.attributes(
                "-alpha",
                clamp(float(self.settings.get("opacity", 1.0)), 0.65, 1.0),
            )
        except Exception:
            pass

    def open_hamburger_menu(self, event):
        menu = tk.Menu(
            self.popup,
            tearoff=False,
            bg=UI_PANEL,
            fg=UI_TEXT,
            activebackground=UI_ACTIVE,
            activeforeground=UI_TEXT,
            disabledforeground=UI_MUTED,
            bd=1,
            relief="solid",
            font=self._font("Segoe UI", 9),
        )

        menu.add_command(label="Numeric color values…", command=self.open_numeric_editor)
        menu.add_command(label="Re-detect Color Wheel", command=self.force_detect)
        menu.add_command(label="Settings…", command=self.open_settings)

        size_menu = tk.Menu(
            menu,
            tearoff=False,
            bg=UI_PANEL,
            fg=UI_TEXT,
            activebackground=UI_ACTIVE,
            activeforeground=UI_TEXT,
            bd=1,
            relief="solid",
            font=self._font("Segoe UI", 9),
        )
        for pct in (100, 125, 140, 150, 175, 200):
            sc = pct / 100.0
            prefix = "✓  " if abs(self.ui_scale - sc) < 0.035 else "    "
            size_menu.add_command(
                label=f"{prefix}{pct}%",
                command=lambda value=sc: self.set_ui_scale(value),
            )
        menu.add_cascade(label="UI size", menu=size_menu)
        menu.add_separator()
        menu.add_command(label="♥ Support on Ko-fi", command=self.open_kofi)
        menu.add_separator()
        menu.add_command(label="Close picker", command=self.close_picker)

        try:
            menu.tk_popup(int(event.x_root), int(event.y_root))
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass
        return "break"

    def open_kofi(self):
        try:
            webbrowser.open(KOFI_URL)
        except Exception:
            pass

    def open_numeric_editor(self):
        """Open a compact CSP-style numeric editor beside the square palette."""
        if self.numeric_window and self.numeric_window.winfo_exists():
            self.numeric_window.destroy()
            self.numeric_window = None

        win = tk.Toplevel(self.root)
        self.numeric_window = win
        win.title("Color values")
        win.transient(self.popup)
        win.attributes("-topmost", True)
        win.resizable(True, True)
        win.configure(bg=UI_PANEL)
        win.protocol("WM_DELETE_WINDOW", lambda: (setattr(self, "numeric_window", None), win.destroy()))

        body = tk.Frame(win, bg=UI_PANEL, padx=14, pady=12)
        body.pack(fill="both", expand=True)
        body.grid_columnconfigure(0, minsize=52)
        for column in (1, 2, 3):
            body.grid_columnconfigure(column, weight=1, uniform="value_fields")
        body.grid_columnconfigure(4, minsize=72)
        tk.Label(
            body,
            text="Numeric color values",
            bg=UI_PANEL,
            fg=UI_TEXT,
            font=("Segoe UI Semibold", 10),
        ).grid(row=0, column=0, columnspan=5, sticky="w", pady=(0, 10))

        rgb = self._current_rgb()
        rgb8 = [int(round(clamp(c, 0.0, 1.0) * 255)) for c in rgb]
        hexv = rgb_to_hex(rgb)
        entry_opts = dict(
            bg=UI_PANEL_2,
            fg=UI_TEXT,
            insertbackground=UI_TEXT,
            relief="solid",
            bd=1,
            justify="center",
            width=8,
            font=("Consolas", 9),
        )

        model_vars = []
        if self.mode == "hsv":
            labels = ("H°", "S%", "V%")
            values = (f"{self.h:.1f}", f"{self.s * 100:.1f}", f"{self.v * 100:.1f}")
            model_name = "HSV"
        else:
            labels = ("L%", "C", "H°")
            values = (f"{self.L * 100:.2f}", f"{self.desired_C:.4f}", f"{self.H:.1f}")
            model_name = "OKLCH"

        tk.Label(body, text=model_name, bg=UI_PANEL, fg=UI_MUTED).grid(
            row=1, column=0, sticky="w", padx=(0, 8)
        )
        for col, (lab, value) in enumerate(zip(labels, values), start=1):
            frame = tk.Frame(body, bg=UI_PANEL)
            frame.grid(row=1, column=col, padx=3, sticky="ew")
            tk.Label(frame, text=lab, bg=UI_PANEL, fg=UI_MUTED, font=("Segoe UI", 7)).pack()
            var = tk.StringVar(value=value)
            model_vars.append(var)
            tk.Entry(frame, textvariable=var, **entry_opts).pack(fill="x")

        note = tk.StringVar(value="")

        def commit_current_model():
            try:
                vals = [float(v.get()) for v in model_vars]
                if self.mode == "hsv":
                    self.h = vals[0] % 360.0
                    self.s = clamp(vals[1] / 100.0, 0.0, 1.0)
                    self.v = clamp(vals[2] / 100.0, 0.0, 1.0)
                else:
                    self.L = clamp(vals[0] / 100.0, 0.0, 1.0)
                    self.desired_C = clamp(vals[1], 0.0, OKLCH_C_MAX)
                    self.H = vals[2] % 360.0
                    self.C = min(
                        self.desired_C,
                        max_chroma_for_lh(self.L, self.H),
                    )
                self.discard_pending_sync()
                self.update_visuals(force_heavy=True)
                self.pending_hue = True
                self.pending_sv = True
                self.flush_inject()
                self._prefetch_neighbor_discs()
                note.set("Applied")
            except Exception:
                note.set("Invalid numeric value")

        self._styled_button(body, "Apply", commit_current_model, width=6).grid(
            row=1, column=4, padx=(8, 0), sticky="s"
        )

        rgb_vars = [tk.StringVar(value=str(v)) for v in rgb8]
        tk.Label(body, text="RGB", bg=UI_PANEL, fg=UI_MUTED).grid(
            row=2, column=0, sticky="w", pady=(12, 0)
        )
        for col, (lab, var) in enumerate(zip(("R", "G", "B"), rgb_vars), start=1):
            frame = tk.Frame(body, bg=UI_PANEL)
            frame.grid(row=2, column=col, padx=3, pady=(12, 0), sticky="ew")
            tk.Label(frame, text=lab, bg=UI_PANEL, fg=UI_MUTED, font=("Segoe UI", 7)).pack()
            tk.Entry(frame, textvariable=var, **entry_opts).pack(fill="x")

        def commit_rgb():
            try:
                vals = [int(float(v.get())) for v in rgb_vars]
                vals = [int(clamp(v, 0, 255)) for v in vals]
                rgbf = tuple(v / 255.0 for v in vals)
                self._set_hsv_from_rgb(rgbf)
                self._set_oklch_from_rgb(rgbf)
                self.discard_pending_sync()
                self.update_visuals(force_heavy=True)
                self.pending_hue = True
                self.pending_sv = True
                self.flush_inject()
                note.set("Applied")
            except Exception:
                note.set("Invalid RGB value")

        self._styled_button(body, "Apply", commit_rgb, width=6).grid(
            row=2, column=4, padx=(8, 0), pady=(12, 0), sticky="s"
        )

        hex_var = tk.StringVar(value=hexv)
        tk.Label(body, text="HEX", bg=UI_PANEL, fg=UI_MUTED).grid(
            row=3, column=0, sticky="w", pady=(12, 0)
        )
        tk.Entry(body, textvariable=hex_var, width=12, **{
            k: v for k, v in entry_opts.items() if k != "width"
        }).grid(row=3, column=1, columnspan=3, sticky="ew", pady=(12, 0), padx=3)

        def commit_hex():
            try:
                text = hex_var.get().strip().lstrip("#")
                if len(text) != 6:
                    raise ValueError
                vals = tuple(int(text[i:i+2], 16) for i in (0, 2, 4))
                rgbf = tuple(v / 255.0 for v in vals)
                self._set_hsv_from_rgb(rgbf)
                self._set_oklch_from_rgb(rgbf)
                self.discard_pending_sync()
                self.update_visuals(force_heavy=True)
                self.pending_hue = True
                self.pending_sv = True
                self.flush_inject()
                note.set("Applied")
            except Exception:
                note.set("Use a 6-digit hex color")

        self._styled_button(body, "Apply", commit_hex, width=6).grid(
            row=3, column=4, padx=(8, 0), pady=(12, 0)
        )
        tk.Label(body, textvariable=note, bg=UI_PANEL, fg=UI_WARN).grid(
            row=4, column=0, columnspan=5, sticky="w", pady=(10, 0)
        )

        win.update_idletasks()
        try:
            requested_width = win.winfo_reqwidth()
            requested_height = win.winfo_reqheight()
            win.minsize(requested_width, requested_height)
            x = self.popup.winfo_x() + self.popup.winfo_width() + 8
            y = self.popup.winfo_y() + self._sc(HEADER_H + MODEL_BAR_H)
            sw = win.winfo_screenwidth()
            if x + requested_width > sw:
                x = max(0, self.popup.winfo_x() - requested_width - 8)
            win.geometry(
                f"{requested_width}x{requested_height}+{x}+{max(0, y)}"
            )
        except Exception:
            pass

    def _styled_button(self, parent, text, command, width=None):
        return tk.Button(
            parent,
            text=text,
            command=command,
            width=width,
            bg=UI_ACTIVE,
            fg=UI_TEXT,
            activebackground=UI_HOVER,
            activeforeground=UI_TEXT,
            relief="flat",
            bd=0,
            padx=10,
            pady=5,
            font=("Segoe UI", 9),
            cursor="hand2",
        )

    def open_settings(self):
        if self.settings_window and self.settings_window.winfo_exists():
            self.settings_window.deiconify()
            self.settings_window.lift()
            return

        win = tk.Toplevel(self.root)
        self.settings_window = win
        win.title(f"CSP Color Picker Settings (v{APP_VERSION})")
        win.transient(self.popup)
        win.attributes("-topmost", True)
        win.resizable(True, True)
        win.configure(bg=UI_PANEL)
        win.protocol("WM_DELETE_WINDOW", win.destroy)

        body = tk.Frame(win, bg=UI_PANEL, padx=18, pady=16)
        body.pack(fill="both", expand=True)
        body.grid_columnconfigure(0, minsize=135)
        body.grid_columnconfigure(1, weight=1)
        body.grid_columnconfigure(2, minsize=48)
        body.grid_rowconfigure(11, weight=1)

        tk.Label(
            body,
            text="Color picker settings",
            bg=UI_PANEL,
            fg=UI_TEXT,
            font=("Segoe UI Semibold", 12),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 14))

        tk.Label(body, text="Popup position", bg=UI_PANEL, fg=UI_TEXT).grid(
            row=1, column=0, sticky="w", pady=6
        )
        spawn_var = tk.StringVar(value=self.settings["spawn_mode"])
        spawn_frame = tk.Frame(body, bg=UI_PANEL)
        spawn_frame.grid(row=1, column=1, columnspan=2, sticky="ew")
        for value, label in (("cursor", "Near cursor"), ("remembered", "Remembered")):
            tk.Radiobutton(
                spawn_frame,
                text=label,
                variable=spawn_var,
                value=value,
                bg=UI_PANEL,
                fg=UI_TEXT,
                activebackground=UI_PANEL,
                activeforeground=UI_TEXT,
                selectcolor=UI_ACTIVE,
                highlightthickness=0,
            ).pack(side="left", padx=(0, 10))

        tk.Label(body, text="Opacity", bg=UI_PANEL, fg=UI_TEXT).grid(
            row=2, column=0, sticky="w", pady=6
        )
        opacity_var = tk.DoubleVar(value=float(self.settings["opacity"]))
        tk.Scale(
            body,
            from_=0.65,
            to=1.0,
            resolution=0.05,
            orient="horizontal",
            variable=opacity_var,
            length=230,
            bg=UI_PANEL,
            fg=UI_TEXT,
            troughcolor=UI_PANEL_2,
            activebackground=UI_ACCENT,
            highlightthickness=0,
        ).grid(row=2, column=1, columnspan=2, sticky="ew", pady=6)

        tk.Label(body, text="UI size", bg=UI_PANEL, fg=UI_TEXT).grid(
            row=3, column=0, sticky="w", pady=6
        )
        scale_var = tk.DoubleVar(value=float(self.ui_scale))
        tk.Scale(
            body,
            from_=MIN_UI_SCALE,
            to=MAX_UI_SCALE,
            resolution=0.05,
            orient="horizontal",
            variable=scale_var,
            length=230,
            bg=UI_PANEL,
            fg=UI_TEXT,
            troughcolor=UI_PANEL_2,
            activebackground=UI_ACCENT,
            highlightthickness=0,
            label="90%  ↔  220%",
        ).grid(row=3, column=1, columnspan=2, sticky="ew", pady=6)

        tk.Label(body, text="CSP integration", bg=UI_PANEL, fg=UI_TEXT).grid(
            row=4, column=0, sticky="w", pady=6
        )
        integration_var = tk.StringVar(value=self.settings["integration_mode"])
        integration_frame = tk.Frame(body, bg=UI_PANEL)
        integration_frame.grid(row=4, column=1, columnspan=2, sticky="ew")
        for value, label in (
            (INTEGRATION_AUTO, "Auto"),
            (INTEGRATION_DIRECT, "Direct"),
            (INTEGRATION_LEGACY, "Legacy CV"),
        ):
            tk.Radiobutton(
                integration_frame,
                text=label,
                variable=integration_var,
                value=value,
                bg=UI_PANEL,
                fg=UI_TEXT,
                activebackground=UI_PANEL,
                activeforeground=UI_TEXT,
                selectcolor=UI_ACTIVE,
                highlightthickness=0,
            ).pack(side="left", padx=(0, 10))

        self.integration_status_var = tk.StringVar(
            value=self.direct_backend.diagnostic
        )
        integration_status = tk.Label(
            body,
            textvariable=self.integration_status_var,
            bg=UI_PANEL,
            fg=UI_MUTED,
            justify="left",
            anchor="w",
            wraplength=390,
        )
        integration_status.grid(
            row=5,
            column=0,
            columnspan=3,
            sticky="ew",
            pady=(0, 6),
        )

        verify_var = tk.BooleanVar(value=bool(self.settings.get("verify_on_open", True)))
        tk.Checkbutton(
            body,
            text="Verify cached CSP wheel when opening the picker",
            variable=verify_var,
            bg=UI_PANEL,
            fg=UI_TEXT,
            selectcolor=UI_ACTIVE,
            activebackground=UI_PANEL,
            activeforeground=UI_TEXT,
            highlightthickness=0,
        ).grid(row=6, column=0, columnspan=3, sticky="w", pady=(10, 5))

        startup_var = tk.BooleanVar(value=bool(self.settings.get("start_with_windows", False)))
        tk.Checkbutton(
            body,
            text="Start with Windows",
            variable=startup_var,
            bg=UI_PANEL,
            fg=UI_TEXT,
            selectcolor=UI_ACTIVE,
            activebackground=UI_PANEL,
            activeforeground=UI_TEXT,
            highlightthickness=0,
        ).grid(row=7, column=0, columnspan=3, sticky="w", pady=5)

        tk.Label(
            body,
            text="Global hotkeys",
            bg=UI_PANEL,
            fg=UI_MUTED,
            font=("Segoe UI Semibold", 9),
        ).grid(row=8, column=0, columnspan=3, sticky="w", pady=(14, 7))

        hotkey_specs = [
            ("Open / close", "picker_hotkey_key"),
            ("Re-detect", "detect_hotkey_key"),
        ]
        hotkey_vars = {}
        for row_offset, (label, key_name) in enumerate(hotkey_specs, start=9):
            tk.Label(body, text=label, bg=UI_PANEL, fg=UI_TEXT).grid(
                row=row_offset, column=0, sticky="w", pady=4
            )
            tk.Label(
                body,
                text="Ctrl+Alt+Shift+",
                bg=UI_PANEL,
                fg=UI_MUTED,
            ).grid(row=row_offset, column=1, sticky="e")
            var = tk.StringVar(value=self.settings[key_name])
            hotkey_vars[key_name] = var
            tk.Entry(
                body,
                textvariable=var,
                width=4,
                justify="center",
                bg=UI_PANEL_2,
                fg=UI_TEXT,
                insertbackground=UI_TEXT,
                relief="solid",
                bd=1,
            ).grid(row=row_offset, column=2, sticky="w")

        note_var = tk.StringVar(value="")
        note_label = tk.Label(
            body,
            textvariable=note_var,
            bg=UI_PANEL,
            fg=UI_WARN,
            justify="left",
            wraplength=390,
        )
        note_label.grid(
            row=11,
            column=0,
            columnspan=3,
            sticky="new",
            pady=(12, 0),
        )

        def resize_note(event):
            wraplength = max(220, int(event.width) - 36)
            note_label.configure(wraplength=wraplength)
            integration_status.configure(wraplength=wraplength)

        body.bind("<Configure>", resize_note)

        buttons = tk.Frame(body, bg=UI_PANEL)
        buttons.grid(row=12, column=0, columnspan=3, sticky="e", pady=(16, 0))

        def save_settings():
            new_keys = {}
            for key_name, var in hotkey_vars.items():
                value = var.get().strip().upper()
                if len(value) != 1 or not value.isalnum():
                    note_var.set("Each hotkey must end in one letter or number.")
                    return
                new_keys[key_name] = value

            old_keys = tuple(
                self.settings[name]
                for name in (
                    "picker_hotkey_key",
                    "detect_hotkey_key",
                )
            )

            old_integration_mode = self.settings["integration_mode"]
            self.settings["spawn_mode"] = spawn_var.get()
            self.settings["opacity"] = float(opacity_var.get())
            self.settings["verify_on_open"] = bool(verify_var.get())
            self.settings["start_with_windows"] = bool(startup_var.get())
            self.settings["integration_mode"] = integration_var.get()
            self.settings.update(new_keys)
            self.settings["ui_scale"] = clamp(
                float(scale_var.get()), MIN_UI_SCALE, MAX_UI_SCALE
            )

            self.cfg["settings"] = dict(self.settings)
            save_config(self.cfg)
            self.apply_popup_opacity()
            self.set_ui_scale(self.settings["ui_scale"], persist=False)
            if self.settings["integration_mode"] != old_integration_mode:
                self.direct_backend.reset()
                self.direct_linked = False

            try:
                set_start_with_windows(self.settings["start_with_windows"])
            except Exception as exc:
                note_var.set(f"Saved, but Windows startup setting failed: {exc}")
                return

            new_key_tuple = tuple(
                self.settings[name]
                for name in (
                    "picker_hotkey_key",
                    "detect_hotkey_key",
                )
            )
            if new_key_tuple != old_keys:
                note_var.set("Saved. Restart once for new global hotkeys to take effect.")
            else:
                note_var.set("Saved.")

        self._styled_button(buttons, "Save", save_settings).pack(side="right")
        self._styled_button(buttons, "Close", win.destroy).pack(side="right", padx=(0, 8))

        win.update_idletasks()
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        requested_width = win.winfo_reqwidth()
        requested_height = win.winfo_reqheight()
        win.minsize(requested_width, requested_height)
        win.geometry(
            f"{requested_width}x{requested_height}"
            f"+{max(20, sw // 2 - requested_width // 2)}"
            f"+{max(20, sh // 2 - requested_height // 2)}"
        )

    # ---------- picker drawing ----------

    def _current_rgb(self):
        """Return the exact encoded sRGB color currently represented by the UI."""
        if self.mode == "hsv":
            return colorsys.hsv_to_rgb(
                self.h / 360.0,
                clamp(self.s, 0.0, 1.0),
                clamp(self.v, 0.0, 1.0),
            )

        rgb, effective_c = oklch_to_srgb_gamut_mapped(
            self.L,
            self.C,
            self.H,
        )
        self.C = effective_c
        return rgb

    def _set_hsv_from_rgb(self, rgb):
        hh, ss, vv = colorsys.rgb_to_hsv(*rgb)
        if ss > 0.0015:
            self.h = (hh * 360.0) % 360.0
        self.s = clamp(ss, 0.0, 1.0)
        self.v = clamp(vv, 0.0, 1.0)

    def _set_oklch_from_rgb(self, rgb):
        L, C, H = srgb_to_oklch(rgb, previous_hue=self.H)
        self.L = clamp(L, 0.0, 1.0)
        self.C = clamp(C, 0.0, OKLCH_C_MAX)
        self.desired_C = self.C
        self.H = H % 360.0

    def _update_mode_button_visuals(self):
        self.hsv_mode_label.configure(
            fg=UI_TEXT if self.mode == "hsv" else UI_MUTED,
            bg=UI_ACTIVE if self.mode == "hsv" else UI_PANEL_3,
        )
        self.oklch_mode_label.configure(
            fg=UI_TEXT if self.mode == "oklch" else UI_MUTED,
            bg=UI_ACTIVE if self.mode == "oklch" else UI_PANEL_3,
        )

    def switch_mode(self, mode):
        mode = str(mode).lower()
        if mode not in ("hsv", "oklch") or mode == self.mode:
            return

        # Finish any native CSP write before changing which model owns state.
        if self.inject_pending or self.pending_hue or self.pending_sv:
            self.flush_inject()

        rgb = self._current_rgb()
        if mode == "hsv":
            self._set_hsv_from_rgb(rgb)
        else:
            self._set_oklch_from_rgb(rgb)

        self.mode = mode
        if self.numeric_window and self.numeric_window.winfo_exists():
            self.numeric_window.destroy()
            self.numeric_window = None
        self.active = None
        self.pending_hue = False
        self.pending_sv = False
        self.discard_pending_sync()

        # Force the canvas to swap raster families even if the numerical values
        # happen to equal the previous cache keys.
        self._last_disc_L = None
        self._last_gradient_H = None
        self._last_gradient_C = None
        self._last_hsv_disc_value_key = None
        self._last_hsv_gradient_h = None
        self._last_hsv_gradient_s = None

        self.cfg["picker_mode"] = self.mode
        save_config(self.cfg)
        self.update_visuals(force_heavy=True)
        if self.mode == "oklch":
            self.root.after(40, self._prefetch_neighbor_discs)

    def _schedule_heavy_refresh(self):
        if self._heavy_refresh_after_id is not None:
            return

        self._heavy_refresh_after_id = self.root.after(
            int(HEAVY_RENDER_INTERVAL * 1000) + 2,
            self._run_deferred_heavy_refresh,
        )

    def _run_deferred_heavy_refresh(self):
        self._heavy_refresh_after_id = None
        if self.picker_visible():
            self.update_visuals(force_heavy=True)

    def _gamut_limits_for_L(self, L):
        """Return cached max-sRGB chroma for 360 integer hues at this L bucket."""
        l_key = int(round(clamp(L, 0.0, 1.0) * DISC_L_STEPS))
        with self._gamut_ring_cache_lock:
            cached = self._gamut_ring_cache.get(l_key)
            if cached is not None:
                self._gamut_ring_cache.move_to_end(l_key)
                return cached

        render_L = l_key / DISC_L_STEPS
        hues = np.arange(GAMUT_RING_HUES, dtype=np.float64)
        hr = np.radians(hues)
        ca = np.cos(hr)
        cb = np.sin(hr)
        low = np.zeros(GAMUT_RING_HUES, dtype=np.float64)
        high = np.full(GAMUT_RING_HUES, OKLCH_C_MAX, dtype=np.float64)

        # Nine vectorized iterations are more than enough for interactive UI.
        for _ in range(9):
            mid = (low + high) * 0.5
            linear = _oklab_to_linear_rgb_np(
                render_L,
                mid * ca,
                mid * cb,
            )
            good = (
                np.all(linear >= -1e-7, axis=-1)
                & np.all(linear <= 1.0 + 1e-7, axis=-1)
            )
            low = np.where(good, mid, low)
            high = np.where(good, high, mid)

        with self._gamut_ring_cache_lock:
            self._gamut_ring_cache[l_key] = low
            self._gamut_ring_cache.move_to_end(l_key)
            while len(self._gamut_ring_cache) > GAMUT_RING_CACHE_SIZE:
                self._gamut_ring_cache.popitem(last=False)
        return low

    def _fast_max_chroma(self, L, H):
        """Cheap interpolated gamut limit used while dragging."""
        ring = self._gamut_limits_for_L(L)
        hue = float(H) % 360.0
        h0 = int(math.floor(hue)) % GAMUT_RING_HUES
        h1 = (h0 + 1) % GAMUT_RING_HUES
        t = hue - math.floor(hue)
        value = float(ring[h0] * (1.0 - t) + ring[h1] * t)
        # Tiny inward bias keeps the approximate drag color safely inside sRGB,
        # avoiding a fallback scalar gamut solve in the common path.
        return max(0.0, value - 0.0025)

    def _build_hc_disc_for_key(self, l_key):
        l_key = int(clamp(l_key, 0, DISC_L_STEPS))
        render_L = np.float32(l_key / DISC_L_STEPS)

        ll = render_L + self._disc_l_offset
        mm = render_L + self._disc_m_offset
        ss = render_L + self._disc_s_offset
        ll = ll * ll * ll
        mm = mm * mm * mm
        ss = ss * ss * ss

        red = 4.0767416621 * ll - 3.3077115913 * mm + 0.2309699292 * ss
        green = -1.2684380046 * ll + 2.6097574011 * mm - 0.3413193965 * ss
        blue = -0.0041960863 * ll - 0.7034186147 * mm + 1.7076147010 * ss

        gamut = (
            self._disc_inside
            & (red >= -1e-7)
            & (red <= 1.0 + 1e-7)
            & (green >= -1e-7)
            & (green <= 1.0 + 1e-7)
            & (blue >= -1e-7)
            & (blue <= 1.0 + 1e-7)
        )

        out = np.zeros((DISC_SIZE, DISC_SIZE, 4), dtype=np.uint8)
        out[self._disc_inside, :3] = np.array((29, 32, 38), dtype=np.uint8)
        out[self._disc_inside, 3] = 255

        lut = self._linear_to_srgb8_lut
        lut_scale = len(lut) - 1
        out[gamut, 0] = lut[
            (np.clip(red[gamut], 0.0, 1.0) * lut_scale + 0.5).astype(np.uint16)
        ]
        out[gamut, 1] = lut[
            (np.clip(green[gamut], 0.0, 1.0) * lut_scale + 0.5).astype(np.uint16)
        ]
        out[gamut, 2] = lut[
            (np.clip(blue[gamut], 0.0, 1.0) * lut_scale + 0.5).astype(np.uint16)
        ]
        out[gamut, 3] = 255
        out[self._disc_edge, 3] = np.rint(
            self._disc_edge_alpha * 255
        ).astype(np.uint8)
        return Image.fromarray(out, mode="RGBA")

    def _prefetch_neighbor_discs(self):
        """Render nearby OKLCH L buckets off the Tk thread while idle."""
        if self.mode != "oklch":
            return
        center = int(round(clamp(self.L, 0.0, 1.0) * DISC_L_STEPS))
        token = self._prefetch_token = self._prefetch_token + 1
        keys = [
            k for d in (1, -1, 2, -2)
            for k in (center + d,)
            if 0 <= k <= DISC_L_STEPS
        ]

        def worker():
            for key in keys:
                if token != self._prefetch_token:
                    return
                with self._disc_cache_lock:
                    if key in self._disc_cache:
                        continue
                image = self._build_hc_disc_for_key(key)
                with self._disc_cache_lock:
                    self._disc_cache[key] = image
                    self._disc_cache.move_to_end(key)
                    while len(self._disc_cache) > DISC_CACHE_SIZE:
                        self._disc_cache.popitem(last=False)
                # Warm the matching gamut-limit ring too.
                self._gamut_limits_for_L(key / DISC_L_STEPS)

        threading.Thread(target=worker, daemon=True).start()

    def make_hs_disc(self, value=None):
        """Return the HSV H/S disc darkened to the requested Value."""
        if self._hsv_disc_image is None:
            sat = self._disc_sat
            hue_deg = (self._disc_screen_angle - 180.0) % 360.0
            h6 = (hue_deg / 60.0) % 6.0
            sector = np.floor(h6).astype(np.int8)
            f = h6 - sector
            one = np.ones_like(sat)
            p = one - sat
            q = one - sat * f
            t = one - sat * (1.0 - f)

            r = np.select(
                [sector == 0, sector == 1, sector == 2, sector == 3, sector == 4],
                [one, q, p, p, t],
                default=one,
            )
            g = np.select(
                [sector == 0, sector == 1, sector == 2, sector == 3, sector == 4],
                [t, one, one, q, p],
                default=p,
            )
            b = np.select(
                [sector == 0, sector == 1, sector == 2, sector == 3, sector == 4],
                [p, p, t, one, one],
                default=q,
            )

            out = np.zeros((DISC_SIZE, DISC_SIZE, 4), dtype=np.uint8)
            rgb8 = np.rint(
                np.stack((r, g, b), axis=-1) * 255.0
            ).astype(np.uint8)
            out[self._disc_inside, :3] = rgb8[self._disc_inside]
            out[self._disc_inside, 3] = 255
            out[self._disc_edge, 3] = np.rint(
                self._disc_edge_alpha * 255
            ).astype(np.uint8)
            self._hsv_disc_image = Image.fromarray(out, mode="RGBA")

        value_key = int(round(clamp(
            self.v if value is None else value,
            0.0,
            1.0,
        ) * 255.0))
        if value_key >= 255:
            return self._hsv_disc_image

        cached = self._hsv_disc_value_cache.get(value_key)
        if cached is not None:
            self._hsv_disc_value_cache.move_to_end(value_key)
            return cached

        lut = [int(round(channel * value_key / 255.0)) for channel in range(256)]
        red, green, blue, alpha = self._hsv_disc_image.split()
        image = Image.merge(
            "RGBA",
            (red.point(lut), green.point(lut), blue.point(lut), alpha),
        )
        self._hsv_disc_value_cache[value_key] = image
        self._hsv_disc_value_cache.move_to_end(value_key)
        while len(self._hsv_disc_value_cache) > 16:
            self._hsv_disc_value_cache.popitem(last=False)
        return image

    def _request_hsv_disc_render(self, value_key, resample):
        """Queue only the newest HSV Value-disc frame for background scaling."""
        value_key = int(clamp(value_key, 0, 255))
        side = max(1, self._sc(DISC_SIZE))

        with self._hsv_disc_render_lock:
            self._hsv_disc_render_request = (value_key, side, resample)
            if self._hsv_disc_render_running:
                return
            self._hsv_disc_render_running = True

        threading.Thread(
            target=self._hsv_disc_render_worker,
            daemon=True,
        ).start()

    def _hsv_disc_render_worker(self):
        while True:
            with self._hsv_disc_render_lock:
                request = self._hsv_disc_render_request
                self._hsv_disc_render_request = None
                if request is None:
                    self._hsv_disc_render_running = False
                    return

            value_key, side, resample = request
            try:
                disc = self.make_hs_disc(value_key / 255.0)
                if disc.size == (side, side):
                    display_disc = disc
                else:
                    display_disc = disc.resize((side, side), resample)
            except Exception:
                continue

            try:
                self.root.after(
                    0,
                    lambda key=value_key, size=side, image=display_disc:
                        self._apply_hsv_disc_render(key, size, image),
                )
            except Exception:
                return

    def _apply_hsv_disc_render(self, value_key, side, display_disc):
        if (
            not self.popup_open
            or self.mode != "hsv"
            or side != max(1, self._sc(DISC_SIZE))
        ):
            return

        current_key = int(round(clamp(self.v, 0.0, 1.0) * 255.0))
        if self.active != "slider" and value_key != current_key:
            return

        try:
            self._hsv_disc_tk = ImageTk.PhotoImage(display_disc)
            self.canvas.itemconfigure(self.disc_id, image=self._hsv_disc_tk)
            self._last_hsv_disc_value_key = value_key
            self._last_hsv_disc_render_time = time.perf_counter()
        except Exception:
            pass

    def make_hsv_value_gradient(self):
        rgb = np.array(
            colorsys.hsv_to_rgb(self.h / 360.0, self.s, 1.0),
            dtype=np.float32,
        )
        values = np.linspace(
            1.0,
            0.0,
            VALUE_H,
            dtype=np.float32,
        )[:, None, None]
        row_rgb = np.clip(
            values * rgb[None, None, :] * 255.0,
            0.0,
            255.0,
        ).astype(np.uint8)
        arr = np.repeat(row_rgb, VALUE_W, axis=1)
        return Image.fromarray(arr, mode="RGB")

    def make_hc_disc(self, l_key=None):
        """Return a cached OKLCH H/C disc for one 0.5%-L bucket."""
        if l_key is None:
            l_key = int(round(clamp(self.L, 0.0, 1.0) * DISC_L_STEPS))
        l_key = int(clamp(l_key, 0, DISC_L_STEPS))
        with self._disc_cache_lock:
            cached = self._disc_cache.get(l_key)
            if cached is not None:
                self._disc_cache.move_to_end(l_key)
                return cached

        image = self._build_hc_disc_for_key(l_key)
        with self._disc_cache_lock:
            # A prefetch worker may have completed the same bucket meanwhile.
            cached = self._disc_cache.get(l_key)
            if cached is not None:
                self._disc_cache.move_to_end(l_key)
                return cached
            self._disc_cache[l_key] = image
            self._disc_cache.move_to_end(l_key)
            while len(self._disc_cache) > DISC_CACHE_SIZE:
                self._disc_cache.popitem(last=False)
        return image

    def _cached_hc_disc(self, l_key):
        """Return a cached raw disc without ever building on Tk's thread."""
        with self._disc_cache_lock:
            cached = self._disc_cache.get(int(l_key))
            if cached is not None:
                self._disc_cache.move_to_end(int(l_key))
            return cached

    def _request_hc_disc_render(self, l_key, resample):
        """
        Coalesce OKLCH disc requests into one background renderer.

        A new pointer event replaces any waiting request instead of creating a
        backlog. The in-progress frame may still be displayed during a slider
        gesture, which gives a smooth, bounded-latency preview while the final
        exact bucket is always requested on mouse-up.
        """
        l_key = int(clamp(l_key, 0, DISC_L_STEPS))
        side = max(1, self._sc(DISC_SIZE))

        with self._disc_render_lock:
            self._disc_render_request = (l_key, side, resample)
            if self._disc_render_running:
                return
            self._disc_render_running = True

        threading.Thread(
            target=self._hc_disc_render_worker,
            daemon=True,
        ).start()

    def _hc_disc_render_worker(self):
        while True:
            with self._disc_render_lock:
                request = self._disc_render_request
                self._disc_render_request = None
                if request is None:
                    self._disc_render_running = False
                    return

            l_key, side, resample = request
            try:
                disc = self.make_hc_disc(l_key)
                if disc.size == (side, side):
                    display_disc = disc
                else:
                    display_disc = disc.resize((side, side), resample)
            except Exception:
                continue

            try:
                self.root.after(
                    0,
                    lambda key=l_key, size=side, image=display_disc:
                        self._apply_hc_disc_render(key, size, image),
                )
            except Exception:
                return

    def _apply_hc_disc_render(self, l_key, side, display_disc):
        """Upload one completed worker image to Tk if it is still relevant."""
        if (
            not self.popup_open
            or self.mode != "oklch"
            or side != max(1, self._sc(DISC_SIZE))
        ):
            return

        current_key = int(round(clamp(self.L, 0.0, 1.0) * DISC_L_STEPS))
        if self.active != "slider" and l_key != current_key:
            return

        try:
            self.disc_tk = ImageTk.PhotoImage(display_disc)
            self.canvas.itemconfigure(self.disc_id, image=self.disc_tk)
            self._last_disc_L = l_key / DISC_L_STEPS
            self._last_disc_render_time = time.perf_counter()
        except Exception:
            pass

    def make_lightness_gradient(self):
        """
        L slider for current H/C.

        Vectorized gamut mapping across the entire slider. Eight binary-search
        iterations are sufficient for an 8-bit display and cut raster cost.
        """
        Ls = self._slider_Ls

        hr = math.radians(self.H)
        ca = math.cos(hr)
        cb = math.sin(hr)

        low = np.zeros_like(Ls)
        high = np.full_like(
            Ls,
            min(self.desired_C, OKLCH_C_MAX),
        )

        for _ in range(8):
            mid = (low + high) * 0.5
            linear = _oklab_to_linear_rgb_np(
                Ls,
                mid * ca,
                mid * cb,
            )
            good = (
                np.all(linear >= -1e-7, axis=-1)
                & np.all(linear <= 1.0 + 1e-7, axis=-1)
            )
            low = np.where(good, mid, low)
            high = np.where(good, high, mid)

        linear = _oklab_to_linear_rgb_np(
            Ls,
            low * ca,
            low * cb,
        )
        srgb = np.clip(
            _linear_rgb_to_srgb_np(linear),
            0.0,
            1.0,
        )
        rgb8 = np.rint(srgb * 255.0).astype(np.uint8)

        arr = np.repeat(
            rgb8[:, None, :],
            VALUE_W,
            axis=1,
        )
        return Image.fromarray(arr, mode="RGB")

    def update_visuals(self, force_heavy=False):
        now = time.perf_counter()
        scale_dirty = bool(self._display_scale_dirty)

        # Image anchors and slider border are always expressed in scaled display
        # coordinates; color math remains in the original logical 336x252 space.
        self.canvas.coords(self.disc_id, self._sc(DISC_X), self._sc(DISC_Y))
        self.canvas.coords(self.value_id, self._sc(VALUE_X), self._sc(VALUE_Y))
        self.canvas.coords(
            self.value_border,
            self._sc(VALUE_X - 1),
            self._sc(VALUE_Y - 1),
            self._sc(VALUE_X + VALUE_W),
            self._sc(VALUE_Y + VALUE_H),
        )
        self.canvas.itemconfigure(
            self.value_border,
            width=max(1, self._sc(1)),
        )

        if self.mode == "hsv":
            value_key = int(round(clamp(self.v, 0.0, 1.0) * 255.0))
            disc_changed = (
                scale_dirty
                or self._hsv_disc_tk is None
                or value_key != self._last_hsv_disc_value_key
            )
            disc_due = (
                force_heavy
                or scale_dirty
                or (now - self._last_hsv_disc_render_time)
                >= HEAVY_RENDER_INTERVAL
            )
            if disc_changed and disc_due and self.popup_open:
                self._request_hsv_disc_render(
                    value_key,
                    Image.Resampling.BILINEAR
                    if self._resize_drag_origin is not None or self.active is not None
                    else Image.Resampling.LANCZOS,
                )
            elif disc_changed and disc_due:
                disc = self.make_hs_disc(self.v)
                display_disc = self._scaled_image(
                    disc,
                    DISC_SIZE,
                    DISC_SIZE,
                    Image.Resampling.LANCZOS,
                )
                self._hsv_disc_tk = ImageTk.PhotoImage(display_disc)
                self._last_hsv_disc_value_key = value_key
                self._last_hsv_disc_render_time = now
            elif disc_changed:
                self._schedule_heavy_refresh()
            if self._hsv_disc_tk is not None:
                self.canvas.itemconfigure(self.disc_id, image=self._hsv_disc_tk)

            gradient_changed = (
                scale_dirty
                or self._last_hsv_gradient_h is None
                or abs(
                    ((self.h - self._last_hsv_gradient_h + 180.0) % 360.0)
                    - 180.0
                ) >= 0.15
                or self._last_hsv_gradient_s is None
                or abs(self.s - self._last_hsv_gradient_s) >= 0.002
            )
            if gradient_changed:
                gradient = self.make_hsv_value_gradient()
                gradient = self._scaled_image(
                    gradient,
                    VALUE_W,
                    VALUE_H,
                    Image.Resampling.BILINEAR,
                )
                self.value_tk = ImageTk.PhotoImage(gradient)
                self.canvas.itemconfigure(self.value_id, image=self.value_tk)
                self._last_hsv_gradient_h = self.h
                self._last_hsv_gradient_s = self.s

            theta = math.radians((self.h + 180.0) % 360.0)
            rr = self.s * (DISC_R - 1)
            slider_value = self.v
            rgb = colorsys.hsv_to_rgb(self.h / 360.0, self.s, self.v)

        else:
            l_key = int(round(clamp(self.L, 0.0, 1.0) * DISC_L_STEPS))
            disc_changed = (
                scale_dirty
                or self._last_disc_L is None
                or abs(self.L - self._last_disc_L) >= 0.0025
            )
            disc_due = (
                force_heavy
                or scale_dirty
                or (now - self._last_disc_render_time) >= HEAVY_RENDER_INTERVAL
            )
            if disc_changed and self.popup_open and self.active == "slider":
                self._request_hc_disc_render(
                    l_key,
                    Image.Resampling.BILINEAR,
                )
            elif disc_changed and disc_due:
                disc = self._cached_hc_disc(l_key)
                if disc is None and self.popup_open:
                    self._request_hc_disc_render(
                        l_key,
                        Image.Resampling.LANCZOS,
                    )
                    disc = None
                elif disc is None:
                    disc = self.make_hc_disc(l_key)

                if disc is not None:
                    display_disc = self._scaled_image(
                        disc,
                        DISC_SIZE,
                        DISC_SIZE,
                        Image.Resampling.BILINEAR
                        if self._resize_drag_origin
                        else Image.Resampling.LANCZOS,
                    )
                    self.disc_tk = ImageTk.PhotoImage(display_disc)
                    self.canvas.itemconfigure(self.disc_id, image=self.disc_tk)
                    self._last_disc_L = self.L
                    self._last_disc_render_time = now
            elif disc_changed:
                self._schedule_heavy_refresh()

            gradient_changed = (
                scale_dirty
                or self._last_gradient_H is None
                or abs(
                    ((self.H - self._last_gradient_H + 180.0) % 360.0)
                    - 180.0
                ) >= 0.25
                or self._last_gradient_C is None
                or abs(self.desired_C - self._last_gradient_C) >= 0.0015
            )
            gradient_due = (
                force_heavy
                or scale_dirty
                or (now - self._last_gradient_render_time) >= HEAVY_RENDER_INTERVAL
            )
            if gradient_changed and gradient_due:
                gradient = self.make_lightness_gradient()
                gradient = self._scaled_image(
                    gradient,
                    VALUE_W,
                    VALUE_H,
                    Image.Resampling.BILINEAR,
                )
                self.value_tk = ImageTk.PhotoImage(gradient)
                self.canvas.itemconfigure(self.value_id, image=self.value_tk)
                self._last_gradient_H = self.H
                self._last_gradient_C = self.desired_C
                self._last_gradient_render_time = now
            elif gradient_changed:
                self._schedule_heavy_refresh()

            theta = math.radians((self.H + 180.0) % 360.0)
            rr = (self.C / OKLCH_C_MAX) * (DISC_R - 1)
            slider_value = self.L
            rgb, effective_c = oklch_to_srgb_gamut_mapped(
                self.L, self.C, self.H
            )
            self.C = effective_c

        # Cheap marker/common UI updates. Marker size and stroke scale with the
        # rest of the palette, which makes the enlarged picker genuinely easier
        # to target rather than merely surrounding a tiny control with padding.
        mx = self._sc(DISC_CX + math.cos(theta) * rr)
        my = self._sc(DISC_CY + math.sin(theta) * rr)
        mr = max(4, self._sc(5))
        shadow_extra = max(1, self._sc(1))
        self.canvas.coords(
            self.marker_shadow,
            mx - mr - shadow_extra,
            my - mr - shadow_extra,
            mx + mr + shadow_extra,
            my + mr + shadow_extra,
        )
        self.canvas.coords(
            self.marker,
            mx - mr,
            my - mr,
            mx + mr,
            my + mr,
        )
        self.canvas.itemconfigure(self.marker_shadow, width=max(2, self._sc(2)))
        self.canvas.itemconfigure(self.marker, width=max(1, self._sc(1.5)))

        sy = self._sc(VALUE_Y + (1.0 - slider_value) * VALUE_H)
        self.canvas.coords(
            self.v_marker_shadow,
            self._sc(VALUE_X - 5),
            sy - self._sc(3),
            self._sc(VALUE_X + VALUE_W + 5),
            sy + self._sc(3),
        )
        self.canvas.coords(
            self.v_marker,
            self._sc(VALUE_X - 4),
            sy - self._sc(2),
            self._sc(VALUE_X + VALUE_W + 4),
            sy + self._sc(2),
        )
        self.canvas.itemconfigure(self.v_marker_shadow, width=max(2, self._sc(2)))
        self.canvas.itemconfigure(self.v_marker, width=max(1, self._sc(1.5)))

        hexv = rgb_to_hex(rgb)
        self.color_swatch.configure(bg=hexv)

        if (
            self.settings.get("integration_mode") != INTEGRATION_LEGACY
            and self.direct_linked
        ):
            self.link_text.set("● CSP direct")
            self.link_label.configure(fg=UI_GOOD)
        elif self.detecting:
            self.link_text.set("● detecting")
            self.link_label.configure(fg=UI_WARN)
        elif self.geom and not self.last_error:
            self.link_text.set("● CSP linked")
            self.link_label.configure(fg=UI_GOOD)
        else:
            self.link_text.set("● not linked")
            self.link_label.configure(fg=UI_BAD)

        self._update_mode_button_visuals()

        if self.mode == "hsv":
            self.gamut_text.set("")
            self.status_text.set(
                f"H {int(round(self.h)) % 360:3d}°   "
                f"S {int(round(self.s * 100)):3d}%   "
                f"V {int(round(self.v * 100)):3d}%"
            )
            self.help_text.set("Hue / Saturation   •   Value slider   •   MMB move")
        else:
            clipped = self.desired_C - self.C
            if clipped > 0.0015:
                if self.ui_scale < 1.20:
                    self.gamut_text.set("GAMUT")
                elif self.ui_scale < 1.45:
                    self.gamut_text.set(f"G {self.C:.3f}")
                else:
                    self.gamut_text.set(f"GAMUT {self.C:.3f}/{self.desired_C:.3f}")
            else:
                self.gamut_text.set("")
            self.status_text.set(
                f"L {self.L * 100:5.1f}%   "
                f"C {self.C:0.3f}   "
                f"H {int(round(self.H)) % 360:3d}°"
            )
            self.help_text.set("Hue / Chroma   •   Lightness slider   •   MMB move")

        self._display_scale_dirty = False

    def _poll_direct_results(self):
        """Apply native-worker results on Tk's thread and route Auto fallback."""
        try:
            while True:
                try:
                    result = self.direct_result_queue.get_nowait()
                except queue.Empty:
                    break

                if result.token != self.direct_request_serial:
                    continue
                if result.success:
                    self.direct_linked = True
                    if self.last_error and self.last_error.startswith("Direct: "):
                        self.last_error = None
                    self.sync_suppressed_until = (
                        time.perf_counter() + SELF_INJECT_SYNC_GUARD_SEC
                    )
                else:
                    self.direct_linked = False
                    if result.diagnostic != self.last_direct_diagnostic:
                        print(f"[CSP direct unavailable] {result.diagnostic}")
                    self.last_direct_diagnostic = result.diagnostic
                    integration_mode = self.settings.get(
                        "integration_mode",
                        INTEGRATION_AUTO,
                    )
                    if should_fallback_to_legacy(integration_mode, False):
                        hwnd = self._current_csp_hwnd()
                        if hwnd:
                            self._inject_legacy_rgb8(
                                hwnd,
                                result.rgb8,
                                send_hue=True,
                                token=result.token,
                            )
                    elif integration_mode == INTEGRATION_DIRECT:
                        self.last_error = f"Direct: {result.diagnostic}"
                try:
                    if self.settings_window and self.settings_window.winfo_exists():
                        self.integration_status_var.set(self.direct_backend.diagnostic)
                except Exception:
                    pass
                self.update_visuals()
        finally:
            self.root.after(SYNC_UI_MS, self._poll_direct_results)

    def _inject_legacy_rgb8(self, hwnd, rgb8, send_hue=True, token=None):
        """Apply an exact RGB request through the existing detected wheel path."""
        if token is not None and token != self.direct_request_serial:
            return False
        if not geometry_is_still_usable(hwnd, self.geom):
            self.pending_legacy_fallback = (token, tuple(rgb8))
            self.geom = None
            self.ensure_detected_async()
            return False

        rgb = tuple(clamp(channel / 255.0, 0.0, 1.0) for channel in rgb8)
        hsv_h, hsv_s, hsv_v = colorsys.rgb_to_hsv(*rgb)
        hx, hy = hue_point(self.geom, hsv_h * 360.0)
        if send_hue and hsv_s > 0.0015:
            post_client_click(hwnd, hx, hy)
        sx, sy = sv_point(self.geom, hsv_s, hsv_v)
        post_client_click(hwnd, sx, sy)

        self.last_injected_target_rgb8 = tuple(rgb8)
        self.last_injected_rgb8 = predict_csp_rgb8_after_hsv_clicks(
            self.geom,
            (hx, hy),
            (sx, sy),
            hsv_h * 360.0,
        )
        self.sync_applied_serial = self.sync_latest_serial
        self.sync_latest = None
        self.sync_suppressed_until = (
            time.perf_counter() + SELF_INJECT_SYNC_GUARD_SEC
        )
        self.last_error = None
        return True

    def ensure_detected_async(self):
        if self.detecting:
            return

        hwnd = find_csp_window()
        if not hwnd:
            self.geom = None
            self.last_error = "CSP not found"
            self.update_visuals()
            return

        if geometry_is_still_usable(hwnd, self.geom):
            return

        self.detecting = True
        self.last_error = None
        self.update_visuals()

        def worker():
            try:
                result = detect_color_wheel(hwnd)
                self.root.after(
                    0,
                    lambda r=result: self._detection_done(r, None),
                )
            except Exception as exc:
                self.root.after(
                    0,
                    lambda e=str(exc): self._detection_done(None, e),
                )

        threading.Thread(target=worker, daemon=True).start()

    def _detection_done(self, geom, error):
        self.detecting = False

        if geom:
            self.geom = geom
            self.csp_hwnd = find_csp_window()
            self.last_error = None
        else:
            self.geom = None
            self.csp_hwnd = None
            self.last_error = error
            if error:
                print(f"[CSP detection failed] {error}")

        self.update_visuals()

        if geom and self.picker_visible():
            self.sync_from_csp()

        fallback = self.pending_legacy_fallback
        self.pending_legacy_fallback = None
        if geom and fallback is not None:
            token, rgb8 = fallback
            if token is None or token == self.direct_request_serial:
                hwnd = self._current_csp_hwnd()
                if hwnd:
                    self._inject_legacy_rgb8(
                        hwnd,
                        rgb8,
                        send_hue=True,
                        token=token,
                    )

    def force_detect(self):
        self.geom = None
        self.ensure_detected_async()

    # ---------- CSP -> picker synchronization ----------

    def _current_csp_hwnd(self):
        hwnd = self.csp_hwnd
        if hwnd and win32gui.IsWindow(hwnd):
            return hwnd

        hwnd = find_csp_window()
        self.csp_hwnd = hwnd
        return hwnd

    def sync_worker_loop(self):
        """High-rate CSP foreground sampler; keep only the newest RGB sample."""
        while not self.sync_stop.is_set():
            if (
                not self.popup_open
                or self.geom is None
                or self.active is not None
                or self.window_drag_origin is not None
                or self.inject_pending
                or self.pending_hue
                or self.pending_sv
                or time.perf_counter() < self.sync_suppressed_until
            ):
                time.sleep(0.004)
                continue

            hwnd = self._current_csp_hwnd()
            if not hwnd:
                time.sleep(0.025)
                continue

            try:
                if not geometry_is_still_usable(hwnd, self.geom):
                    time.sleep(0.025)
                    continue
                rgb8 = fast_read_csp_foreground_rgb8(hwnd, self.geom)
            except Exception:
                rgb8 = None

            if rgb8 is not None:
                self.sync_latest = tuple(rgb8)
                self.sync_latest_serial += 1

            time.sleep(SYNC_SAMPLE_SEC)

    def apply_latest_sync_to_ui(self):
        """Apply at most one CSP RGB sample per UI frame in the active model."""
        try:
            if (
                self.popup_open
                and self.active is None
                and self.window_drag_origin is None
                and self.sync_latest is not None
                and self.sync_latest_serial != self.sync_applied_serial
                and time.perf_counter() >= self.sync_suppressed_until
            ):
                rgb8 = tuple(self.sync_latest)
                self.sync_applied_serial = self.sync_latest_serial

                echo_distances = []
                if self.last_injected_rgb8 is not None:
                    echo_distances.append(
                        _rgb_distance(rgb8, self.last_injected_rgb8)
                    )
                if self.last_injected_target_rgb8 is not None:
                    echo_distances.append(
                        _rgb_distance(rgb8, self.last_injected_target_rgb8)
                    )

                is_self_echo = (
                    echo_distances
                    and min(echo_distances) <= SELF_ECHO_RGB_DISTANCE
                )
                if is_self_echo:
                    return

                self.last_injected_rgb8 = None
                self.last_injected_target_rgb8 = None
                rgb = tuple(c / 255.0 for c in rgb8)

                if self.mode == "hsv":
                    hh, ss, vv = colorsys.rgb_to_hsv(*rgb)
                    new_h = self.h if ss <= 0.0015 else (hh * 360.0) % 360.0
                    changed = not (
                        abs(((new_h - self.h + 180.0) % 360.0) - 180.0) < 0.18
                        and abs(ss - self.s) < 0.0015
                        and abs(vv - self.v) < 0.0015
                    )
                    if changed:
                        self.h = new_h
                        self.s = clamp(ss, 0.0, 1.0)
                        self.v = clamp(vv, 0.0, 1.0)
                        self.update_visuals()
                else:
                    L, C, H = srgb_to_oklch(rgb, previous_hue=self.H)
                    changed = not (
                        abs(L - self.L) < 0.0012
                        and abs(C - self.C) < 0.0012
                        and abs(((H - self.H + 180.0) % 360.0) - 180.0) < 0.20
                    )
                    if changed:
                        self.L = clamp(L, 0.0, 1.0)
                        self.C = clamp(C, 0.0, OKLCH_C_MAX)
                        self.desired_C = self.C
                        self.H = H % 360.0
                        self.update_visuals()
        finally:
            self.root.after(SYNC_UI_MS, self.apply_latest_sync_to_ui)

    def sync_from_csp(self):
        """Queue one immediate exact RGB sample when the picker first appears."""
        if self.active is not None or self.window_drag_origin is not None:
            return
        if time.perf_counter() < self.sync_suppressed_until:
            return

        hwnd = self._current_csp_hwnd()
        if not hwnd or self.geom is None:
            return

        try:
            rgb8 = fast_read_csp_foreground_rgb8(hwnd, self.geom)
        except Exception:
            rgb8 = None

        if rgb8 is None:
            return
        self.sync_latest = tuple(rgb8)
        self.sync_latest_serial += 1

    def start_window_drag(self, event):
        self.window_drag_origin = (
            int(event.x_root),
            int(event.y_root),
            int(self.popup.winfo_x()),
            int(self.popup.winfo_y()),
        )

    def drag_window(self, event):
        if self.window_drag_origin is None:
            return

        start_x, start_y, win_x, win_y = self.window_drag_origin

        new_x = win_x + int(event.x_root) - start_x
        new_y = win_y + int(event.y_root) - start_y

        try:
            win32gui.SetWindowPos(
                self.popup_hwnd,
                win32con.HWND_TOPMOST,
                new_x,
                new_y,
                0,
                0,
                win32con.SWP_NOSIZE
                | win32con.SWP_NOACTIVATE
                | win32con.SWP_SHOWWINDOW,
            )
        except Exception:
            self.popup.geometry(f"+{new_x}+{new_y}")

    def end_window_drag(self, _event):
        self.window_drag_origin = None
        try:
            self.settings["popup_pos"] = [
                int(self.popup.winfo_x()),
                int(self.popup.winfo_y()),
            ]
            self.cfg["settings"] = dict(self.settings)
            save_config(self.cfg)
        except Exception:
            pass

    # ---------- mouse interaction ----------

    def discard_pending_sync(self):
        """Drop any CSP sample queued before a local picker gesture."""
        self.sync_applied_serial = self.sync_latest_serial
        self.sync_latest = None

    def point_is_disc(self, x, y):
        return math.hypot(x - DISC_CX, y - DISC_CY) <= DISC_R

    def point_is_value(self, x, y):
        return (
            VALUE_X - 9 <= x <= VALUE_X + VALUE_W + 9
            and VALUE_Y <= y <= VALUE_Y + VALUE_H
        )

    def set_hc(self, x, y):
        dx = x - DISC_CX
        dy = y - DISC_CY
        rr = math.hypot(dx, dy)

        if rr <= 0.0001:
            requested_C = 0.0
        else:
            requested_C = clamp(rr / DISC_R, 0.0, 1.0) * OKLCH_C_MAX
            angle = math.degrees(math.atan2(dy, dx)) % 360.0
            self.H = (angle - 180.0) % 360.0

        self.desired_C = requested_C
        # Interactive path uses the 360-hue vectorized gamut cache. The exact
        # 13-iteration scalar solve is still run once when the gesture ends.
        self.C = min(self.desired_C, self._fast_max_chroma(self.L, self.H))
        self.update_visuals()
        self.schedule_inject(send_hue=True)

    def set_lightness(self, y):
        self.L = clamp(1.0 - ((y - VALUE_Y) / VALUE_H), 0.0, 1.0)
        self.C = min(self.desired_C, self._fast_max_chroma(self.L, self.H))
        self.update_visuals()
        self.schedule_inject(send_hue=True)

    def set_hs(self, x, y):
        dx = x - DISC_CX
        dy = y - DISC_CY
        rr = math.hypot(dx, dy)
        if rr <= 0.0001:
            self.s = 0.0
        else:
            self.s = clamp(rr / DISC_R, 0.0, 1.0)
            angle = math.degrees(math.atan2(dy, dx)) % 360.0
            self.h = (angle - 180.0) % 360.0
        self.update_visuals()
        self.schedule_inject(send_hue=True)

    def set_value(self, y):
        self.v = clamp(1.0 - ((y - VALUE_Y) / VALUE_H), 0.0, 1.0)
        self.update_visuals()
        self.schedule_inject(send_hue=False)

    def mouse_wheel(self, e):
        """Fine-adjust V/L with the wheel anywhere over the color controls."""
        x, y = self._logical_xy(e.x, e.y)
        if not (self.point_is_disc(x, y) or self.point_is_value(x, y)):
            return
        direction = 1.0 if e.delta > 0 else -1.0
        # Tk's Shift modifier is bit 0 on Windows.
        fine = bool(getattr(e, "state", 0) & 0x0001)
        step = 0.001 if fine else 0.01
        self.discard_pending_sync()

        if self.mode == "hsv":
            self.v = clamp(self.v + direction * step, 0.0, 1.0)
            self.update_visuals()
            self.schedule_inject(send_hue=False)
        else:
            self.L = clamp(self.L + direction * step, 0.0, 1.0)
            self.C = min(self.desired_C, max_chroma_for_lh(self.L, self.H))
            self.update_visuals()
            self.schedule_inject(send_hue=True)
        return "break"

    def mouse_down(self, e):
        # Stop idle prefetch work as soon as a new gesture starts so it cannot
        # compete with the live disc renderer for CPU or memory bandwidth.
        self._prefetch_token += 1
        x, y = self._logical_xy(e.x, e.y)
        if self.point_is_disc(x, y):
            self.active = "disc"
            self.discard_pending_sync()
            if self.mode == "hsv":
                self.set_hs(x, y)
            else:
                self.set_hc(x, y)
        elif self.point_is_value(x, y):
            self.active = "slider"
            self.discard_pending_sync()
            if self.mode == "hsv":
                self.set_value(y)
            else:
                self.set_lightness(y)
        else:
            self.active = None

    def mouse_drag(self, e):
        x, y = self._logical_xy(e.x, e.y)
        if self.active == "disc":
            dx = x - DISC_CX
            dy = y - DISC_CY
            rr = math.hypot(dx, dy)
            if rr > DISC_R and rr > 0:
                scale = DISC_R / rr
                x = DISC_CX + dx * scale
                y = DISC_CY + dy * scale

            if self.mode == "hsv":
                self.set_hs(x, y)
            else:
                self.set_hc(x, y)

        elif self.active == "slider":
            y = clamp(y, VALUE_Y, VALUE_Y + VALUE_H)
            if self.mode == "hsv":
                self.set_value(y)
            else:
                self.set_lightness(y)

    def mouse_up(self, _e):
        if self.active == "disc":
            self.pending_hue = True
            self.pending_sv = True
        elif self.active == "slider":
            self.pending_sv = True
            if self.mode == "oklch":
                # Changing OKLCH L changes the resulting RGB hue/SV together.
                self.pending_hue = True

        if self.mode == "oklch" and self.active in ("disc", "slider"):
            # Final exact gamut solve prevents the fast drag approximation from
            # ever changing the committed color.
            self.C = min(
                self.desired_C,
                max_chroma_for_lh(self.L, self.H),
            )

        self.active = None
        self.update_visuals(force_heavy=True)
        self.flush_inject()
        if self.mode == "oklch":
            self.root.after(160, self._prefetch_neighbor_discs)

    def schedule_inject(self, send_hue=True):
        self.pending_sv = True
        self.pending_hue = self.pending_hue or bool(send_hue)
        if self.inject_pending:
            return
        self.inject_pending = True
        self.root.after(LIVE_UPDATE_MS, self.flush_inject)

    def flush_inject(self):
        if not (self.pending_hue or self.pending_sv):
            self.inject_pending = False
            return

        hwnd = self._current_csp_hwnd()
        if not hwnd:
            self.inject_pending = False
            self.last_error = "CSP not found"
            self.update_visuals()
            return

        send_hue = self.pending_hue
        self.pending_hue = False
        self.pending_sv = False

        self.sync_suppressed_until = max(
            self.sync_suppressed_until,
            time.perf_counter() + SELF_INJECT_SYNC_GUARD_SEC,
        )

        try:
            if self.mode == "hsv":
                hsv_h = (self.h % 360.0) / 360.0
                hsv_s = clamp(self.s, 0.0, 1.0)
                hsv_v = clamp(self.v, 0.0, 1.0)
                rgb = colorsys.hsv_to_rgb(hsv_h, hsv_s, hsv_v)
            else:
                rgb, effective_c = oklch_to_srgb_gamut_mapped(
                    self.L, self.C, self.H
                )
                self.C = effective_c
                hsv_h, hsv_s, hsv_v = colorsys.rgb_to_hsv(*rgb)
                # OKLCH changes are converted as a whole, so always update CSP's
                # hue as well as its S/V square when chromatic.
                send_hue = True

            rgb8 = tuple(
                int(round(clamp(c, 0.0, 1.0) * 255.0)) for c in rgb
            )
            self.direct_request_serial += 1
            request_token = self.direct_request_serial
            integration_mode = self.settings.get(
                "integration_mode",
                INTEGRATION_AUTO,
            )

            if integration_mode in (INTEGRATION_AUTO, INTEGRATION_DIRECT):
                # The worker holds only the newest request and sends at no more
                # than 60 Hz. Native acknowledgement never blocks Tk or pen input.
                self.last_injected_target_rgb8 = rgb8
                self.last_injected_rgb8 = rgb8
                self.sync_applied_serial = self.sync_latest_serial
                self.sync_latest = None
                self.direct_backend.submit(hwnd, rgb8, request_token)
            else:
                self._inject_legacy_rgb8(
                    hwnd,
                    rgb8,
                    send_hue=send_hue,
                    token=None,
                )

        except Exception as exc:
            self.last_error = str(exc)
            self.update_visuals()
        finally:
            self.inject_pending = False

    def _on_popup_map(self, _event=None):
        try:
            if not win32gui.IsIconic(self.popup_hwnd):
                self.popup_open = True
                self.root.after_idle(self._refresh_companion_style)
        except Exception:
            self.popup_open = True

    def _refresh_companion_style(self):
        try:
            if self.popup.state() != "withdrawn":
                self.popup_hwnd = make_toplevel_companion(self.popup)
        except Exception:
            pass

    def _on_popup_unmap(self, _event=None):
        self.popup_open = False

    def minimize_picker(self):
        """Minimize the borderless companion safely into the system tray."""
        self.popup_open = False
        try:
            self.popup.withdraw()
        except Exception:
            pass

    def show_picker(self):
        hwnd = find_csp_window()
        if not hwnd:
            messagebox.showerror(APP_NAME, "Clip Studio Paint is not running.")
            return

        self.csp_hwnd = hwnd

        needs_detect = not geometry_is_still_usable(hwnd, self.geom)
        if (
            not needs_detect
            and self.settings.get("verify_on_open", True)
            and self.geom is not None
        ):
            needs_detect = not verify_cached_wheel(hwnd, self.geom)

        if needs_detect:
            self.geom = None
            self.ensure_detected_async()

        self._apply_ui_scale_layout(refresh=True)
        self.apply_popup_opacity()
        self.popup.update_idletasks()
        popup_w, popup_h = self._popup_requested_size()

        mx, my = win32api.GetCursorPos()
        try:
            mon = win32api.MonitorFromPoint(
                (mx, my),
                win32con.MONITOR_DEFAULTTONEAREST,
            )
            left, top, right, bottom = win32api.GetMonitorInfo(mon)["Work"]
        except Exception:
            left, top = 0, 0
            right = self.root.winfo_screenwidth()
            bottom = self.root.winfo_screenheight()

        remembered = self.settings.get("popup_pos")
        if (
            self.settings.get("spawn_mode") == "remembered"
            and isinstance(remembered, list)
            and len(remembered) == 2
        ):
            x, y = int(remembered[0]), int(remembered[1])
        else:
            x = mx + self._sc(18)
            y = my + self._sc(18)
            if x + popup_w > right:
                x = mx - popup_w - self._sc(18)
            if y + popup_h > bottom:
                y = my - popup_h - self._sc(18)

        x = int(clamp(x, left, max(left, right - popup_w)))
        y = int(clamp(y, top, max(top, bottom - popup_h)))

        self.popup.geometry(f"{popup_w}x{popup_h}+{x}+{y}")
        self.popup.update_idletasks()
        self.popup_hwnd = make_toplevel_companion(self.popup)
        self.popup.deiconify()
        self.popup.update_idletasks()

        try:
            win32gui.SetWindowPos(
                self.popup_hwnd,
                win32con.HWND_TOPMOST,
                x,
                y,
                popup_w,
                popup_h,
                win32con.SWP_SHOWWINDOW | win32con.SWP_NOACTIVATE,
            )
        except Exception:
            try:
                self.popup.lift()
            except Exception:
                pass

        self.popup_open = True
        self.sync_from_csp()

    def picker_visible(self):
        try:
            return (
                self.popup.state() != "withdrawn"
                and not win32gui.IsIconic(self.popup_hwnd)
            )
        except Exception:
            return False

    def close_picker(self):
        self.popup_open = False
        self.popup.withdraw()
        if self.numeric_window and self.numeric_window.winfo_exists():
            self.numeric_window.destroy()
            self.numeric_window = None

        rgb = self._current_rgb()
        hh, ss, vv = colorsys.rgb_to_hsv(*rgb)
        saved_h = self.h if ss <= 0.0015 else (hh * 360.0) % 360.0
        L, C, H = srgb_to_oklch(rgb, previous_hue=self.H)

        self.cfg["picker_mode"] = self.mode
        self.cfg["last_hsv"] = {"h": saved_h, "s": ss, "v": vv}
        self.cfg["last_oklch"] = {"L": L, "C": C, "H": H}
        self.settings["ui_scale"] = round(self.ui_scale, 3)
        try:
            self.settings["popup_pos"] = [
                int(self.popup.winfo_x()),
                int(self.popup.winfo_y()),
            ]
        except Exception:
            pass
        self.cfg["settings"] = dict(self.settings)
        save_config(self.cfg)

    # ---------- system tray ----------

    TRAY_MSG_ID = win32con.WM_USER + 20
    TRAY_MENU_TOGGLE_ID = 1023
    TRAY_MENU_QUIT_ID = 1024

    def tray_loop(self):
        """Own the notification-area icon on a native Win32 thread."""
        message_map = {
            self.TRAY_MSG_ID: self._on_tray_notify,
            win32con.WM_DESTROY: self._on_tray_destroy,
        }

        wc = win32gui.WNDCLASS()
        wc.hInstance = win32gui.GetModuleHandle(None)
        wc.lpszClassName = "CSPColorPickerTrayWnd"
        wc.lpfnWndProc = message_map
        try:
            window_class = win32gui.RegisterClass(wc)
        except Exception:
            window_class = wc.lpszClassName

        try:
            self.tray_hwnd = win32gui.CreateWindow(
                window_class,
                APP_NAME,
                win32con.WS_OVERLAPPED,
                0, 0, 0, 0,
                0, 0, wc.hInstance, None,
            )
        except Exception:
            return

        hicon = self._load_tray_icon()
        try:
            win32gui.Shell_NotifyIcon(
                win32gui.NIM_ADD,
                (
                    self.tray_hwnd,
                    0,
                    win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
                    self.TRAY_MSG_ID,
                    hicon,
                    f"{APP_NAME} (v{APP_VERSION})",
                ),
            )
            self.tray_icon_added = True
        except Exception:
            pass

        win32gui.PumpMessages()

    def _load_tray_icon(self):
        try:
            if APP_ICON.is_file():
                return win32gui.LoadImage(
                    0, str(APP_ICON), win32con.IMAGE_ICON,
                    win32api.GetSystemMetrics(win32con.SM_CXSMICON),
                    win32api.GetSystemMetrics(win32con.SM_CYSMICON),
                    win32con.LR_LOADFROMFILE,
                )
        except Exception:
            pass
        try:
            module_path = (
                sys.executable if getattr(sys, "frozen", False) else sys.argv[0]
            )
            large, small = win32gui.ExtractIconEx(module_path, 0, 1)
            for icon in large:
                if not small or icon != small[0]:
                    win32gui.DestroyIcon(icon)
            if small:
                return small[0]
        except Exception:
            pass
        return win32gui.LoadIcon(0, win32con.IDI_APPLICATION)

    def _on_tray_notify(self, hwnd, msg, wparam, lparam):
        if lparam in (win32con.WM_LBUTTONUP, win32con.WM_LBUTTONDBLCLK):
            self.root.after(0, self.toggle_picker)
        elif lparam == win32con.WM_RBUTTONUP:
            self._show_tray_menu(hwnd)
        return 0

    def _on_tray_destroy(self, hwnd, msg, wparam, lparam):
        try:
            if self.tray_icon_added:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (hwnd, 0))
                self.tray_icon_added = False
        except Exception:
            pass
        win32gui.PostQuitMessage(0)
        return 0

    def _show_tray_menu(self, hwnd):
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(
            menu,
            win32con.MF_STRING,
            self.TRAY_MENU_TOGGLE_ID,
            "Open/Close Picker",
        )
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(
            menu,
            win32con.MF_STRING,
            self.TRAY_MENU_QUIT_ID,
            "Quit CSP Color Picker",
        )

        x, y = win32gui.GetCursorPos()
        # Required so clicking away dismisses the native popup menu correctly.
        win32gui.SetForegroundWindow(hwnd)
        command = win32gui.TrackPopupMenu(
            menu,
            win32con.TPM_LEFTALIGN
            | win32con.TPM_RIGHTBUTTON
            | win32con.TPM_RETURNCMD
            | win32con.TPM_NONOTIFY,
            x, y, 0, hwnd, None,
        )
        win32gui.PostMessage(hwnd, win32con.WM_NULL, 0, 0)
        win32gui.DestroyMenu(menu)

        if command == self.TRAY_MENU_TOGGLE_ID:
            self.root.after(0, self.toggle_picker)
        elif command == self.TRAY_MENU_QUIT_ID:
            self.root.after(0, self.quit_app)

    def quit_app(self):
        """Persist state, remove the tray icon, and end the background app."""
        self.sync_stop.set()
        try:
            self.direct_backend.close()
        except Exception:
            pass
        try:
            self.close_picker()
        except Exception:
            pass
        try:
            if self.tray_hwnd and self.tray_icon_added:
                win32gui.Shell_NotifyIcon(
                    win32gui.NIM_DELETE,
                    (self.tray_hwnd, 0),
                )
                self.tray_icon_added = False
        except Exception:
            pass
        os._exit(0)

    def hotkey_loop(self):
        user32 = ctypes.windll.user32

        registrations = [
            (HOTKEY_PICKER_ID, self.picker_hotkey_vk, "picker_hotkey_key", self.toggle_picker),
            (HOTKEY_DETECT_ID, self.detect_hotkey_vk, "detect_hotkey_key", self.force_detect),
        ]

        registered = []
        for hotkey_id, vk, setting_name, _callback in registrations:
            ok = user32.RegisterHotKey(None, hotkey_id, HOTKEY_MODS, vk)
            if ok:
                registered.append(hotkey_id)
            else:
                key = self.settings[setting_name]
                self.root.after(
                    0,
                    lambda k=key: messagebox.showwarning(
                        APP_NAME,
                        f"Could not register Ctrl+Alt+Shift+{k}.",
                    ),
                )

        callback_by_id = {item[0]: item[3] for item in registrations}
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message != win32con.WM_HOTKEY:
                    continue
                callback = callback_by_id.get(msg.wParam)
                if callback is not None:
                    self.root.after(0, callback)
        finally:
            for hotkey_id in registered:
                user32.UnregisterHotKey(None, hotkey_id)

    def toggle_picker(self):
        if self.picker_visible():
            self.close_picker()
        else:
            self.show_picker()

    def run(self):
        print()
        print("CSP Color Picker v8.7.1 — HSV + OKLCH")
        print("-----------------------------------")
        print(f"Ctrl+Alt+Shift+{self.settings['picker_hotkey_key']} : open/close picker")
        print(f"Ctrl+Alt+Shift+{self.settings['detect_hotkey_key']} : force Color Wheel re-detection")
        print()
        print("Use the large HSV / OKLCH tabs to switch models.")
        print("HSV = H/S disc + V slider.")
        print("OKLCH = H/C disc + perceptual L slider with constant-L gamut mapping.")
        print("Switching preserves the currently displayed sRGB color.")
        print("Use the hamburger menu for numeric values, re-detect, sizing and Settings.")
        print("Drag the bottom-right grip to scale the whole palette.")
        print("Keep CSP's docked Color Wheel visible.")
        print()
        self.root.mainloop()

if __name__ == "__main__":
    PickerApp().run()
