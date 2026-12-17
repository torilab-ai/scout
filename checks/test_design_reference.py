"""Design comparison hook: synthetic run folders and a synthetic prototype; no device and no external model."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scout_mobile.services import design_reference
from scout_mobile.contracts.evidence import allowed
from checks.tool_patch import patch_tools

PNG = bytes.fromhex('89504e470d0a1a0a0000000d4948445200000001000000010806000000'
                    '1f15c4890000000d49444154789c6360000002000154a24f5f0000000049454e44ae426082')
PROTOTYPE = """<!doctype html><html><body style="margin:0;background:#eee">
<div style="padding:40px">
  <div data-screen-label="V4 Video detail locked" style="width:402px;height:874px;background:#222;color:#fff">
    <div id="title">Exclusive Content</div><button id="unlock" style="cursor:pointer" onclick="document.getElementById('title').innerText='Unlocked'">Unlock</button>
  </div>
  <div data-screen-label="V6 Unlock sheet" style="width:402px;height:874px;background:#fff">Unlock sheet</div>
</div></body></html>"""


class DesignComparisonTests(unittest.TestCase):
    def setUp(self):
        self.run = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.run)
        (self.run / '004.png').write_bytes(PNG)
        self.design = self.run.parent / f'{self.run.name}-design.png'
        self.design.write_bytes(PNG)
        self.addCleanup(self.design.unlink)

    def test_image_design_is_copied_and_prepared_with_default_criteria(self):
        prepared = design_reference.prepare(self.run, '004.png', str(self.design))
        self.assertEqual(prepared['design']['image'], 'design-01.png')
        self.assertEqual([c['id'] for c in prepared['criteria']], ['same_screen', 'layout', 'copy', 'controls', 'visual_style'])
        self.assertTrue((self.run / 'design-01.png').is_file())
        self.assertTrue(allowed(self.run, 'design-01.png'))
        self.assertTrue(allowed(self.run, 'design-comparison.json'))

    def test_inputs_are_validated(self):
        with self.assertRaises(design_reference.DesignError):design_reference.prepare(self.run, '009.png', str(self.design))
        with self.assertRaises(design_reference.DesignError):design_reference.prepare(self.run, '../x.png', str(self.design))
        with self.assertRaises(design_reference.DesignError):design_reference.prepare(self.run, '004.png', str(self.run / 'missing.png'))
        with self.assertRaises(design_reference.DesignError):
            design_reference.prepare(self.run, '004.png', str(self.design), screen='V4')  # screen is for prototypes.
        with self.assertRaises(design_reference.DesignError):
            design_reference.prepare(self.run, '004.png', str(self.design), criteria=[{'id': 'a', 'question': 'x'}, {'id': 'a', 'question': 'y'}])

    def test_record_needs_one_explained_verdict_per_criterion_and_computes_overall(self):
        criteria = [{'id': 'copy', 'question': 'Same button copy?'}, {'id': 'layout', 'question': 'Same order?'}]
        prepared = design_reference.prepare(self.run, '004.png', str(self.design), criteria=criteria)
        cid = prepared['comparison_id']
        with self.assertRaises(design_reference.DesignError):
            design_reference.record(self.run, cid, [{'id': 'copy', 'verdict': 'match', 'explanation': 'ok'}])
        with self.assertRaises(design_reference.DesignError):
            design_reference.record(self.run, cid, [{'id': 'copy', 'verdict': 'same', 'explanation': 'ok'}, {'id': 'layout', 'verdict': 'match', 'explanation': 'ok'}])
        with self.assertRaises(design_reference.DesignError):
            design_reference.record(self.run, cid, [{'id': 'copy', 'verdict': 'match', 'explanation': ''}, {'id': 'layout', 'verdict': 'match', 'explanation': 'ok'}])
        recorded = design_reference.record(self.run, cid, [
            {'id': 'copy', 'verdict': 'deviation', 'explanation': 'The button reads "View Now" in the app and "Unlock" in the design.'},
            {'id': 'layout', 'verdict': 'match', 'explanation': 'Avatar, title, button and preview are in the same order.'}])
        self.assertEqual(recorded['overall'], 'deviation')
        self.assertIn('run verdict is unchanged', recorded['reviewer'])
        with self.assertRaises(design_reference.DesignError):
            design_reference.record(self.run, cid, [{'id': 'copy', 'verdict': 'match', 'explanation': 'x'}, {'id': 'layout', 'verdict': 'match', 'explanation': 'x'}])
        saved = json.loads((self.run / 'design-comparison.json').read_text())['comparisons']
        self.assertEqual(saved[0]['status'], 'recorded')
        second = design_reference.prepare(self.run, '004.png', str(self.design), criteria=criteria)
        self.assertEqual(second['design']['image'], 'design-02.png')
        both = design_reference.record(self.run, second['comparison_id'], [
            {'id': 'copy', 'verdict': 'match', 'explanation': 'Same.'}, {'id': 'layout', 'verdict': 'not_comparable', 'explanation': 'Sheet covers it.'}])
        self.assertEqual(both['overall'], 'inconclusive')

    def test_mcp_tool_returns_the_checklist_and_both_images(self):
        from scout_mobile import mcp_server
        root = self.run.parent / f'{self.run.name}-root'
        (root / 'runner-output' / 'r1').mkdir(parents=True)
        self.addCleanup(shutil.rmtree, root)
        (root / 'runner-output' / 'r1' / '004.png').write_bytes(PNG)
        with patch_tools('ROOT', root):
            reply = mcp_server.prepare_design_comparison('r1', '004.png', str(self.design))
        packet = json.loads(reply[0])
        self.assertEqual(packet['run_id'], 'r1')
        self.assertEqual(len(reply), 3)
        self.assertEqual([type(item).__name__ for item in reply[1:]], ['Image', 'Image'])

    def test_mcp_server_sends_the_reply_as_text_and_two_images(self):
        # FastMCP refused to serialize Image objects as structured output; the tool must reply with plain content.
        import asyncio
        from scout_mobile import mcp_server
        root = self.run.parent / f'{self.run.name}-root2'
        (root / 'runner-output' / 'r2').mkdir(parents=True)
        self.addCleanup(shutil.rmtree, root)
        (root / 'runner-output' / 'r2' / '004.png').write_bytes(PNG)
        with patch_tools('ROOT', root):
            content = asyncio.run(mcp_server.mcp.call_tool('prepare_design_comparison', {'run_id': 'r2', 'screenshot': '004.png', 'design': str(self.design)}))
        blocks = content[0] if isinstance(content, tuple) else content
        self.assertEqual([block.type for block in blocks], ['text', 'image', 'image'])

    @unittest.skipUnless(Path(design_reference.DEFAULT_CHROME).is_file(), 'Google Chrome is not installed')
    def test_rendering_works_when_the_low_file_descriptors_are_free(self):
        # A stdio MCP server can leave fds 3 and 4 free, so the DevTools pipes themselves get those numbers.
        import os
        folder = self.run / 'export'
        folder.mkdir()
        (folder / 'Exclusive.dc.html').write_text(PROTOTYPE, encoding='utf-8')
        # Run it in a process where fds 3 and 4 are closed, like a stdio MCP server; the parent of this test may hold them.
        import subprocess, sys, textwrap
        script = textwrap.dedent(f'''
            import os
            for fd in (3, 4):
                try:os.close(fd)
                except OSError:pass
            from pathlib import Path
            from scout_mobile.services import design_reference
            print(design_reference.render({str(folder / 'Exclusive.dc.html')!r}, Path({str(self.run / 'design-01.png')!r}), screen='V6', settle_s=.3)['screen'])
        ''')
        done = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=120,
                              cwd=str(Path(__file__).resolve().parents[1]), stdin=subprocess.PIPE)
        self.assertEqual(done.stdout.strip(), 'V6 Unlock sheet', done.stderr[-800:])

    @unittest.skipUnless(Path(design_reference.DEFAULT_CHROME).is_file(), 'Google Chrome is not installed')
    def test_prototype_is_rendered_in_chrome_by_screen_label_after_clicks(self):
        folder = self.run / 'export'
        folder.mkdir()
        (folder / 'Exclusive.dc.html').write_text(PROTOTYPE, encoding='utf-8')
        listed = design_reference.list_screens(str(folder / 'Exclusive.dc.html'), settle_s=.3)
        self.assertEqual([s['label'] for s in listed['screens']], ['V4 Video detail locked', 'V6 Unlock sheet'])
        self.assertIn('Unlock', listed['clickable'])
        out = self.run / 'design-01.png'
        rendered = design_reference.render(str(folder / 'Exclusive.dc.html'), out, screen='V4', clicks=['Unlock'], settle_s=.3)
        self.assertEqual(rendered['screen'], 'V4 Video detail locked')
        width = int.from_bytes(out.read_bytes()[16:20], 'big')
        height = int.from_bytes(out.read_bytes()[20:24], 'big')
        self.assertEqual((width, height), (402, 874))
        with self.assertRaises(design_reference.DesignError):
            design_reference.render(str(folder / 'Exclusive.dc.html'), out, screen='V9', settle_s=.3)
        with self.assertRaises(design_reference.DesignError):
            design_reference.render(str(folder / 'Exclusive.dc.html'), out, clicks=['Nope'], settle_s=.3)


if __name__ == '__main__':
    unittest.main()
