"""Lightweight bootstrap gate tests; no compiler, make, downloads or hardware."""
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from unixnu import kernel
from unixnu.util import Error

OBJ = 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837'
RECIPES = ('osfmk/DEVELOPMENT/startup.o.json',
           'iokit/DEVELOPMENT/IOPlatformExpert.cpo.json',
           'bsd/DEVELOPMENT/vfs_conf.o.json',
           'osfmk/DEVELOPMENT/prng_random.o.json')
EXTRA = ('version.o', 'lastkerneldataconst.o', 'lastkernelconstructor.o', 'nonlto.o')


class BootstrapInputsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.tree = Path(self.temporary.name)
        self.ctx = SimpleNamespace(tree=self.tree, logs=self.tree / 'logs', jobs=2,
                                   schema_version=1, board={}, need_config=lambda: {})
        script = self.tree / 'scripts/build-xnu-4k-baseline.sh'
        script.parent.mkdir()
        script.write_text('# unit-test mock; not executed')
        self.root = self.tree / OBJ

    def write_recipe(self, relative):
        recipe = self.root / relative
        recipe.parent.mkdir(parents=True, exist_ok=True)
        output = recipe.with_suffix('')
        source = self.tree / '.cache/xnu-work' / (output.stem + '.c')
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text('/* unit test source */')
        output.write_bytes(b'unit test object fixture')
        record = {'directory': str(recipe.parent), 'file': str(source), 'output': output.name,
                  'arguments': ['clang', '-c', str(source), '-o', output.name]}
        recipe.write_text(json.dumps(record) + ',' + chr(10))
        return recipe, record

    def write_inputs(self, relative_filelist=False):
        for relative in RECIPES:
            self.write_recipe(relative)
        for name in EXTRA:
            (self.root / name).write_bytes(b'unit test extra object')
        paths = [Path(relative).with_suffix('') for relative in RECIPES]
        filelist = self.root / 'link.filelist'
        filelist.write_text(chr(10).join(str(path if relative_filelist else self.root / path) for path in paths) + chr(10))

    def execute(self, callback):
        events = []

        def run(command, **kwargs):
            self.assertEqual(kwargs['env'].get('BUILD_OBJECT_JSON_RECORDS'), '1')
            kind = 'bootstrap' if kwargs['env'].get('XNU_BOOTSTRAP') == '1' else 'final'
            events.append(kind)
            callback(kind)

        with ExitStack() as stack:
            stack.enter_context(patch.dict(kernel.os.environ, {}, clear=True))
            stack.enter_context(patch.object(kernel.platform, 'system', return_value='Linux'))
            stack.enter_context(patch.object(kernel, 'linux_env', return_value={}))
            stack.enter_context(patch.object(kernel, 'tool'))
            stack.enter_context(patch.object(kernel, 'run', side_effect=run))
            def build_archives(ctx, env):
                self.assertEqual(env.get('BUILD_OBJECT_JSON_RECORDS'), '1')
                events.append('archives')

            archives = stack.enter_context(patch.object(kernel, 'build_archives', side_effect=build_archives))
            try:
                kernel.build(self.ctx, {})
            finally:
                self.events = events
                self.archives = archives

    def test_seed_record_alone_does_not_establish_readiness(self):
        self.write_recipe(RECIPES[0])
        errors = kernel.bootstrap_input_errors(self.ctx)
        self.assertTrue(any('link.filelist' in error for error in errors))
        self.assertTrue(any('IOPlatformExpert' in error for error in errors))

    def test_complete_absolute_and_relative_filelists(self):
        for relative in (False, True):
            with self.subTest(relative=relative):
                self.write_inputs(relative)
                self.assertEqual(kernel.bootstrap_input_errors(self.ctx), [])

    def test_blank_and_missing_filelists_are_rejected(self):
        self.write_inputs()
        path = self.root / 'link.filelist'
        path.write_text(' ' + chr(10) + chr(9) + chr(10))
        self.assertIn('link.filelist has no objects', kernel.bootstrap_input_errors(self.ctx))
        path.unlink()
        self.assertIn('missing or empty link.filelist', kernel.bootstrap_input_errors(self.ctx))

    def test_each_named_link_object_must_exist_and_be_nonempty(self):
        self.write_inputs()
        obj = self.root / Path(RECIPES[0]).with_suffix('')
        obj.write_bytes(b'')
        self.assertTrue(any('link.filelist object' in error for error in kernel.bootstrap_input_errors(self.ctx)))
        obj.unlink()
        self.assertTrue(any('link.filelist object' in error for error in kernel.bootstrap_input_errors(self.ctx)))

    def test_each_extra_non_lto_link_input_is_required(self):
        self.write_inputs()
        for name in EXTRA:
            with self.subTest(name=name):
                path = self.root / name
                previous = path.read_bytes()
                path.unlink()
                self.assertIn(f'missing or empty {name}', kernel.bootstrap_input_errors(self.ctx))
                path.write_bytes(previous)

    def test_malformed_and_incomplete_recipes_are_rejected(self):
        self.write_inputs()
        path, valid = self.write_recipe(RECIPES[1])
        for contents in ('not json', '{}', 'null',
                         json.dumps({**valid, 'arguments': []}),
                         json.dumps({**valid, 'directory': None}),
                         json.dumps({**valid, 'arguments': ['clang', '-c', valid['file'], '-o']})):
            with self.subTest(contents=contents):
                path.write_text(contents)
                self.assertTrue(any(RECIPES[1] in error for error in kernel.bootstrap_input_errors(self.ctx)))

    def test_recipe_output_must_match_its_generated_object(self):
        self.write_inputs()
        path, record = self.write_recipe(RECIPES[1])
        record['output'] = 'unrelated.o'
        record['arguments'][-1] = record['output']
        (path.parent / record['output']).write_bytes(b'unrelated fixture')
        path.write_text(json.dumps(record))
        self.assertTrue(any(RECIPES[1] in error for error in kernel.bootstrap_input_errors(self.ctx)))

    def test_recipe_source_must_exist(self):
        self.write_inputs()
        path, record = self.write_recipe(RECIPES[2])
        Path(record['file']).unlink()
        self.assertTrue(any(RECIPES[2] in error for error in kernel.bootstrap_input_errors(self.ctx)))

    def test_compile_failure_after_seed_stops_before_archives(self):
        failure = Error('header compilation failed')

        def callback(kind):
            self.assertEqual(kind, 'bootstrap')
            self.write_recipe(RECIPES[0])
            raise failure

        with self.assertRaisesRegex(Error, 'bootstrap inputs incomplete') as caught:
            self.execute(callback)
        self.assertIs(caught.exception.__cause__, failure)
        self.assertEqual(self.events, ['bootstrap'])
        self.archives.assert_not_called()

    def test_zero_exit_without_complete_inputs_still_stops(self):
        with self.assertRaisesRegex(Error, 'bootstrap inputs incomplete'):
            self.execute(lambda kind: self.write_recipe(RECIPES[0]))
        self.assertEqual(self.events, ['bootstrap'])

    def test_expected_link_failure_with_fresh_complete_inputs_continues(self):
        def callback(kind):
            if kind == 'bootstrap':
                self.write_inputs()
                raise Error('undefined external archive symbols')

        self.execute(callback)
        self.assertEqual(self.events, ['bootstrap', 'archives', 'final'])

    def test_complete_bootstrap_success_continues(self):
        self.execute(lambda kind: self.write_inputs() if kind == 'bootstrap' else None)
        self.assertEqual(self.events, ['bootstrap', 'archives', 'final'])

    def test_complete_existing_inputs_keep_incremental_skip(self):
        self.write_inputs()
        self.execute(lambda kind: self.assertEqual(kind, 'final'))
        self.assertEqual(self.events, ['archives', 'final'])

    def test_stale_filelist_cannot_mask_new_source_failure(self):
        self.write_inputs()
        (self.root / RECIPES[1]).unlink()
        objects = {path: path.read_bytes() for path in self.root.rglob('*.o')}

        def callback(kind):
            self.assertEqual(kind, 'bootstrap')
            self.assertFalse((self.root / 'link.filelist').exists())
            self.assertEqual({path: path.read_bytes() for path in objects}, objects)
            raise Error('new source compilation failed')

        with self.assertRaisesRegex(Error, 'bootstrap inputs incomplete'):
            self.execute(callback)
        self.assertEqual(self.events, ['bootstrap'])

    def test_missing_record_for_existing_object_forces_recompile(self):
        self.write_inputs()
        recipe = self.root / RECIPES[0]
        output = recipe.with_suffix('')
        recipe.unlink()

        def callback(kind):
            if kind == 'bootstrap':
                self.assertFalse(output.exists())
                self.write_inputs()

        self.execute(callback)
        self.assertEqual(self.events, ['bootstrap', 'archives', 'final'])

    def test_final_link_failure_is_never_swallowed(self):
        def callback(kind):
            if kind == 'bootstrap':
                self.write_inputs()
                raise Error('expected bootstrap unresolved symbols')
            raise Error('actual final link failed')

        with self.assertRaisesRegex(Error, 'actual final link failed'):
            self.execute(callback)
        self.assertEqual(self.events, ['bootstrap', 'archives', 'final'])


if __name__ == '__main__':
    unittest.main()
