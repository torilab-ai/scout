"""Platform-aware device discovery shared by CLI, MCP and dashboard."""
from .device import AndroidDevice

def connected(platform: str = 'Android', adb: str = 'adb') -> list[str]:
    if platform == 'Android':return AndroidDevice.connected(adb)
    if platform == 'iOS':
        from .ios_device import discover_ios
        return [item['serial'] for item in discover_ios()]
    if platform == 'Web':
        # One local browser target; each run opens its own agent-browser session.
        from .web_device import available
        return ['web'] if available() else []
    raise ValueError('Platform must be Android, iOS or Web.')
