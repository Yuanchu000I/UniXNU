"""Keep zero initialization while removing only the obsolete clang acknowledgement."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
spec = importlib.util.spec_from_file_location('prepare_xnu_auto_init', HERE / 'prepare-xnu.py')
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)

OPTION = '-enable-trivial-auto-var-init-zero-knowing-it-will-be-removed-from-clang'
ZERO = '\t-ftrivial-auto-var-init=zero ' + chr(92) + '\n'
OPT_IN = '\t' + OPTION + ' ' + chr(92) + '\n'


class AutoVarInitRewriteTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.makeinc = self.root / 'makedefs/MakeInc.def'
        self.makeinc.parent.mkdir()
        replacement = patch.object(prepare, 'XNU', self.root)
        replacement.start()
        self.addCleanup(replacement.stop)

    def test_exact_xnu8796_context_removes_only_confirmation_line(self):
        original = '# untouched before\nCFLAGS_GEN = $(DEBUG_CFLAGS) ' + chr(92) + '\n' + ZERO + OPT_IN + '\t-fsigned-bitfields\n# untouched after\n'
        self.makeinc.write_text(original)
        prepare.rewrite_auto_var_init()
        result = self.makeinc.read_text()
        self.assertEqual(result, original.replace(OPT_IN, '', 1))
        self.assertEqual(result.count('-ftrivial-auto-var-init=zero'), 1)
        self.assertNotIn(OPTION, result)

    def test_rewrite_is_idempotent(self):
        self.makeinc.write_text(ZERO + OPT_IN + 'tail\n')
        prepare.rewrite_auto_var_init()
        once = self.makeinc.read_bytes()
        prepare.rewrite_auto_var_init()
        self.assertEqual(self.makeinc.read_bytes(), once)

    def test_newer_xnu_without_opt_in_is_unchanged(self):
        original = '# newer source\n' + ZERO + 'other-flags\n'
        self.makeinc.write_text(original)
        prepare.rewrite_auto_var_init()
        self.assertEqual(self.makeinc.read_text(), original)

    def test_missing_zero_or_changed_context_fails_without_writing(self):
        for original in (OPT_IN, ZERO + '# interposed context\n' + OPT_IN,
                         ZERO.replace('zero', 'pattern') + OPT_IN,
                         ZERO + OPT_IN.replace('\t', '  ')):
            self.makeinc.write_text(original)
            with self.subTest(original=original), self.assertRaisesRegex(SystemExit, 'keep zero initialization'):
                prepare.rewrite_auto_var_init()
            self.assertEqual(self.makeinc.read_text(), original)

    def test_repeated_confirmation_fails_without_writing(self):
        original = ZERO + OPT_IN + OPT_IN
        self.makeinc.write_text(original)
        with self.assertRaisesRegex(SystemExit, 'unrecognized'):
            prepare.rewrite_auto_var_init()
        self.assertEqual(self.makeinc.read_text(), original)


if __name__ == '__main__':
    unittest.main()
