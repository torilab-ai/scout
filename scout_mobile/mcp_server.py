"""Scout's MCP server entry point (`scout-mcp`). The tools live in scout_mobile/mcp_tools, one module per group.

The names below are re-exported so code that imports them from scout_mobile.mcp_server keeps working; patch a
helper in the module that uses it (scout_mobile.mcp_tools.<group>), not here."""
from __future__ import annotations

from .mcp_tools import app, devices, cases, blocks, runs, review, qc, accounts, sandbox, design, session
from .mcp_tools.app import *  # noqa: F401,F403
from .mcp_tools.devices import *  # noqa: F401,F403
from .mcp_tools.cases import *  # noqa: F401,F403
from .mcp_tools.blocks import *  # noqa: F401,F403
from .mcp_tools.runs import *  # noqa: F401,F403
from .mcp_tools.review import *  # noqa: F401,F403
from .mcp_tools.qc import *  # noqa: F401,F403
from .mcp_tools.accounts import *  # noqa: F401,F403
from .mcp_tools.sandbox import *  # noqa: F401,F403
from .mcp_tools.design import *  # noqa: F401,F403
from .mcp_tools.session import *  # noqa: F401,F403

from .mcp_tools.accounts import AVATAR_STYLES, _account_emails, _account_facts, _check_suite, _logins_missing, check_actor_accounts, check_before_run, find_accounts, list_actors, run_suite_by_actor, save_actor, set_actor_accounts  # noqa: F401
from .mcp_tools.app import AUTO_SYNC, CheckpointInput, EVIDENCE_FILES, PENDING_MCP_RUNS, PENDING_MCP_RUNS_LOCK, PENDING_MCP_RUN_TTL, StartingConditionsInput, _LIBRARY_CLIENTS, _LIBRARY_CLIENT_LOCK, _bridge_request, _covered_cases, _drive_mcp_agent, _expire_pending_runs, _library_dashboard, _mcp_agent_response, _read_run_json, _register_tool, _run_case, _run_directory, _run_tools_in_threads, _select_device, _start_batch, _start_library_session, _suite_cases, _sync_finished, _workspace_scoped_tool, mcp  # noqa: F401
from .mcp_tools.blocks import _block_run_case, draft_setup_block, get_setup_block, list_setup_blocks, run_setup_block, save_setup_block  # noqa: F401
from .mcp_tools.cases import NOT_RUN_REASONS, _author_cases, _contract_report, _normalize_case_item, clear_test_runs, create_test_case, delete_test_case, draft_typed_path, get_test_case, get_test_case_history, get_test_case_template, get_ticket_contract, import_generated_test_cases, import_test_cases, list_test_cases, list_test_suites, list_test_workspaces, mark_generated_case_explored, record_not_run_reason, record_session_on_case, update_test_case, validate_test_cases  # noqa: F401
from .mcp_tools.review import _evidence_files, add_review_note, export_project_report, export_run_evidence_bundle, get_run_evidence, list_run_evidence, prepare_run_verification, record_checkpoint_review, record_run_verification  # noqa: F401
from .mcp_tools.runs import CASE_FIELDS, _prompt_account, compare_platform_runs, enter_text, get_failure_investigation, get_run_progress, get_run_result, get_run_screenshot, get_saved_run, list_recent_runs, run_mobile_test, run_mobile_test_from_prompt, run_test_case, run_test_suite, run_test_suite_on_both_platforms, stop_run, sync_run_result  # noqa: F401
from .mcp_tools.sandbox import _recording_request, create_sandbox_variant, draft_sandbox_scenario_from_recording, get_sandbox_recording, get_sandbox_run_report, get_sandbox_template, get_scenario_matrix, get_scenario_matrix_report, get_scenario_matrix_template, list_sandbox_recordings, list_sandbox_scenarios, list_scenario_matrices, prepare_sandbox_certificate, run_scenario_matrix, save_sandbox_scenario, save_scenario_matrix, start_sandbox_recording, stop_sandbox_recording, validate_sandbox_scenario  # noqa: F401
from .mcp_tools.session import _session_workspace, mobile_back, mobile_batch, mobile_block, mobile_check, mobile_clear, mobile_find, mobile_list_sessions, mobile_long_press, mobile_screenshot, mobile_session_end, mobile_session_start, mobile_snapshot, mobile_swipe, mobile_tap, mobile_type, mobile_wait, review_check, web_act, web_browser, web_eval, web_inspect  # noqa: F401


def main() -> None:
    load_local_env()
    from . import driver
    app.AUTO_SYNC = True  # main() turns dashboard sync on; imports and checks never write to the dashboard
    driver.on_session_end = _sync_finished
    _run_tools_in_threads()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
