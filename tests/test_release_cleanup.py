"""Release retention and failure cleanup checks; no AWS or service processes are used."""
from contextlib import ExitStack, contextmanager
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import mock_open, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import deploy_backend


@unittest.skipIf(os.name == 'nt', 'Deployment cleanup targets the Linux EC2 filesystem.')
class ReleaseCleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'chagok'
        self.releases = self.root / 'releases'
        self.releases.mkdir(parents=True)
        self.current = self.root / 'current'
        self.previous = self.root / 'previous'
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(deploy_backend, 'ROOT', self.root))
        stack.enter_context(patch.object(deploy_backend, 'CURRENT', self.current))
        stack.enter_context(patch.object(deploy_backend, 'PREVIOUS', self.previous))

    def release(self, letter, suffix):
        directory = self.releases / (letter * 24 + '.' + suffix)
        directory.mkdir()
        (directory / 'payload').write_text('keep or remove with this release', encoding='utf-8')
        return directory

    def test_current_and_previous_are_kept_and_abandoned_release_is_removed(self):
        active = self.release('a', 'current1')
        previous = self.release('b', 'previous')
        failed = self.release('c', 'failed01')
        self.current.symlink_to(active, target_is_directory=True)
        self.previous.symlink_to(previous, target_is_directory=True)

        deploy_backend.cleanup_releases()

        self.assertTrue((active / 'payload').is_file())
        self.assertTrue((previous / 'payload').is_file())
        self.assertFalse(failed.exists())
        self.assertEqual(self.current.resolve(), active)
        self.assertEqual(self.previous.resolve(), previous)

    def test_both_references_can_point_to_the_same_release(self):
        active = self.release('a', 'current1')
        failed = self.release('b', 'failed01')
        self.current.symlink_to(active, target_is_directory=True)
        self.previous.symlink_to(active, target_is_directory=True)

        deploy_backend.cleanup_releases()

        self.assertTrue(active.is_dir())
        self.assertFalse(failed.exists())

    def test_unknown_folders_files_and_symbolic_links_are_not_removed(self):
        unknown = self.releases / 'manual-backup'
        unknown.mkdir()
        regular = self.releases / ('a' * 24 + '.regular1')
        regular.write_text('not a release directory', encoding='utf-8')
        outside = self.root / 'runtime'
        outside.mkdir()
        payload = outside / 'must-stay'
        payload.write_text('runtime files', encoding='utf-8')
        linked = self.releases / ('b' * 24 + '.linked01')
        linked.symlink_to(outside, target_is_directory=True)

        deploy_backend.cleanup_releases()

        self.assertTrue(unknown.is_dir())
        self.assertTrue(regular.is_file())
        self.assertTrue(linked.is_symlink())
        self.assertTrue(payload.is_file())

    def test_dangling_or_external_reference_prevents_all_deletion(self):
        failed = self.release('a', 'failed01')
        outside = self.root / 'outside'
        outside.mkdir()
        for destination in (self.releases / 'missing', outside):
            with self.subTest(destination=destination):
                self.previous.symlink_to(destination, target_is_directory=True)
                try:
                    deploy_backend.cleanup_releases()
                    self.assertTrue((failed / 'payload').is_file())
                finally:
                    self.previous.unlink()

    def test_reference_to_a_subdirectory_protects_the_whole_release(self):
        active = self.release('a', 'current1')
        nested = active / 'spring'
        nested.mkdir()
        self.current.symlink_to(nested, target_is_directory=True)

        deploy_backend.cleanup_releases()

        self.assertTrue((active / 'payload').is_file())
        self.assertTrue(nested.is_dir())

    def test_deletion_error_is_reported_without_hiding_the_deployment_error(self):
        failed = self.release('a', 'failed01')
        with patch.object(deploy_backend.shutil, 'rmtree', side_effect=PermissionError('busy')):
            with patch('sys.stderr', new_callable=io.StringIO) as errors:
                deploy_backend.cleanup_releases()

        self.assertTrue(failed.is_dir())
        self.assertIn('Could not remove unused backend release', errors.getvalue())

    @contextmanager
    def command(self, mode):
        argv = ['deploy_backend.py', mode, '--bucket', 'test-bucket',
                '--release-id', 'a' * 24, '--scope', 'spring']
        with ExitStack() as stack:
            stack.enter_context(patch.object(sys, 'argv', argv))
            stack.enter_context(patch.object(deploy_backend.os, 'geteuid', return_value=0))
            stack.enter_context(patch.object(deploy_backend, 'validate_runtime'))
            stack.enter_context(patch('builtins.open', mock_open()))
            stack.enter_context(patch('fcntl.flock'))
            stack.enter_context(patch.object(deploy_backend.signal, 'signal'))
            cleanup = stack.enter_context(patch.object(deploy_backend, 'cleanup_releases'))
            yield cleanup

    def test_preparation_failure_still_runs_final_cleanup(self):
        with self.command('activate') as cleanup:
            with patch.object(deploy_backend, 'activate', side_effect=RuntimeError('install failed')):
                with self.assertRaisesRegex(RuntimeError, 'install failed'):
                    deploy_backend.main()
            cleanup.assert_called_once_with()

    def test_failed_recovery_keeps_release_folders_for_inspection(self):
        with self.command('activate') as cleanup:
            with patch.object(deploy_backend, 'activate',
                              side_effect=deploy_backend.BackendRestoreError('recovery failed')):
                with self.assertRaisesRegex(deploy_backend.BackendRestoreError, 'recovery failed'):
                    deploy_backend.main()
            cleanup.assert_not_called()

    def test_successful_rollback_runs_cleanup(self):
        with self.command('rollback') as cleanup:
            with patch.object(deploy_backend, 'rollback') as rollback:
                deploy_backend.main()
            rollback.assert_called_once_with('a' * 24, '')
            cleanup.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
