"""Synthetic inputs: Jev's answers are faked here; this checks Scout's decisions, not Jev's judgments."""
import os
import struct
import unittest
import zlib
from unittest import mock

from scout_mobile.judge import image_judge
from scout_mobile.judge.model import ModelError


def png(width=400, height=800):
    row = b'\x00' + b'\x80\x80\x80' * width
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(row * height)) + chunk(b'IEND', b''))


def answering(noul, sent=None):
    def post(url, key, body, headers=None):
        if sent is not None:sent.append((body, headers))
        return {'model': 'jev-1.14.0', 'answers': {'holds': {'type': 'noul', 'noul': noul}}}
    return post


class JudgeTests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {'TYPESAFE_API_KEY': 'test', 'SCOUT_JEV_IMAGE_PASS': 'on'})
        env.start();self.addCleanup(env.stop)

    def test_request_sends_the_image_and_one_noul(self):
        sent = []
        image_judge.judge(png(), 'The story card shows', 'TC Story', post=answering(0.9, sent))
        body, headers = sent[0]
        self.assertEqual(headers, {'TypeSafe-Danger-Zone-Images': 'true'})
        self.assertEqual(list(body['questions']), ['holds'])
        self.assertIn('The story card shows', body['questions']['holds']['instructions'])
        self.assertEqual(body['state']['screen'], next(iter(body['assets'])))
        self.assertTrue(body['assets'][body['state']['screen']]['data_base64'])

    def test_passes_only_from_the_threshold(self):
        self.assertTrue(image_judge.judge(png(), 'x', 't', post=answering(0.8))['pass'])
        for noul in (0.79, 0.5, 0.0):
            self.assertFalse(image_judge.judge(png(), 'x', 't', post=answering(noul))['pass'])

    def test_failure_off_switch_and_missing_key_never_pass(self):
        def down(url, key, body, headers=None):raise ModelError('Model provider returned HTTP 503; no action executed.')
        self.assertFalse(image_judge.judge(png(), 'x', 't', post=down)['pass'])
        self.assertFalse(image_judge.judge(png(), 'x', 't', post=lambda *a, **k: {'answers': {}})['pass'])
        with mock.patch.dict(os.environ, {'SCOUT_JEV_IMAGE_PASS': 'off'}):
            self.assertIn('off', image_judge.judge(png(), 'x', 't', post=answering(1.0))['note'])
        with mock.patch.dict(os.environ, {'TYPESAFE_API_KEY': ''}):
            self.assertFalse(image_judge.judge(png(), 'x', 't', post=answering(1.0))['pass'])


if __name__ == '__main__':
    unittest.main()
