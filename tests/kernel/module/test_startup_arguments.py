"""Startup receives CLI arguments, returns output and owns partial resources."""

import asyncio
import textwrap
from importlib import import_module
from uuid import uuid4

import pytest

from alira.cli import entrypoint
from alira.kernel.module import ModuleLoadError


@pytest.fixture
def sources(tmp_path, monkeypatch, module_manager_factory):
    package = f"startup_modules_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)

    def create(
        name,
        startup="async def startup(self, *args, **kwargs): self.calls = ['startup']\n",
        *,
        requires=(),
        globals_code="",
    ):
        folder = root / name
        folder.mkdir()
        (folder / "__init__.py").touch()
        (folder / "module.yaml").write_text(
            f"name: {name}\nversion: '1'\nrequired_modules: {list(requires)!r}\n"
        )
        (folder / "main.py").write_text(
            "import asyncio\n"
            "from alira.kernel.module import BaseModule\n" + globals_code +
            "class Module(BaseModule):\n" + textwrap.indent(startup, "    ") +
            "    async def shutdown(self): self.calls = getattr(self, 'calls', []) + ['shutdown']\n"
        )

    return manager, create


async def test_cli_routes_quoted_arguments_and_prints_returns_after_all_plans(
    sources, monkeypatch, capsys, module_kernel,
):
    manager, create = sources
    create(
        "base",
        "async def startup(self, command, *, count):\n"
        "    self.calls = ['startup']\n"
        "    self.args = (command,)\n"
        "    self.kwargs = {'count': count}\n"
        "    return f'base: {command}, count={count}'\n",
    )
    create(
        "child",
        "async def startup(self, command, *, title, no_sync=False):\n"
        "    self.calls = ['startup']\n"
        "    await asyncio.sleep(0)\n"
        "    self.args = (command,)\n"
        "    self.kwargs = {'title': title, 'no_sync': no_sync}\n"
        "    return f'child: {command}, title={title}, no_sync={no_sync}'\n",
        requires=("base",),
    )
    create("legacy")
    monkeypatch.setattr("alira.cli.application.module_manager", manager)
    application = import_module("alira.cli.application")
    monkeypatch.setattr(application, "print_logo", lambda: None)
    monkeypatch.setattr(application.logger, "info", lambda message: None)
    monkeypatch.setattr(application.logger, "debug", lambda message: None)
    loaded = asyncio.Event()
    load = manager._start_modules

    async def loading(*names, **kwargs):
        await load(*names, **kwargs)
        loaded.set()

    monkeypatch.setattr(manager, "_start_modules", loading)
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
        assert manager.modules["child"].calls == ["startup"]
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
    assert manager.modules["child"].calls == ["startup", "shutdown"]


async def test_startup_finishes_before_dependents_and_output_waits_for_all_modules(
    sources, capsys
):
    manager, create = sources
    create(
        "base",
        "async def startup(self, *args):\n"
        "    self.calls = ['startup']\n"
        "    entered.set()\n"
        "    await release.wait()\n"
        "    return 'base ready'\n",
        globals_code="entered = asyncio.Event()\nrelease = asyncio.Event()\n",
    )
    create(
        "child",
        "async def startup(self, *args):\n"
        "    self.calls = ['startup']\n"
        "    return 'child ready'\n",
        requires=("base",),
    )
    create("fast", "async def startup(self, *args): return 'fast ready'\n")
    manager.discover()
    base = import_module(f"{manager.package}.base.main")
    task = asyncio.create_task(manager._start_modules("child", "fast"))
    try:
        await asyncio.wait_for(base.entered.wait(), 2)
        assert not hasattr(manager.modules["child"], "calls")
        assert "child" not in manager.loaded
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


@pytest.mark.parametrize("failure", ["raise ValueError('startup failed')", "return 42"])
async def test_startup_failure_cleans_resources_and_skips_dependents(
    sources, capsys, failure
):
    manager, create = sources
    create(
        "broken",
        "async def startup(self, *args):\n"
        "    self.calls = ['startup']\n"
        f"    {failure}\n",
    )
    create("child", requires=("broken",))
    create("independent", "async def startup(self, *args): return 'still running'\n")
    await manager._start_modules("child", "independent")
    assert manager.loaded == {"independent"}
    assert manager.modules["broken"].calls == ["startup", "shutdown"]
    assert not hasattr(manager.modules["child"], "calls")
    output = capsys.readouterr()
    assert output.out.splitlines()[-1] == "still running"
    assert "[module:broken] startup failed" in output.err
    await manager.stop()


async def test_cancellation_during_startup_cleans_module_once(sources):
    manager, create = sources
    create(
        "base",
        "async def startup(self, *args):\n"
        "    self.calls = ['startup']\n"
        "    entered.set()\n"
        "    await asyncio.Event().wait()\n",
        globals_code="entered = asyncio.Event()\n",
    )
    create("child", requires=("base",))
    manager.discover()
    base = import_module(f"{manager.package}.base.main")
    task = asyncio.create_task(manager._start_modules("child"))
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
        {"module_args": {"missing": []}},
        {"module_kwargs": {"missing": {"mode": "serve"}}},
    ],
)
async def test_invalid_argument_targets_fail_before_startup(sources, options):
    manager, create = sources
    create("legacy")
    with pytest.raises(ModuleLoadError):
        await manager._start_modules("legacy", **options)
    assert not hasattr(manager.modules["legacy"], "calls")


@pytest.mark.parametrize(
    "startup, expected",
    [
        ("async def startup(self, *args): return None\n", []),
        ("async def startup(self, *args): return ''\n", [""]),
    ],
)
async def test_startup_without_cli_arguments_and_optional_output(
    sources, capsys, startup, expected
):
    manager, create = sources
    create("demo", startup)
    await manager._start_modules("demo")
    assert capsys.readouterr().out.splitlines() == [
        "modules load success: demo",
        *expected,
    ]
    await manager.stop()


async def test_startup_signature_failure_is_isolated_and_cleans_resources(sources):
    manager, create = sources
    create("strict", "async def startup(self): return None\n")
    create("independent")
    await manager._start_modules("strict", "independent", module_args={"strict": ["unexpected"]})
    assert manager.loaded == {"independent"}
    assert manager.modules["strict"].calls == ["shutdown"]
    await manager.stop()
