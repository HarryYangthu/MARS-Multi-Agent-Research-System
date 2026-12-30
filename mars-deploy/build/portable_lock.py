"""Build a relocatable Windows CPython 3.13 lock from the actual, pinned offline wheels."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path


PIN = re.compile(r"([\w.-]+)==([\w.!+_-]+)\s+--hash=sha256:([0-9a-fA-F]{64})", re.ASCII)
HEADER = """lock-version = "1.0"
created-by = "mars-deploy"
requires-python = "==3.13.*"
environments = ["implementation_name == 'cpython' and sys_platform == 'win32' and platform_machine == 'AMD64'"]
"""


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _compatible(python: str, abi: str, platform: str) -> bool:
    interpreters, abis, platforms = (set(value.split(".")) for value in (python, abi, platform))
    if "win_amd64" in platforms:
        if "cp313" in interpreters and "cp313" in abis:
            return True
        if "abi3" in abis and any(f"cp3{minor}" in interpreters for minor in range(2, 14)):
            return True
    if "none" in abis and platforms & {"win_amd64", "any"}:
        return bool(interpreters & {"py3", "cp313"}) or any(f"py3{minor}" in interpreters for minor in range(14))
    return False


def write_lock(bundle: Path) -> None:
    """Refuse to write if any pin or wheel is missing, duplicated, incompatible, or altered."""
    wheels, requirements = bundle / "wheels", bundle / "requirements.txt"
    target = bundle / "pylock.windows-x64.toml"
    if any(p.is_symlink() for p in (wheels, requirements, target)):
        raise ValueError("Offline lock inputs and output must not be links")
    pins = {}
    for number, line in enumerate(requirements.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.partition("#")[0].strip()
        if not line:
            continue
        match = PIN.fullmatch(line)
        if not match:
            raise ValueError(f"Expected a single pinned SHA-256 on requirements.txt line {number}")
        name, version, digest = match.groups()
        key = _canonical(name)
        if key in pins:
            raise ValueError(f"Duplicate pin for {key}")
        pins[key] = (version, digest.lower())
    if not pins:
        raise ValueError("Empty requirements.txt")

    packages = {}
    for path in wheels.iterdir():
        if path.suffix.lower() != ".whl":
            continue
        parts = path.stem.split("-")
        if (
            path.is_symlink()
            or not path.is_file()
            or not re.fullmatch(r"[A-Za-z0-9_.!+-]+\.whl", path.name)
            or len(parts) not in (5, 6)
            or not _compatible(*parts[-3:])
        ):
            raise ValueError(f"Invalid or incompatible Windows wheel: {path.name}")
        key = _canonical(parts[0])
        if key in packages or key not in pins or pins[key][0] != parts[1]:
            raise ValueError(f"Unexpected or duplicate wheel: {path.name}")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != pins[key][1]:
            raise ValueError(f"SHA-256 mismatch: {path.name}")
        packages[key] = (
            f'\n[[packages]]\nname = "{key}"\nversion = "{parts[1]}"\n'
            f'wheels = [{{ path = "wheels/{path.name}", size = {path.stat().st_size}, '
            f'hashes = {{ sha256 = "{digest}" }} }}]\n'
        )
    missing = pins.keys() - packages.keys()
    if missing:
        raise ValueError(f"Missing wheels: {', '.join(sorted(missing))}")
    target.write_text(HEADER + "".join(packages[key] for key in sorted(packages)), encoding="utf-8", newline="\n")
