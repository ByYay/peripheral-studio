"""Publish a stopped one-folder release and retire obsolete Vite entry bundles."""
from filecmp import cmp
import os
from pathlib import Path
import re
from shutil import copyfile
import sys
from tempfile import NamedTemporaryFile


def install(release, destination):
    release, destination = Path(release).resolve(), Path(destination).resolve()
    if release == destination or release in destination.parents or destination in release.parents:
        raise ValueError("Use separate build and installation directories")
    entry = Path("_internal/frontend/dist/index.html")
    exe = Path("UnifiedPeripheralManager.exe")
    if not all((release / file).is_file() for file in (entry, exe)):
        raise ValueError("Incomplete one-folder release")
    files = [p.relative_to(release) for p in release.rglob("*") if p.is_file()]
    for name in sorted(files, key=lambda p: (p == exe, p == entry)):
        source, target = release / name, destination / name
        if destination not in target.resolve().parents:
            raise ValueError("Installation path escapes its destination")
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and cmp(source, target, shallow=False):
            continue
        with NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            temporary = Path(tmp.name)
        try:
            copyfile(source, temporary)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    # Only retire hashed application entry bundles, after the new index is in place.
    assets = destination / entry.parent / "assets"
    if assets.is_dir() and destination in assets.resolve().parents:
        for file in assets.iterdir():
            if (re.fullmatch(r"index-[A-Za-z0-9_-]{8}\.(js|css)", file.name)
                    and file.is_file() and not file.is_symlink()
                    and not (release / file.relative_to(destination)).exists()):
                file.unlink()


if __name__ == "__main__":
    install(*sys.argv[1:])
