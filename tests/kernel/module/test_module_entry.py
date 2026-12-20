"""Module entries receive initialized instances and participate in startup."""

import asyncio
from contextlib import asynccontextmanager
from importlib import import_module
from uuid import uuid4

import pytest

from alira.cli import entrypoint
from alira.kernel.module import ModuleLoadError


@pytest.fixture
def sources(tmp_path, monkeypatch, module_manager_factory):
    package = f"entry_modules_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)

    def create(name, entry="", *, requires=()):
        folder = root / name
        folder.mkdir()
        (folder / "__init__.py").touch()
        (folder / "module.yaml").write_text(
            f"name: {name}\nversion: '1'\nrequired_modules: {list(requires)!r}\n"
        )
        (folder / "main.py").write_text(
            "import asyncio\n"
            "from alira.kernel.module import BaseModule\n"
            "class Module(BaseModule):\n"
            "    async def startup(self): self.calls = ['startup']\n"
            "    async def shutdown(self): self.calls.append('shutdown')\n" + entry
        )

    return manager, create


async def test_cli_routes_quoted_arguments_and_prints_returns_after_all_plans(
    sources, monkeypatch, capsys
):
    manager, create = sources
    create(
        "base",
        "def module_entry(module, command, *, count):\n"
        "    assert module.calls == ['startup']\n"
        "    module.args = (command,)\n"
        "    module.kwargs = {'count': count}\n"
        "    module.calls.append('entry')\n"
        "    return f'base: {command}, count={count}'\n",
    )
    create(
        "child",
        "async def module_entry(module, command, *, title, no_sync=False):\n"
        "    await asyncio.sleep(0)\n"
        "    module.args = (command,)\n"
        "    module.kwargs = {'title': title, 'no_sync': no_sync}\n"
        "    module.calls.append('entry')\n"
        "    return f'child: {command}, title={title}, no_sync={no_sync}'\n",
        requires=("base",),
    )
    create("legacy")
    monkeypatch.setattr(entrypoint, "module_manager", manager)
    monkeypatch.setattr("alira.cli.application.print_logo", lambda: None)
    monkeypatch.setattr("alira.cli.application.logger.info", lambda message: None)

    @asynccontextmanager
    async def lifespan():
        try:
            yield
        finally:
            await manager.stop()

    monkeypatch.setattr("alira.cli.application.lifespan", lifespan)
    loaded = asyncio.Event()
    load = manager.load

    async def loading(*names, **kwargs):
        await load(*names, **kwargs)
        loaded.set()

    monkeypatch.setattr(manager, "load", loading)
    # Each grouped string is one shell positional; inner quotes preserve spaces.
    task = asyncio.create_task(
        entrypoint.run(
            [
                "run",
                "--no-sync",
                'child serve --title "hello world" --no-sync',
                "base describe --count -2",
                "legacy",
            ]
        )
    )
    try:
        await asyncio.wait_for(loaded.wait(), 2)
        assert manager.loaded == {"base", "child", "legacy"}
        assert manager.modules["child"].args == ("serve",)
        assert manager.modules["child"].kwargs == {
            "title": "hello world",
            "no_sync": True,
        }
        assert manager.modules["base"].args == ("describe",)
        assert manager.modules["base"].kwargs == {"count": "-2"}
        assert manager.modules["child"].calls == ["startup", "entry"]
        lines = capsys.readouterr().out.splitlines()
        assert lines == [
            "modules load success: base -> child",
            "modules load success: legacy",
            "child: serve, title=hello world, no_sync=True",
            "base: describe, count=-2",
        ]
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert manager.modules["child"].calls == ["startup", "entry", "shutdown"]


async def test_entry_finishes_before_dependents_and_output_waits_for_all_modules(
    sources, capsys
):
    manager, create = sources
    create(
        "base",
        "entered = asyncio.Event()\n"
        "release = asyncio.Event()\n"
        "async def module_entry(module, *args):\n"
        "    entered.set()\n"
        "    await release.wait()\n"
        "    return 'base ready'\n",
    )
    create(
        "child",
        "def module_entry(module, *args): return 'child ready'\n",
        requires=("base",),
    )
    create("fast", "def module_entry(module, *args): return 'fast ready'\n")
    manager.discover()
    base = import_module(f"{manager.package}.base.main")
    task = asyncio.create_task(manager.load("child", "fast"))
    try:
        await asyncio.wait_for(base.entered.wait(), 2)
        assert not hasattr(manager.modules["child"], "calls")
        assert capsys.readouterr().out == ""
        base.release.set()
        await task
        assert capsys.readouterr().out.splitlines() == [
            "modules load success: base -> child",
            "modules load success: fast",
            "child ready",
            "base ready",
            "fast ready",
        ]
    finally:
        base.release.set()
        await task
        await manager.stop()


@pytest.mark.parametrize("failure", ["raise ValueError('entry failed')", "return 42"])
async def test_entry_failure_cleans_resources_and_skips_dependents(
    sources, capsys, failure
):
    manager, create = sources
    create("broken", f"def module_entry(module, *args): {failure}\n")
    create("child", requires=("broken",))
    create("independent", "def module_entry(module, *args): return 'still running'\n")
    await manager.load("child", "independent")
    assert manager.loaded == {"independent"}
    assert manager.modules["broken"].calls == ["startup", "shutdown"]
    assert not hasattr(manager.modules["child"], "calls")
    output = capsys.readouterr()
    assert output.out.splitlines()[-1] == "still running"
    assert "[module:broken] startup failed" in output.err
    await manager.stop()


async def test_cancellation_during_entry_cleans_module_once(sources):
    manager, create = sources
    create(
        "base",
        "entered = asyncio.Event()\n"
        "async def module_entry(module, *args):\n"
        "    entered.set()\n"
        "    await asyncio.Event().wait()\n",
    )
    create("child", requires=("base",))
    manager.discover()
    base = import_module(f"{manager.package}.base.main")
    task = asyncio.create_task(manager.load("child"))
    await asyncio.wait_for(base.entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await manager.stop()
    assert manager.modules["base"].calls == ["startup", "shutdown"]
    assert not hasattr(manager.modules["child"], "calls")
    assert not manager.loaded


@pytest.mark.parametrize(
    "options",
    [
        {"module_args": {"legacy": ["serve"]}},
        {"module_args": {"missing": []}},
        {"module_kwargs": {"legacy": {"mode": "serve"}}},
        {"module_kwargs": {"missing": {"mode": "serve"}}},
    ],
)
async def test_invalid_argument_targets_fail_before_startup(sources, options):
    manager, create = sources
    create("legacy")
    with pytest.raises(ModuleLoadError):
        await manager.load("legacy", **options)
    assert not hasattr(manager.modules["legacy"], "calls")


@pytest.mark.parametrize(
    "entry, expected",
    [
        ("def module_entry(module, *args): return None\n", []),
        ("def module_entry(module, *args): return ''\n", [""]),
    ],
)
async def test_entry_without_cli_arguments_and_optional_output(
    sources, capsys, entry, expected
):
    manager, create = sources
    create("demo", entry)
    await manager.load("demo")
    assert capsys.readouterr().out.splitlines() == [
        "modules load success: demo",
        *expected,
    ]
    await manager.stop()


async def test_non_callable_entry_does_not_publish_discovery(sources):
    manager, create = sources
    create("valid", "def module_entry(module, *args): return 'ready'\n")
    create("invalid", "module_entry = 42\n")
    with pytest.raises(ModuleLoadError, match="module_entry must be callable"):
        manager.discover()
    assert not manager.modules


async def test_failed_startup_never_calls_entry(sources):
    manager, create = sources
    create("demo", "def module_entry(module, *args): module.entry_called = True\n")
    manager.discover()

    async def fail():
        manager.modules["demo"].calls = ["startup"]
        raise RuntimeError("startup failed")

    manager.modules["demo"].startup = fail
    await manager.load("demo")
    assert not hasattr(manager.modules["demo"], "entry_called")
    assert manager.modules["demo"].calls == ["startup", "shutdown"]
