<img src="assets/csp-color-picker.png" width="96" height="96" alt="CSP Color Picker icon">

# CSP Color Picker

**HSV familiarity. OKLCH control. A floating palette for Clip Studio Paint.**

[Downloads](https://github.com/Mortimoos/CSP-HSV/releases) · [Build from source](#build-from-source) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)

Choose colors with a conventional HSV disc or adjust perceptual lightness with
OKLCH. Keep the compact, resizable palette beside your canvas and synchronize
colors with Clip Studio Paint on Windows.

![CSP Color Picker showing the HSV palette and Direct connection](docs/images/picker.png)

## Features

- HSV hue/saturation disc and Value slider; OKLCH hue/chroma disc and Lightness slider.
- Gamut mapping reduces chroma while preserving OKLCH lightness and hue.
- Switching models preserves the selected RGB color.
- Numeric HSV, OKLCH, RGB and hex editor; mouse-wheel fine adjustment.
- Resizable palette, remembered positioning, opacity, configurable hotkeys and tray controls.
- Coalesced color updates and a non-activating palette designed for painting workflows.
- Strictly version-gated Direct integration with automatic computer-vision fallback.

## Download and run

Download `CSP-Color-Picker-8.7.1-Windows-x64.zip` from
[Releases](https://github.com/Mortimoos/CSP-HSV/releases), extract it, and run
`CSP-Color-Picker.exe`. **Python is not required for the packaged app.**

Use Windows 10/11 x64 and a separately installed, licensed copy of CSP.
Open CSP and show **Window > Color Wheel**, keeping the palette docked and visible.
Start the picker, leave integration set to **Auto**, and select a color.
Settings are stored in `%APPDATA%\CSP OKLCH Picker\config.json`.
The executable is unsigned; verify the included SHA-256 checksum against the release.

## Controls

| Control | Action |
| --- | --- |
| HSV / OKLCH | Switch model while preserving color |
| Disc / side slider | Hue and saturation/chroma / Value or Lightness |
| Mouse wheel | Fine adjustment |
| Middle-button drag | Move the palette |
| Bottom-right grip | Resize |
| Hamburger menu | Numeric editor, Settings, detection and sizing |
| Ctrl+Alt+Shift+C | Show or hide picker (configurable) |
| Ctrl+Alt+Shift+K | Re-detect CSP Color Wheel (configurable) |
| System-tray menu | Show, hide or quit |

## CSP compatibility and limitations

| Mode | Behavior |
| --- | --- |
| Auto | Attempts Direct, then falls back to Legacy CV |
| Direct | Native Windows hook calls a version-validated CSP RGB setter |
| Legacy CV | Detects and clicks the visible docked Color Wheel without moving your cursor |

The included Direct profile targets **CSP 4.0.10 x64** only. Matching requires
architecture, PE timestamp, image size and signature checks, not just the version
label. Unmatched builds are rejected. Other versions may work through Legacy CV,
but compatibility with every CSP version, theme and palette layout is not guaranteed.
Read-back in **all modes** requires the visible Color Wheel foreground swatch.

This is an sRGB picker, not an ICC soft-proofing or CMYK tool. CV positioning can
quantize color values. HDR, unusual display scaling, multiple monitors and tablet
hardware require testing on the user's system. See [validation](docs/validation.md)
for the maintainer-confirmed application checks and release packaging checks.

## Troubleshooting

- **Not linked:** open the docked Color Wheel, keep it visible and re-detect.
- **After a CSP update:** use Auto or Legacy CV; never reuse unverified Direct offsets.
- **Colors do not synchronize:** run both applications at the same privilege level;
  check the backend diagnostic in Settings and re-detect after changing the layout.
- **Picker is hidden:** use the tray menu or the configured show/hide hotkey.
- **Security software blocks Direct:** select Legacy CV; do not disable security protection.
- **Settings fail to load:** quit the picker and back up/rename its config.json, then restart.
- **Windows N/KN:** OpenCV may require the Windows Media Feature Pack.

## Run from source

The release build uses **Python 3.13 x64**. From the repository directory:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe .\OKLCH-HSV.py
```

Without a compiled native bridge, Auto uses the Legacy CV backend.

## Build from source

Install Python 3.13 x64 and Visual Studio C++ x64 Build Tools with a Windows SDK:

```powershell
.\build_csp_color_picker.ps1
```

The script creates an isolated `.venv`, installs pinned dependencies, builds the
native bridge, runs Python and native smoke tests, collects license notices,
builds with the checked-in PyInstaller spec, scans the archive, and packages
the executable, notices and checksums under `dist/`.
Run the BAT wrapper if preferred. Builds use fixed Python package versions;
byte-for-byte identity across MSVC/Windows SDK versions is not promised.
GitHub Actions uses the same process and uploads an artifact; it never publishes a release.

## Contribute and report issues

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, architecture and testing.
Use the [issue forms](https://github.com/Mortimoos/CSP-HSV/issues/new/choose) for
bugs and suggestions. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## License and disclaimer

Project code is **source-available** under the [CSP Color Picker License](LICENSE).
You may use it for free, including commercial artwork, study and modify it, and
share it for free. You may not sell the application or modified versions, or
charge for access to them, without the author's written permission. This sale
restriction means the project is not OSI-defined open source. Dependencies retain
their own licenses; see [third-party notices](THIRD_PARTY_NOTICES.md) and the
`licenses/` directory supplied in release packages.

This is an **unofficial third-party application**, not affiliated with, sponsored
by or endorsed by CELSYS, Inc. Clip Studio Paint is a CELSYS product and is not
included. The optional Direct backend uses undocumented interoperability details;
future CSP updates can break it.
