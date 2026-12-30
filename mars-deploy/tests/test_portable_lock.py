"""Portable distribution locks use a single verified wheel per pinned distribution."""

import hashlib
import importlib.util
import tomllib
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "build/portable_lock.py"
spec = importlib.util.spec_from_file_location("portable_lock", SCRIPT)
lock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lock)


@pytest.fixture
def bundle(tmp_path):
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    pins = []
    for package, tag in (
        ("z_native", "cp313-cp313-win_amd64"),
        ("plain", "py2.py3-none-any"),
        ("abi", "cp38-abi3-win_amd64"),
    ):
        data = package.encode()
        (wheels / f"{package}-1.2+cpu-{tag}.whl").write_bytes(data)
        pins.append(f"{package}==1.2+cpu --hash=sha256:{hashlib.sha256(data).hexdigest()}")
    (tmp_path / "requirements.txt").write_text("\n".join(pins), encoding="utf-8")
    return tmp_path


def test_lock_is_portable_sorted_and_repeatable(bundle):
    target = bundle / "pylock.windows-x64.toml"
    lock.write_lock(bundle)
    first = target.read_bytes()
    relocated = bundle.rename(bundle.with_name(bundle.name + " moved"))
    lock.write_lock(relocated)
    assert (relocated / target.name).read_bytes() == first
    manifest = tomllib.loads(first.decode())
    assert manifest["requires-python"] == "==3.13.*"
    assert "win32" in manifest["environments"][0] and "AMD64" in manifest["environments"][0]
    assert [p["name"] for p in manifest["packages"]] == ["abi", "plain", "z-native"]
    for item in manifest["packages"]:
        (wheel,) = item["wheels"]
        assert wheel["path"].startswith("wheels/")
        data = (relocated / wheel["path"]).read_bytes()
        assert wheel["hashes"]["sha256"] == hashlib.sha256(data).hexdigest()
        assert wheel["size"] == len(data)


@pytest.mark.parametrize("change", ["missing", "version", "hash", "extra", "duplicate", "platform", "python", "pin"])
def test_inconsistent_bundle_keeps_existing_lock(bundle, change):
    target = bundle / "pylock.windows-x64.toml"
    target.write_bytes(b"previous")
    wheel = next((bundle / "wheels").glob("z_native*"))
    if change == "missing":
        wheel.unlink()
    elif change == "hash":
        wheel.write_bytes(b"damaged")
    elif change == "version":
        wheel.rename(wheel.with_name(wheel.name.replace("1.2", "1.3")))
    elif change == "extra":
        wheel.with_name("unexpected-1.2-py3-none-any.whl").write_bytes(b"new")
    elif change == "duplicate":
        wheel.with_name("Z.Native-1.2+cpu-py3-none-any.whl").write_bytes(wheel.read_bytes())
    elif change == "platform":
        wheel.rename(wheel.with_name(wheel.name.replace("win_amd64", "win_arm64")))
    elif change == "python":
        wheel.rename(wheel.with_name(wheel.name.replace("cp313", "cp314")))
    else:
        pins = bundle / "requirements.txt"
        pins.write_bytes(pins.read_bytes() + b"\n" + pins.read_bytes())
    with pytest.raises(ValueError):
        lock.write_lock(bundle)
    assert target.read_bytes() == b"previous"
