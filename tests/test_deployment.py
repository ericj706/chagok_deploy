"""Regression tests for release selection, artifact integrity, and deployment failure paths."""
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import release
import integration_plan
import package_release
import deploy_backend
import aws_deploy


def manifest():
    return {name: {'repository': item['repository'], 'sha': 'a' * 40}
            for name, item in release.CONFIG.items()}


def run(**changes):
    value = {'head_sha': 'a' * 40, 'head_branch': 'main', 'event': 'push',
             'status': 'completed', 'conclusion': 'success',
             'created_at': '2026-01-01T00:00:00Z', 'updated_at': '2026-01-01T00:01:00Z',
             'html_url': 'https://example.test/ci'}
    value.update(changes)
    return value


class SourceSelectionTests(unittest.TestCase):
    def test_manifest_accepts_known_full_shas(self):
        self.assertEqual(release.validate_manifest(manifest()), manifest())

    def test_manifest_rejects_untrusted_repository(self):
        value = manifest()
        value['spring']['repository'] = 'stranger/untrusted'
        with self.assertRaises(ValueError):
            release.validate_manifest(value)

    def test_manifest_rejects_branch_or_short_sha(self):
        for ref in ['main', 'abc123', 'A' * 40, 'a' * 40 + '\n']:
            value = manifest()
            value['python']['sha'] = ref
            with self.assertRaises(ValueError):
                release.validate_manifest(value)

    def test_manifest_rejects_missing_and_extra_components(self):
        for value in [{}, {**manifest(), 'unknown': {}}]:
            with self.assertRaises(ValueError):
                release.validate_manifest(value)

    def test_green_ci_requires_exact_push_main_success(self):
        bad = [run(event='pull_request'), run(head_sha='b' * 40), run(head_branch='feature'),
               run(status='in_progress'), run(conclusion='failure')]
        with patch.object(release, 'api', return_value={'workflow_runs': bad}):
            with self.assertRaises(release.NotReady):
                release.green_run('spring', 'limjunhee/chagok_java', 'a' * 40)
        with patch.object(release, 'api', return_value={'workflow_runs': bad + [run()]}):
            self.assertEqual(release.green_run('spring', 'limjunhee/chagok_java', 'a' * 40), run())

    def test_stale_manual_source_cannot_deploy(self):
        with patch.object(release, 'api', return_value={'sha': 'b' * 40}):
            with self.assertRaisesRegex(ValueError, 'stale'):
                release.resolve('spring', 'limjunhee/chagok_java', 'a' * 40, require_ci=True)

    def test_fingerprint_changes_for_runtime_config_and_models(self):
        original = manifest()
        key = release.release_id(original, 'config1', 's3://models/v1/')
        changed = deepcopy(original)
        changed['python']['sha'] = 'b' * 40
        self.assertNotEqual(key, release.release_id(changed, 'config1', 's3://models/v1/'))
        self.assertNotEqual(key, release.release_id(original, 'config2', 's3://models/v1/'))
        self.assertNotEqual(key, release.release_id(original, 'config1', 's3://models/v2/'))
        changed = deepcopy(original)
        changed['flutter']['sha'] = 'c' * 40
        self.assertEqual(key, release.release_id(changed, 'config1', 's3://models/v1/'))

    def test_pinned_integration_does_not_resolve_latest(self):
        with patch.dict(os.environ, {'MANIFEST_JSON': json.dumps(manifest()),
                                     'SOURCE_COMPONENT': 'all', 'SOURCE_REPOSITORY': '', 'SOURCE_REF': ''}):
            with patch.object(integration_plan, 'resolve') as resolver:
                with patch.object(integration_plan, 'emit') as emitter:
                    integration_plan.main()
                    resolver.assert_not_called()
                    self.assertEqual(emitter.call_args.args[0]['spring_sha'], 'a' * 40)

    def test_collector_skips_running_deployment(self):
        with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'ericj706/chagok_deploy'}):
            with patch.object(release, 'resolve', return_value=(manifest(), {'spring': run()})):
                with patch.object(release, 'api', side_effect=[{'commit': {'sha': 'config'}},
                                      {'workflow_runs': [run(status='in_progress')]}]) as api:
                    release.collect()
                    self.assertEqual(api.call_count, 2)

    def test_collector_dispatches_deploy_without_manual_sha(self):
        with patch.dict(os.environ, {'GITHUB_REPOSITORY': 'ericj706/chagok_deploy'}):
            with patch.object(release, 'resolve', return_value=(manifest(), {'spring': run()})):
                with patch.object(release, 'api', side_effect=[{'commit': {'sha': 'config'}},
                                                           {'workflow_runs': []}, {}]) as api:
                    release.collect()
                    self.assertEqual(api.call_args.kwargs['payload'],
                                     {'ref': 'deploy', 'inputs': {'source_component': 'all'}})


class ArtifactTests(unittest.TestCase):
    def test_dependency_pins_include_hash(self):
        report = {'install': [{'metadata': {'name': 'example', 'version': '1.2'},
                              'download_info': {'archive_info': {'hashes': {'sha256': 'a' * 64}}}}]}
        self.assertIn('example==1.2 --hash=sha256:' + 'a' * 64,
                      package_release.lock_requirements(report))

    def test_unhashed_or_empty_dependencies_rejected(self):
        for report in [{'install': []}, {'install': [{'metadata': {'name': 'x', 'version': '1'},
                                                     'download_info': {}}]}]:
            with self.assertRaises(ValueError):
                package_release.lock_requirements(report)

    def test_package_excludes_secrets_training_and_weights(self):
        names = ['.env', '.env.prod', '.git', '.venv', 'model', 'chagokdata', 'training',
                 'secret.pem', 'movie.mp4', 'weights.onnx', 'AppStart.py', 'model.py']
        excluded = package_release.ignore('', names)
        self.assertEqual(set(names) - set(excluded), {'AppStart.py', 'model.py'})

    def test_archive_cannot_escape_release_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            archive = directory / 'unsafe.tar.gz'
            with tarfile.open(archive, 'w:gz') as output:
                item = tarfile.TarInfo('../outside.txt')
                item.size = 4
                output.addfile(item, io.BytesIO(b'bad!'))
            with self.assertRaises(tarfile.FilterError):
                deploy_backend.extract(archive, directory / 'release')
            self.assertFalse((directory / 'outside.txt').exists())


class RecoveryTests(unittest.TestCase):
    def test_backend_rejects_ec2_s3_state_mismatch_before_changes(self):
        with patch.object(deploy_backend, 'target', return_value=Path('/other')):
            with patch.object(deploy_backend, 'identity', return_value='c' * 24):
                with self.assertRaisesRegex(RuntimeError, 'differs'):
                    deploy_backend.activate('bucket', 'a' * 24, 's3://models/v1/', 'b' * 24)

    def test_backend_readiness_rejects_non_spring_403(self):
        model = io.BytesIO(json.dumps({'상태': 'ready', '엔진': 'onnx'}).encode())
        denied = HTTPError('http://localhost/auth/user', 403, 'denied', {}, io.BytesIO(b'<Error>AccessDenied</Error>'))
        with patch.object(deploy_backend, 'urlopen', side_effect=[model, denied]):
            self.assertFalse(deploy_backend.healthy())

    def test_backend_refuses_unrelated_release_rollback(self):
        with patch.object(deploy_backend, 'target', return_value=Path('/irrelevant')):
            with patch.object(deploy_backend, 'identity', return_value='c' * 24):
                with self.assertRaisesRegex(RuntimeError, 'unrelated'):
                    deploy_backend.rollback('a' * 24, 'b' * 24)

    def test_backend_restores_exact_previous_release(self):
        current, old = Path('/current'), Path('/previous')
        with patch.object(deploy_backend, 'target', side_effect=[current, old]):
            with patch.object(deploy_backend, 'identity', side_effect=['a' * 24, 'a' * 24, 'b' * 24]):
                with patch.object(deploy_backend, 'restore') as restore:
                    deploy_backend.rollback('a' * 24, 'b' * 24)
                    restore.assert_called_once_with(old)

    def test_ssm_eventual_consistency_is_retried(self):
        responses = [subprocess.CompletedProcess([], 1, '', 'InvocationDoesNotExist'),
                     subprocess.CompletedProcess([], 0, json.dumps({'Status': 'Success'}), '')]
        with patch.dict(os.environ, {'EC2_INSTANCE_ID': 'i-12345678'}):
            with patch.object(aws_deploy.subprocess, 'run', side_effect=responses) as call:
                with patch.object(aws_deploy.time, 'sleep'):
                    aws_deploy.wait_command('id')
                    self.assertEqual(call.call_count, 2)

    def test_ssm_failure_does_not_report_success(self):
        result = subprocess.CompletedProcess([], 0, json.dumps({'Status': 'Failed'}), '')
        with patch.dict(os.environ, {'EC2_INSTANCE_ID': 'i-12345678'}):
            with patch.object(aws_deploy.subprocess, 'run', return_value=result):
                with self.assertRaisesRegex(RuntimeError, 'Failed'):
                    aws_deploy.wait_command('id')

    def test_s3_access_denied_is_not_treated_as_first_deploy(self):
        result = subprocess.CompletedProcess([], 1, '', 'AccessDenied')
        with patch.object(aws_deploy.subprocess, 'run', return_value=result):
            with self.assertRaisesRegex(RuntimeError, 'AccessDenied'):
                aws_deploy.read_state('example')

    def test_preflight_lists_missing_settings_before_aws(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'AWS_REGION'):
                release.preflight()


if __name__ == '__main__':
    unittest.main()
