# Release verification

## v8.7.1 icon update — 11 December 2026

- All 12 original automated tests and the native synthetic UI-thread test passed.
- Windows package built successfully; its 1,143 archive entries passed the package audit.
- All seven embedded executable icon images exactly match the generated ICO
  (16, 24, 32, 48, 64, 128 and 256 pixels). The bundled runtime ICO also matches.
- Windows successfully loaded the runtime icon through the application's tray
  icon loader. No desktop application interaction was needed for these checks.
- Application windows now inherit the icon; color controls and palette layout
  were not changed. Real CSP/tablet interaction was not retested for this update.

## v8.7 verification

## Application checks

The maintainer explicitly confirmed that the application works and that HSV,
OKLCH, CSP synchronization, resizing, positioning and focus checks had already
been performed. These are maintainer-reported results, not a claim that the
release-preparation agent completed those tests. Desktop retesting was stopped
at the maintainer's request.

The release is a packaging-only rebuild of the existing v8.7 application.
OKLCH-HSV.py, csp_direct.py, csp_direct_profiles.py and native C++ sources match
the original repository revision 3bc6248. New experimental application fixes
from release preparation are not included.

## Release checks

- Packaging-only Windows build completed on 9 December 2026 using Python 3.13.5
  x64 and Visual Studio 2019 C++ tools. All 12 original automated tests passed.
- Native bridge synthetic smoke test passed: RGB #12ABEF was applied on the
  target's UI thread. This is separate from the maintainer's real CSP tests.
- The final PyInstaller archive contains 1,142 entries; FFmpeg is absent.
- Original commercial executable checksum verified against its SHA256SUMS.txt.
- All 25 locally available commits and 92 unique historical blobs scanned for
  common credential markers, personal filesystem paths, email strings and binary
  content. No matches in blobs. Commit metadata does contain an author email.
- Full original Git history saved and bundle verified before source cleanup.
- Dependency notices collected from installed pinned packages, Python and Tcl/Tk.
- PyInstaller contents checked for FFmpeg, CSP files, settings, private keys,
  recordings and debug artifacts. A file-name scan is not a guarantee of absence
  of every possible secret and is not an antivirus certification.

Checksums are supplied with the release assets. A new clean Windows installation, physical tablet, HDR and multi-monitor
hardware were not independently tested during release preparation.
