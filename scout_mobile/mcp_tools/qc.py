"""MCP tools: the test report handed to QC on a ticket."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from mcp.server.fastmcp.utilities.types import Image
from ..contracts import skill_import
from ..jobs import qc_report
from .app import _run_directory, mcp


@mcp.tool()
def start_qc_report(ticket: str, title: str, environment: str, csv_path: str | None = None, csv_text: str | None = None,
                    sheet_url: str | None = None, run_ids: list[str] | None = None, build_tested: str = '', device: str = '',
                    date: str = '', replace: bool = False) -> dict[str, Any]:
    """Export or hand over test results to QC on a ticket: start a report with every QC case, its result, note and
    screenshots in order. Reports finished tests; runs none. Give QC's case list as csv_path (.csv or their .md table),
    csv_text or a Google Sheets link. Screenshots before a check named qc<case number>_... in run_ids link to that case.
    Next: list_run_steps to find the other screens, update_qc_report, preview_qc_report, export_qc_report.
    build_tested is the build the runs used (see builds_in_runs), not the one QC will install."""
    if sum(map(bool, (csv_path, csv_text, sheet_url))) != 1:
        raise ValueError('Provide exactly one of csv_path, csv_text or sheet_url.')
    if sheet_url:
        csv_text, _ = skill_import.fetch_sheet(sheet_url)
    elif csv_path:
        path = Path(csv_path).expanduser()
        if path.suffix.casefold() not in {'.csv', '.md'} or not path.is_file() or path.stat().st_size > 5_000_000:
            raise ValueError(f'csv_path must be an existing .csv or .md file up to 5 MB: {path}')
        csv_text = path.read_text(encoding='utf-8-sig')
    runs = run_ids or []
    for run_id in runs:
        _run_directory(run_id)
    details = {'title': title, 'environment': environment, 'build_tested': build_tested, 'device': device, 'date': date}
    return qc_report.start(ticket.strip().upper(), csv_text or '', details, runs, replace)


@mcp.tool()
def list_run_steps(run_id: str, query: str = '', offset: int = 0, limit: int = 60) -> dict[str, Any]:
    """A local run's steps: number, action, the screen's text after it, and why a step has no screenshot to share. Use
    the numbers as `steps` in update_qc_report. query keeps the steps whose action, screen or check contains it."""
    _run_directory(run_id)
    return qc_report.steps(run_id, query, max(0, offset), max(1, min(limit, 200)))


@mcp.tool()
def update_qc_report(ticket: str, cases: list[dict[str, Any]] | None = None, details: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fill in a QC report and get what is left to do. Only the fields given change; one wrong entry saves nothing.
    Each case: number, result, note, shots, no_shots_reason.
    - result starts with Pass, Fail, Partial, Blocked, Not tested or N/A; say which kind of fail, as "Fail (app bug)". A
      fixed bug is a Pass only after testing it again.
    - note: what was seen; required unless Pass.
    - shots, in order: {"run": id, "steps": "2-4,7", "caption": optional} or, for a screenshot taken outside Scout,
      {"file": absolute path, "caption": text}. Pick the screens that prove the expected result; replaces earlier shots.
    - no_shots_reason: required without shots. Never use a similar screen in place of a missing one.
    details: title, environment, build_tested, device, date, intro, sessions (run IDs), questions (unanswered ones only).
    Never include emails, passwords or account logins."""
    return qc_report.update(ticket.strip().upper(), cases or [], details or {})


@mcp.tool(structured_output=False)  # Labels and pictures: plain content, not a structured result.
def preview_qc_report(ticket: str, case_numbers: list[str]) -> list[Any]:
    """Small pictures of the screenshots chosen for these QC cases, about 24 at a time, each after its label. Look at
    every case before exporting: replace wrong, blank or private screens, and correct a note its screenshots disprove."""
    shown, left = qc_report.preview(ticket.strip().upper(), case_numbers)
    reply: list[Any] = [f'{len(shown)} screenshots.' + (f' Ask again for cases: {", ".join(left)}.' if left else '')]
    for label, path in shown:
        data, image_format = qc_report.thumbnail(path)
        reply += [label, Image(data=data, format=image_format)]
    return reply


@mcp.tool()
def export_qc_report(ticket: str) -> dict[str, Any]:
    """Write the QC report zip and a short ticket comment in Markdown; refuses while a case is unfinished. Login screens
    are left out, and emails_in_text must be 0 before sharing. Scout posts nothing: attach the zip and post the comment
    with your ticket tool only when the user asks."""
    return qc_report.export(ticket.strip().upper())
