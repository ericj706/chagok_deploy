"""Interactive EC2 provisioning. Reads secrets privately; never prints passwords or JWT keys."""
from __future__ import annotations

import argparse
import base64
import getpass
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
from urllib.parse import parse_qs, quote, urlsplit

from deploy_backend import load_environment, validate_runtime, validate_spring_environment

ENV_FILE = Path('/etc/chagok/spring.env')
CA_FILE = '/etc/pki/tls/certs/chagok-rds-ca.pem'


def write_environment(values):
    ENV_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lines = ['# Private systemd EnvironmentFile. Do not commit or share this file.']
    for key, value in values.items():
        if '\n' in value or '\r' in value or '\0' in value:
            raise ValueError('Environment values must fit on one line: ' + key)
        encoded = value.replace('\\', '\\\\').replace('"', '\\"')
        lines.append(key + '="' + encoded + '"')
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=ENV_FILE.parent,
                                     prefix='spring.', delete=False) as output:
        temporary = Path(output.name)
        os.chmod(temporary, 0o600)
        output.write('\n'.join(lines) + '\n')
    temporary.replace(ENV_FILE)


def prompt(label, default=''):
    value = input(label + (f' [{default}]' if default else '') + ': ').strip()
    return value or default


def configure():
    values = load_environment() if ENV_FILE.exists() else {}
    old_url = urlsplit(values.get('SPRING_DATASOURCE_URL', '').removeprefix('jdbc:'))
    old_host = old_url.hostname or ''
    if 'REPLACE_' in old_host or old_host in ('localhost', '127.0.0.1'):
        old_host = ''
    host = prompt('RDS 엔드포인트(주소만 입력)', old_host)
    if not re.fullmatch(r'[A-Za-z0-9.-]+', host) or '.' not in host:
        raise ValueError('RDS 엔드포인트의 호스트 이름만 입력해 주세요. 포트와 https://는 제외합니다.')
    database = prompt('사용할 데이터베이스 이름', 'chagok')
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,62}', database):
        raise ValueError('DB 이름은 영문·숫자·밑줄로 입력해 주세요.')
    old_user = values.get('SPRING_DATASOURCE_USERNAME', '')
    username = prompt('RDS 사용자 이름', old_user if old_user and 'REPLACE_' not in old_user else 'postgres')
    password = getpass.getpass('RDS 비밀번호(입력 내용이 표시되지 않습니다): ')
    if not username or not password:
        raise ValueError('RDS 사용자 이름과 비밀번호가 필요합니다.')
    old_origin = values.get('APP_CORS_ALLOWED_ORIGIN', '')
    origin = prompt('CloudFront 웹 주소(https:// 포함)',
                    old_origin if old_origin and 'REPLACE_' not in old_origin else '').rstrip('/')
    parsed = urlsplit(origin)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.path or parsed.query or
            parsed.fragment or parsed.username or parsed.password):
        raise ValueError('CloudFront 주소는 https://도메인 형식으로 입력해 주세요. /login 같은 경로는 제외합니다.')
    key = values.get('JWT_SECRET', '')
    try:
        valid_key = len(base64.b64decode(key, validate=True)) >= 32
    except ValueError:
        valid_key = False
    if not valid_key:
        key = base64.b64encode(secrets.token_bytes(32)).decode('ascii')
    values.update({
        'SPRING_DATASOURCE_URL': f'jdbc:postgresql://{host}:5432/{quote(database)}?sslmode=verify-full&sslrootcert={CA_FILE}',
        'SPRING_DATASOURCE_USERNAME': username,
        'SPRING_DATASOURCE_PASSWORD': password,
        'JWT_SECRET': key,
        'AUTH_COOKIE_SECURE': 'true',
        'AUTH_COOKIE_SAME_SITE': 'Lax',
        'APP_CORS_ALLOW_LOCALHOST': 'false',
        'APP_CORS_ALLOWED_ORIGIN': origin,
        'SPRING_JPA_HIBERNATE_DDL_AUTO': values.get('SPRING_JPA_HIBERNATE_DDL_AUTO', 'update'),
    })
    write_environment(values)
    validate_spring_environment()
    print('Spring 환경값을 /etc/chagok/spring.env에 저장했습니다. 비밀번호와 JWT 키는 출력하지 않습니다.')
    print('최초 테이블 생성에는 update를 사용합니다. 관리자 등록 뒤 lock-schema를 실행하세요.')


def sql_literal(value):
    return "'" + value.replace("'", "''") + "'"


def sql_identifier(value):
    return '"' + value.replace('"', '""') + '"'


def database_settings():
    values = validate_spring_environment()
    url = urlsplit(values['SPRING_DATASOURCE_URL'].removeprefix('jdbc:'))
    if not url.hostname or not url.path.strip('/'):
        raise ValueError('Invalid database JDBC URL.')
    return values, url, parse_qs(url.query)


def query(sql, *, database=None, sensitive=False):
    values, url, options = database_settings()
    environment = dict(os.environ)
    environment.update({
        'PGHOST': url.hostname, 'PGPORT': str(url.port or 5432),
        'PGDATABASE': database or url.path.strip('/'),
        'PGUSER': values['SPRING_DATASOURCE_USERNAME'],
        'PGPASSWORD': values['SPRING_DATASOURCE_PASSWORD'],
        'PGSSLMODE': options.get('sslmode', ['verify-full'])[0],
        'PGSSLROOTCERT': options.get('sslrootcert', [CA_FILE])[0],
        'PGCONNECT_TIMEOUT': '10',
    })
    result = subprocess.run(['psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1'], input=sql,
                            env=environment, text=True, capture_output=True, timeout=60)
    if result.returncode:
        if sensitive:
            raise RuntimeError('관리자 등록에 실패했습니다. DB의 pgcrypto 설치 권한과 관리자 ID 중복을 확인해 주세요.')
        detail = result.stderr.strip().splitlines()
        raise RuntimeError(detail[0] if detail else 'PostgreSQL command failed.')
    return result.stdout.strip()


def create_database():
    _, url, _ = database_settings()
    name = url.path.strip('/')
    exists = query('SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = ' + sql_literal(name) + ');',
                   database='postgres')
    if exists == 't':
        print('데이터베이스가 이미 있습니다. 기존 데이터를 유지합니다: ' + name)
        return
    query('CREATE DATABASE ' + sql_identifier(name) + ';', database='postgres')
    print('데이터베이스를 생성했습니다: ' + name)
    print('테이블은 첫 Spring 배포가 생성합니다. 샘플 SQL은 자동 실행하지 않습니다.')


def create_admin():
    ready = query("SELECT to_regclass('public.branch') IS NOT NULL AND to_regclass('public.admin') IS NOT NULL;")
    if ready != 't':
        raise RuntimeError('먼저 Spring 단독 CD를 완료해 branch/admin 테이블을 생성해 주세요.')
    code = prompt('관리자에게 연결할 지점 코드', 'GN001')
    name = prompt('지점 이름', '강남점')
    login_id = prompt('새 관리자 로그인 ID', 'admin')
    admin_name = prompt('관리자 이름', '관리자')
    if (not 1 <= len(code) <= 20 or not 1 <= len(name) <= 50 or
            not 1 <= len(login_id) <= 50 or not 1 <= len(admin_name) <= 20):
        raise ValueError('지점 코드·이름·로그인 ID의 길이를 확인해 주세요.')
    if query('SELECT EXISTS (SELECT 1 FROM public.admin WHERE login_id = ' + sql_literal(login_id) + ');') == 't':
        raise ValueError('이미 있는 관리자 ID입니다. 다른 ID를 입력해 주세요. 기존 비밀번호는 변경하지 않습니다.')
    password = getpass.getpass('새 관리자 비밀번호(8자 이상): ')
    confirm = getpass.getpass('새 관리자 비밀번호 확인: ')
    if password != confirm or len(password) < 8 or len(password.encode('utf-8')) > 72:
        raise ValueError('비밀번호 확인이 같아야 하며, 8자 이상·UTF-8 72바이트 이하여야 합니다.')
    # Secrets go through stdin, never command arguments or shell/psql history.
    sql = (
        'BEGIN;\nCREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;\n'
        'INSERT INTO public.branch (branch_code, name, open_time, close_time, status, updated_at) VALUES ('
        + sql_literal(code) + ', ' + sql_literal(name) + ", '10:30', '20:00', 'OPERATING', CURRENT_TIMESTAMP) "
        'ON CONFLICT (branch_code) DO NOTHING;\n'
        'INSERT INTO public.admin (branch_id, name, login_id, password, updated_at) '
        'SELECT branch_id, ' + sql_literal(admin_name) + ', ' + sql_literal(login_id)
        + ', public.crypt(' + sql_literal(password) + ", public.gen_salt('bf', 12)), CURRENT_TIMESTAMP "
        'FROM public.branch WHERE branch_code = ' + sql_literal(code) + ' RETURNING admin_id;\nCOMMIT;\n'
    )
    admin_id = query(sql, sensitive=True)
    print('관리자 계정을 등록했습니다. 로그인 ID: ' + login_id + ', 관리자 ID: ' + admin_id)
    print('기존 지점과 관리자 비밀번호는 덮어쓰지 않습니다. 다음으로 lock-schema를 실행하세요.')


def lock_schema():
    values = validate_spring_environment()
    values['SPRING_JPA_HIBERNATE_DDL_AUTO'] = 'validate'
    write_environment(values)
    print('DDL 모드를 validate로 저장했습니다. sudo systemctl restart chagok-spring.service 를 실행하세요.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['configure', 'create-database', 'create-admin', 'lock-schema'])
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit('Run with sudo /usr/bin/python3.12 scripts/setup_spring_database.py ...')
    validate_runtime()
    try:
        {'configure': configure, 'create-database': create_database,
         'create-admin': create_admin, 'lock-schema': lock_schema}[args.command]()
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        raise SystemExit(str(error)) from None


if __name__ == '__main__':
    main()
