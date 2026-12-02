"""Install a user command which reuses the current Alira Python environment."""

import ntpath
import os
import shlex
import sys
from pathlib import Path

from alira.shared.application import config

_MARKER = "# Installed by Alira."


def _configure_shell_path(directory: Path) -> str:
    """Configure the owning shell's startup files and return its PATH command."""
    home = Path.home()
    shell = Path(os.environ.get("SHELL", "/bin/sh")).name
    export = f'export PATH={shlex.quote(str(directory))}:"$PATH"'
    line = (
        f'case ":$PATH:" in *:{shlex.quote(str(directory))}:*) ;; *) {export} ;; esac'
    )
    if shell == "zsh":
        startups = [Path(os.environ.get("ZDOTDIR", str(home))) / ".zshrc"]
    elif shell == "bash":
        login = next(
            (
                home / name
                for name in (".bash_profile", ".bash_login", ".profile")
                if (home / name).exists()
            ),
            home / ".profile",
        )
        startups = [home / ".bashrc", login]
    elif shell == "fish":
        startups = [
            Path(os.environ.get("XDG_CONFIG_HOME", str(home / ".config")))
            / "fish/conf.d/alira.fish"
        ]
        export = line = f"fish_add_path --path {shlex.quote(str(directory))}"
    else:
        startups = [home / ".profile"]
    for startup in startups:
        previous = startup.read_text(encoding="utf-8") if startup.exists() else ""
        if line not in previous.splitlines():
            startup.parent.mkdir(parents=True, exist_ok=True)
            with startup.open("a", encoding="utf-8") as stream:
                stream.write(f"\n{_MARKER}\n{line}\n")
    return export


def _configure_windows_path(directory: Path) -> None:
    """Persist a user PATH entry once and notify desktop environment owners."""
    import ctypes
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        "Environment",
        0,
        winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE,
    ) as key:
        try:
            previous, _ = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            previous = ""
        entries = {
            ntpath.normcase(ntpath.normpath(ntpath.expandvars(item)))
            for item in previous.split(";")
            if item
        }
        if ntpath.normcase(ntpath.normpath(str(directory))) not in entries:
            winreg.SetValueEx(
                key,
                "Path",
                0,
                winreg.REG_EXPAND_SZ,
                f"{directory};{previous}" if previous else str(directory),
            )
            ctypes.windll.user32.SendMessageTimeoutW(
                0xFFFF, 0x001A, 0, ctypes.c_wchar_p("Environment"), 0x0002, 5000, None
            )


def install_command() -> Path:
    """Publish a launcher for this interpreter in the user's command path.

    Use ~/.local/bin on POSIX and ~/bin on Windows. If that directory is absent
    from PATH, add it to the current shell's startup files
    and print the export needed by the already-running parent shell. On Windows,
    write a .cmd launcher to ~/bin and persist the user PATH with winreg.

    Returns:
        Absolute launcher path. The launcher invokes this environment's Python
        directly, so running Alira does not require uv or an activated environment.

    Raises:
        FileExistsError: The destination contains a command not created by Alira.
        OSError: Publishing the launcher or updating the user shell setup failed.

    The environment must remain installed at its current location. This operation
    installs no packages and does not duplicate the module dependency environment.
    """
    home = Path.home()
    paths = [Path(item).expanduser() for item in os.get_exec_path() if item]
    directory = home / ("bin" if os.name == "nt" else ".local/bin")
    directory.mkdir(parents=True, exist_ok=True)
    launcher = directory / ("alira.cmd" if os.name == "nt" else "alira")
    current_command = Path(sys.argv[0])
    already_installed = (
        launcher.exists()
        and current_command.is_file()
        and launcher.samefile(current_command)
    )
    if launcher.exists() or launcher.is_symlink():
        if not already_installed and (
            launcher.is_symlink() or _MARKER.encode() not in launcher.read_bytes()
        ):
            raise FileExistsError(f"Existing command is preserved: {launcher}")
    if os.name == "nt":
        content = f'@echo off\nrem {_MARKER}\n"{sys.executable}" -m alira.main %*\n'
    else:
        content = f'#!/bin/sh\n{_MARKER}\nexec {shlex.quote(sys.executable)} -m alira.main "$@"\n'
    if not already_installed:
        launcher.write_text(content, encoding="utf-8")
        launcher.chmod(0o755)
    if directory not in paths:
        if os.name == "nt":
            _configure_windows_path(directory)
            print(f'Start a new terminal, or run: set "PATH={directory};%PATH%"')
        else:
            export = _configure_shell_path(directory)
            print(f"For this terminal, run: {export}")
    print(f"Installed global command: {launcher}")
    return launcher


def offer_command_install() -> None:
    """Ask once on an interactive, argument-free invocation; accept only y/Y.

    Declining is remembered under ~/.alira. EOF and noninteractive input leave
    the question pending for a later terminal invocation. Installation errors
    propagate without marking the prompt complete, allowing a later retry.
    """
    marker = Path(config.ALIRA_HOME) / "command-install.json"
    if marker.exists() or not sys.stdin.isatty():
        return
    try:
        answer = input(
            "Install a global alira command for this Python environment? [y/N]: "
        )
    except EOFError:
        return
    if answer in {"y", "Y"}:
        install_command()
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('{"prompted": true}\n', encoding="utf-8")
