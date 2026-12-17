import json
import unittest
from unittest.mock import patch

from scout_mobile.judge import model
from scout_mobile.devices.device import Element


def answer(text):
    return {'choices': [{'message': {'content': json.dumps({'text': text})}}]}


FIELD = Element('1', 'textbox', 'Describe her', '', 'android.widget.EditText', '', (0, 0, 10, 10), ('TYPE_TEXT',), False)


class SpaceOnlyTextTests(unittest.TestCase):
    def run_helper(self, goal, text):
        with patch.object(model, 'getenv', lambda name, default='': 'key' if name == 'TEXT_MODEL_API_KEY' else default), \
                patch.object(model, 'post_json', lambda *a, **k: answer(text)):
            return model.field_text(goal, FIELD, '', [])

    def test_spaces_are_typed_when_the_case_tests_space_only_input(self):
        self.assertEqual(self.run_helper('DSC-06 Empty and space-only description', '   '), '   ')

    def test_spaces_are_refused_for_an_ordinary_field(self):
        with self.assertRaises(model.ModelError):
            self.run_helper('Describe her look', '   ')

    def test_empty_text_is_always_refused(self):
        with self.assertRaises(model.ModelError):
            self.run_helper('DSC-06 Empty and space-only description', '')
