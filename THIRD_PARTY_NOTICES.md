# Third-party notices

The project license applies to original project code, not to third-party components.
Its no-sale restriction does not override third-party license grants.
Release packages include unmodified license notices collected from the exact
installed wheels in `licenses/`, plus Python and Tcl/Tk notices.

| Component | License / attribution |
| --- | --- |
| Python | Python Software Foundation license and included third-party notices |
| Tcl/Tk | BSD-style terms supplied with Python |
| Pillow | MIT-CMU / HPND and bundled codec notices |
| NumPy | BSD-3-Clause and bundled numerical-library notices |
| pywin32 | PSF-style license, included with the wheel |
| OpenCV | Apache-2.0; Python packaging MIT; included third-party notices |
| PyInstaller | GPL-2.0 with bootloader distribution exception; selected files Apache-2.0 |
| Other build tools | See exact wheel notices and inventory.json |

OpenCV wheels contain an LGPL FFmpeg video plugin. This application uses image
processing, not video decoding: the PyInstaller spec explicitly excludes that
plugin and packaging fails if any FFmpeg entry remains. Its upstream notices are
retained for completeness, even though that plugin is not distributed.

PyInstaller's exception permits an application under its own license to be distributed in a frozen
executable; it does not replace dependency license obligations.

Sources: [PyInstaller license](https://www.pyinstaller.org/en/stable/license.html),
[OpenCV Python licensing](https://github.com/opencv/opencv-python#licensing).

No CELSYS executables, DLLs, icons, brushes, fonts or artwork are build inputs.
The optional Direct compatibility profile contains a short executable byte
signature and build identifiers used to reject unsupported versions. It relies
on undocumented CSP internals; this is not a statement of CELSYS authorization
or a legal determination about reverse-engineering terms.
