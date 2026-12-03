# Build from the project root: python -m PyInstaller --noconfirm UPM.spec
from pathlib import Path

root = Path(SPECPATH)
assets = root / 'frontend' / 'dist'
if not (assets / 'index.html').is_file():
    raise RuntimeError('Build frontend/dist before packaging the desktop application.')

# Optional workspace hardware dependencies; hardware.runtime loads them from
# hardware/vendor and hardware/tools beside its module, and reports them missing otherwise.
icon = root / 'desktop' / 'assets' / 'upm.ico'  # packaging/make_icon.py
# Ship the assets reachable from this build's manifest, even in a reused dist directory.
import json
manifest = json.loads((assets / '.vite' / 'manifest.json').read_text(encoding='utf8'))
files = {'index.html'}
for chunk in manifest.values():
    files.add(chunk['file'])
    files.update(chunk.get('css', []))
    files.update(chunk.get('assets', []))
datas = [(str(assets / name), str(Path('frontend/dist') / Path(name).parent)) for name in sorted(files)]
datas.append((str(icon), 'desktop/assets'))
vendor = root / 'hardware/vendor'
for file in sorted(vendor.rglob('*')):
    if not file.is_file():
        continue
    rel = file.relative_to(vendor)
    if (rel.parts[0] == 'rivalcfg' and file.suffix == '.py'
            or len(rel.parts) == 1 and file.name.startswith('hid.') and file.suffix == '.pyd'
            or rel.parts[0].endswith('.dist-info') and ('licenses' in rel.parts or file.name in ('METADATA', 'LICENSE', 'COPYING'))):
        datas.append((str(file), str(Path('hardware/vendor') / rel.parent)))
tool = root / 'hardware/tools/headsetcontrol.exe'
if tool.is_file():
    datas.append((str(tool), 'hardware/tools'))

a = Analysis(
    [str(root / 'packaging' / 'entry.py')],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=['webview', 'webview.platforms.winforms', 'webview.platforms.edgechromium',
                   'pystray._win32', '_cffi_backend'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['cryptography', 'PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'webview.platforms.qt',
              'webview.platforms.gtk', 'webview.platforms.cocoa', 'webview.platforms.android',
              'cefpython3', 'tkinter'],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name='UnifiedPeripheralManager',
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    console=False, disable_windowed_traceback=False, icon=str(icon),
)
app = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="UnifiedPeripheralManager")
