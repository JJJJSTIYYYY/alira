"""Quoted module groups distinguish positional values from named options."""

import pytest

from alira.cli.commands.run import parse_module_arguments
from alira.cli.parser import build_parser


@pytest.mark.parametrize(
    "group, args, kwargs",
    [
        ('demo describe --label "hello world"', ["describe"], {"label": "hello world"}),
        (
            "demo first --label='hello world' --count=-2 last",
            ["first", "last"],
            {"label": "hello world", "count": "-2"},
        ),
        ("demo --label ''", [], {"label": ""}),
        (
            "demo --verbose --no-sync --count -2",
            [],
            {"verbose": True, "no_sync": True, "count": "-2"},
        ),
        ("demo -- --label hello", ["--label", "hello"], {}),
        ("demo --label=--literal", [], {"label": "--literal"}),
        ("demo -2 -x", ["-2", "-x"], {}),
    ],
)
def test_module_argument_binding(group, args, kwargs):
    assert parse_module_arguments(build_parser(), [group]) == (
        ["demo"],
        {"demo": args},
        {"demo": kwargs},
    )
