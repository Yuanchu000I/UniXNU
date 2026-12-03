"""The exact selected profile environment must reach header restoration."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from unixnu import kernel, patches


TARGET = {'UNIXNU_IOS_VERSION': '16.5', 'UNIXNU_XNU_TAG': 'xnu-8796.101.5',
          'UNIXNU_XNU_ARCH': 'arm64', 'UNIXNU_XNU_TARGET': 'ios',
          'UNIXNU_DRIVERKIT_TAG': 'xnu-8796.101.5', 'UNIXNU_TRUSTCACHE_TAG': 'xnu-8796.101.5'}


class PrepareEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.tree = Path(self.temporary.name)
        self.work = self.tree / 'out'
        self.work.mkdir()
        self.ctx = SimpleNamespace(tree=self.tree, work=self.work, board={'kernel': {}})
        self.modules = {('refer', 'xnu'): SimpleNamespace(path=self.tree / 'refer/xnu')}
        self.manifest = self.tree / '.cache/sources/xnu-restored-headers.json'
        self.manifest.parent.mkdir(parents=True)
        self.calls = []
        self.expected_env = TARGET
        for replacement in (patch.object(patches, 'plan', return_value=[]),
                            patch.object(patches, 'git', return_value='source-revision\n'),
                            patch.object(patches, 'run', side_effect=self.fake_run)):
            replacement.start()
            self.addCleanup(replacement.stop)

    def fake_run(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if command[0] == 'git':
            (Path(command[-1]) / '.git').mkdir(parents=True)
        else:
            self.assertEqual(command, ['python3', self.tree / 'scripts/prepare-xnu-source.py'])
            self.assertEqual(kwargs, {'cwd': self.tree, 'env': self.expected_env})
            self.assertFalse(self.manifest.exists(), 'old target manifest must be cleared before restoration')
            self.manifest.write_text(json.dumps([{'source_tag': 'current-target', 'name': 'current.h'}]))

    def test_exact_ios165_environment_is_forwarded(self):
        self.manifest.write_text('[{"source_tag": "xnu-10063.121.3", "name": "old17.h"}]')
        result = patches.prepare(self.ctx, self.modules, env=TARGET)
        self.assertEqual(result.read_text(), '')
        signature = json.loads((self.work / 'xnu-inputs.json').read_text())
        self.assertEqual(signature['headers'], {'driverkit_tag': 'xnu-8796.101.5', 'trustcache_tag': 'xnu-8796.101.5'})
        self.assertNotIn('old17', self.manifest.read_text())

    def test_matching_header_target_reuses_worktree(self):
        patches.prepare(self.ctx, self.modules, env=TARGET)
        self.calls.clear()
        patches.prepare(self.ctx, self.modules, env=dict(TARGET, UNRELATED='not-an-input'))
        self.assertEqual(self.calls, [])

    def test_either_header_tag_change_invalidates_previous_signature(self):
        patches.prepare(self.ctx, self.modules, env=TARGET)
        for key in ('UNIXNU_DRIVERKIT_TAG', 'UNIXNU_TRUSTCACHE_TAG'):
            changed = dict(TARGET, **{key: 'xnu-other-target'})
            self.expected_env = changed
            self.calls.clear()
            patches.prepare(self.ctx, self.modules, env=changed)
            self.assertEqual(len(self.calls), 2)
            self.expected_env = TARGET
            patches.prepare(self.ctx, self.modules, env=TARGET)

    def test_old_signature_without_header_identity_is_invalidated(self):
        patches.prepare(self.ctx, self.modules, env=TARGET)
        stamp = self.work / 'xnu-inputs.json'
        previous = json.loads(stamp.read_text())
        del previous['headers']
        stamp.write_text(json.dumps(previous))
        self.calls.clear()
        patches.prepare(self.ctx, self.modules, env=TARGET)
        self.assertEqual(len(self.calls), 2)

    def test_legacy_call_without_environment_is_compatible(self):
        self.expected_env = None
        with patch.dict(os.environ, {'UNIXNU_DRIVERKIT_TAG': 'legacy-driver', 'UNIXNU_TRUSTCACHE_TAG': 'legacy-trust'}):
            patches.prepare(self.ctx, self.modules)
        headers = json.loads((self.work / 'xnu-inputs.json').read_text())['headers']
        self.assertEqual(headers, {'driverkit_tag': 'legacy-driver', 'trustcache_tag': 'legacy-trust'})

    def test_restore_failure_does_not_publish_preparation_stamp(self):
        def fail(command, **kwargs):
            if command[0] == 'git':
                return self.fake_run(command, **kwargs)
            raise RuntimeError('header restoration failed')
        with patch.object(patches, 'run', side_effect=fail), self.assertRaisesRegex(RuntimeError, 'restoration failed'):
            patches.prepare(self.ctx, self.modules, env=TARGET)
        self.assertFalse((self.work / 'xnu-inputs.json').exists())


class BuildEnvironmentTests(unittest.TestCase):
    def test_build_passes_version_environment_to_prepare(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / 'scripts/build-xnu-4k-baseline.sh'
            script.parent.mkdir()
            script.touch()
            ctx = SimpleNamespace(tree=root, schema_version=2, jobs=1, logs=root)
            with patch.object(kernel.platform, 'system', return_value='Darwin'), \
                 patch.object(kernel, 'tool'), patch.object(kernel, 'xnu_env', return_value={}), \
                 patch.object(kernel, 'version_env', return_value=TARGET), \
                 patch.object(kernel, 'build_archives'), patch.object(kernel, 'run') as run, \
                 patch.object(kernel, 'bootstrap_input_errors', return_value=[]), \
                 patch.object(kernel.patches, 'prepare', return_value=root / 'patches.list') as prepare:
                kernel.build(ctx, {})
            args, kwargs = prepare.call_args
            self.assertEqual(args, (ctx, {}))
            for key, value in TARGET.items():
                self.assertEqual(kwargs['env'][key], value)
            self.assertIs(kwargs['env'], run.call_args.kwargs['env'])


if __name__ == '__main__':
    unittest.main()
