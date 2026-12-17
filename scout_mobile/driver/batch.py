"""Batches and setup-block replays in a driver session, and saving a walked route as a block."""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any
from ..core.config import ROOT
from ..runner.execution_runtime import Boundary
from ..contracts.skill_import import draft_path
from .common import BATCH_OPS, BLOCK_TIMEOUT_SECONDS, BlockReplay, DriverError, LONG_PRESS_MS, MAX_BATCH, MAX_BLOCKS, READ_LIMIT, WAITING_OPS, _read_block_state, _write_block_state


class BatchMixin:
    """Batches and setup-block replays in a driver session, and saving a walked route as a block. Mixed into DriverSession (session.py)."""

    def _target_ref(self, step: dict[str, Any]) -> str:
        """A batch step names its control by `ref`, or by exact `label` or resource `id` on the current screen."""
        if step.get('ref'):return str(step['ref'])
        label, resource = step.get('label'), step.get('id')
        if not label and not resource:raise DriverError('INVALID_ARGS', 'This step needs ref, label or id.', retry='never')
        screen, foreground = self._fresh()
        self._require_in_app(screen, foreground)
        snapshot = self._take(screen, foreground)
        matches = [e for e in screen.elements if (not label or e.label.casefold() == str(label).casefold()) and (not resource or e.resource_id == resource)]
        if len(matches) != 1:
            raise DriverError('STALE_REF' if not matches else 'AMBIGUOUS_TARGET',
                              f'{len(matches)} controls match {label or resource!r} on the current screen.', 'Use a ref from the attached snapshot.',
                              details={'reason': 'label_absent' if not matches else 'label_ambiguous'}, snapshot=self._snapshot_data(snapshot))
        return f'@{snapshot.id}:e{matches[0].index}'

    def block(self, name: str, params: dict[str, dict[str, str]] | None = None, shared_params: dict[str, str] | None = None,
              account_username: str = '', resume: bool = False) -> dict[str, Any]:
        """Replay a saved setup block, after the blocks its `after` chain needs, on this session's device and record
        every action in this session's trace. No model chooses a step. Passed when the block's ends_on_text is on screen;
        on a stop the reply names the action and the host carries on from the current screen itself. With resume, the
        replay starts after the furthest block of the chain whose end text is on screen now, when the last replay on this
        device ran that part of the chain with the same revisions and params."""
        if self.ended is not None:raise DriverError('SESSION_ENDED', 'This session has ended.', 'Start a new session.', retry='never')
        if self.platform == 'Web':raise DriverError('UNSUPPORTED_ACTION', 'Setup blocks run on Android and iOS sessions.', retry='never')
        if self.blocks_run >= MAX_BLOCKS:raise DriverError('ACTION_LIMIT', f'A session replays at most {MAX_BLOCKS} setup blocks.', 'End this session and start a new one.', retry='never')
        from ..contracts import setup_blocks
        from ..runner.agent import with_unique
        from ..judge.starting_conditions import validate_account_username
        bad = lambda message: DriverError('INVALID_ARGS', message, retry='never')
        try:
            names = setup_blocks.chain(self.platform, self.package, name)
            params = params or {}
            unknown = sorted(set(params) - set(names))
            if unknown:raise bad(f'params names {unknown[0]!r}, which is not in the chain {" -> ".join(names)}.')
            actions = []
            for block_name in names:
                declared = {p['name'] for p in setup_blocks.load(self.platform, self.package, block_name)['params']}
                given = {k: v for k, v in (shared_params or {}).items() if k in declared} | params.get(block_name, {})
                actions.append({'id': block_name, 'operation': 'USE_BLOCK', 'package': self.package, 'block': block_name, 'params': given})
            execution = {'schema_version': 2, 'required_capabilities': ['setup_blocks'], 'actions': actions, 'finish': 'verify',
                         'timeout_seconds': BLOCK_TIMEOUT_SECONDS}
            expanded, records = setup_blocks.expand(execution, self.platform)
            target = setup_blocks.load(self.platform, self.package, name)
            username = validate_account_username(account_username)
        except DriverError:raise
        except (ValueError, KeyError, setup_blocks.BlockError) as exc:raise bad(str(exc)[:300]) from None
        if any(a['operation'] == 'REQUIRE' and a['require_account'] for a in expanded['actions']) and not username:
            raise bad(f'{" -> ".join(names)} checks the signed-in account: pass account_username.')
        if any(a['operation'] == 'PURCHASE_ENTRY' for a in expanded['actions']):raise bad('Setup blocks cannot buy.')
        agent = self.agent
        skipped: list[dict[str, Any]] = []
        mark = lambda record: {'block': record['block'], 'revision': record['revision'], 'params': record['params']}
        if resume:
            screen_now, _ = self._fresh()
            visible = agent.redact(screen_now.text).casefold()
            before = _read_block_state(self.serial, self.package)
            for k in range(len(records) - 1, -1, -1):
                block_k = setup_blocks.load(self.platform, self.package, records[k]['block'], revision=records[k]['revision'])
                end_text = re.sub(r'\{\{\s*([^{}\s]*)\s*\}\}', lambda m: records[k]['params'].get(m.group(1), m.group(0)), block_k['ends_on_text'])
                if [mark(r) for r in records[:k + 1]] == before[:k + 1] and end_text.casefold() in visible:
                    skipped = records[:k + 1]
                    break
        skip_ids = {i for record in skipped for i in record['action_ids']}
        if skipped:
            expanded = {**expanded, 'actions': [a for a in expanded['actions'] if a['id'] not in skip_ids]}
        saved = (agent.execution, agent.execution_template, agent.boundary, agent.account_username, agent.account_source)
        self.blocks_run += 1
        first_step = len(agent.history)
        agent.execution_template = expanded
        agent.execution = with_unique(expanded, agent.unique_value)
        agent.boundary = Boundary(agent)
        if username:agent.account_username, agent.account_source = username, 'run input'
        runner = BlockReplay(agent, self.blocks_run)
        started = time.monotonic()
        try:
            runner.replay.update(mode='replaying')
            actions_now = agent.execution['actions']
            for position, action in enumerate(actions_now):
                runner.this_action, runner.next_action = action, (actions_now[position + 1] if position + 1 < len(actions_now) else None)
                try:runner.run_action(action)
                except Exception as exc:
                    runner.stopped(exc, position, action)
                    break
                runner.replay['replayed'] = position + 1
            else:
                agent.flush_screenshots(raise_errors=False)
                runner.replay.update(mode='replayed')
                runner.event('replay_finished', replayed=runner.replay['replayed'], total=runner.replay['total'])
        finally:
            agent.execution, agent.execution_template, agent.boundary, agent.account_username, agent.account_source = saved
        for entry in agent.history[first_step:]:  # each replayed step names the block it came from (<block>.<action>)
            entry.setdefault('block', str(entry.get('action_id') or name).split('.')[0])
        screen, foreground = self._fresh()
        reached = target['ends_on_text'].casefold() in agent.redact(screen.text).casefold()
        status = 'Passed' if runner.replay['mode'] == 'replayed' and reached else 'Stopped'
        # Kept for resume: every block of the chain that ran to its last action, so a stop keeps what came before it.
        done_ids = skip_ids | {a['id'] for a in actions_now[:runner.replay['replayed']]}
        finished = []
        for record in records:
            if status != 'Passed' and not set(record['action_ids']) <= done_ids:break
            finished.append(mark(record))
        _write_block_state(self.serial, self.package, finished)
        agent.history.append({'step': len(agent.history), 'driver': True, 'operation': 'BLOCK', 'label': name, 'block_chain': names,
                              'status': status, 'replay': runner.replay, 'blocks': records, 'screenshot': None, 'elapsed_ms': agent.elapsed_ms()})
        agent._save_partial_trace()
        self.actions += 1
        reply = {'block': name, 'chain': names, 'status': status, 'replayed': runner.replay['replayed'], 'total': runner.replay['total'],
                 'ends_on_text': target['ends_on_text'], 'reached_end_screen': reached, 'seconds': round(time.monotonic() - started, 1),
                 'first_step': first_step, 'last_step': len(agent.history) - 2}
        if skipped:
            reply['resumed_after'] = skipped[-1]['block']
            reply['note'] = (f'Started after {skipped[-1]["block"]}: its end text was on screen and the last replay on this device ran '
                             'it with the same params. Changes made by hand since then are still there.')
        if status != 'Passed':
            reply['stopped'] = {k: runner.replay[k] for k in ('stop_reason', 'action_id', 'operation', 'detail') if k in runner.replay} or {'detail': 'The end screen text is not on screen.'}
            reply['next'] = 'Carry on from the current screen yourself to reach the block\'s end screen, then continue the case.'
        reply['snapshot'] = self._reply_snapshot(self.last_snapshot, self._take(screen, foreground))
        return reply

    def batch(self, steps: list[dict[str, Any]], until_text: str | None = None, save_as: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run up to MAX_BATCH steps in order, each guarded and recorded like a single call; stop at the first failure,
        or as soon as `until_text` is on screen. Only the final screen is returned. With save_as, a batch whose steps all
        ran is saved as a setup block (the route only: checks and reads are left out)."""
        if self.ended is not None:raise DriverError('SESSION_ENDED', 'This session has ended.', 'Start a new session.', retry='never')
        if save_as is not None:self._check_save_as(save_as, steps)
        if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_BATCH or not all(isinstance(step, dict) for step in steps):
            raise DriverError('INVALID_ARGS', f'steps must be a list of 1–{MAX_BATCH} objects.', retry='never')
        if until_text is not None and (not isinstance(until_text, str) or not until_text.strip() or len(until_text) > 240):
            raise DriverError('INVALID_ARGS', 'until_text must be 1–240 characters.', retry='never')
        for index, step in enumerate(steps):
            if step.get('op') not in BATCH_OPS:
                raise DriverError('INVALID_ARGS', f'Step {index}: op must be one of {", ".join(sorted(BATCH_OPS))}.', retry='never')
        for index, step in enumerate(steps):
            if step.get('wait_text') is not None:
                text, timeout = step['wait_text'], step.get('timeout_ms', 5000)
                if step['op'] not in WAITING_OPS:
                    raise DriverError('INVALID_ARGS', f'Step {index}: wait_text applies to {", ".join(sorted(WAITING_OPS))}.', retry='never')
                if not isinstance(text, str) or not text.strip() or len(text) > 240 or type(timeout) is not int or not 100 <= timeout <= 60000:
                    raise DriverError('INVALID_ARGS', f'Step {index}: wait_text must be 1–240 characters and timeout_ms 100–60000.', retry='never')
            if step.get('expect_text') is not None:
                text, timeout = step['expect_text'], step.get('expect_ms', 3000)
                if not isinstance(text, str) or not text.strip() or len(text) > 240 or type(timeout) is not int or not 0 <= timeout <= 30000:
                    raise DriverError('INVALID_ARGS', f'Step {index}: expect_text must be 1–240 characters and expect_ms 0–30000.', retry='never')
        start = self.last_snapshot
        batch_first_step = len(self.agent.history)
        results: list[dict[str, Any]] = []
        stopped = None
        for index, step in enumerate(steps):
            op = step['op']
            if step.get('expect_text') is not None:
                # The step runs only on the screen it was written for: otherwise the batch stops here and returns that screen.
                expected = step['expect_text'].strip()
                on_screen = self.last_snapshot is not None and expected.casefold() in self.agent.redact(self.last_snapshot.screen.text).casefold()
                if not on_screen:
                    try:
                        self.wait(expected, None, max(int(step.get('expect_ms', 3000)), 100), 250)
                        on_screen = True
                    except DriverError as exc:
                        if exc.code != 'TIMEOUT':raise
                if not on_screen:
                    results.append({'index': index, 'op': op, 'ok': False, 'code': 'NOT_EXPECTED_SCREEN', 'message': f'{expected!r} is not on screen; the step was not run.'})
                    stopped = 'expect_text'
                    break
            self._step_wait = (step['wait_text'].strip(), step.get('timeout_ms', 5000)) if op in WAITING_OPS and step.get('wait_text') is not None else None
            try:
                if op == 'tap':reply = self.tap(self._target_ref(step))
                elif op == 'long_press':
                    hold = int(step.get('hold_ms', LONG_PRESS_MS))
                    if step.get('text') is not None:reply = self.long_press(None, str(step['text']), hold)
                    else:reply = self.long_press(self._target_ref(step), None, hold)
                elif op == 'type':reply = self.type(self._target_ref(step), step.get('text'), step.get('credential'), step.get('keep_keyboard') is True)
                elif op == 'clear':reply = self.clear(self._target_ref(step))
                elif op == 'swipe':reply = self.swipe(str(step.get('direction', '')), self._target_ref(step) if (step.get('ref') or step.get('label') or step.get('id')) else None,
                                                      str(step['text']) if step.get('text') is not None else None)
                elif op == 'back':reply = self.back()
                elif op == 'wait':reply = self.wait(step.get('text'), step.get('absent_text'), int(step.get('timeout_ms', 5000)), int(step.get('poll_ms', 250)))
                elif op == 'check':reply = self.check(step.get('check_id', ''), step.get('method', ''), step.get('expected', ''), step.get('state'),
                                                      step.get('required', True), step.get('context_text', ''), int(step.get('timeout_ms', 0)), int(step.get('poll_ms', 250)),
                                                      step.get('near_text', ''), step.get('since', ''), step.get('rules'), step.get('tolerance_s', 2), step.get('case_id', ''))
                elif op == 'find':reply = self.find(step.get('query', ''))
                elif op == 'block':reply = self.block(str(step.get('name', '')), step.get('params'), step.get('shared_params'), str(step.get('account_username', '')), step.get('resume') is True)
                elif op == 'read':reply = self.snapshot()
                else:reply = self.snapshot()
            except DriverError as exc:
                self._step_wait = None
                results.append({'index': index, 'op': op, 'ok': False, 'code': exc.code, 'message': exc.message})
                exc.details = {**exc.details, 'failed_step': index, 'results': results}
                if exc.snapshot is None and self.last_snapshot is not None:exc.snapshot = self._snapshot_data(self.last_snapshot)
                raise
            except (TypeError, ValueError) as exc:
                self._step_wait = None
                results.append({'index': index, 'op': op, 'ok': False, 'code': 'INVALID_ARGS', 'message': str(exc)[:200]})
                raise DriverError('INVALID_ARGS', f'Step {index}: {str(exc)[:200]}', retry='never', details={'failed_step': index, 'results': results}) from None
            summary = {'index': index, 'op': op, 'ok': True}
            self._step_wait = None
            for key in ('step', 'page_changed', 'verdict', 'id', 'matches', 'status', 'replayed', 'resumed_after'):
                if key in reply:summary[key] = reply[key]
            if op == 'check':
                # A described checkpoint: who judged it, what Jev said, and the image to open for a review.
                summary.update({key: reply[key] for key in ('judged_by', 'jev', 'screenshot', 'run_id') if key in reply and reply.get('expected') is not None})
            if op == 'read' and self.last_snapshot is not None:
                # The text of a screen the batch passes through, so the host can judge it afterwards without stopping there.
                text = self.agent.redact(self.last_snapshot.screen.text)
                summary['text'] = text[:READ_LIMIT]
                if len(text) > READ_LIMIT:summary['text_truncated'] = True
                if step.get('label'):summary['label'] = str(step['label'])[:80]
            results.append(summary)
            if until_text and self.last_snapshot is not None and until_text.casefold() in self.agent.redact(self.last_snapshot.screen.text).casefold():
                stopped = 'until_text'
                break
        final = self._reply_snapshot(start, self.last_snapshot) if self.last_snapshot is not None else None
        reply = {'completed': len(results), 'total': len(steps), 'stopped': stopped or ('all_steps' if len(results) == len(steps) else None),
                 'results': results}
        ran = reply['stopped'] in {'all_steps', 'until_text'}
        if save_as is not None:
            if ran:reply.update(self._save_batch_block(save_as, steps[:len(results)], batch_first_step, start, until_text))
            else:reply['save_error'] = 'Not saved: the batch did not run to its end.'
        elif ran:
            seen = self._note_repeated_batch(steps)
            if seen >= 2:reply['suggest_save'] = (f'This batch has run in {seen} sessions on {self.package}. Save it for everyone with '
                                                  'save_as {"name": ..., "ends_on_text": ...}, then replay it with mobile_block.')
        reply['snapshot'] = final
        return reply

    def _check_save_as(self, save_as: Any, steps: list[dict[str, Any]]) -> None:
        bad = lambda message: DriverError('INVALID_ARGS', 'save_as: ' + message, retry='never')
        allowed = {'name', 'description', 'starts_from', 'ends_on', 'ends_on_text', 'params', 'replace'}
        if not isinstance(save_as, dict) or set(save_as) - allowed:
            raise bad('give an object with name and optionally ' + ', '.join(sorted(allowed - {'name'})) + '.')
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,39}', str(save_as.get('name') or '')):
            raise bad('name uses lowercase letters, digits and _, starting with a letter.')
        if self.platform not in {'Android', 'iOS'}:raise bad('setup blocks are saved for Android and iOS apps.')
        if any(step.get('credential') for step in steps):raise bad('a block never types credentials.')
        blocks = [i for i, step in enumerate(steps) if step.get('op') == 'block']
        if blocks and blocks != [0]:raise bad('a replayed block may only be the first step (it becomes the new block\'s `after`).')
        params = save_as.get('params') or {}
        if not isinstance(params, dict) or any(not re.fullmatch(r'[a-z][a-z0-9_]{0,29}', str(k)) or not isinstance(v, str) or not v for k, v in params.items()):
            raise bad('params maps lowercase names to the values typed or tapped in this batch.')

    def _save_batch_block(self, save_as: dict[str, Any], steps: list[dict[str, Any]], first: int, start: Any, until_text: str | None) -> dict[str, Any]:
        """Turn the steps this batch just ran into a setup block and save it in the session's workspace."""
        from ..contracts import setup_blocks
        name = save_as['name']
        try:
            existing = setup_blocks.load(self.platform, self.package, name)['revision']
        except (setup_blocks.BlockError, OSError, ValueError, KeyError):
            existing = 0
        if existing and save_as.get('replace') is not True:
            return {'save_error': f'Not saved: {name} already exists (revision {existing}). Pass replace: true to save a new revision.'}
        typed = [str(step['text']) for step in steps if step.get('op') == 'type' and step.get('text')]
        drafted = draft_path(self.agent.history[first:], self.package, typed)
        if drafted['unsupported']:return {'save_error': 'Not saved: ' + '; '.join(drafted['unsupported'])[:400]}
        actions = [a for a in drafted['execution']['actions'] if a['operation'] != 'USE_BLOCK']
        if not actions:return {'save_error': 'Not saved: the batch has no route steps (only checks, reads or a block).'}
        literals = dict(save_as.get('params') or {})
        for number, text in enumerate(typed, 1):  # typed text becomes a param, so the block works with other values
            if text not in literals.values():literals[f'text_{number}'] = text
        actions, _ = setup_blocks.parameterize(actions, literals)
        waits = [str(step.get('wait_text') or '') for step in steps if step.get('wait_text')]
        ends_on_text = str(save_as.get('ends_on_text') or (until_text or '') or (waits[-1] if waits else '')).strip()
        if not ends_on_text:return {'save_error': 'Not saved: give save_as.ends_on_text, a text that is always on the screen the route ends on.'}
        first_text = next((t for t in (self.agent.redact(start.screen.text).split(' · ') if start is not None else []) if t.strip()), '')
        after = str(steps[0].get('name') or '') if steps and steps[0].get('op') == 'block' else ''
        block = {'name': name, 'platform': self.platform, 'package': self.package,
                 'description': str(save_as.get('description') or f'Recorded from a batch in driver session {self.run_id}.')[:500],
                 'starts_from': str(save_as.get('starts_from') or (f'the end of {after}' if after else f'the screen showing {first_text[:60]!r}'))[:200],
                 'ends_on': str(save_as.get('ends_on') or ends_on_text)[:200], 'ends_on_text': ends_on_text, 'after': after,
                 'params': [{'name': k, 'description': '', 'default': v, 'choices': []} for k, v in literals.items()], 'actions': actions}
        try:
            saved = setup_blocks.save(block, existing)
        except (setup_blocks.BlockError, ValueError) as exc:
            return {'save_error': 'Not saved: ' + str(exc)[:400]}
        return {'saved_block': {'name': name, 'revision': saved['revision'], 'actions': len(actions), 'after': after,
                                'params': {k: v for k, v in literals.items()}, 'ends_on_text': ends_on_text,
                                'next': 'Replay it with mobile_block; commit setup-blocks/ so other testers get it.'}}

    def _note_repeated_batch(self, steps: list[dict[str, Any]]) -> int:
        """How many sessions on this app have run the same route steps; counted per workspace."""
        from ..core.scope import current
        route = [{k: step.get(k) for k in ('op', 'label', 'id', 'text', 'direction', 'name', 'wait_text') if step.get(k) is not None}
                 for step in steps if step.get('op') not in {'check', 'read', 'snapshot', 'find', 'wait'}]
        if len(route) < 3 or any(step.get('credential') for step in steps):return 0
        key = hashlib.sha256(json.dumps(route, sort_keys=True).encode()).hexdigest()[:16]
        path = ROOT / 'runner-output' / '.batch-seen' / (re.sub(r'[^A-Za-z0-9_.-]', '_', f'{current() or "default"}-{self.package}') + '.json')
        try:seen = json.loads(path.read_text())
        except (OSError, ValueError):seen = {}
        sessions = set(seen.get(key, [])) | {self.run_id}
        seen[key] = sorted(sessions)[-20:]
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(seen))
        except OSError:pass
        return len(sessions)
