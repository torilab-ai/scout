"""Patch a name in every module of a split Scout package that holds it.

The MCP tools are split across scout_mobile/mcp_tools/<group>.py and the driver across scout_mobile/driver/<part>.py,
so a shared helper or constant (say _library_dashboard, ROOT) is a global in each module that uses it. Patching it in
one module would miss the others, so these patch all of them (the package itself included) with the same object and
yield it, like unittest.mock.patch.object."""
from __future__ import annotations

import importlib
import pkgutil
from contextlib import ExitStack, contextmanager
from unittest import mock

import scout_mobile.driver as driver_package
import scout_mobile.mcp_tools as tools_package


def _modules(package):
    return [package] + [importlib.import_module(f'{package.__name__}.{info.name}') for info in pkgutil.iter_modules(package.__path__)]


TOOL_MODULES = _modules(tools_package)
DRIVER_MODULES = _modules(driver_package)


@contextmanager
def _patch_all(modules, name, new=mock.DEFAULT, **kwargs):
    holders = [module for module in modules if name in vars(module)]
    if not holders:raise AttributeError(f'No module has {name!r}.')
    if new is mock.DEFAULT:new = mock.MagicMock(**kwargs)
    with ExitStack() as stack:
        for module in holders:stack.enter_context(mock.patch.object(module, name, new))
        yield new


def patch_tools(name, new=mock.DEFAULT, **kwargs):
    return _patch_all(TOOL_MODULES, name, new, **kwargs)


def patch_driver(name, new=mock.DEFAULT, **kwargs):
    return _patch_all(DRIVER_MODULES, name, new, **kwargs)
