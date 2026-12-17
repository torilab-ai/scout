"""Layer model for scout_mobile. A module may import only from its own layer or a lower one.

checks/test_architecture.py enforces this, including lazy imports inside functions.
Every top-level module or folder is assigned a layer; the modules in a folder share it.
"""
from __future__ import annotations

LAYERS:tuple[tuple[str,str,tuple[str,...]],...]=(
    ('foundation','Configuration and product identity; no Scout imports.',
     ('core',)),
    ('platform','Device drivers: observe, act, record. Knows nothing about tests.',
     ('devices',)),
    ('contracts','Pure policies and schemas: execution contract, safety patterns, evidence rules.',
     ('contracts',)),
    ('intelligence','Model-backed judgment (Jev): operation choice, checkpoints, starting conditions, block picks, image passes.',
     ('judge',)),
    ('runtime_services','Run-time side services: network sandbox and recording, run analysis, designs, UAT accounts, ticket contracts.',
     ('sandbox','services')),
    ('engine','Run orchestration: the node pipeline, the runner, leases, lifecycle, capabilities, driver sessions.',
     ('engine','runner','driver')),
    ('application','Job and session management, dashboard sync.',
     ('jobs',)),
    ('interfaces','Entry points: CLI, MCP server and its tools, local device bridge.',
     ('__main__','__init__','mcp_server','mcp_tools','local_server')),
)

# Known upward imports, kept explicit so they cannot grow silently.
ALLOWED_UPWARD:frozenset[tuple[str,str]]=frozenset({
    # runner/capabilities.py: diagnose() reports dashboard and job health; it belongs in application.
    ('runner','jobs'),
})

LAYER_OF:dict[str,int]={module:index for index,(_,_,modules) in enumerate(LAYERS) for module in modules}


def describe()->list[dict]:
    return [{'layer':name,'rank':index,'summary':summary,'modules':list(modules)} for index,(name,summary,modules) in enumerate(LAYERS)]
