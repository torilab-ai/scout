"""Patch a name in every Scout MCP tool module that holds it.

The tools are split across scout_mobile/mcp_tools/<group>.py, and a shared helper (say _library_dashboard) is a global
in each group that uses it. Patching it in one module would miss the others, so this patches all of them with the
same object and yields it, like unittest.mock.patch.object."""
from __future__ import annotations

import importlib
import pkgutil
from contextlib import ExitStack, contextmanager
from unittest import mock

import scout_mobile.mcp_tools as package

MODULES = [importlib.import_module(f'{package.__name__}.{info.name}') for info in pkgutil.iter_modules(package.__path__)]


@contextmanager
def patch_tools(name, new=mock.DEFAULT, **kwargs):
    holders = [module for module in MODULES if hasattr(module, name)]
    if not holders:raise AttributeError(f'No MCP tool module has {name!r}.')
    if new is mock.DEFAULT:new = mock.MagicMock(**kwargs)
    with ExitStack() as stack:
        for module in holders:stack.enter_context(mock.patch.object(module, name, new))
        yield new
