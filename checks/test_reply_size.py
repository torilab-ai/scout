import shutil
import struct
import unittest
import zlib

from scout_mobile.driver import _brief_check, _brief_dashboard
from scout_mobile.contracts.execution_contract import validate_execution
from scout_mobile.contracts.reply_size import REVIEW_LONG_EDGE, compact_reply, review_image

PACKAGE = 'com.example.app'


def png(width: int, height: int) -> bytes:
    row = b'\x00' + b'\x80\x80\x80' * width
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(row * height)) + chunk(b'IEND', b''))


class CompactReplyTests(unittest.TestCase):
    def execution(self):
        return validate_execution({'schema_version': 2, 'required_capabilities': ['setup_blocks', 'target_gestures'], 'actions': [
            {'id': 'open', 'operation': 'TAP', 'package': PACKAGE, 'selector': {'text': 'Inbox'}, 'wait_text': 'Inbox', 'timeout_ms': 10000},
            {'id': 'scroll', 'operation': 'SWIPE', 'package': PACKAGE, 'selector': {'text': 'Feed'}, 'direction': 'up', 'travel': [0.8, 0.2]},
            {'id': 'chat', 'operation': 'USE_BLOCK', 'package': PACKAGE, 'block': 'open_chat', 'params': {'avatar': 'Sora'}}]})

    def test_saved_case_drops_defaults_and_round_trips(self):
        full = self.execution()
        reply = compact_reply({'case': {'id': 'c1', 'execution': full, 'title': 'T'}})
        compact = reply['case']['execution']
        self.assertEqual(compact['schema_version'], 2)
        self.assertNotIn('lifecycle', compact)
        self.assertEqual(compact['actions'][0], {'id': 'open', 'operation': 'TAP', 'package': PACKAGE, 'selector': {'text': 'Inbox'},
                                                 'wait_text': 'Inbox', 'timeout_ms': 10000})
        self.assertEqual(compact['actions'][1]['travel'], [0.8, 0.2])
        self.assertEqual(compact['actions'][2]['params'], {'avatar': 'Sora'})
        self.assertEqual(validate_execution(compact), full)
        self.assertEqual(reply['case']['title'], 'T')

    def test_setup_block_actions_are_compacted_and_other_lists_kept(self):
        block = {'name': 'open_chat', 'actions': [{**self.execution()['actions'][0], 'when': 'Inbox'}]}
        reply = compact_reply({'block': block, 'snapshot': {'elements': [{'ref': '@s1:e1', 'actions': ['TAP']}]}, 'actions': 5})
        self.assertNotIn('hold_ms', reply['block']['actions'][0])
        self.assertEqual(reply['block']['actions'][0]['when'], 'Inbox')
        self.assertEqual(reply['snapshot']['elements'][0]['actions'], ['TAP'])
        self.assertEqual(reply['actions'], 5)


class SessionEndTests(unittest.TestCase):
    def test_satisfied_check_keeps_only_its_id(self):
        self.assertEqual(_brief_check({'id': 'a', 'method': 'text_present', 'expected': 'Hi', 'required': True, 'verdict': 'satisfied',
                                       'reason': 'Literal case-insensitive text check on the observed screen.', 'attempts': 1}),
                         {'id': 'a', 'verdict': 'satisfied'})
        missed = _brief_check({'id': 'b', 'method': 'text_present', 'expected': 'Bye', 'required': True, 'verdict': 'not_satisfied', 'reason': 'Not shown.', 'attempts': 2})
        self.assertEqual(missed['expected'], 'Bye')
        self.assertEqual(missed['reason'], 'Not shown.')
        self.assertEqual(missed['attempts'], 2)

    def test_dashboard_counts_uploads_and_keeps_failures(self):
        brief = _brief_dashboard({'dashboard_run_id': 'r', 'uploaded_evidence': ['000.png', 'result.json'], 'evidence_failures': [],
                                  'covered_cases': [{'case_id': 'c', 'uploaded_evidence': ['000.png'], 'evidence_failures': ['001.png']}]})
        self.assertEqual(brief['uploaded_evidence'], 2)
        self.assertNotIn('evidence_failures', brief)
        self.assertEqual(brief['covered_cases'][0], {'case_id': 'c', 'uploaded_evidence': 1, 'evidence_failures': ['001.png']})


class ReviewImageTests(unittest.TestCase):
    def test_full_size_and_small_images_are_unchanged(self):
        small = png(300, 600)
        self.assertEqual(review_image(small), (small, 'png'))
        big = png(540, 1300)
        self.assertEqual(review_image(big, full_size=True), (big, 'png'))

    @unittest.skipUnless(shutil.which('sips'), 'sips is macOS only')
    def test_phone_screen_is_scaled_to_reading_size(self):
        data, image_format = review_image(png(540, 1300))
        self.assertEqual(image_format, 'jpeg')
        self.assertTrue(data.startswith(b'\xff\xd8'))
        import subprocess, tempfile, pathlib
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / 'out.jpg'
            path.write_bytes(data)
            out = subprocess.run(['sips', '-g', 'pixelHeight', str(path)], capture_output=True, text=True).stdout
        self.assertEqual(int(out.split()[-1]), REVIEW_LONG_EDGE)


if __name__ == '__main__':
    unittest.main()
