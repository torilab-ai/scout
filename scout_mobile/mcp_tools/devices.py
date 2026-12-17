"""MCP tools: devices, runner capabilities and environment diagnosis."""
from __future__ import annotations

from typing import Any, Literal
from ..core.config import load_local_env, getenv
from ..devices.device import AndroidDevice
from ..runner.capabilities import capabilities, diagnose
from ..jobs import dashboard_runtime
from .app import _read_run_json, _run_directory, _select_device, mcp


@mcp.tool()
def list_android_devices(adb: str | None = None) -> dict[str, Any]:
    """List authorized Android devices available to the local ADB runner."""
    load_local_env()
    adb_path = adb or getenv("ADB_PATH") or "adb"
    devices = AndroidDevice.connected(adb_path)
    return {"devices": devices, "count": len(devices), "adb": adb_path}


@mcp.tool()
def search_android_packages(query: str, serial: str | None = None, limit: int = 30, adb: str | None = None) -> dict[str, Any]:
    """Search third-party Android package IDs installed on a connected device, useful for setting a project's app ID."""
    query = query.strip().casefold()
    if not query or len(query) > 120:
        raise ValueError("query must be 1–120 characters.")
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100.")
    load_local_env()
    adb_path = adb or getenv("ADB_PATH") or "adb"
    device_serial = _select_device(adb_path, serial)
    output = AndroidDevice(device_serial, adb_path).command("shell", "pm", "list", "packages", "-3", timeout=20).stdout.decode(errors="replace")
    packages = sorted({line.removeprefix("package:").strip() for line in output.splitlines() if line.startswith("package:")})
    matches = [package for package in packages if query in package.casefold()]
    return {"device": device_serial, "query": query, "packages": matches[:limit], "count": len(matches), "truncated": len(matches) > limit}


@mcp.tool()
def get_runner_capabilities(platform: Literal['Android','iOS'] = 'Android', backend: Literal['appium','adb'] = 'appium') -> dict[str, Any]:
    """Read this loaded MCP runner's build and supported opt-in contracts. Does not operate a device."""
    return capabilities(platform, backend)


@mcp.tool()
def get_runner_pipeline(run_id: str | None = None, node: str | None = None) -> dict[str, Any]:
    """Inspect the run engine: layers and the node pipeline (with installed plugins), or with run_id the node graph and per-node outcomes/timings that run used. Optionally filter the trace to one node. Does not operate a device."""
    from ..core.architecture import describe as describe_layers
    from ..engine import build_pipeline
    load_local_env()
    if run_id is None:
        return {"layers": describe_layers(), "pipeline": build_pipeline().describe()}
    report = _read_run_json(_run_directory(run_id), "pipeline.json", None)
    if report is None:
        raise ValueError("This run has no pipeline.json; it predates the node pipeline.")
    if node:
        report["trace"] = [item for item in report["trace"] if item["node"] == node]
    return {"run_id": run_id, **report}


@mcp.tool()
def diagnose_environment(serial: str | None = None, package: str | None = None, workspace_id: str | None = None) -> dict[str, Any]:
    """Read-only readiness. Credentials are presence-only; proxy routing/CA and feature readiness are not inferred. No app launch, reset or service startup."""
    load_local_env()
    report = diagnose(serial, package, workspace_id)
    # Old code in this server or the bridge is the usual cause of "the fix did not apply" after updating Scout.
    warnings = dashboard_runtime.code_warnings()
    report['checks'].append({'dependency': 'scout_code', 'status': 'outdated' if warnings else 'ready', 'remedy': ' '.join(warnings)})
    return report


@mcp.tool()
def reconcile_device_cleanup(run_id: str, serial: str) -> dict[str, Any]:
    """Restore validated reversible settings recorded by a previous failed lifecycle cleanup on the explicitly selected idle device. Does not clear app data or rerun a test."""
    from ..runner.lifecycle import reconcile
    load_local_env()
    return reconcile(run_id,serial)


@mcp.tool()
def list_ios_devices() -> dict[str, Any]:
    """List connected paired iPhones/iPads and already booted iOS simulators on this Mac."""
    from ..devices.ios_device import discover_ios
    devices = discover_ios()
    return {"devices": devices, "count": len(devices)}
