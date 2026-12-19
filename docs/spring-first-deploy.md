# 모델 없이 Spring·RDS를 연결하고 관리자 로그인하기

대상은 **Amazon Linux 2023 x86_64**, 기존 Web S3·Deploy S3·CloudFront, SSM Online인 EC2입니다. React 화면은 이미 웹 전용 CD로 배포한 상태에서 진행합니다.

이번에는 `deployment_scope=spring`으로 **Spring만 배포**합니다. Python·AI 모델·Redis·파일 업로드용 S3는 필요하지 않습니다. Python 3.12는 EC2 배포 도구를 실행하는 용도로만 설치합니다.

별도 도메인이 없는 현재 로그인 시연은 다음 연결을 사용합니다.

```text
브라우저 → HTTPS → CloudFront → HTTP 80 → EC2 NGINX → 127.0.0.1:8080 Spring
                                                            ↓
                                                   TLS로 RDS PostgreSQL 연결
```

CloudFront와 EC2 사이의 HTTP 구간은 암호화되지 않습니다. 테스트 계정으로만 시연하고, 운영 전에는 EC2 원본용 도메인·신뢰할 수 있는 인증서와 HTTPS 원본으로 전환합니다. CloudFront 기본 인증서는 브라우저와 CloudFront 사이에 적용됩니다.

## 1. AWS 보안 그룹과 IAM 준비

1. **RDS → 데이터베이스 → 해당 PostgreSQL DB → 연결 및 보안**에서 EC2와 같은 VPC인지 확인합니다.
2. RDS 보안 그룹의 인바운드에 **TCP 5432 / 소스: EC2에 연결된 보안 그룹**을 등록합니다. RDS 엔드포인트와 마스터 사용자 이름을 메모합니다.
3. EC2 보안 그룹의 인바운드에 **HTTP 80 / 소스: AWS 관리형 접두사 목록 `com.amazonaws.global.cloudfront.origin-facing`**을 등록합니다. 기존 EC2 터미널 접속용 규칙은 유지합니다. 8080·8000을 외부에 열 필요는 없습니다.
4. EC2에 연결된 `chagok-ec2-role`은 `AmazonSSMManagedInstanceCore`와 Deploy 버킷의 배포 파일 읽기가 필요합니다. 이미 설정한 역할을 사용합니다.

EC2 역할에 Deploy S3 읽기 권한이 없다면 아래 정책을 인라인 정책으로 추가합니다. `DEPLOY_BUCKET_NAME`을 실제 Deploy 버킷 이름으로 바꿉니다.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::DEPLOY_BUCKET_NAME",
      "Condition": { "StringLike": { "s3:prefix": ["releases", "releases/*"] } }
    },
    {
      "Effect": "Allow",
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::DEPLOY_BUCKET_NAME/releases/*"
    }
  ]
}
```

GitHub의 `chagok-github-deploy` 사용자 권한에는 기존 Deploy 버킷 업로드·읽기, 해당 EC2에 대한 SSM 명령 실행·조회 권한이 필요합니다. 이번 작업은 RDS나 EC2를 새로 생성하지 않습니다.

## 2. EC2에서 배포 코드와 Spring 실행 환경 준비

EC2 터미널에서 아래 블록을 순서대로 실행합니다. 기존 폴더가 있으면 해당 폴더를 갱신합니다.

```bash
sudo dnf update -y
sudo timedatectl set-timezone Asia/Seoul
sudo dnf install -y git

mkdir -p ~/app
if [ ! -d ~/app/chagok_deploy/.git ]; then
  git clone -b deploy --single-branch https://github.com/ericj706/chagok_deploy.git ~/app/chagok_deploy
fi
cd ~/app/chagok_deploy
git switch deploy
git pull --ff-only origin deploy

sudo bash infra/bootstrap-ec2.sh --spring-only
```

이 명령은 Java 21·Python 3.12 도구·NGINX·SSM Agent·PostgreSQL 클라이언트와 RDS CA 인증서를 준비합니다. `chagok-spring.service`를 등록하지만 아직 JAR가 없어도 됩니다. AI 패키지·모델·Python 서비스는 설치·시작하지 않습니다. 기존 환경 파일은 덮어쓰지 않습니다. 기존 폴더에 작업 중인 변경이 있어 Git이 중단하면 해당 변경을 보존한 상태로 정리합니다.

## 3. RDS 접속 정보와 JWT 설정

같은 EC2 폴더에서 실행합니다.

```bash
sudo /usr/bin/python3.12 scripts/setup_spring_database.py configure
```

터미널 질문에 아래 값을 입력합니다.

| 질문 | 입력 |
|---|---|
| RDS 엔드포인트 | `xxx.ap-northeast-2.rds.amazonaws.com` 형태의 주소만 |
| 데이터베이스 이름 | `chagok` |
| RDS 사용자 이름 | RDS 생성 시 정한 마스터 사용자 이름 |
| RDS 비밀번호 | 해당 사용자의 비밀번호. 입력 중 표시되지 않음 |
| CloudFront 웹 주소 | `https://xxx.cloudfront.net` 형태. `/login` 등 경로 제외 |

값은 root 전용 `/etc/chagok/spring.env`에 저장합니다. JWT 비밀키는 기존 유효한 키가 있으면 유지하고, 없으면 생성해 이 파일에만 저장합니다. 비밀번호와 키를 채팅이나 GitHub Variables에 입력하지 않습니다.

기본으로 HTTPS용 Secure 로그인 쿠키, 실제 CloudFront CORS 출처, RDS 인증서 검증을 설정합니다. 최초에는 Hibernate `update`로 테이블을 생성하며 샘플 SQL은 실행하지 않습니다. `create`·`create-drop`은 이 배포에서 허용하지 않습니다.

다음 명령으로 `chagok` 데이터베이스를 준비합니다.

```bash
sudo /usr/bin/python3.12 scripts/setup_spring_database.py create-database
```

DB가 있으면 보존합니다. DB가 없으면 생성하며, 테이블은 첫 Spring 실행 시 생성합니다. `postgres` 관리 DB 접속·DB 생성 권한이 있는 RDS 사용자로 진행합니다.

## 4. EC2 NGINX에 API 경로 연결

앞서 실습에서 만든 `app.service`는 새 서비스와 8080 포트가 겹치지 않도록 중지합니다. 없는 서비스이면 이 명령은 그대로 넘어갑니다.

```bash
sudo systemctl disable --now app.service 2>/dev/null || true

sudo install -m 644 infra/nginx-spring-demo.conf /etc/nginx/conf.d/chagok-spring-demo.conf
sudo nginx -t
sudo systemctl restart nginx
```

새 설정은 `/backend/login_admin`을 Spring의 `/login_admin`으로 전달합니다. 다른 경로는 404를 반환합니다. AL2023 기본 NGINX 서버가 있어도 CloudFront의 원본 Host를 처리하도록 설정했습니다.

## 5. CloudFront에 EC2 원본과 API 동작 추가

**EC2 → 해당 인스턴스 → 세부 정보 → 퍼블릭 IPv4 DNS**를 복사합니다. IP 숫자가 아니라 `ec2-...compute.amazonaws.com` 형태의 주소입니다.

**CloudFront → 기존 배포 → 원본 → 원본 생성**에서 입력합니다.

| 항목 | 값 |
|---|---|
| 원본 도메인 | EC2의 퍼블릭 IPv4 DNS |
| 이름 | `chagok-api` |
| 원본 경로 | 비움 |
| 원본 프로토콜 | **HTTP만** |
| HTTP 포트 | **80** |

이어 **동작 → 동작 생성**에서 입력합니다.

| 항목 | 값 |
|---|---|
| 경로 패턴 | `/backend/*` |
| 원본 | `chagok-api` |
| 뷰어 프로토콜 정책 | HTTP를 HTTPS로 리디렉션 |
| 허용 메서드 | GET, HEAD, OPTIONS, PUT, POST, PATCH, DELETE |
| 캐시 정책 | `CachingDisabled` |
| 원본 요청 정책 | `AllViewerExceptHostHeader` |
| 함수 연결 | 없음 |

API 동작은 기본 `Default (*)`보다 우선합니다. 기존 기본 동작의 Web S3·OAC와 React 경로 함수는 유지합니다. API 오류를 index.html·200으로 바꾸는 전역 사용자 지정 오류 응답은 사용하지 않습니다. CloudFront 설정 배포가 완료된 뒤 다음 단계로 진행합니다.

## 6. GitHub 설정 후 Spring 단독 배포 실행

**chagok_deploy → Settings → Secrets and variables → Actions → Variables**에 다음 값이 있어야 합니다.

| Variable | 값 |
|---|---|
| `AWS_REGION` | 기존 AWS 리전 |
| `DEPLOY_BUCKET` | 기존 Deploy 버킷 이름 |
| `EC2_INSTANCE_ID` | 배포할 EC2의 `i-...` ID |
| `PUBLIC_BASE_URL` | 위에 입력한 `https://xxx.cloudfront.net` |
| `CD_ENABLED` | `false` |

기존 Web 배포용 `WEB_BUCKET`, `CLOUDFRONT_DISTRIBUTION_ID`와 Secrets의 `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`는 유지합니다. 이번 Spring 모드에는 `MODELS_S3_URI`가 필요하지 않습니다.

**Actions → CHAGOK AWS production CD → Run workflow**에서 선택합니다.

```text
Branch: deploy
deployment_scope: spring
source_component: all
source_repository: 비움
source_ref: 비움
```

기준 Spring 저장소(`limjunhee/chagok_java`)의 현재 main과 그 커밋의 성공한 `java-ci.yml` push 실행을 자동 선택합니다. Spring CI에 포함된 기존 검사 통과는 필요하지만, 이번 CD는 Python·React·Flutter의 현재 버전이나 모델을 별도로 요구하지 않습니다. source_component는 배포 범위가 아닙니다.

실행 흐름은 **Spring 버전 선택 → EC2 준비 확인 → bootJar → Deploy S3 보관 → SSM으로 버전 전환 → Spring의 익명 JSON 401/403 확인 → 공개 `/backend/auth/user` 경로 확인**입니다. React 파일은 다시 올리지 않습니다. DB 스키마 변경 자체는 자동 롤백 대상이 아닙니다.

## 7. 첫 관리자 계정 등록 및 스키마 모드 고정

Spring CD가 성공하면 EC2 터미널로 돌아와 실행합니다.

```bash
cd ~/app/chagok_deploy
sudo /usr/bin/python3.12 scripts/setup_spring_database.py create-admin
```

지점 코드·지점 이름·관리자 로그인 ID·관리자 이름·관리자 비밀번호를 입력합니다. 비밀번호는 두 번 숨겨서 입력하고 DB에는 BCrypt 해시만 저장합니다. `pgcrypto` 확장 설치 권한이 필요하며 RDS 마스터 사용자로 진행합니다. 같은 지점 코드가 있으면 기존 지점을 사용합니다. 기존 관리자 ID의 비밀번호를 덮어쓰지 않습니다.

이어서 최초 테이블 자동 생성 모드를 종료합니다.

```bash
sudo /usr/bin/python3.12 scripts/setup_spring_database.py lock-schema
sudo systemctl restart chagok-spring.service
```

이후 실행은 `ddl-auto=validate`로 스키마를 확인합니다. 새로운 테이블·컬럼을 추가하는 작업은 운영 DB 마이그레이션으로 관리합니다.

## 8. 브라우저에서 관리자 로그인

```text
https://본인CloudFront주소/login
```

방금 만든 관리자 ID와 비밀번호를 입력합니다. 관리자 로그인 쿠키로 `/backend/auth/user`를 확인하고 대시보드로 이동합니다. 영상·번호판·AI 챗봇 기능은 Python·모델을 배포한 뒤 사용할 수 있습니다. React 로그인 응답 검증·대시보드 오류 수정 파일은 React 소스 담당자가 반영해야 하며, 이 저장소의 Spring 배포가 React 소스를 수정하지 않습니다.

실패 시 확인할 로그는 다음입니다. 비밀 환경 파일 내용을 공개하지 않습니다.

```bash
sudo systemctl status chagok-spring.service --no-pager
sudo journalctl -u chagok-spring.service -n 80 --no-pager
```

## 이후 전체 배포로 전환

Spring 단독 모드는 모델 준비 전 초기 단계입니다. 성공 상태를 기존 `current/release.json`에 기록하고, 전체 배포는 그 Spring 릴리스를 이전 버전으로 인식합니다. 첫 전체 배포가 실패하면 이전 Spring 단독 버전으로 복구할 수 있습니다.

전체 백엔드를 한 번 배포한 환경에서 Spring 단독 모드로 되돌리는 것은 차단합니다. 이미 운영 중인 Python을 끊지 않도록 이후에는 `all`을 사용합니다. 전체 배포 전에는 기본 bootstrap으로 Python 환경을 추가하고, 모델·python.env·원본 HTTPS를 준비합니다. 준비가 끝날 때까지 `CD_ENABLED=false`를 유지합니다.

이 변경을 작성하면서 테스트·빌드·실제 AWS 배포는 실행하지 않았습니다. 위 명령과 CD를 사용자가 실행할 때 EC2와 RDS가 변경됩니다.
