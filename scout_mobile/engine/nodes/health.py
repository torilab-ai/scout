"""Step-stage app health: accessibility lint of the settled screen, and crashes/ANRs of the app from the device log.

Both only record evidence on the step; neither changes the run's verdict. Disable them with SCOUT_DISABLED_NODES.
"""
from __future__ import annotations
from ..node import Node, RunContext


class AccessibilityAudit(Node):
    name='accessibility_audit';role='verification'
    summary='Lint the settled screen for unnamed controls and touch targets under 48 dp / 44 pt; record new findings on the step.'
    requires=('entry','next_screen')
    def run(self,ctx:RunContext):
        found=ctx.agent.note_accessibility(ctx.next_screen)
        if found:ctx.entry['accessibility']=found


class AppFailureWatch(Node):
    name='app_failure_watch';role='verification'
    summary='When the app left the foreground or a crash/ANR dialog shows, read its crashes and ANRs from logcat (Android).'
    requires=('entry','next_screen')
    def run(self,ctx:RunContext):
        agent=ctx.agent
        if not agent.app_failure_suspected(ctx.next_screen,ctx.settled_foreground or ''):return
        failures=agent.app_failures(new_only=True)
        if failures:ctx.entry['app_failures']=failures
