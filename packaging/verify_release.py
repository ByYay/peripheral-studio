"""Check the Windows one-folder build against this checkout before installation."""
import json
import marshal
import os
from pathlib import Path
import types

from PyInstaller.archive.readers import CArchiveReader


ROOT = Path(__file__).resolve().parents[1]
FIRST_PARTY = {'automation', 'backend', 'desktop', 'hardware'}


def normalized(code):
    return code.replace(co_filename='', co_consts=tuple(
        normalized(value) if isinstance(value, types.CodeType) else value for value in code.co_consts))


def verify(folder):
    runtime = folder / '_internal'
    archive = CArchiveReader(str(folder / 'UnifiedPeripheralManager.exe'))
    modules = archive.open_embedded_archive('PYZ.pyz')
    count = 0
    for name in modules.toc:
        if name.split('.')[0] == 'cryptography':
            raise ValueError('Unused cryptography dependency in EXE')
        if name.split('.')[0] not in FIRST_PARTY:
            continue
        path = ROOT.joinpath(*name.split('.'))
        path = path / '__init__.py' if path.is_dir() else path.with_suffix('.py')
        code = compile(path.read_bytes(), path.name, 'exec', dont_inherit=True)
        if normalized(modules.extract(name)) != normalized(code):
            raise ValueError(f'Packaged code mismatch: {name}')
        count += 1
    if not FIRST_PARTY.issubset(modules.toc):
        raise ValueError('Application package missing from EXE')
    entry = compile((ROOT / 'packaging/entry.py').read_bytes(), 'entry', 'exec', dont_inherit=True)
    if normalized(marshal.loads(archive.extract('entry'))) != normalized(entry):
        raise ValueError('Packaged entry point mismatch')

    sources = ROOT / 'frontend/dist'
    target = runtime / 'frontend/dist'
    manifest = json.loads((sources / '.vite/manifest.json').read_text(encoding='utf8'))
    assets = {'index.html'}
    for chunk in manifest.values():
        assets.update([chunk['file']], chunk.get('css', []), chunk.get('assets', []))
    if assets != {p.relative_to(target).as_posix() for p in target.rglob('*') if p.is_file()}:
        raise ValueError('Missing or obsolete frontend assets')
    for name in assets:
        if (sources / name).read_bytes() != (target / name).read_bytes():
            raise ValueError(f'Packaged frontend mismatch: {name}')

    user_path = os.environ.get('USERPROFILE', '')
    markers = {variant.encode(enc).lower() for enc in ('utf-8', 'utf-16le')
               for variant in (user_path, user_path.replace('\\', '/')) if user_path}
    vendor = runtime / 'hardware/vendor'
    for path in folder.rglob('*'):
        if not path.is_file():
            continue
        python_crypto = any(part == 'cryptography' or (part.startswith('cryptography-') and part.endswith('.dist-info'))
                            for part in path.relative_to(folder).parts)
        if path.suffix == '.pyc' or path.name == 'rivalcfg.exe' or python_crypto:
            raise ValueError(f'Unexpected release file: {path.name}')
        data = path.read_bytes()
        if markers:
            content = data.lower()
            if any(marker in content for marker in markers):
                raise ValueError(f'Local build path in {path.name}')
        if path.is_relative_to(vendor) and (ROOT / 'hardware/vendor' / path.relative_to(vendor)).read_bytes() != data:
            raise ValueError(f'Vendor file mismatch: {path.name}')
    print(f'Verified {count} application modules, entry point, {len(assets)} frontend assets and distribution files.')


if __name__ == '__main__':
    verify(ROOT / 'dist/UnifiedPeripheralManager')
