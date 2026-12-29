"""A second Alira process controls the original host across source updates."""

import json
import os
import signal
import socket
import subprocess
import sys
import time

import pytest


@pytest.mark.parametrize("cold_target", [False, True])
def test_cli_reuses_the_running_host_when_an_earlier_port_becomes_free(tmp_path, cold_target):
    home = tmp_path / "home"
    settings = home / ".alira" / "config.yaml"
    settings.parent.mkdir(parents=True)
    env = os.environ | {"HOME": str(home), "USERPROFILE": str(home), "UV_OFFLINE": "1"}
    command = [sys.executable, "-m", "alira.main"]
    demo = tmp_path / "demo"
    (demo / "src").mkdir(parents=True)
    events = tmp_path / "events"

    def publish(version):
        (demo / "module.yaml").write_text(f"name: demo\nversion: '{version}'\n")
        (demo / "main.py").write_text(
            "import os\n"
            "from pathlib import Path\n"
            "from alira.kernel import BaseModule\n"
            "class Demo(BaseModule):\n"
            "    def record(self, action):\n"
            f"        with Path({str(events)!r}).open('a') as stream:\n"
            f"            print(os.getpid(), action, 'code-{version}', self.version, file=stream)\n"
            "    async def startup(self): self.record('start')\n"
            "    async def shutdown(self): self.record('stop')\n"
        )

    def cli(*args, success=True):
        result = subprocess.run(
            [*command, *args], cwd=tmp_path, env=env, capture_output=True, text=True,
            timeout=15, check=False,
        )
        if success:
            assert result.returncode == 0, result.stdout + result.stderr
        else:
            assert result.returncode > 0, result.stdout + result.stderr
            assert "Traceback" not in result.stderr
        return result.stdout

    publish(1)
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        with socket.socket() as available:
            available.bind(("127.0.0.1", 0))
            address = available.getsockname()
        ports = [occupied.getsockname()[1], address[1]]
        settings.write_text(json.dumps({"HOTRELOAD": {"ports": ports}}))
        cli("add", "hotreload", str(demo), "--no-sync")
        log = tmp_path / "host.log"
        with log.open("w") as output:
            host = subprocess.Popen(
                [*command, "run", "hotreload demo" if cold_target else "hotreload"],
                cwd=tmp_path, env=env,
                stdout=output, stderr=subprocess.STDOUT,
            )
        try:
            deadline = time.monotonic() + 15
            while True:
                if host.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(f"Host did not start on {address}: {log.read_text()}")
                with socket.socket() as probe:
                    if probe.connect_ex(address) == 0:
                        break
                time.sleep(0.02)
            # A newly vacant lower port must never create a second host.
            occupied.close()
            status = json.loads(cli("run", "reload --status"))
            assert status["pid"] == host.pid and "hotreload" in status["loaded"]
            if not cold_target:
                started = json.loads(cli("run", "hotreload demo"))
                assert started["started"] == ["demo"]
            assert "demo" in json.loads(cli("run", "hotreload"))["loaded"]
            assert events.read_text().splitlines() == [f"{host.pid} start code-1 1"]

            publish(2)
            result = json.loads(cli("run", "reload demo"))
            assert result["restored"] == ["demo"] and result["instance"] == status["instance"]
            cli("run", "hotreload missing_target", success=False)
            cli("run", "hotreload demo --unload")
            status = json.loads(cli("run", "reload --status"))
            assert status["disabled"] == ["demo"] and "demo" not in status["loaded"]
            cli("run", "hotreload demo")
            host.send_signal(signal.SIGTERM)
            assert host.wait(timeout=10) == 0, log.read_text()
        finally:
            if host.poll() is None:
                host.kill()
                host.wait(timeout=5)

    assert events.read_text().splitlines() == [
        f"{host.pid} {action} code-{version} {version}"
        for version in (1, 2, 2)
        for action in ("start", "stop")
    ]
    with socket.socket() as probe:
        assert probe.connect_ex(address) != 0
    cli("run", "reload --status", success=False)
