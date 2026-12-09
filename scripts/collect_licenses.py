"""Collect actual installed wheel notices for the reproducible release build."""
from importlib import metadata
from pathlib import Path
import shutil
import sys
import json

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'build' / 'licenses'
OUT.mkdir(parents=True, exist_ok=True)
packages = ('Pillow', 'numpy', 'opencv-python', 'pywin32', 'pyinstaller',
            'pyinstaller-hooks-contrib', 'altgraph', 'packaging', 'pefile',
            'pywin32-ctypes', 'setuptools')
inventory = []
for name in packages:
    dist = metadata.distribution(name)
    count = 0
    for relative in dist.files or []:
        if any(word in relative.name.lower() for word in ('license', 'copying', 'notice')):
            source = Path(dist.locate_file(relative))
            if source.is_file() and source.suffix.lower() not in ('.py', '.pyc'):
                target = OUT / name / str(relative).replace('..', '_parent_')
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                count += 1
    inventory.append({'name': name, 'version': dist.version, 'notice_files': count})
    if not count:
        raise RuntimeError(f'No license notice found for {name}')
python_license = Path(sys.base_prefix) / 'LICENSE.txt'
if not python_license.exists():
    raise RuntimeError('Missing Python license')
shutil.copyfile(python_license, OUT / 'Python-LICENSE.txt')
for name in ('tcl8.6', 'tk8.6'):
    license_path = Path(sys.base_prefix) / 'tcl' / name / 'license.terms'
    if license_path.exists():
        shutil.copyfile(license_path, OUT / f'{name}-license.terms')
    elif 'Scriptics' not in python_license.read_text(encoding='utf-8'):
        raise RuntimeError(f'Missing {name} license (also absent from Python notices)')
(OUT / 'inventory.json').write_text(json.dumps(inventory, indent=2), encoding='utf-8')
print(json.dumps(inventory, indent=2))
