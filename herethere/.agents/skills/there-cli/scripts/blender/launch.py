"""Launch or reuse one authenticated interactive Blender session per profile."""

import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from importlib.metadata import version
from pathlib import Path

import click
from profile_lock import locked, open_private, private_directory

from herethere.everywhere.config import ConnectionConfig
from herethere.here import ServerConfig, get_server_host_key_fingerprint
from herethere.here.server import generate_private_key
from herethere.there.cli import cli

BOOTSTRAP = Path(__file__).resolve().with_name("bootstrap.py")
PROBE = BOOTSTRAP.with_name("probe.py")
RUNTIME_ROOT = Path(f"/tmp/herethere-blender-{os.getuid()}")


def desktop_profile():
    root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return (root / "herethere/blender.env").resolve()


def session_directory(path):
    private_directory(RUNTIME_ROOT)
    directory = RUNTIME_ROOT / hashlib.sha256(os.fsencode(path)).hexdigest()
    private_directory(directory)
    return directory


def profile(path, port):
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        key_path = path.with_suffix(".host_key")
        if not key_path.exists():
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                try:
                    generate_private_key(tmp.name)
                    os.replace(tmp.name, key_path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
        files = path.with_suffix(".files")
        files.mkdir(mode=0o700, exist_ok=True)
        password = secrets.token_urlsafe(32)
        server = ServerConfig(
            "blender", password, port=port, key_path=str(key_path), sftp_root=str(files)
        )
        client = ConnectionConfig(
            server.host,
            port,
            server.username,
            password,
            host_key_sha256=get_server_host_key_fingerprint(str(key_path)),
        )
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            name = tmp.name
        try:
            server.save(name, "here")
            client.save(name, "there")
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
    return load_profile(path)


def load_profile(path):
    client = ConnectionConfig.load("there", str(path))
    server = ServerConfig.load("here", str(path))
    if (
        client.host != "127.0.0.1"
        or server.host != client.host
        or server.port != client.port
        or not client.password
        or client.password != server.password
        or client.username != server.username
        or get_server_host_key_fingerprint(server.key_path) != client.host_key_sha256
    ):
        raise ValueError("Invalid loopback profile or host-key pin")
    return client


def ensure(path, blender, port, timeout, wheel, offline, online, *, reuse_only=False):
    if online and offline:
        raise ValueError("Choose either --online or --offline")
    deadline = time.monotonic() + timeout
    wheel_digest = hashlib.sha256(wheel.read_bytes()).hexdigest() if wheel else None

    def probe():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for Blender")
        # AsyncSSH and asyncio shutdown can outlive coroutine cancellation.
        # Bound the entire probe process, including its cleanup.
        try:
            result = subprocess.run(
                [sys.executable, "-B", PROBE, path, wheel_digest or ""],
                timeout=remaining,
                capture_output=True,
                text=True,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise TimeoutError("Timed out waiting for Blender") from None
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "Blender probe failed")
        return json.loads(result.stdout)

    blender_version = None
    if path.is_file():
        load_profile(path)
        blender_version = probe()

    status = "reused"
    if blender_version is None:
        if reuse_only:
            raise RuntimeError(f"No running Herethere Blender session for {path}")
        state = session_directory(path)
        with locked(state / "launch.lock", deadline - time.monotonic()):
            profile(path, port)
            # Another launcher may have started Blender while we waited.
            blender_version = probe()
            if blender_version is None:
                status = "started"
                blender_version = start_blender(
                    path, state, blender, wheel, wheel_digest, offline, online, probe
                )

    if status == "reused" and blender is not None:
        result = subprocess.run(
            [blender, "--version"],
            capture_output=True,
            text=True,
            timeout=max(0, deadline - time.monotonic()),
            check=True,
        )
        requested = re.search(
            r"^Blender (\d+\.\d+\.\d+)\b", result.stdout, re.MULTILINE
        )
        running = ".".join(map(str, blender_version))
        if not requested:
            raise ValueError(
                f"Could not read the Blender version from {blender} --version"
            )
        if running != requested[1]:
            raise ValueError(
                f"{path} is running Blender {running}; "
                f"{blender} reports {requested[1]}. "
                "Select a separate --config and a free --port."
            )
    return dict(
        ok=True, status=status, config=str(path), blender_version=blender_version
    )


def start_blender(path, state, blender, wheel, wheel_digest, offline, online, probe):
    log = state / "blender.log"
    fallback_cache = RUNTIME_ROOT / "blender-cache"
    private_directory(fallback_cache)
    env = dict(
        os.environ,
        HERE_BLENDER_BUILD=wheel_digest or version("herethere"),
        HERE_BLENDER_CONFIG=str(path),
        HERE_BLENDER_SHARED_CACHE=str(desktop_profile().parent / "blender-cache"),
        HERE_BLENDER_CACHE=str(fallback_cache),
        HERE_BLENDER_WHEEL=str(wheel or ""),
        HERE_BLENDER_OFFLINE=str(int(offline)),
    )
    with open_private(log, "w") as output:
        process = subprocess.Popen(
            [
                blender or "blender",
                *(["--online-mode"] if online else []),
                "--python-exit-code",
                "1",
                "--python",
                BOOTSTRAP,
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            start_new_session=True,
        )
    try:
        while True:
            if process.poll() is not None:
                with open_private(log, "r", errors="replace") as output:
                    reason = next(
                        (
                            line.strip()
                            for line in output
                            if line.startswith("Herethere startup failed:")
                        ),
                        "Blender exited",
                    )
                raise RuntimeError(f"{reason}. See {log}")  # noqa: TRY301
            time.sleep(0.2)
            blender_version = probe()
            if blender_version is not None:
                return blender_version
    except BaseException:
        # start_new_session makes Blender's PID the group ID for pip too.
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        raise


@click.group()
@click.option("--config", type=click.Path(path_type=Path))
@click.pass_context
def main(ctx, config):
    for name in list(os.environ):
        if name.startswith(("HERE_", "THERE_")):
            del os.environ[name]
    ctx.obj = config.resolve() if config is not None else desktop_profile()


@main.command("ensure")
@click.option("--blender", help="Blender executable. On reuse, require its version.")
@click.option(
    "--port",
    type=click.IntRange(1, 65535),
    default=8022,
    help="Port for a new profile.",
)
@click.option(
    "--reuse-only", is_flag=True, help="Require a running managed Blender session."
)
@click.option("--timeout", type=click.IntRange(min=1), default=180)
@click.option(
    "--wheel",
    type=click.Path(exists=True, dir_okay=False, resolve_path=True, path_type=Path),
)
@click.option("--offline", is_flag=True)
@click.option("--online", is_flag=True)
@click.pass_obj
def ensure_command(path, **options):
    try:
        result = ensure(path, **options)
    except Exception as exc:
        click.echo(
            json.dumps(dict(ok=False, error=str(exc) or type(exc).__name__)), err=True
        )
        raise SystemExit(1) from None
    click.echo(json.dumps(result))


@main.command(
    "there", context_settings={"ignore_unknown_options": True, "help_option_names": []}
)
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
@click.pass_obj
def there(path, args):
    if not path.is_file():
        raise click.ClickException("Run ensure to initialize this profile")
    cli.main(args=["--config", str(path), *args], prog_name="there")


if __name__ == "__main__":
    main()
