"""Audit the PyInstaller archive and assemble only explicit release files."""
from pathlib import Path
import hashlib
import json
import shutil
import zipfile
from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / 'dist'
EXE = DIST / 'CSP-Color-Picker.exe'
NAME = 'CSP-Color-Picker-8.7.1-Windows-x64'
archive = CArchiveReader(str(EXE))
names = sorted(archive.toc)
for name in names:
    lower = name.lower().replace('\\', '/')
    if any(token in lower for token in ('ffmpeg', 'clipstudiopaint', 'config.json', '.env', '.git/', 'commercial', 'recording', '.mp4', '.clip')):
        raise RuntimeError(f'Unexpected bundled file: {name}')
    if lower.endswith(('.pem', '.key', '.pdb')):
        raise RuntimeError(f'Unexpected private/debug file: {name}')
bundle = DIST / NAME
bundle.mkdir(exist_ok=True)
shutil.copyfile(EXE, bundle / EXE.name)
for source, target in [('LICENSE', 'LICENSE.txt'), ('THIRD_PARTY_NOTICES.md', 'THIRD_PARTY_NOTICES.md'), ('docs/releases/8.7.1.md', 'RELEASE-NOTES.md')]:
    shutil.copyfile(ROOT / source, bundle / target)
shutil.copytree(ROOT / 'build/licenses', bundle / 'licenses', dirs_exist_ok=True)
(bundle / 'README.txt').write_text('CSP Color Picker 8.7.1\n\nExtract this folder and run CSP-Color-Picker.exe. Python is not required.\nOpen CSP and show its docked Color Wheel. Use Auto integration.\nDocumentation: https://github.com/Mortimoos/CSP-HSV\nUnsigned executable; see RELEASE-NOTES.md and licenses/.\nUnofficial; not affiliated with CELSYS. CSP is not included.\n', encoding='utf-8')
(bundle / 'BUNDLE-CONTENTS.json').write_text(json.dumps(names, indent=2), encoding='utf-8')
hashes = []
for path in sorted(bundle.rglob('*')):
    if path.is_file() and path.name != 'SHA256SUMS.txt':
        hashes.append(f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(bundle).as_posix()}')
(bundle / 'SHA256SUMS.txt').write_text('\n'.join(hashes) + '\n', encoding='utf-8')
zip_path = DIST / (NAME + '.zip')
with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as z:
    for path in sorted(bundle.rglob('*')):
        if path.is_file():
            z.write(path, path.relative_to(DIST))
(DIST / 'SHA256SUMS.txt').write_text(
    f'{hashlib.sha256(zip_path.read_bytes()).hexdigest()}  {zip_path.name}\n'
    f'{hashlib.sha256(EXE.read_bytes()).hexdigest()}  {EXE.name}\n', encoding='utf-8')
print(f'Audited {len(names)} bundled entries; packaged {zip_path.name}')
