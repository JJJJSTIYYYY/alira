"""The optional user command runs the installed package without uv."""

import asyncio
import os
import subprocess
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from alira.cli import bootstrap, entrypoint
from alira.kernel.module import module_manager


@pytest.fixture
def command_home(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("POSIX launcher and shell configuration")
    home = tmp_path / "home with spaces"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("ZDOTDIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(bootstrap.config, "ALIRA_HOME", str(home / ".alira"))
    monkeypatch.setattr(bootstrap.sys.stdin, "isatty", lambda: True)
    monkeypatch.setenv("PATH", str(home / ".local/bin"))
    return home


@pytest.mark.parametrize("answer", ["y", "Y"])
async def test_first_empty_invocation_installs_once_and_launcher_runs_without_uv(
    command_home, monkeypatch, capsys, answer
):
    prompt = Mock(return_value=answer)
    monkeypatch.setattr("builtins.input", prompt)
    monkeypatch.setattr(
        module_manager,
        "discover",
        Mock(side_effect=AssertionError("discovered modules")),
    )
    await entrypoint.run([])
    await entrypoint.run([])
    prompt.assert_called_once()
    assert "usage: alira" in capsys.readouterr().out
    launcher = command_home / ".local/bin/alira"
    result = await asyncio.to_thread(
        subprocess.run,
        [str(launcher), "--help"],
        check=False,
        env=os.environ,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "usage: alira" in result.stdout


@pytest.mark.parametrize("answer", ["n", "N", "", "yes"])
def test_declining_preserves_uv_workflow_and_is_remembered(
    command_home, monkeypatch, answer
):
    prompt = Mock(return_value=answer)
    monkeypatch.setattr("builtins.input", prompt)
    bootstrap.offer_command_install()
    bootstrap.offer_command_install()
    prompt.assert_called_once()
    assert not (command_home / ".local/bin/alira").exists()


def test_noninteractive_invocation_does_not_record_a_decision(
    command_home, monkeypatch
):
    monkeypatch.setattr(bootstrap.sys.stdin, "isatty", lambda: False)
    bootstrap.offer_command_install()
    assert not (command_home / ".alira").exists()


def test_missing_user_bin_updates_shell_configuration_once(
    command_home, monkeypatch, capsys
):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("SHELL", "/bin/zsh")
    bootstrap.install_command()
    bootstrap.install_command()
    startup = (command_home / ".zshrc").read_text()
    assert startup.count("export PATH=") == 1
    assert "For this terminal, run:" in capsys.readouterr().out


def test_existing_user_command_is_preserved_and_can_be_retried(
    command_home, monkeypatch
):
    command = command_home / ".local/bin/alira"
    command.parent.mkdir(parents=True)
    command.write_text("existing command")
    monkeypatch.setattr("builtins.input", lambda _: "y")
    with pytest.raises(FileExistsError, match="preserved"):
        bootstrap.offer_command_install()
    assert command.read_text() == "existing command"
    assert not (bootstrap.config.deployment_state_directory() / "command-install.json").exists()


def test_current_global_console_script_is_already_installed(command_home, monkeypatch):
    command = command_home / ".local/bin/alira"
    command.parent.mkdir(parents=True)
    command.write_text("current console script")
    monkeypatch.setattr(bootstrap.sys, "argv", [str(command)])
    assert bootstrap.install_command() == command
    assert command.read_text() == "current console script"


def test_zsh_startup_uses_zdotdir(command_home, monkeypatch):
    settings = command_home / "zsh-settings"
    settings.mkdir()
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.setenv("ZDOTDIR", str(settings))

    bootstrap.install_command()

    assert "export PATH=" in (settings / ".zshrc").read_text()


@pytest.mark.parametrize("sources_bashrc", [False, True])
def test_bash_login_can_resolve_the_installed_command(
    command_home, monkeypatch, sources_bashrc
):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("SHELL", "/bin/bash")
    (command_home / ".bash_profile").write_text(
        '. "$HOME/.bashrc"\n' if sources_bashrc else "# Existing login settings\n"
    )
    command = bootstrap.install_command()

    result = subprocess.run(
        ["/bin/bash", "--login", "-c", "command -v alira; printf '%s\\n' \"$PATH\""],
        check=False,
        env=os.environ,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == str(command)
    assert lines[1].split(os.pathsep).count(str(command.parent)) == 1


def test_user_command_is_not_installed_in_another_environment(
    command_home, monkeypatch
):
    scripts = command_home / "another-environment/bin"
    scripts.mkdir(parents=True)
    monkeypatch.setenv("PATH", f"{scripts}:/usr/bin:/bin")
    monkeypatch.setenv("SHELL", "/bin/sh")

    assert bootstrap.install_command() == command_home / ".local/bin/alira"
    assert not (scripts / "alira").exists()


def test_fish_path_uses_its_configuration_directory(command_home, monkeypatch):
    settings = command_home / "fish-settings"
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("SHELL", "/usr/bin/fish")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(settings))

    bootstrap.install_command()

    configuration = (settings / "fish/conf.d/alira.fish").read_text()
    assert "fish_add_path --path " in configuration
    assert str(command_home / ".local/bin") in configuration
    assert not (command_home / ".profile").exists()


@pytest.mark.parametrize(
    "previous", [None, r"C:\Tools", r"C:\USERS\EXAMPLE\BIN;C:\Tools"]
)
def test_windows_path_is_persisted_once_and_broadcast(monkeypatch, previous):
    import ctypes

    state = {"path": previous}

    def read(*_):
        if state["path"] is None:
            raise FileNotFoundError
        return state["path"], 2

    def write(*arguments):
        state["path"] = arguments[-1]

    winreg = SimpleNamespace(
        HKEY_CURRENT_USER=1,
        KEY_QUERY_VALUE=1,
        KEY_SET_VALUE=2,
        REG_EXPAND_SZ=2,
        OpenKey=lambda *_: nullcontext("environment"),
        QueryValueEx=read,
        SetValueEx=Mock(side_effect=write),
    )
    broadcast = Mock()
    monkeypatch.setitem(sys.modules, "winreg", winreg)
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(user32=SimpleNamespace(SendMessageTimeoutW=broadcast)),
        raising=False,
    )
    from pathlib import Path

    directory = Path("C:/Users/example/bin")
    bootstrap._configure_windows_path(directory)
    bootstrap._configure_windows_path(directory)

    writes = 0 if previous and "EXAMPLE" in previous else 1
    assert winreg.SetValueEx.call_count == broadcast.call_count == writes
    assert (
        state["path"]
        .lower()
        .replace("/", "\\")
        .split(";")
        .count(r"c:\users\example\bin")
        == 1
    )


def test_deployments_prompt_independently_and_latest_launcher_selects_package(
    command_home, monkeypatch, tmp_path
):
    prompt = Mock(return_value='y')
    monkeypatch.setattr('builtins.input', prompt)
    roots = []
    for name in ('first', 'second'):
        package = tmp_path / name / 'alira'
        package.mkdir(parents=True)
        (package / '__init__.py').touch()
        (package / 'main.py').write_text(
            'import sys\ndef main():\n'
            f'    print({name!r}, *sys.argv[1:])\n'
        )
        roots.append(package)
        monkeypatch.setattr(bootstrap.config, 'deployment_directory', lambda package=package: package)
        bootstrap.offer_command_install()
        bootstrap.offer_command_install()
        assert (bootstrap.config.deployment_state_directory() / 'command-install.json').exists()
        launcher = command_home / '.local/bin/alira'
        result = subprocess.run(
            [str(launcher), 'argument with spaces'], cwd=tmp_path,
            capture_output=True, text=True, check=True,
        )
        assert result.stdout.strip() == f'{name} argument with spaces'
    assert prompt.call_count == 2
    # Returning to the older deployment does not steal the global command back.
    monkeypatch.setattr(bootstrap.config, 'deployment_directory', lambda: roots[0])
    bootstrap.offer_command_install()
    assert prompt.call_count == 2
    result = subprocess.run(
        [str(launcher)], cwd=tmp_path, capture_output=True, text=True, check=True,
    )
    assert result.stdout.strip() == 'second'
