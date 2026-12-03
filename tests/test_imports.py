"""Every module must import cleanly (catches syntax errors in code paths no other test touches)."""

import importlib
import pkgutil

import pytest

import agent
import ui.views

MODULES = sorted(
    {m.name for m in pkgutil.walk_packages(agent.__path__, "agent.")}
    | {m.name for m in pkgutil.walk_packages(ui.views.__path__, "ui.views.")}
)


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name):
    importlib.import_module(name)
