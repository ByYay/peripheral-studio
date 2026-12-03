"""Stage a complete one-folder application before publishing it to a stopped installation."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import sys

EXE = Path("UnifiedPeripheralManager.exe")
ENTRY = Path("_internal/frontend/dist/index.html")
BUNDLES = ENTRY.parent / "assets"
MANIFEST = Path(".peripheral-studio-files.json")


@contextmanager
def install_lock(path):
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            if stream.tell() == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield  # Closing the file releases the lock even after a process crash.


def linked(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def legacy_generated(name):
    parts = name.parts
    if name.parent == BUNDLES:
        return bool(re.fullmatch(r"index-[A-Za-z0-9_-]{8}\.(js|css)", name.name))
    if parts[:3] == ("_internal", "hardware", "vendor"):
        return "__pycache__" in parts or parts[3:] == ("bin", "rivalcfg.exe")
    return (len(parts) > 1 and parts[0] == "_internal"
            and (parts[1] == "cryptography" or re.fullmatch(r"cryptography-[\d.]+\.dist-info", parts[1])))


def copy_custom(old, stage, managed):
    def visit(directory):
        for item in directory.iterdir():
            rel = item.relative_to(old)
            target = stage / rel
            if rel == MANIFEST or rel in managed or legacy_generated(rel):
                continue
            if linked(item):
                raise ValueError(f"Cannot stage a linked installation entry: {rel}")
            if item.is_dir():
                if target.is_file():
                    continue
                target.mkdir(exist_ok=True)
                visit(item)
            elif item.is_file() and not target.exists():
                shutil.copy2(item, target)
    visit(old)


@contextmanager
def staged_release(transaction):
    stage = transaction / "release"
    if linked(stage):
        raise ValueError("Unsafe staged release")
    if stage.exists():
        shutil.rmtree(stage)
    try:
        yield stage
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def install(release, destination):
    release = Path(release).resolve(strict=True)
    destination = Path(destination).absolute()
    if linked(destination) or destination != destination.resolve():
        raise ValueError("Installation directory must be a direct path")
    if release == destination or release in destination.parents or destination in release.parents:
        raise ValueError("Use separate build and installation directories")
    if not all((release / name).is_file() for name in (ENTRY, EXE)):
        raise ValueError("Incomplete one-folder release")
    destination.parent.mkdir(parents=True, exist_ok=True)
    transaction = destination.with_name("." + destination.name + ".install-transaction")
    owner = transaction / "owner"
    backup = transaction / "previous"
    lock = destination.with_name("." + destination.name + ".install.lock")
    if linked(lock) or linked(transaction):
        raise ValueError("Unsafe transaction path")
    with install_lock(lock):
        if transaction.exists():
            if (linked(owner) or not owner.is_file() or owner.read_text(encoding="utf8") != destination.name
                    or linked(backup) or any(p not in (owner, backup, transaction / "release") for p in transaction.iterdir())):
                raise ValueError("Unrecognized installation transaction; directory preserved")
        else:
            transaction.mkdir()
            owner.write_text(destination.name, encoding="utf8")
        if backup.exists():
            if not destination.exists():
                os.replace(backup, destination)
            elif (destination / MANIFEST).is_file():
                shutil.rmtree(backup)
            else:
                raise ValueError("Resolve conflicting installation directories")
        with staged_release(transaction) as stage:
            if any(linked(path) for path in release.rglob("*")):
                raise ValueError("Release contains linked files")
            shutil.copytree(release, stage)
            published = sorted(p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file())
            if destination.exists():
                manifest = destination / MANIFEST
                managed = set()
                if manifest.is_file():
                    if linked(manifest):
                        raise ValueError("Unsafe installation manifest")
                    entries = json.loads(manifest.read_text(encoding="utf8"))
                    if not isinstance(entries, list) or not all(isinstance(e, str) and (e == EXE.name or e.startswith("_internal/")) and ".." not in Path(e).parts for e in entries):
                        raise ValueError("Invalid installation manifest")
                    managed = {Path(e) for e in entries}
                copy_custom(destination, stage, managed)
            (stage / MANIFEST).write_text(json.dumps(published), encoding="utf8")
            if destination.exists():
                os.replace(destination, backup)
            try:
                os.replace(stage, destination)
            except BaseException:
                if backup.exists():
                    os.replace(backup, destination)
                raise
            if backup.exists():
                shutil.rmtree(backup)
            # Retain the owner marker across upgrades, including interrupted cleanup.


if __name__ == "__main__":
    install(*sys.argv[1:])
