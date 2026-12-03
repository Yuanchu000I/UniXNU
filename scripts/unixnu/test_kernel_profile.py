"""Profile target/staging checks; no compiler, IPSW, or hardware calls."""
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from unixnu import kernel
from unixnu.util import Error


class LinuxProfileTargetTests(unittest.TestCase):
    def context(self, linux=None, **profile):
        board = {'os': {'arch': 'arm64', 'ios_version': '16.5', **profile}, 'kernel': {}}
        if linux is not None:
            board['kernel']['linux'] = linux
        return SimpleNamespace(board=board)

    def test_legacy_linux_default_is_unchanged(self):
        self.assertEqual(kernel.linux_target(self.context()), ('17.0', 'arm64-apple-ios17.0'))

    def test_explicit_ios165_target(self):
        ctx = self.context({'sdk_version': '16.5', 'triple': 'arm64-apple-ios16.5'})
        self.assertEqual(kernel.linux_target(ctx), ('16.5', 'arm64-apple-ios16.5'))

    def test_newer_sdk_and_equivalent_deployment_version_are_allowed(self):
        ctx = self.context({'sdk_version': '17.0', 'triple': 'arm64-apple-ios16.5.0'})
        self.assertEqual(kernel.linux_target(ctx), ('17.0', 'arm64-apple-ios16.5.0'))

    def test_arm64e_requires_matching_profile(self):
        ctx = self.context({'sdk_version': '16.5', 'triple': 'arm64e-apple-ios16.5'}, arch='arm64e')
        self.assertEqual(kernel.linux_target(ctx), ('16.5', 'arm64e-apple-ios16.5'))

    def test_explicit_target_validation_fails_closed(self):
        invalid = [
            {'sdk_version': '16.5'},
            {'triple': 'arm64-apple-ios16.5'},
            {'sdk_version': '16.5', 'triple': 'arm64-apple-ios16.5', 'sdk_verison': '16.5'},
            {'sdk_version': 16.5, 'triple': 'arm64-apple-ios16.5'},
            {'sdk_version': '16.5 -DMOCK=1', 'triple': 'arm64-apple-ios16.5'},
            {'sdk_version': '16.5', 'triple': 'arm64-apple-ios16.5 -arch arm64'},
            {'sdk_version': '16.5', 'triple': 'arm64-apple-ios17.0'},
            {'sdk_version': '16.5', 'triple': 'arm64e-apple-ios16.5'},
            {'sdk_version': '16.4', 'triple': 'arm64-apple-ios16.5'},
            {'sdk_version': '016.5', 'triple': 'arm64-apple-ios16.5'},
            ['sdk_version', 'triple'],
        ]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(Error):
                kernel.linux_target(self.context(value))

    def test_invalid_profile_deployment_is_rejected(self):
        with self.assertRaises(Error):
            kernel.linux_target(self.context({'sdk_version': '16.5', 'triple': 'arm64-apple-ios16.5'}, ios_version=16.5))

    def test_linux_env_uses_profile_sdk_and_triple(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in ('llvm/bin/clang', 'CommandLineTools/usr/bin/ld',
                             'CommandLineTools/usr/bin/xnu-host-cc', 'CommandLineTools/usr/libexec/migcom',
                             'XcodeDefault.xctoolchain/usr/bin/iig', 'bin/xcrun', 'bin/lzfse'):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            ctx = self.context({'sdk_version': '16.5', 'triple': 'arm64-apple-ios16.5'})
            ctx.tree = root / 'tree'
            with patch.dict(kernel.os.environ, {'UNIXNU_TOOLCHAIN': str(root)}):
                env = kernel.linux_env(ctx)
            self.assertEqual(env['UNIXNU_SDK_VERSION'], '16.5')
            self.assertEqual(env['DARWIN_TRIPLE'], 'arm64-apple-ios16.5')
            self.assertEqual(env['UNIXNU_SDKROOT'], str(ctx.tree / '.cache/fakeroot'))
            self.assertEqual(env['CROSS_EXTRA_FLAGS'], '-mllvm -disable-atexit-based-global-dtor-lowering')


class ExplicitNativeKernelTests(unittest.TestCase):
    DATA = struct.pack('<8I', 0xfeedfacf, 0x100000c, 0, 2, 0, 0, 0, 0) + b'staging-only test'

    def context(self, root, configuration, skip=True):
        return SimpleNamespace(tree=root / 'tree', work=root / 'out',
                               args=SimpleNamespace(skip_prelink=skip), board={'kernel': configuration})

    def test_explicit_native_path_needs_no_prelink_spec_or_ipsw(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ctx = self.context(root, {'native_kernel': 'build/native.macho', 'prelink': {}})
            source = ctx.tree / 'build/native.macho'
            source.parent.mkdir(parents=True)
            source.write_bytes(self.DATA)
            with patch.object(kernel.ipsw, 'Ipsw', side_effect=AssertionError('must not fetch')), \
                 patch.object(kernel, 'run', side_effect=AssertionError('must not prelink')):
                output = kernel.prelink(ctx)
            self.assertEqual(output.read_bytes(), self.DATA)
            record = json.loads(output.with_suffix('.json').read_text())
            self.assertTrue(record['prelink_skipped'])
            self.assertFalse(record['kernelcache_kexts_added'])
            self.assertFalse(record['boot_verified'])
            self.assertEqual(record['candidate_sha256'], hashlib.sha256(self.DATA).hexdigest())

    def test_invalid_explicit_native_paths_do_not_fall_back(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = root / 'tree'
            tree.mkdir()
            (tree / 'legacy').write_bytes(self.DATA)
            for value in ('', '../outside', str(root / 'outside'), 16.5, None):
                ctx = self.context(root, {'native_kernel': value, 'prelink': {'kernel': 'legacy'}})
                with self.subTest(path=value), self.assertRaisesRegex(Error, 'native_kernel'):
                    kernel.prelink(ctx)
            self.assertFalse((root / 'out').exists())

    def test_symlink_escape_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = root / 'tree'
            tree.mkdir()
            outside = root / 'outside'
            outside.write_bytes(self.DATA)
            (tree / 'link').symlink_to(outside)
            ctx = self.context(root, {'native_kernel': 'link'})
            with self.assertRaisesRegex(Error, 'inside the build tree'):
                kernel.prelink(ctx)

    def test_missing_explicit_native_path_does_not_fall_back(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = root / 'tree'
            tree.mkdir()
            (tree / 'legacy').write_bytes(self.DATA)
            ctx = self.context(root, {'native_kernel': 'missing', 'prelink': {'kernel': 'legacy'}})
            with self.assertRaisesRegex(Error, 'missing.*not found'):
                kernel.prelink(ctx)

    def test_native_field_does_not_enable_unrequested_prelink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ctx = self.context(root, {'native_kernel': 'native'}, skip=False)
            with patch.object(kernel.ipsw, 'Ipsw', side_effect=AssertionError('must not fetch')), \
                 self.assertRaisesRegex(Error, 'no.*prelink'):
                kernel.prelink(ctx)
            self.assertFalse((root / 'out').exists())

    def test_empty_spec_without_native_field_is_still_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ctx = self.context(root, {'prelink': {}})
            with self.assertRaisesRegex(Error, 'no.*prelink'):
                kernel.prelink(ctx)

    def test_bad_native_bytes_preserve_previous_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ctx = self.context(root, {'native_kernel': 'native'})
            ctx.tree.mkdir()
            (ctx.tree / 'native').write_bytes(b'not a Mach-O')
            output = ctx.work / 'kernel/kernel.macho'
            output.parent.mkdir(parents=True)
            output.write_bytes(b'previous')
            output.with_suffix('.json').write_text('{"previous": true}')
            with self.assertRaisesRegex(Error, 'MH_EXECUTE'):
                kernel.prelink(ctx)
            self.assertEqual(output.read_bytes(), b'previous')
            self.assertEqual(json.loads(output.with_suffix('.json').read_text()), {'previous': True})


if __name__ == '__main__':
    unittest.main()
