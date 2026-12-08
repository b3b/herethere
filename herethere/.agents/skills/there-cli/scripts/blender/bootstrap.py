"""Install and verify the server with Blender's own interpreter."""

import hashlib
import os
import runpy
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
CHECK = """
import sys
from importlib.metadata import version
from pathlib import Path
target, release = sys.argv[1:]
if target:
    sys.path.insert(0, target)
import herethere.here
if target and not Path(herethere.here.__file__).resolve().is_relative_to(target):
    sys.exit(1)
sys.exit(0 if not release or version('herethere') == release else 1)
"""


def verified(python, target, release):
    return (
        subprocess.run(
            [python, "-I", "-B", "-c", CHECK, str(target), release],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        == 0
    )


def install(python, requirement, staging):
    installer = python
    with tempfile.TemporaryDirectory(dir=staging.parent) as private:
        if subprocess.run(
            [python, "-I", "-B", "-m", "pip", "--version"],
            capture_output=True,
            check=False,
        ).returncode:
            subprocess.run([python, "-I", "-B", "-m", "venv", private], check=True)
            installer = Path(private) / "bin/python"
        subprocess.run(
            [
                installer,
                "-I",
                "-B",
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-cache-dir",
                "--only-binary=:all:",
                "--target",
                staging,
                requirement,
            ],
            check=True,
        )


def dependencies(config, build, wheel, online, fallback=None, *, shared=None):
    python = (
        Path(sys.prefix)
        / "bin"
        / f"python{sys.version_info.major}.{sys.version_info.minor}"
    )
    if not python.is_file():
        raise RuntimeError(f"Missing Blender Python interpreter: {python}")
    release = "" if wheel else build
    if not wheel and verified(python, "", release):
        return
    identity = (build, sysconfig.get_config_var("SOABI"), sysconfig.get_platform())
    key = hashlib.sha256(repr(identity).encode()).hexdigest()
    local = config.parent / "blender-cache"
    primary = (Path(shared) if shared else local) / key
    alternate = Path(fallback) / key if fallback else primary
    targets = dict.fromkeys((primary, local / key, alternate))
    for target in targets:
        if target.is_dir() and verified(python, target, release):
            sys.path.insert(0, str(target))
            return
    if not online:
        raise RuntimeError(
            f"No usable Herethere installation for {python}; "
            "downloads disabled. Allow installation with ensure --online"
        )

    filesystem = runpy.run_path(str(SCRIPTS / "profile_lock.py"))
    lock = filesystem["locked"]
    target = primary
    try:
        install_cached(python, target, release, wheel, build, lock)
    except OSError as exc:
        if alternate == primary or not filesystem["write_denied"](exc):
            raise
        target = alternate
        install_cached(python, target, release, wheel, build, lock)
    sys.path.insert(0, str(target))


def install_cached(python, target, release, wheel, build, lock):
    root = target.parent
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with lock(target.with_suffix(".lock"), 180):
        if not (target.is_dir() and verified(python, target, release)):
            with tempfile.TemporaryDirectory(dir=root) as temporary:
                staging = Path(temporary) / "packages"
                requirement = f"herethere=={release}"
                if wheel:
                    # Install the exact bytes identified by the launcher.
                    snapshot = Path(temporary) / Path(wheel).name
                    shutil.copyfile(wheel, snapshot)
                    if hashlib.sha256(snapshot.read_bytes()).hexdigest() != build:
                        raise ValueError("Local wheel changed during startup")
                    requirement = str(snapshot)
                try:
                    install(python, requirement, staging)
                except subprocess.CalledProcessError as exc:
                    raise RuntimeError(
                        f"Dependency installation for {python} failed "
                        f"(exit {exc.returncode}). See installer output in the log"
                    ) from None
                if not verified(python, staging, release):
                    raise RuntimeError(
                        f"Server import failed with {python} in {staging}"
                    )
                if target.exists():
                    shutil.rmtree(target)
                staging.rename(target)


def main():
    import bpy  # noqa: PLC0415

    config = Path(os.environ["HERE_BLENDER_CONFIG"])
    build = os.environ["HERE_BLENDER_BUILD"]
    online = bpy.app.online_access and os.environ["HERE_BLENDER_OFFLINE"] == "0"
    dependencies(
        config,
        build,
        os.environ["HERE_BLENDER_WHEEL"],
        online,
        os.environ.get("HERE_BLENDER_CACHE"),
        shared=os.environ.get("HERE_BLENDER_SHARED_CACHE"),
    )
    runpy.run_path(str(SCRIPTS / "server.py"))["start"](config, build)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Herethere startup failed: {exc}", flush=True)
        raise
