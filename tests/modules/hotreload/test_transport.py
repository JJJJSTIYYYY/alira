"""Exercise actual loopback probes, owner election and peer shutdown."""

import asyncio
import json
import os
import socket

import pytest

from alira.kernel import DependencyError
from alira.modules.hotreload.src.server import ControlServer
from alira.modules.hotreload.src.shared.control import (
    ADDRESS,
    PROTOCOL,
    SERVICE,
    control_launch,
    deployment_id,
)
from alira.shared.application import config


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ALIRA_HOME", str(tmp_path))
    root = config.deployment_state_directory()
    root.mkdir(parents=True)
    settings = root / "config.yaml"

    def set_ports(*ports):
        settings.write_text(json.dumps({"HOTRELOAD": {"ports": ports}}))

    return set_ports


async def test_service_requires_authentication_and_closes_pending_probes(registry, unused_tcp_port):
    registry(unused_tcp_port)
    owner = ControlServer()
    key = config.deployment_state_directory() / "hotreload.key"
    await owner.start(())
    try:
        if os.name == "posix":
            assert key.stat().st_mode & 0o077 == 0
        reader, writer = await asyncio.open_connection(ADDRESS, unused_tcp_port)
        writer.write(b'{"action":"probe","nonce":"test"}\n')
        identity = json.loads(await reader.readline())
        assert identity["service"] == SERVICE
        assert identity["deployment"] == deployment_id()
        assert identity["protocol"] == PROTOCOL
        assert identity["pid"] == os.getpid()
        writer.write(b'{"proof":"not-authorized","action":"reload","names":["demo"]}\n')
        assert await asyncio.wait_for(reader.read(), 2) == b""
        writer.close()

        idle, connection = await asyncio.open_connection(ADDRESS, unused_tcp_port)
        idle_probe = b'{"action":"probe","nonce":"second"}\n'
        connection.write(idle_probe)
        assert json.loads(await idle.readline())["challenge"] != identity["challenge"]
    finally:
        await asyncio.wait_for(owner.stop(), 2)
    assert await idle.read() == b""
    connection.close()
    assert not key.exists()


async def test_owner_lock_survives_registry_change_and_failed_second_start(
    registry, unused_tcp_port_factory,
):
    first, second = unused_tcp_port_factory(), unused_tcp_port_factory()
    registry(first)
    owner = ControlServer()
    await owner.start(())
    try:
        key = config.deployment_state_directory() / "hotreload.key"
        original = key.read_bytes()
        registry(second)
        with pytest.raises(DependencyError, match="did not respond"):
            async with control_launch(["demo"], {}):
                pytest.fail("Duplicate application")
        other = ControlServer()
        try:
            with pytest.raises(DependencyError, match="already owns"):
                await other.start(())
        finally:
            await other.stop()
        assert key.read_bytes() == original
    finally:
        await owner.stop()
    async with control_launch(["demo"], {}) as local:
        assert local


async def test_all_ports_busy_fails_and_releases_owner_lock(registry):
    owner = ControlServer()
    with socket.socket() as occupied:
        occupied.bind((ADDRESS, 0))
        occupied.listen()
        registry(occupied.getsockname()[1])
        try:
            with pytest.raises(DependencyError, match="No available port"):
                await owner.start(())
        finally:
            await owner.stop()
    replacement = ControlServer()
    try:
        await replacement.start(())
        assert replacement.serving
    finally:
        await replacement.stop()


@pytest.mark.parametrize("peer", ["unrelated", "different_deployment", "incompatible"])
async def test_probe_does_not_send_commands_to_unmatched_peers(registry, peer):
    seen = []
    closed = asyncio.Event()

    async def listen(reader, writer):
        seen.append(json.loads(await reader.readline()))
        if peer == "unrelated":
            writer.write(b"not a hotreload server\n")
        else:
            reply = {
                "service": SERVICE,
                "deployment": "another" if peer == "different_deployment" else deployment_id(),
                "protocol": PROTOCOL + 1,
            }
            writer.write(json.dumps(reply).encode() + b"\n")
        seen.append(await reader.read())
        writer.close()
        closed.set()

    async with await asyncio.start_server(listen, ADDRESS, 0) as server:
        registry(server.sockets[0].getsockname()[1])
        if peer == "incompatible":
            with pytest.raises(DependencyError, match="Incompatible"):
                async with control_launch(["demo"], {}):
                    pytest.fail("Duplicate application")
        else:
            async with control_launch(["demo"], {}) as local:
                assert local
        await asyncio.wait_for(closed.wait(), 2)
    assert seen[0]["action"] == "probe" and "names" not in seen[0]
    assert seen[1] == b""


@pytest.mark.parametrize("ports", [[], [True], [65536], [0], ["8000"]])
async def test_invalid_registry_rejected_before_kernel_startup(registry, ports):
    registry(*ports)
    with pytest.raises(DependencyError, match="HOTRELOAD.ports"):
        async with control_launch(["demo"], {}):
            pytest.fail("Invalid registry accepted")


async def test_concurrent_cold_commands_send_both_requests_to_one_primary(
    registry, unused_tcp_port, module_manager_factory, tmp_path, monkeypatch,
):
    from alira.modules.hotreload import main

    registry(unused_tcp_port)
    package = "cold_start_example"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    monkeypatch.setattr(main, "module_manager", manager)
    manager.register(main.Module("hotreload", "0.1.0"))
    for name in ("first", "second"):
        folder = root / name
        folder.mkdir()
        (folder / "module.yaml").write_text(f"name: {name}\nversion: '1'\n")
        (folder / "main.py").write_text(
            "from alira.kernel import BaseModule\nclass Module(BaseModule): pass\n"
        )

    async def command(name):
        async with control_launch([name], {}) as primary:
            if primary:
                # Simulate slow dependency preparation before startup binds a port.
                await asyncio.sleep(0.15)
                await manager.run(
                    "hotreload", no_sync=True, module_args={"hotreload": [name]},
                )
            return primary

    try:
        roles = await asyncio.wait_for(asyncio.gather(command("first"), command("second")), 10)
        assert roles.count(True) == 1
        assert manager.loaded == {"hotreload", "first", "second"}
    finally:
        await manager.stop()


async def test_failed_launch_releases_unclaimed_lock_and_server_shutdown_releases_claim(
    registry, unused_tcp_port,
):
    registry(unused_tcp_port)
    with pytest.raises(DependencyError, match="preflight"):
        async with control_launch((), {}) as primary:
            assert primary
            raise DependencyError("preflight failed")

    async with control_launch((), {}) as primary:
        assert primary
        server = ControlServer()
        try:
            await server.start(())
        finally:
            await server.stop()
        # The application's lifetime can extend beyond a targeted service unload.
        async with control_launch((), {}) as next_primary:
            assert next_primary
