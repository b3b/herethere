"""Installed Blender skill contracts, without requiring Blender in CI."""

import asyncio
import errno
import hashlib
import importlib
import json
import runpy
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from click.testing import CliRunner

SCRIPTS = (
    Path(__file__).resolve().parents[1]
    / "herethere/.agents/skills/there-cli/scripts/blender"
)


@pytest.fixture
def scripts(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    modules = SimpleNamespace(
        **{
            name: importlib.import_module(name)
            for name in ("profile_lock", "bootstrap", "launch", "probe")
        }
    )
    monkeypatch.setattr(modules.launch, "RUNTIME_ROOT", tmp_path / "runtime")
    return modules


def test_profile(scripts, tmp_path, monkeypatch):
    path = tmp_path / "test.env"
    config = scripts.launch.profile(path, 8912)
    assert path.stat().st_mode & 0o077 == 0
    assert config == scripts.launch.profile(path, 0)
    path.unlink()
    assert scripts.launch.profile(path, 8913).host_key_sha256 == config.host_key_sha256
    monkeypatch.setenv("THERE_HOST_KEY_SHA256", "changed")
    with pytest.raises(ValueError, match="pin"):
        scripts.launch.profile(path, 0)


def test_lock(scripts, tmp_path, monkeypatch):
    lock = scripts.profile_lock.locked
    path = tmp_path / "lock"
    with lock(path, 1):
        with pytest.raises(TimeoutError), lock(path, 0):
            pytest.fail("acquired twice")
        sleep = Mock(side_effect=InterruptedError)
        monkeypatch.setattr(scripts.profile_lock.time, "sleep", sleep)
        with pytest.raises(InterruptedError), lock(path, 1):
            pytest.fail("acquired twice")
    with lock(path, 0):
        pass


@pytest.mark.parametrize(
    ("identity", "wheel_digest", "error"),
    [
        (["__herethere_blender__", "older-release", [5, 3, 0]], None, None),
        (["__herethere_blender__", None, [5, 3, 0]], None, None),
        (["__herethere_blender__", "digest", [5, 3, 0]], "digest", None),
        (["other", "digest", [5, 3, 0]], None, ValueError),
        (["__herethere_blender__", "old", [5, 3, 0]], "digest", ValueError),
        (["__herethere_blender__", "build", [5]], None, ValueError),
        (ConnectionRefusedError, None, None),
        (TimeoutError, None, TimeoutError),
        (PermissionError, None, PermissionError),
    ],
)
def test_probe(scripts, monkeypatch, identity, wheel_digest, error):
    client = AsyncMock()
    monkeypatch.setattr(scripts.probe, "Client", lambda: client)
    if isinstance(identity, list):
        client.get.return_value = identity
    else:
        client.connect.side_effect = identity
    probe = scripts.probe.inspect_session(None, wheel_digest)
    if error:
        with pytest.raises(error):
            asyncio.run(probe)
    else:
        result = asyncio.run(probe)
        assert result == (identity[-1] if isinstance(identity, list) else None)
    client.disconnect.assert_awaited_once()


@pytest.mark.parametrize("error", [None, PermissionError("access denied")])
def test_probe_command(scripts, tmp_path, monkeypatch, capsys, error):
    path = tmp_path / "blender.env"
    scripts.launch.profile(path, 8912)
    client = AsyncMock()
    client.connect.side_effect = error
    client.get.return_value = ["__herethere_blender__", "wheel", [5, 3, 0]]
    monkeypatch.setattr("herethere.there.client.Client", lambda: client)
    monkeypatch.setattr(sys, "argv", ["probe.py", str(path), "wheel"])
    if error:
        with pytest.raises(SystemExit, match="access denied"):
            runpy.run_path(str(scripts.launch.PROBE), run_name="__main__")
    else:
        runpy.run_path(str(scripts.launch.PROBE), run_name="__main__")
        assert json.loads(capsys.readouterr().out) == [5, 3, 0]


@pytest.mark.parametrize("mode", ["reuse", "start", "exited", "timeout", "wrong"])
def test_ensure(scripts, tmp_path, monkeypatch, mode):
    launcher = scripts.launch
    process = Mock()
    process.poll.return_value = 1 if mode == "exited" else None
    popen = Mock(return_value=process)
    killpg = Mock(side_effect=ProcessLookupError if mode == "exited" else None)
    monkeypatch.setattr(launcher.os, "killpg", killpg)
    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    found = subprocess.CompletedProcess([], 0, stdout="[5, 3, 0]")
    refused = subprocess.CompletedProcess([], 0, stdout="null")
    wrong = subprocess.CompletedProcess([], 1, stderr="wrong service")
    version_info = subprocess.CompletedProcess([], 0, stdout="Blender 5.3.0\n")
    responses = {"wrong": [wrong], "reuse": [found, version_info]}.get(
        mode, [refused, found]
    )
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=responses))
    if mode == "timeout":
        monkeypatch.setattr(
            launcher,
            "time",
            SimpleNamespace(monotonic=Mock(side_effect=[1, 1, 1, 5]), sleep=Mock()),
        )
    wheel = tmp_path / "test.whl"
    wheel.touch()
    args = (tmp_path / "profile.env", "blender", 8000, 1, wheel, False, True)
    if mode in ("exited", "timeout", "wrong"):
        with pytest.raises((RuntimeError, TimeoutError, ValueError)):
            launcher.ensure(*args)
    else:
        assert launcher.ensure(*args)["status"] == (
            "started" if mode == "start" else "reused"
        )
    assert popen.called == (mode not in ("wrong", "reuse"))
    assert process.wait.called == (mode in ("exited", "timeout"))
    if process.wait.called:
        killpg.assert_called_once_with(process.pid, signal.SIGKILL)
    else:
        killpg.assert_not_called()


def test_startup_timeout_stops_installer(scripts, tmp_path, monkeypatch):
    blender = tmp_path / "blender"
    blender.write_text(
        '#!/bin/sh\nexec 9>"$0.lock"\nflock -x 9\nsleep 10 &\ntouch "$0.ready"\nwait\n'
    )
    blender.chmod(0o700)
    ready = blender.with_suffix(".ready")

    probe = tmp_path / "probe.py"
    probe.write_text(
        "import fcntl, time\nfrom pathlib import Path\n"
        f"if Path({str(ready)!r}).exists():\n"
        f"    with open({str(tmp_path / 'probe.lock')!r}, 'w') as lock:\n"
        "        fcntl.flock(lock, fcntl.LOCK_EX)\n"
        "        time.sleep(30)\n"
        "print('null')\n"
    )
    monkeypatch.setattr(scripts.launch, "PROBE", probe)
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="Timed out waiting for Blender"):
        scripts.launch.ensure(
            tmp_path / "profile.env", blender, 8000, 2, None, False, False
        )
    assert time.monotonic() - started < 5
    assert ready.exists()
    assert (tmp_path / "probe.lock").exists()
    subprocess.run(["flock", "-n", tmp_path / "probe.lock", "true"], check=True)
    # The sleeping child inherited fd 9. Killing only the parent leaves it locked.
    subprocess.run(
        ["flock", "-w", "1", blender.with_suffix(".lock"), "true"], check=True
    )


@pytest.mark.parametrize(
    ("output", "expected"),
    [("Blender 5.3.0\n", "running Blender 4.3.2"), ("unknown", "Could not read")],
)
def test_reuse_explicit_blender(scripts, tmp_path, monkeypatch, output, expected):
    responses = [
        subprocess.CompletedProcess([], 0, stdout="[4,3,2]"),
        subprocess.CompletedProcess([], 0, stdout=output),
    ]
    run = Mock(side_effect=responses)
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError, match=expected):
        scripts.launch.ensure(
            tmp_path / "scene.env", "/opt/blender", 8022, 5, None, False, False
        )
    assert run.call_args.args[0] == ["/opt/blender", "--version"]


def test_reuse_read_only_default_profile(scripts, tmp_path, monkeypatch):
    launcher = scripts.launch
    path = tmp_path / "herethere/blender.env"
    path.parent.mkdir()
    launcher.profile(path, 8022)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(launcher, "locked", Mock(side_effect=PermissionError))
    monkeypatch.setattr(Path, "mkdir", Mock(side_effect=PermissionError))
    found = subprocess.CompletedProcess([], 0, stdout="[5, 3, 0]")
    run = Mock(return_value=found)
    monkeypatch.setattr(subprocess, "run", run)

    runner = CliRunner()
    result = runner.invoke(launcher.main, ["ensure", "--reuse-only"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == dict(
        ok=True, status="reused", config=str(path), blender_version=[5, 3, 0]
    )
    launcher.locked.assert_not_called()
    Path.mkdir.assert_not_called()
    assert run.call_args.args[0] == [sys.executable, "-B", launcher.PROBE, path, ""]

    forward = Mock()
    monkeypatch.setattr(launcher.cli, "main", forward)
    assert runner.invoke(launcher.main, ["there", "ping"]).exit_code == 0
    forward.assert_called_once_with(
        args=["--config", str(path), "ping"], prog_name="there"
    )


@pytest.mark.parametrize("existing", [False, True])
def test_reuse_only_never_launches(scripts, tmp_path, monkeypatch, existing):
    launcher = scripts.launch
    path = tmp_path / "herethere/blender.env"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    if existing:
        launcher.profile(path, 8022)
    refused = Mock(return_value=subprocess.CompletedProcess([], 0, stdout="null"))
    monkeypatch.setattr(subprocess, "run", refused)
    start = Mock(side_effect=AssertionError("reuse-only started Blender"))
    monkeypatch.setattr(subprocess, "Popen", start)

    result = CliRunner().invoke(launcher.main, ["ensure", "--reuse-only"])
    assert result.exit_code == 1
    assert "No running Herethere Blender session" in json.loads(result.output)["error"]
    assert path.exists() is existing
    assert refused.called is existing
    assert not launcher.RUNTIME_ROOT.exists()
    start.assert_not_called()


def test_restart_existing_profile_rechecks_with_lock(scripts, tmp_path, monkeypatch):
    launcher = scripts.launch
    path = tmp_path / "blender.env"
    launcher.profile(path, 8022)
    refused = subprocess.CompletedProcess([], 0, stdout="null")
    found = subprocess.CompletedProcess([], 0, stdout="[5, 3, 0]")
    run = Mock(side_effect=[refused, found])
    monkeypatch.setattr(subprocess, "run", run)
    start = Mock(side_effect=AssertionError("another launcher started Blender"))
    monkeypatch.setattr(launcher, "start_blender", start)

    assert (
        launcher.ensure(path, None, 8022, 1, None, False, False)["status"] == "reused"
    )
    assert (launcher.session_directory(path) / "launch.lock").exists()
    assert run.call_count == 2
    start.assert_not_called()


@pytest.mark.parametrize("mode", ["home", "xdg", "explicit"])
def test_start_new_profile(scripts, tmp_path, monkeypatch, mode):
    launcher = scripts.launch
    if mode == "home":
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path))
        config_home = tmp_path / ".config"
    else:
        config_home = tmp_path / "config"
        monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    default = config_home / "herethere/blender.env"
    args = []
    path = default
    if mode == "explicit":
        path = tmp_path / "workspace/blender.env"
        args = ["--config", str(path)]
    runner = CliRunner()
    result = runner.invoke(launcher.main, [*args, "there", "ping"])
    assert result.exit_code == 1
    assert not path.exists()

    refused = subprocess.CompletedProcess([], 0, stdout="null")
    found = subprocess.CompletedProcess([], 0, stdout="[5, 3, 0]")
    monkeypatch.setattr(
        subprocess, "run", Mock(side_effect=[refused, refused, found, found])
    )
    start = Mock(return_value=Mock(poll=Mock(return_value=None)))
    monkeypatch.setattr(subprocess, "Popen", start)
    port_option = ["--port", "8023"] if mode == "explicit" else []
    result = runner.invoke(launcher.main, [*args, "ensure", *port_option])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["status"] == "started"
    assert json.loads(result.output)["config"] == str(path)
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert path.exists()
    assert launcher.load_profile(path).port == (8023 if mode == "explicit" else 8022)
    if mode == "explicit":
        assert not config_home.exists()
    result = runner.invoke(launcher.main, [*args, "ensure"])
    assert json.loads(result.output)["status"] == "reused"
    start.assert_called_once()
    env = start.call_args.kwargs["env"]
    assert env["HERE_BLENDER_CONFIG"] == str(path)
    assert env["HERE_BLENDER_SHARED_CACHE"] == str(default.parent / "blender-cache")

    forward = Mock()
    monkeypatch.setattr(launcher.cli, "main", forward)
    assert runner.invoke(launcher.main, [*args, "there", "ping"]).exit_code == 0
    forward.assert_called_once_with(
        args=["--config", str(path), "ping"], prog_name="there"
    )


def test_restart_with_read_only_profile(scripts, tmp_path, monkeypatch):
    launcher = scripts.launch
    home = tmp_path / "config"
    path = home / "herethere/blender.env"
    client = launcher.profile(path, 8022)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    path.parent.chmod(0o500)
    before = {item.name: item.stat().st_mtime_ns for item in path.parent.iterdir()}
    refused = subprocess.CompletedProcess([], 0, stdout="null")
    found = subprocess.CompletedProcess([], 0, stdout="[5, 3, 0]")
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=[refused, refused, found]))
    start = Mock(return_value=Mock(poll=Mock(return_value=None)))
    monkeypatch.setattr(subprocess, "Popen", start)
    try:
        result = CliRunner().invoke(launcher.main, ["ensure"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["status"] == "started"
        assert json.loads(result.output)["config"] == str(path)
        assert launcher.load_profile(path) == client
        assert {
            item.name: item.stat().st_mtime_ns for item in path.parent.iterdir()
        } == before
        state = launcher.session_directory(path)
        for directory in (
            state,
            launcher.RUNTIME_ROOT,
            launcher.RUNTIME_ROOT / "blender-cache",
        ):
            assert directory.stat().st_mode & 0o777 == 0o700
        for name in ("launch.lock", "blender.log"):
            assert (state / name).stat().st_mode & 0o777 == 0o600
    finally:
        path.parent.chmod(0o700)


@pytest.mark.parametrize("symlink", [False, True])
def test_refuse_unsafe_runtime(scripts, tmp_path, monkeypatch, symlink):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    root = scripts.launch.RUNTIME_ROOT
    if symlink:
        target = tmp_path / "outside"
        target.mkdir(mode=0o700)
        root.symlink_to(target, target_is_directory=True)
    else:
        target = root
        root.mkdir()
        root.chmod(0o755)
    result = CliRunner().invoke(scripts.launch.main, ["ensure"])
    assert result.exit_code == 1
    assert "runtime directory is not private" in result.output
    assert not list(target.iterdir())


@pytest.mark.parametrize(
    "entry", ["state", "cache", "launch.lock", "blender.log", "hardlink"]
)
def test_refuse_linked_runtime_entries(scripts, tmp_path, monkeypatch, entry):
    launcher = scripts.launch
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    profile = tmp_path / "herethere/blender.env"
    state = launcher.session_directory(profile)
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)
    sentinel = outside / "sentinel"
    sentinel.write_text("original contents")
    if entry == "state":
        state.rmdir()
        state.symlink_to(outside, target_is_directory=True)
    elif entry == "cache":
        (launcher.RUNTIME_ROOT / "blender-cache").symlink_to(
            outside, target_is_directory=True
        )
    elif entry == "hardlink":
        (state / "blender.log").hardlink_to(sentinel)
    else:
        (state / entry).symlink_to(sentinel)
    refused = Mock(return_value=subprocess.CompletedProcess([], 0, stdout="null"))
    start = Mock(side_effect=AssertionError("unsafe runtime started Blender"))
    monkeypatch.setattr(subprocess, "run", refused)
    monkeypatch.setattr(subprocess, "Popen", start)

    result = CliRunner().invoke(launcher.main, ["ensure"])
    assert result.exit_code == 1
    error = json.loads(result.output)["error"]
    assert any(
        reason in error
        for reason in ("not private", "symbolic links", "Unsafe Blender runtime file")
    )
    assert sentinel.read_text() == "original contents"
    assert list(outside.iterdir()) == [sentinel]
    start.assert_not_called()


def test_denied_default_profile_write(scripts, tmp_path, monkeypatch):
    launcher = scripts.launch
    path = tmp_path / "herethere/blender.env"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    alternate = launcher.session_directory(path) / "blender.env"
    launcher.profile(alternate, 8023)
    mkdir = Path.mkdir

    def guarded_mkdir(directory, *args, **kwargs):
        if directory == path.parent:
            raise PermissionError(errno.EACCES, "Permission denied", str(directory))
        return mkdir(directory, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", guarded_mkdir)
    probe = Mock(side_effect=AssertionError("probed an unselected profile"))
    monkeypatch.setattr(subprocess, "run", probe)
    runner = CliRunner()
    result = runner.invoke(launcher.main, ["ensure"])
    assert result.exit_code == 1
    assert str(path.parent) in json.loads(result.output)["error"]
    assert not path.exists()
    assert runner.invoke(launcher.main, ["there", "ping"]).exit_code == 1
    probe.assert_not_called()


def test_cli(scripts, tmp_path, monkeypatch):
    runner = CliRunner()
    path = tmp_path / "blender.env"
    monkeypatch.setenv("HERE_PORT", "unexpected")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    found = subprocess.CompletedProcess([], 0, stdout="[5, 3, 0]")
    monkeypatch.setattr(subprocess, "run", Mock(return_value=found))
    args = ["--config", str(path)]
    assert runner.invoke(scripts.launch.main, [*args, "there"]).exit_code == 1
    assert (
        runner.invoke(
            scripts.launch.main, [*args, "ensure", "--online", "--offline"]
        ).exit_code
        == 1
    )
    result = runner.invoke(scripts.launch.main, [*args, "ensure", "--port", "8022"])
    assert json.loads(result.output)["config"] == str(path)
    forward = Mock()
    monkeypatch.setattr(scripts.launch.cli, "main", forward)
    assert (
        runner.invoke(
            scripts.launch.main, [*args, "there", "--json", "get", "1"]
        ).exit_code
        == 0
    )
    forward.assert_called_once_with(
        args=["--config", str(path), "--json", "get", "1"], prog_name="there"
    )
    monkeypatch.setattr(sys, "argv", ["launch.py", "--help"])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(str(SCRIPTS / "launch.py"), run_name="__main__")
    assert exit_info.value.code == 0


def test_verified(scripts, tmp_path):
    assert scripts.bootstrap.verified(sys.executable, "", version("herethere"))
    assert not scripts.bootstrap.verified(sys.executable, tmp_path, "")


@pytest.mark.parametrize("missing", [True, False])
def test_installer(scripts, tmp_path, monkeypatch, missing):
    run = Mock(return_value=SimpleNamespace(returncode=int(missing)))
    monkeypatch.setattr(subprocess, "run", run)
    scripts.bootstrap.install("blender-python", "herethere==1", tmp_path / "packages")
    command = run.call_args.args[0]
    assert "--only-binary=:all:" in command
    if missing:
        assert "venv" in run.call_args_list[1].args[0]
        assert str(command[0]).startswith(str(tmp_path))
    else:
        assert command[0] == "blender-python"


def test_cache_retry_and_reuse(scripts, monkeypatch, tmp_path):
    bootstrap = scripts.bootstrap
    monkeypatch.setattr(sys, "path", sys.path.copy())

    def verify(_python, target, release):
        return bool(target and (Path(target) / "working").exists())

    monkeypatch.setattr(bootstrap, "verified", verify)
    config = tmp_path / "profile.env"
    wheel = tmp_path / "local.whl"
    wheel.write_bytes(b"build")
    build = hashlib.sha256(wheel.read_bytes()).hexdigest()

    def setup(online=True):
        bootstrap.dependencies(config, build, wheel, online)

    with pytest.raises(ValueError, match="changed"):
        bootstrap.dependencies(config, "bad-digest", wheel, True)
    with pytest.raises(RuntimeError, match="downloads disabled"):
        setup(False)
    monkeypatch.setattr(
        bootstrap, "install", Mock(side_effect=subprocess.CalledProcessError(1, "pip"))
    )
    with pytest.raises(RuntimeError, match="Dependency installation"):
        setup()
    monkeypatch.setattr(bootstrap, "install", Mock())
    with pytest.raises(RuntimeError, match="import failed"):
        setup()

    def install(_python, requirement, staging):
        assert Path(requirement).read_bytes() == b"build"
        staging.mkdir()
        (staging / "working").touch()

    installer = Mock(side_effect=install)
    monkeypatch.setattr(bootstrap, "install", installer)
    setup()
    target = Path(sys.path[0])
    (target / "working").unlink()
    setup()
    setup(False)
    assert installer.call_count == 2
    monkeypatch.setattr(bootstrap, "verified", Mock(return_value=True))
    bootstrap.dependencies(config, "1", None, False)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    with pytest.raises(RuntimeError, match="interpreter"):
        setup()


@pytest.mark.parametrize("mode", ["read-only", "no-fallback", "full-disk"])
def test_dependency_cache_fallback(scripts, monkeypatch, tmp_path, mode):
    bootstrap = scripts.bootstrap
    monkeypatch.setattr(sys, "path", sys.path.copy())
    config = tmp_path / "blender.env"
    primary = config.parent / "blender-cache"
    fallback = None if mode == "no-fallback" else tmp_path / "runtime-cache"
    mkdir = Path.mkdir

    def guarded_mkdir(directory, *args, **kwargs):
        if directory == primary:
            raise OSError(errno.ENOSPC if mode == "full-disk" else errno.EROFS, mode)
        return mkdir(directory, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", guarded_mkdir)
    monkeypatch.setattr(
        bootstrap,
        "verified",
        lambda _, target, __: bool(target and Path(target).is_dir()),
    )
    install = Mock(side_effect=lambda _, requirement, staging: staging.mkdir())
    monkeypatch.setattr(bootstrap, "install", install)
    if mode == "read-only":
        bootstrap.dependencies(config, "1.0", None, True, fallback)
        bootstrap.dependencies(config, "1.0", None, False, fallback)
        assert Path(sys.path[0]).parent == fallback
        assert not primary.exists()
        install.assert_called_once()
    else:
        with pytest.raises(OSError, match=mode):
            bootstrap.dependencies(config, "1.0", None, True, fallback)
        install.assert_not_called()


def test_bootstrap_adapter(scripts, monkeypatch, tmp_path):
    timers = Mock()
    bpy = SimpleNamespace(app=SimpleNamespace(online_access=False, timers=timers))
    monkeypatch.setitem(sys.modules, "bpy", bpy)
    monkeypatch.setenv("HERE_BLENDER_CONFIG", str(tmp_path / "profile.env"))
    monkeypatch.setenv("HERE_BLENDER_BUILD", version("herethere"))
    monkeypatch.setenv("HERE_BLENDER_WHEEL", "")
    monkeypatch.setenv("HERE_BLENDER_OFFLINE", "1")
    monkeypatch.setattr("herethere.here.ServerConfig.load", Mock())
    start = AsyncMock()
    monkeypatch.setattr("herethere.here.start_server", start)
    loop = asyncio.new_event_loop()
    monkeypatch.setattr(asyncio, "new_event_loop", lambda: loop)
    try:
        runpy.run_path(str(SCRIPTS / "bootstrap.py"), run_name="__main__")
        callback = timers.register.call_args.args[0]
        assert callback() > 0
        assert timers.register.call_args.kwargs == {"persistent": True}
        assert start.await_args.args[1]["bpy"] is bpy
    finally:
        loop.close()


def test_cold_offline_setup_error(scripts, monkeypatch, tmp_path, capsys):
    monkeypatch.setitem(
        sys.modules, "bpy", SimpleNamespace(app=SimpleNamespace(online_access=False))
    )
    path = tmp_path / "profile.env"
    monkeypatch.setenv("HERE_BLENDER_CONFIG", str(path))
    monkeypatch.setenv("HERE_BLENDER_BUILD", "local-wheel")
    monkeypatch.setenv("HERE_BLENDER_WHEEL", "local.whl")
    monkeypatch.setenv("HERE_BLENDER_OFFLINE", "0")
    with pytest.raises(RuntimeError, match="downloads disabled"):
        runpy.run_path(str(SCRIPTS / "bootstrap.py"), run_name="__main__")
    diagnostic = capsys.readouterr().out

    def start(*args, stdout, **kwargs):
        stdout.write(diagnostic)
        return Mock(poll=Mock(return_value=1))

    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(
        subprocess,
        "run",
        Mock(return_value=subprocess.CompletedProcess([], 0, stdout="null")),
    )
    monkeypatch.setattr(scripts.launch.os, "killpg", Mock())
    result = CliRunner().invoke(scripts.launch.main, ["--config", str(path), "ensure"])
    assert result.exit_code == 1
    error = json.loads(result.output)["error"]
    assert "ensure --online" in error
    assert str(scripts.launch.session_directory(path) / "blender.log") in error


def test_profiles_share_one_release_install(scripts, monkeypatch, tmp_path):

    bootstrap = scripts.bootstrap
    callers = Barrier(2)
    monkeypatch.setattr(sys, "path", sys.path.copy())

    def verified(_python, target, release):
        assert release == "1.0"
        if target:
            return (Path(target) / "installed").exists()
        callers.wait(timeout=5)
        return False

    def install(_python, requirement, staging):
        assert requirement == "herethere==1.0"
        staging.mkdir()
        (staging / "installed").touch()

    installer = Mock(side_effect=install)
    monkeypatch.setattr(bootstrap, "verified", verified)
    monkeypatch.setattr(bootstrap, "install", installer)
    shared = tmp_path / "shared" / "cache"
    profiles = [tmp_path / name / "blender.env" for name in ("first", "second")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [
            pool.submit(
                bootstrap.dependencies, profile, "1.0", None, True, shared=shared
            )
            for profile in profiles
        ]
        for job in jobs:
            job.result(timeout=10)
    installer.assert_called_once()
    assert sys.path[0] == sys.path[1]
    assert Path(sys.path[0]).parent == shared
    assert all(not profile.parent.exists() for profile in profiles)
