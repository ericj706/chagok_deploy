"""Resolve exact CPU wheel hashes on Amazon Linux, rather than on an Ubuntu runner."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile


def platform_info():
    release = platform.freedesktop_os_release()
    libc, version = platform.libc_ver()
    result = {'system': platform.system(), 'machine': platform.machine(),
              'python': f'{sys.version_info.major}.{sys.version_info.minor}',
              'os_id': release.get('ID'), 'os_version': release.get('VERSION_ID'),
              'libc': libc, 'libc_version': version}
    if (result['system'], result['machine'], result['python'], result['os_id'],
            result['os_version'], libc) != ('Linux', 'x86_64', '3.12', 'amzn', '2023', 'glibc'):
        raise ValueError('Dependency resolution requires Amazon Linux 2023 x86_64 / Python 3.12.')
    return result


def resolve(requirements, output, cpu_torch=False):
    profile = platform_info()
    base = [sys.executable, '-m', 'pip', 'install', '--dry-run', '--ignore-installed',
            '--only-binary=:all:', '--disable-pip-version-check']
    with tempfile.TemporaryDirectory(prefix='chagok-resolve-') as temporary:
        directory = Path(temporary)
        constraints = []
        if cpu_torch:
            report = directory / 'torch-report.json'
            subprocess.run(base + ['--index-url', 'https://download.pytorch.org/whl/cpu',
                                  '--report', str(report), 'torch', 'torchvision'], check=True)
            packages = json.loads(report.read_text(encoding='utf-8'))['install']
            pins = {row['metadata']['name']: row['metadata']['version'] for row in packages
                    if row['metadata']['name'] in ('torch', 'torchvision')}
            if set(pins) != {'torch', 'torchvision'}:
                raise ValueError('CPU torch/torchvision versions were not resolved.')
            path = directory / 'cpu-constraints.txt'
            path.write_text(''.join(f'{name}=={version}\n' for name, version in pins.items()), encoding='utf-8')
            constraints = ['-c', str(path)]
        subprocess.run(base + ['--extra-index-url', 'https://download.pytorch.org/whl/cpu',
                              *constraints, '-r', str(requirements), '--report', str(output)], check=True)
    report = json.loads(output.read_text(encoding='utf-8'))
    names = {
        row['metadata']['name'].lower().replace('_', '-')
        for row in report['install']
    }
    # 관리·모니터링용 Python 바인딩만 허용
    allowed_nvidia_packages = {'nvidia-ml-py'}

    gpu_packages = sorted(
        name for name in names
        if name.startswith('nvidia-')
        and name not in allowed_nvidia_packages
    )
    if gpu_packages:
        raise ValueError(
            'GPU dependencies were selected for a CPU deployment: '
            + ', '.join(gpu_packages)
        )
    if cpu_torch and not {'torch', 'torchvision'} <= names:
        raise ValueError('The runtime report is missing the selected CPU packages.')
    output.with_name('dependency-platform.json').write_text(
        json.dumps(profile, indent=2) + '\n', encoding='utf-8')
    print('Resolved deployment platform:', json.dumps(profile))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--requirements', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path('dependency-report.json'))
    parser.add_argument('--cpu-torch', action='store_true')
    args = parser.parse_args()
    resolve(args.requirements, args.output, args.cpu_torch)


if __name__ == '__main__':
    main()
