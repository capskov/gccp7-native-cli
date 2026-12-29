import unittest

from command_reference import comparable_help


class HelpComparisonTests(unittest.TestCase):
    def test_python_minor_wrapping_is_equivalent(self):
        original = '# CLI\n\n## gccp demo\n\n~~~text\nusage: gccp demo [--alpha A]\n  [--beta B]\n~~~\n\nKeep note.\n'
        wrapped = original.replace('[--alpha A]\n  [--beta B]', '[--alpha A] [--beta B]')
        self.assertEqual(comparable_help(original), comparable_help(wrapped))

    def test_changed_flag_or_order_is_not_equivalent(self):
        original = '~~~text\nusage: gccp demo --alpha A --beta B\n~~~\n'
        for changed in (original.replace('--beta', '--gamma'),
                        original.replace('--alpha A --beta B', '--beta B --alpha A'),
                        original.replace('--beta B', '--beta C')):
            self.assertNotEqual(comparable_help(original), comparable_help(changed))

    def test_editorial_text_and_fence_structure_remain_strict(self):
        original = '## gccp demo\n\n~~~text\nusage: gccp demo\n~~~\n\nKeep note.\n'
        for changed in (original.replace('Keep note.', 'Keep  note.'),
                        original.replace('## gccp demo', '## gccp other'),
                        original.replace('~~~text', '~~~json')):
            self.assertNotEqual(comparable_help(original), comparable_help(changed))


if __name__ == '__main__':
    unittest.main()
