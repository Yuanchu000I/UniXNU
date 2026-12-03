"""Target-aware cc_kext cache tests. Fetch and compiler calls are mocked."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CcKextTargetTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.commands = []
        self.environment = patch.dict(os.environ, {
            'UNIXNU_XNU_ARCH': 'arm64', 'UNIXNU_IOS_VERSION': '16.5',
            'UNIXNU_SDK_VERSION': '16.5', 'UNIXNU_XNU_TAG': 'xnu-8796.101.5',
            'UNIXNU_XNU_COMMIT': 'test-source-revision'})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.prepare = self.load_target()
        self.output = self.prepare.FAKEROOT / 'usr/local/lib/kernel/libcc_kext.a'
        self.stamp = self.output.with_suffix('.target.json')
        self.output.parent.mkdir(parents=True)
        self.fetcher = patch.object(self.prepare, 'fetch', side_effect=self.fake_fetch)
        self.fetch = self.fetcher.start()
        self.addCleanup(self.fetcher.stop)
        self.runner = patch.object(self.prepare.subprocess, 'run', side_effect=self.fake_run)
        self.run = self.runner.start()
        self.addCleanup(self.runner.stop)

    def load_target(self):
        target = load_module('test_cc_target', HERE.parent / 'kernel_target.py')
        with patch.dict(sys.modules, {'kernel_target': target}):
            prepare = load_module('test_prepare_xnu', HERE / 'prepare-xnu.py')
        prepare.ROOT = self.root
        prepare.XNU = self.root / '.cache/xnu-work'
        prepare.FAKEROOT = self.root / '.cache/fakeroot'
        return prepare

    @staticmethod
    def fake_fetch(directory, url, commit, *paths):
        for path in paths:
            (directory / path).mkdir(parents=True, exist_ok=True)

    def object_data(self, *, version=None, subtype=None):
        major, minor = map(int, (version or os.environ['UNIXNU_IOS_VERSION']).split('.')[:2])
        subtype = {'arm64': 0, 'arm64e': 2}[os.environ['UNIXNU_XNU_ARCH']] if subtype is None else subtype
        return struct.pack('<8I', 0xfeedfacf, 0x100000c, subtype, 1, 1, 24, 0, 0) + \
               struct.pack('<6I', 0x32, 24, 2, major << 16 | minor << 8, major << 16 | minor << 8, 0)

    def fake_run(self, command, **kwargs):
        self.commands.append(command)
        output = Path(command[command.index('-o') + 1])
        if command[1] == 'clang':
            output.write_bytes(self.object_data())
        elif command[1] == 'libtool':
            output.write_bytes(b'!<arch>\n' + b'archive mock of checked target objects')
        else:
            raise AssertionError(f'Unexpected process: {command}')
        return subprocess.CompletedProcess(command, 0)

    def assert_compilation(self, triple='arm64-apple-ios16.5', arch='arm64'):
        compiled = [cmd for cmd in self.commands if cmd[1] == 'clang']
        self.assertEqual(len(compiled), len(self.prepare.PROFILE_SOURCES))
        for cmd in compiled:
            self.assertEqual(cmd[cmd.index('-target') + 1], triple)
            self.assertEqual(cmd[cmd.index('-arch') + 1], arch)
            self.assertTrue(cmd[cmd.index('-o') + 1].is_relative_to(self.output.parent))
        self.assertEqual(list(self.output.parent.glob('.cc_kext-*')), [])

    def test_explicit_ios165_target_and_real_hash_receipt(self):
        self.prepare.build_cc_kext()
        self.assert_compilation()
        receipt = json.loads(self.stamp.read_text())
        self.assertEqual(receipt['inputs']['triple'], 'arm64-apple-ios16.5')
        self.assertEqual(receipt['inputs']['sdk_version'], '16.5')
        self.assertEqual(receipt['sha256'], hashlib.sha256(self.output.read_bytes()).hexdigest())

    def test_verified_cache_does_not_fetch_or_compile(self):
        self.prepare.build_cc_kext()
        self.commands.clear()
        self.fetch.reset_mock()
        self.prepare.build_cc_kext()
        self.assertEqual(self.commands, [])
        self.fetch.assert_not_called()

    def test_unstamped_legacy_archive_is_rebuilt(self):
        self.output.write_bytes(b'!<arch>\niOS 17 archive')
        self.prepare.build_cc_kext()
        self.assert_compilation()
        self.assertNotIn(b'iOS 17 archive', self.output.read_bytes())

    def test_sdk_source_or_recipe_change_invalidates_cache(self):
        self.prepare.build_cc_kext()
        original = json.loads(self.stamp.read_text())
        for key in ('sdk_version', 'xnu_tag', 'xnu_commit', 'recipe', 'llvm_commit', 'libc_commit'):
            receipt = json.loads(json.dumps(original))
            receipt['inputs'][key] = 'different-input'
            self.stamp.write_text(json.dumps(receipt))
            self.commands.clear()
            with self.subTest(key=key):
                self.prepare.build_cc_kext()
                self.assert_compilation()

    def test_wrong_target_missing_or_corrupt_receipt_cannot_relabel_archive(self):
        self.prepare.build_cc_kext()
        original = json.loads(self.stamp.read_text())
        wrong = json.loads(json.dumps(original))
        wrong['inputs']['triple'] = 'arm64-apple-ios17.0'
        for text in (json.dumps(wrong), '{invalid-json', 'null', '[]'):
            self.stamp.write_text(text)
            self.commands.clear()
            with self.subTest(receipt=text):
                self.prepare.build_cc_kext()
                self.assert_compilation()

    def test_modified_archive_hash_invalidates_cache(self):
        self.prepare.build_cc_kext()
        self.output.write_bytes(b'!<arch>\nreplaced foreign archive')
        self.commands.clear()
        self.prepare.build_cc_kext()
        self.assert_compilation()

    def test_compile_or_link_failure_preserves_archive_and_receipt(self):
        self.output.write_bytes(b'previous archive')
        self.stamp.write_text('{"previous": true}')
        for failing_tool in ('clang', 'libtool'):
            def fail(command, **kwargs):
                if command[1] == failing_tool:
                    raise subprocess.CalledProcessError(1, command)
                return self.fake_run(command, **kwargs)
            with self.subTest(tool=failing_tool), patch.object(self.prepare.subprocess, 'run', side_effect=fail):
                with self.assertRaises(subprocess.CalledProcessError):
                    self.prepare.build_cc_kext()
            self.assertEqual(self.output.read_bytes(), b'previous archive')
            self.assertEqual(self.stamp.read_text(), '{"previous": true}')
            self.assertEqual(list(self.output.parent.glob('.cc_kext-*')), [])

    def test_wrong_object_deployment_or_architecture_cannot_publish(self):
        self.output.write_bytes(b'previous archive')
        for data in (self.object_data(version='17.0'), self.object_data(subtype=2)):
            def wrong_object(command, **kwargs):
                self.assertEqual(command[1], 'clang')
                Path(command[command.index('-o') + 1]).write_bytes(data)
            with self.subTest(data=data), patch.object(self.prepare.subprocess, 'run', side_effect=wrong_object):
                with self.assertRaises(SystemExit):
                    self.prepare.build_cc_kext()
            self.assertEqual(self.output.read_bytes(), b'previous archive')
            self.assertFalse(self.stamp.exists())

    def test_invalid_archive_cannot_publish(self):
        self.output.write_bytes(b'previous archive')
        def bad_archive(command, **kwargs):
            self.fake_run(command, **kwargs)
            if command[1] == 'libtool':
                Path(command[command.index('-o') + 1]).write_bytes(b'not an archive')
        with patch.object(self.prepare.subprocess, 'run', side_effect=bad_archive), self.assertRaises(SystemExit):
            self.prepare.build_cc_kext()
        self.assertEqual(self.output.read_bytes(), b'previous archive')
        self.assertFalse(self.stamp.exists())

    def test_arm64e_target_is_selected_and_checked(self):
        with patch.dict(os.environ, {'UNIXNU_XNU_ARCH': 'arm64e'}):
            target = load_module('test_cc_target_e', HERE.parent / 'kernel_target.py')
            with patch.multiple(self.prepare, ARCH=target.ARCH, TRIPLE=target.TRIPLE, check_object=target.check_object):
                self.prepare.build_cc_kext()
        self.assert_compilation('arm64e-apple-ios16.5', 'arm64e')

    def test_legacy_default_remains_arm64_ios17(self):
        keys = ('UNIXNU_XNU_ARCH', 'UNIXNU_IOS_VERSION', 'UNIXNU_SDK_VERSION')
        with patch.dict(os.environ, {key: value for key, value in os.environ.items() if key not in keys}, clear=True):
            target = load_module('test_cc_target_legacy', HERE.parent / 'kernel_target.py')
            self.assertEqual((target.ARCH, target.TRIPLE), ('arm64', 'arm64-apple-ios17.0'))
            with patch.multiple(self.prepare, ARCH=target.ARCH, TRIPLE=target.TRIPLE, check_object=target.check_object), \
                 patch.object(self, 'object_data', return_value=self.object_data(version='17.0', subtype=0)):
                self.prepare.build_cc_kext()
        self.assert_compilation('arm64-apple-ios17.0')
        self.assertEqual(json.loads(self.stamp.read_text())['inputs']['sdk_version'], '17.0')


if __name__ == '__main__':
    unittest.main()
