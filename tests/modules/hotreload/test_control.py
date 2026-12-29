"""Exercise real event dispatch, deployment and source re-import in one process."""

import asyncio
from importlib import import_module
from pathlib import Path
from uuid import uuid4

import pytest

from alira.kernel import DependencyError, ModuleLoadError, bus
from alira.kernel.comlink import NotificationDTO
from alira.modules.hotreload import main
from alira.modules.hotreload.src.shared import (
    HOTRELOAD_CHANGE,
    HOTRELOAD_UPGRADED,
    ModuleUpgraded,
    reload_modules,
    unload_modules,
)
from alira.shared.type import ModuleNotLoadedError


@pytest.fixture
async def control(tmp_path, module_manager_factory, monkeypatch):
    package = f"hotreload_test_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    monkeypatch.setattr(main, "module_manager", manager)
    manager.register(main.Module("hotreload", "0.1.0", alias=["reload"]))

    def write(name, *requires, version="1", code="old", fail=False, aliases=()):
        directory = root / name
        directory.mkdir(exist_ok=True)
        (directory / "module.yaml").write_text(
            f"name: {name}\nversion: '{version}'\nrequired_modules: {list(requires)!r}\n"
            f"alias: {list(aliases)!r}\n"
        )
        (directory / "main.py").write_text(
            "from alira.kernel import BaseModule\n"
            "class Module(BaseModule):\n"
            "    async def startup(self, *args, **kwargs):\n"
            f"        self.state = ({code!r}, args, kwargs)\n"
            f"        if {fail!r}: raise RuntimeError('broken startup')\n"
        )

    write("base")
    write("child", "base>=1")
    write("leaf", "child")
    write("peer")
    await manager.add("leaf", "peer", no_sync=True)
    await manager.run("hotreload", no_sync=True)
    try:
        await manager.run(
            "leaf", "peer", protect_running=True,
            module_args={"child": ("profile",)}, module_kwargs={"child": {"flag": True}},
        )
        yield manager, write
    finally:
        await manager.stop()


async def test_cascade_reloads_changed_sources_arguments_and_notifies_upgrade(control):
    manager, write = control
    peer = manager.modules["peer"]
    result = await unload_modules("base")
    assert result.unloaded == {"base", "child", "leaf"}
    assert result.disabled == {"base"}
    assert result.pending == {"child", "leaf"}
    assert manager.loaded == {"peer", "hotreload"}

    write("child", "base>=1", "extra", version="2", code="new")
    write("extra")
    async with bus.expect_event(HOTRELOAD_UPGRADED, module="hotreload", time_out=5) as waiter:
        result = await reload_modules("base")
        notification = await waiter.wait()
    assert notification.context.data == ModuleUpgraded("child", "1", "2")
    assert result.restored == {"base", "child", "leaf"}
    assert not result.pending
    assert not result.failed
    assert not result.disabled
    assert manager.loaded == {"base", "child", "leaf", "extra", "peer", "hotreload"}
    assert manager.modules["peer"] is peer
    assert manager.modules["child"].state == ("new", ("profile",), {"flag": True})
    assert manager.list()["child"] == "2"


@pytest.mark.parametrize("rediscover", [False, True])
async def test_disabling_a_pending_module_breaks_automatic_recovery(control, rediscover):
    manager, _ = control
    await unload_modules("base")
    result = await unload_modules("child")
    assert result.disabled == {"base", "child"}
    assert result.pending == {"leaf"}
    if rediscover:
        manager.discover(names=["child"], incremental=True)
    result = await reload_modules("base")
    assert result.restored == {"base"}
    assert result.pending == {"leaf"}
    assert result.disabled == {"child"}
    assert manager.loaded == {"base", "peer", "hotreload"}
    result = await reload_modules("child")
    assert result.restored == {"child", "leaf"}
    assert manager.modules["child"].state == ("old", ("profile",), {"flag": True})


async def test_discovery_alone_does_not_replace_saved_startup_arguments(control):
    manager, _ = control
    await unload_modules("base")
    manager.discover(names=["child"], incremental=True)

    result = await reload_modules("base")
    assert manager.modules["child"].state == ("old", ("profile",), {"flag": True})
    assert result.restored == {"base", "child", "leaf"}


@pytest.mark.parametrize("keep_source", [True, False])
async def test_recovery_skips_removed_deployments_behind_a_disabled_module(
    control, tmp_path, keep_source,
):
    manager, _ = control
    await unload_modules("base")
    await unload_modules("child")
    await manager.remove("child", "leaf", no_sync=True)
    if not keep_source:
        (manager.modules_dir / "child").rename(tmp_path / "removed-child")

    result = await reload_modules("base")
    assert result.restored == {"base"}
    assert result.disabled == {"child"}
    assert result.pending == {"leaf"}
    assert manager.deployments.isdisjoint({"child", "leaf"})


async def test_importing_a_listener_while_pending_does_not_pin_old_dependencies(control):
    manager, write = control
    await unload_modules("base")
    await unload_modules("child")
    (manager.modules_dir / "leaf" / "listener.py").write_text(
        "from alira.kernel.comlink import bus\n"
        "@bus.subscriber\n"
        "class Listener:\n"
        "    @bus.handles('ready', module='leaf')\n"
        "    async def receive(self, event): pass\n"
    )
    import_module(f"{manager.package}.leaf.listener")
    write("leaf", "base", version="2")

    result = await reload_modules("base")
    assert result.restored == {"base", "leaf"}
    assert result.disabled == {"child"}
    assert "child" not in manager.loaded
    assert manager.modules["leaf"].version == "2"
    assert manager.modules["leaf"].required_modules == ["base"]


async def test_recovery_refreshes_code_imported_while_pending(control):
    manager, write = control
    await unload_modules("base")
    import_module(f"{manager.package}.child.main")
    write("child", "base", version="2", code="new")

    await reload_modules("base")
    assert manager.modules["child"].version == "2"
    assert manager.modules["child"].state == ("new", ("profile",), {"flag": True})


async def test_all_prerequisites_must_be_available(control):
    manager, write = control
    write("child", "base", "peer")
    await reload_modules("child")
    await unload_modules("base")
    await unload_modules("peer")
    result = await reload_modules("base")
    assert result.pending == {"child", "leaf"}
    assert manager.loaded == {"base", "hotreload"}
    result = await reload_modules("peer")
    assert result.restored == {"peer", "child", "leaf"}


@pytest.mark.parametrize("prerequisite", ["peer", "extra"])
async def test_same_version_changes_prerequisites_and_refreshes_deployment(control, prerequisite):
    manager, write = control
    if prerequisite == "extra":
        write("extra")
    write("child", prerequisite, aliases=("worker",))
    await reload_modules("base")
    await manager.lock(check=True)
    assert prerequisite in manager.loaded
    assert manager.modules["child"].required_modules == [prerequisite]
    assert (await unload_modules("base")).unloaded == {"base"}
    assert (await unload_modules("worker")).disabled == {"base", "child"}
    write("child", prerequisite, aliases=("new_worker",))
    result = await reload_modules("child")
    assert result.restored == {"child", "leaf"}
    assert manager.preview_unload("new_worker").targets == ("child",)


async def test_updated_pending_module_can_drop_its_old_prerequisite(control):
    manager, write = control
    await unload_modules("base")
    write("child", "peer", version="2")
    result = await reload_modules("peer")
    assert result.restored == {"peer", "child", "leaf"}
    assert result.disabled == {"base"}
    assert "base" not in manager.loaded


async def test_invalid_replacement_preserves_running_instances(control):
    manager, write = control
    original = dict(manager.modules)
    write("child", "base>=2")
    with pytest.raises(DependencyError, match="version conflict"):
        await reload_modules("base")
    assert dict(manager.modules) == original
    assert manager.loaded == original.keys()


async def test_declaration_changed_during_shutdown_requires_a_new_preflight(control):
    manager, write = control

    async def change_source():
        write("child", "peer", code="changed")

    manager.modules["child"].shutdown = change_source
    with pytest.raises(ModuleLoadError, match="selection changed"):
        await reload_modules("base")
    assert manager.loaded == {"hotreload", "peer"}

    result = await reload_modules("base")
    assert result.restored == {"base", "child", "leaf"}
    assert manager.modules["child"].required_modules == ["peer"]
    assert manager.modules["child"].state == ("changed", ("profile",), {"flag": True})


async def test_unsupported_requirement_marker_is_rejected_before_shutdown(control):
    manager, _ = control
    original = dict(manager.modules)
    manifest = manager.modules_dir / "child" / "module.yaml"
    manifest.write_text(
        manifest.read_text() + """requirements: ['demo; "example" in dependency_groups']\n"""
    )
    with pytest.raises(DependencyError, match="Invalid Python requirement"):
        await reload_modules("base")
    assert dict(manager.modules) == original
    assert manager.loaded == original.keys()


async def test_failed_startup_retries_with_repaired_source_and_original_arguments(control):
    manager, write = control
    write("child", "base", fail=True)
    result = await reload_modules("base")
    assert result.restored == {"base"}
    assert result.failed == result.pending == {"child", "leaf"}
    assert manager.loaded == {"base", "peer", "hotreload"}
    write("child", "base", code="ok")
    result = await reload_modules("child")
    assert result.restored == {"child", "leaf"}
    assert not result.pending
    assert manager.modules["child"].state == ("ok", ("profile",), {"flag": True})


async def test_failed_import_preserves_recovery_records(control):
    manager, write = control
    (manager.modules_dir / "child" / "main.py").write_text("raise RuntimeError('broken import')")
    with pytest.raises(RuntimeError, match="broken import"):
        await reload_modules("base")
    assert manager.loaded == {"hotreload", "peer"}
    write("child", "base", code="ok")
    result = await reload_modules("base")
    assert result.restored == {"base", "child", "leaf"}
    assert manager.modules["child"].state == ("ok", ("profile",), {"flag": True})


async def test_direct_start_supersedes_old_snapshot(control):
    manager, _ = control
    await unload_modules("base")
    await manager.run("base", protect_running=True, module_args={"base": ["new"]})
    result = await reload_modules("base")
    assert result.unloaded == {"base"}
    assert result.restored == {"base", "child", "leaf"}
    assert manager.modules["base"].state == ("old", ("new",), {})


async def test_control_refuses_self_unload_and_is_not_available_after_stop(control):
    manager, _ = control
    with pytest.raises(ModuleLoadError, match="cannot unload hotreload"):
        await unload_modules("reload")
    assert (await manager.check_health("hotreload"))["hotreload"]["health"]
    await manager.stop()
    with pytest.raises(ModuleNotLoadedError):
        await reload_modules("base")


async def test_control_rejects_waiting_from_a_foreground_handler(control, comlink_test_sources):
    manager, _ = control
    comlink_test_sources(Path(__file__).parent, "test_control")
    errors = []

    @bus.subscribe("request", module="test_control", background=False)
    async def handler(event):
        try:
            await unload_modules("base")
        except RuntimeError as exc:
            errors.append(str(exc))

    await bus.post_and_wait(event_name="request", context=NotificationDTO(), time_out=5)
    assert errors == ["Run module control outside an active event handler chain"]
    assert "base" in manager.loaded


async def test_cancelled_wait_does_not_abandon_an_admitted_operation(control):
    manager, _ = control
    async with asyncio.timeout(5):
        async with manager.transaction():
            async with bus.expect_event(HOTRELOAD_CHANGE, module="hotreload") as waiter:
                caller = asyncio.create_task(unload_modules("base"))
                event = await waiter.wait()
            caller.cancel()
            with pytest.raises(asyncio.CancelledError):
                await caller
            assert "base" in manager.loaded
        result = await event.context.result.completion
    assert result.disabled == {"base"}
    assert result.pending == {"child", "leaf"}
    assert manager.loaded == {"peer", "hotreload"}


async def test_shutdown_cancels_a_request_waiting_for_the_transaction(control):
    manager, _ = control
    async with asyncio.timeout(5), manager.transaction():
        async with bus.expect_event(HOTRELOAD_CHANGE, module="hotreload") as waiter:
            request = asyncio.create_task(reload_modules("base"))
            await waiter.wait()
        await manager.stop()
        with pytest.raises(asyncio.CancelledError):
            await request
