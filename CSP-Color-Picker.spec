# Build only explicit application inputs; never collect a developer directory.
from pathlib import Path
root = Path(SPECPATH)
a = Analysis(
    [str(root / 'OKLCH-HSV.py')], pathex=[str(root)],
    binaries=[(str(root / 'native/bin/csp_direct_bridge.dll'), '.')],
    datas=[(str(root / 'build/licenses'), 'licenses'),
           (str(root / 'assets/csp-color-picker.ico'), 'assets')],
    hiddenimports=['win32timezone'],
    excludes=['pytest', 'IPython', 'matplotlib', 'scipy'],
    noarchive=False,
)
# This picker uses OpenCV image processing only. Exclude its unused FFmpeg
# video plugin so the release does not distribute LGPL multimedia binaries.
a.binaries = [entry for entry in a.binaries if 'ffmpeg' not in entry[0].lower()]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [],
          name='CSP-Color-Picker', debug=False, strip=False,
          upx=False, console=False, icon=str(root / 'assets/csp-color-picker.ico'))
