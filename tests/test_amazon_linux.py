"""Check the runtime differences that previously prevented Amazon Linux deployments."""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import platform
import shlex
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import aws_deploy
import deploy_backend
import package_release
import release
import resolve_dependencies


def profile():
    return {'system': 'Linux', 'machine': 'x86_64', 'python': '3.12',
            'os_id': 'amzn', 'os_version': '2023', 'libc': 'glibc', 'libc_version': '2.34'}


@contextmanager
def linux(os_id='amzn', version='2023', machine='x86_64', glibc='2.34'):
    with ExitStack() as stack:
        stack.enter_context(patch.object(platform, 'freedesktop_os_release', return_value={'ID': os_id, 'VERSION_ID': version}))
        stack.enter_context(patch.object(platform, 'system', return_value='Linux'))
        stack.enter_context(patch.object(platform, 'machine', return_value=machine))
        stack.enter_context(patch.object(platform, 'libc_ver', return_value=('glibc', glibc)))
        yield


class RuntimeTests(unittest.TestCase):
    def test_resolver_and_ec2_accept_amazon_linux_2023(self):
        with linux():
            value = resolve_dependencies.platform_info()
            self.assertEqual(value, profile())
            deploy_backend.validate_runtime(value)

    def test_wrong_os_and_architecture_rejected_before_install(self):
        for os_id, version, machine in [('ubuntu', '24.04', 'x86_64'), ('amzn', '2', 'x86_64'),
                                        ('amzn', '2023', 'aarch64')]:
            with self.subTest(os_id=os_id, version=version, machine=machine):
                with linux(os_id, version, machine):
                    with self.assertRaises(ValueError):
                        deploy_backend.validate_runtime(profile())
                    with self.assertRaises(ValueError):
                        resolve_dependencies.platform_info()

    def test_system_python39_cannot_run_deployment(self):
        with linux(), patch.object(deploy_backend.sys, 'version_info', (3, 9, 21)):
            with self.assertRaisesRegex(ValueError, 'Python 3.12'):
                deploy_backend.validate_runtime()

    def test_ubuntu_or_newer_glibc_wheels_cannot_install(self):
        for changes in [{'os_id': 'ubuntu'}, {'machine': 'aarch64'}, {'libc_version': '2.39'},
                        {'python': '3.11'}, {'libc_version': ''}]:
            with self.subTest(changes=changes), linux():
                with self.assertRaises(ValueError):
                    deploy_backend.validate_runtime({**profile(), **changes})

    def test_ssm_preflight_explicitly_uses_python312(self):
        with patch.object(aws_deploy, 'send_commands') as send:
            aws_deploy.preflight()
            commands, comment = send.call_args.args
            self.assertEqual(shlex.split(commands[1])[0], '/usr/bin/python3.12')
            self.assertIn('/opt/chagok/runtime/java/bin/java', '\n'.join(commands))

    def test_ssm_activation_and_checksum_use_python312(self):
        original = Path.cwd()
        with tempfile.TemporaryDirectory() as temporary:
            try:
                os.chdir(temporary)
                Path('deployer.sha256').write_text('a' * 64)
                Path('previous-state.json').write_text('{}')
                settings = {'DEPLOY_BUCKET': 'example-bucket', 'RELEASE_ID': 'a' * 24,
                            'MODELS_S3_URI': 's3://example-models/v1/', 'AWS_REGION': 'ap-northeast-2'}
                with patch.dict(os.environ, settings), patch.object(aws_deploy, 'send_commands') as send:
                    aws_deploy.backend('activate')
                    commands = send.call_args.args[0]
                    self.assertEqual(shlex.split(commands[-1])[0], '/usr/bin/python3.12')
                    self.assertEqual(shlex.split(commands[-2])[0], '/usr/bin/python3.12')
            finally:
                os.chdir(original)


class BundleTests(unittest.TestCase):
    def test_bundle_keeps_platform_lock_and_excludes_source_secrets(self):
        original = Path.cwd()
        with tempfile.TemporaryDirectory() as temporary:
            try:
                os.chdir(temporary)
                for path in ['spring-source/build/libs', 'python-source/model', 'react-source/dist']:
                    Path(path).mkdir(parents=True)
                Path('spring-source/build/libs/app.jar').write_bytes(b'test executable jar')
                Path('python-source/AppStart.py').write_text('app = None\n')
                Path('python-source/.env').write_text('SECRET=do-not-package')
                Path('python-source/model/large.onnx').write_bytes(b'outside source bundle')
                Path('react-source/dist/index.html').write_text('<html><head></head><body></body></html>')
                manifest = {name: {'repository': config['repository'], 'sha': 'a' * 40}
                            for name, config in release.CONFIG.items()}
                Path('release.json').write_text(json.dumps(manifest))
                report = {'install': [{'metadata': {'name': 'example', 'version': '1'},
                                      'download_info': {'archive_info': {'hashes': {'sha256': 'a' * 64}}}}]}
                Path('dependency-report.json').write_text(json.dumps(report))
                Path('dependency-platform.json').write_text(json.dumps(profile()))
                args = ['package_release.py', '--release-id', 'b' * 24, '--dependency-report', 'dependency-report.json']
                with patch.object(sys, 'argv', args):
                    package_release.main()
                with tarfile.open('artifacts/backend.tar.gz') as archive:
                    names = archive.getnames()
                self.assertIn('python/dependency-platform.json', names)
                self.assertIn('python/requirements.lock', names)
                self.assertNotIn('python/.env', names)
                self.assertFalse(any(name.startswith('python/model') for name in names))
                self.assertIn('chagok-release', Path('artifacts/web/index.html').read_text())
            finally:
                os.chdir(original)


if __name__ == '__main__':
    unittest.main()
