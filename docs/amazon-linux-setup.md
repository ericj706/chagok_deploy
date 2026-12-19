# Amazon Linux 2023 EC2에서 자동 배포 시작하기

대상은 **Amazon Linux 2023 / x86_64**입니다. 기존 EC2를 유지하고 Java 21·Python 3.12·NGINX·SSM으로 구성합니다. Amazon Linux 2 또는 ARM용 절차가 아닙니다.

이 문서는 전체 배포(`deployment_scope=all`) 안내입니다. **모델·EC2 준비를 뒤로 미루고 React 화면부터 올리려면 [웹 우선 배포 안내](web-first-deploy.md)를 먼저 진행합니다.** 웹 우선 배포는 `MODELS_S3_URI`가 필요하지 않으며 이 문서의 EC2 준비 단계를 실행하지 않습니다.

React를 이미 배포했고 모델 없이 로그인부터 사용하려면 [Spring·RDS 우선 배포 안내](spring-first-deploy.md)를 진행합니다. Spring 단독 모드는 별도 `--spring-only` bootstrap과 최초 DB·관리자 등록 명령을 제공하며, `python.env`·모델을 요구하지 않습니다.

아직 실제 AWS 계정/인스턴스에 접속해 배포를 실행한 상태는 아닙니다. 아래 순서로 설정하고 첫 CD를 수동 검증한 뒤 자동 수집을 활성화합니다. GitHub에서 저장소를 clone하는 것만으로 자동 배포가 연결되지는 않습니다.

| 단계 | 작업 위치 | 완료 조건 |
|---|---|---|
| 1 | EC2 | OS·CPU 확인, deploy 저장소 최신화 |
| 2 | AWS 콘솔 | EC2 인스턴스 역할, SSM 연결 |
| 3 | EC2 | bootstrap 실행, Java 21·Python 3.12 준비 |
| 4 | AWS/RDS 및 EC2 | 운영 스키마·환경 파일·모델 준비 |
| 5 | DNS·EC2·CloudFront | HTTPS origin과 웹/API 분기 |
| 6 | IAM·GitHub | 배포 사용자 Access Key와 GitHub Secrets/Variables 입력 |
| 7 | GitHub Actions | deploy 브랜치 첫 CD 성공 |
| 8 | GitHub | CD_ENABLED=true로 자동 수집 활성화 |

## 1. EC2에서 OS 확인 후 저장소 최신화

```bash
cat /etc/os-release
uname -m
```

`ID=amzn`, `VERSION_ID=2023`, `x86_64`인지 확인합니다. 처음 가져오는 경우:

```bash
sudo dnf install -y git
mkdir -p ~/app
cd ~/app
git clone -b deploy --single-branch https://github.com/ericj706/chagok_deploy.git
cd chagok_deploy
```

앞서 안내대로 이미 clone했다면 다시 clone하지 않고 기존 폴더에서 갱신합니다.

```bash
cd ~/app/chagok_deploy
git status --short
git branch --show-current
git pull --ff-only origin deploy
```

작업 중 수정한 파일이 있으면 내용을 먼저 확인합니다. `reset --hard`로 덮어쓰지 않습니다. 프로젝트를 다른 경로에 clone했다면 그 위치로 이동합니다.

오래된 AMI에서 `python3.12` 패키지를 찾지 못한다면 저장소 버전을 확인합니다.

```bash
sudo dnf check-release-update
```

초기 구축 중인 인스턴스를 최신 AL2023 릴리스로 올리기로 했다면 `sudo dnf upgrade --releasever=latest -y` 후 필요 시 재부팅·재접속하고 bootstrap을 다시 실행합니다. 단순 `dnf update`는 AMI에 고정된 저장소 버전 안에서만 업데이트할 수 있습니다. [AWS 업데이트 안내](https://docs.aws.amazon.com/linux/al2023/ug/managing-repos-os-updates.html)

## 2. AWS 콘솔에서 EC2 역할과 SSM 준비

1. IAM에서 EC2용 역할을 만들고 `AmazonSSMManagedInstanceCore`를 연결합니다.
2. 그 역할에 배포 S3의 `releases/*`와 모델 S3 prefix를 읽을 수 있는 `s3:GetObject`, 버킷의 `s3:ListBucket` 권한을 추가합니다. SSE-KMS를 쓰면 키 복호화 권한도 필요합니다.
3. EC2 → 인스턴스 선택 → 작업 → 보안 → IAM 역할 수정에서 연결합니다.
4. EC2에 외부 HTTPS 접근이나 SSM/S3용 VPC endpoint가 있어야 합니다. 의존성·토크나이저 다운로드에는 별도의 외부 HTTPS 접근도 필요합니다.

EC2에서 다음 명령으로 확인합니다. `aws configure`로 장기 Access Key를 넣는 과정은 필요하지 않습니다.

```bash
aws sts get-caller-identity
sudo systemctl status amazon-ssm-agent --no-pager
```

CLI/Agent가 아직 없다면 다음 bootstrap이 설치합니다. 역할 연결 후 Systems Manager의 관리형 노드에서 **Online**인지 확인합니다. Agent 실행 중이어도 IAM/네트워크가 잘못되면 Online이 되지 않을 수 있습니다. [AWS SSM 안내](https://docs.aws.amazon.com/systems-manager/latest/userguide/agent-install-al2.html)

## 3. EC2 초기 설정 실행

저장소 루트에서 실행합니다.

```bash
sudo bash infra/bootstrap-ec2.sh
```

설치/구성 내용:

- `dnf`로 Corretto Java 21, Python 3.12와 pip, NGINX, AWS CLI v2, SSM Agent, OpenCV용 시스템 라이브러리를 준비합니다.
- Spring/Python 실행 사용자 `chagok`와 `/opt/chagok`, `/etc/chagok`를 만듭니다.
- Spring은 `/opt/chagok/runtime/java/bin/java`로 실행해 기존 기본 Java 17과 충돌하지 않게 합니다.
- Amazon Linux의 기본 `/usr/bin/python3`는 변경하지 않습니다. SSM과 venv 생성은 `/usr/bin/python3.12`를 명시합니다.
- systemd 유닛과 NGINX location 조각을 설치합니다. 기존 비밀 환경 파일 및 기존 NGINX server 설정은 보존합니다.
- SSM/NGINX를 시작합니다. Spring/Python은 첫 CD가 버전 파일을 설치할 때 시작합니다.

```bash
/opt/chagok/runtime/java/bin/java -version
python3.12 --version
aws --version
sudo systemctl status amazon-ssm-agent nginx --no-pager
```

21과 3.12가 표시되면 됩니다. 이 단계에 **app.jar가 없는 것은 정상**입니다. EC2에서 `gradlew`를 실행하거나 `/home/ec2-user/app/app.jar`를 만들 필요가 없습니다.

이전에 이미지의 예시대로 `app.service`를 만들었다면 `sudo systemctl cat app.service`로 내용을 확인합니다. 그것이 이전 차곡 수동 실행 서비스임을 확인한 경우에만 `sudo systemctl disable --now app.service`로 중지해 새 Spring의 8080 포트와 충돌하지 않게 합니다. 다른 서비스는 중지하지 않습니다.

## 4. RDS·모델·운영 환경 파일 준비

RDS PostgreSQL을 만들고 EC2 보안 그룹에서만 5432 접근을 허용합니다. Spring용 운영 스키마와 초기 관리자 계정을 먼저 준비합니다. Python 챗봇을 함께 시작하므로 챗봇 DB의 pgvector 확장과 해당 테이블도 준비해야 합니다. 현재 Python은 시작 중 모델·Gemini·PostgreSQL을 초기화합니다.

EC2에서 root 전용 환경 파일을 편집합니다.

```bash
sudoedit /etc/chagok/spring.env
sudoedit /etc/chagok/python.env
```

Spring 파일:

- `SPRING_DATASOURCE_URL=jdbc:postgresql://실제RDS주소:5432/chagok`
- `SPRING_DATASOURCE_USERNAME`, `SPRING_DATASOURCE_PASSWORD`: 운영 DB 계정
- `JWT_SECRET`: 강한 Base64 서명 키
- `AUTH_COOKIE_SECURE=true`, `APP_CORS_ALLOW_LOCALHOST=false`
- `APP_CORS_ALLOWED_ORIGIN=https://실제웹주소`: CloudFront 도메인 또는 웹 사용자 지정 도메인. 끝에 `/`를 붙이지 않습니다.
- `CHATBOT_INTERNAL_KEY`: Python 파일과 동일한 비밀값

Python 파일:

- `GEMINI_API_KEY`, `CHATBOT_INTERNAL_KEY`
- `CHATBOT_DB_HOST`, `CHATBOT_DB_PORT`, `CHATBOT_DB_NAME`, `CHATBOT_DB_USER`, `CHATBOT_DB_PASSWORD`

현재 소스는 위 `CHATBOT_DB_*`를 환경 변수로 읽습니다. 이전의 DB 하드코딩 문제는 수정된 상태입니다. 비밀값을 GitHub 코드·채팅·로그에 올리지 않습니다. `REPLACE_` 예시값을 모두 교체해야 CD 사전 검사를 통과합니다. bootstrap은 기존 파일을 덮어쓰지 않으므로 이미 만들었던 환경 파일에는 새 항목을 직접 추가해야 합니다.

모델은 비공개 S3의 **수정하지 않는 버전 prefix**에 업로드합니다. 별도 버킷 없이 기존 Deploy 버킷의 `s3://실제Deploy버킷이름/models/v1/`을 사용해도 됩니다. 그 아래에 [README의 모델 구조](../README.md#5-ai-모델과-현재-소스의-준비-사항)대로 `model/` 폴더를 넣습니다. 번호판 파일 세 개는 `model/plate/`에 배치합니다. 번호판·주차·위반·챗봇 모델 모두 현재 통합 서버가 필요로 하는 실제 파일이어야 하며, `MODELS_S3_URI`에는 `model/` 바로 위의 버전 prefix를 지정합니다. 다운로드는 전체 배포(`all`)에서만 수행합니다.

운영 Spring은 `ddl-auto=validate`, `sql.init.mode=never`로 실행합니다. DB가 비어 있어도 CD가 샘플 SQL로 자동 생성/초기화하지 않습니다.

## 5. NGINX HTTPS origin과 CloudFront 준비

1. EC2의 고정 주소에 origin용 도메인을 연결합니다. 예: `origin.example.com`.
2. 그 도메인에 유효한 공인 CA 인증서를 EC2에 설치합니다. 자체 서명 인증서는 CloudFront origin HTTPS에 사용할 수 없습니다.
3. `infra/nginx-https.conf.example`의 origin 도메인과 fullchain/개인키 경로를 실제 값으로 바꿉니다. 인증서가 준비된 뒤 server 블록을 `/etc/nginx/conf.d/chagok.conf`에 설치합니다.
4. 해당 파일의 `include /etc/nginx/chagok/backend-location.conf;`는 bootstrap이 준비한 API 프록시 조각을 사용합니다.
5. EC2 443 접근을 CloudFront origin 통신에 맞게 허용합니다. 8080/8000을 외부에 열 필요는 없습니다.

```bash
sudo nginx -t
sudo systemctl reload nginx
```

기존 NGINX 설정을 통째로 교체하지 않습니다. 운영 중인 TLS 설정이 있다면 거기에 API location 조각을 포함할 수 있습니다. CloudFront는 origin domain 또는 전달된 Host와 맞는 유효한 인증서 체인을 요구합니다. [AWS origin HTTPS 안내](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-https-cloudfront-to-custom-origin.html)

CloudFront는 다음과 같이 설정합니다.

| 경로 | Origin | 설정 |
|---|---|---|
| 기본 `/*` | React 전용 S3 REST endpoint | OAC, index.html, 정적 파일 |
| `/backend/*` | EC2 origin 도메인 | HTTPS Only, 캐시 끄기, 모든 HTTP 메서드 허용 |

API behavior의 origin request policy는 Authorization·쿠키·Origin·쿼리 문자열을 전달해야 합니다. 예를 들어 `AllViewerExceptHostHeader`를 사용하고 위 Spring의 `APP_CORS_ALLOWED_ORIGIN`에 실제 웹 출처를 설정합니다. 웹 로그인은 쿠키를 사용하므로 쿠키 전달을 생략하면 안 됩니다. NGINX는 `/backend/login_admin`을 Spring의 `/login_admin`으로 전달합니다.

SPA fallback은 웹 경로에만 적용하고 `/backend/*`의 401/403을 index.html로 바꾸지 않도록 합니다. 영상 업로드 용량, SSE, 분석 처리 시간에 맞게 CloudFront와 NGINX 제한을 설정합니다. 공개 URL이 HTTPS이고 React S3가 CloudFront로 조회 가능한지 확인합니다.

## 6. 배포 IAM 사용자와 GitHub Secrets/Variables 등록

EC2 인스턴스 역할과 **GitHub Actions 배포용 IAM 사용자는 별개**입니다. GitHub는 IAM 사용자의 Access Key로 인증하며, EC2는 기존 인스턴스 역할로 SSM/S3에 접근합니다.

1. IAM 사용자 `chagok-github-deploy`를 만듭니다. 콘솔 로그인용 비밀번호는 필요하지 않습니다.
2. 배포/웹 S3 목록·객체 읽기/쓰기·객체 태그 읽기/쓰기, 지정 EC2와 AWS-RunShellScript 문서에 대한 SSM 명령 실행, 명령 결과 조회/취소, 지정 CloudFront의 무효화/상태 조회 권한을 사용자에게 연결합니다. 필요한 정책 범위는 [README IAM 설명](../README.md#3-iam과-github-access-key-인증)을 참고합니다.
3. 사용자 상세 → 보안 자격 증명 → 액세스 키 생성에서 키 쌍을 발급합니다.
4. GitHub `chagok_deploy → Settings → Secrets and variables → Actions → Secrets → New repository secret`에서 아래 두 값을 등록합니다.

| Repository Secret | 입력값 |
|---|---|
| `AWS_ACCESS_KEY_ID` | 발급한 Access Key ID |
| `AWS_SECRET_ACCESS_KEY` | 발급한 Secret Access Key |

Secret Access Key는 생성할 때만 표시됩니다. GitHub Secrets에 저장하고 코드·채팅·로그에는 넣지 않습니다. 배포용 키를 정기적으로 교체합니다. OIDC 공급자나 GitHub 배포용 역할은 현재 방식에 필요하지 않습니다.

GitHub `chagok_deploy → Settings → Secrets and variables → Actions → Variables`에 등록합니다.

| 이름 | 입력값 |
|---|---|
| `AWS_REGION` | 사용 중인 AWS 리전 |
| `DEPLOY_BUCKET` | 배포 버전 보관용 비공개 버킷 이름 |
| `WEB_BUCKET` | React 전용 버킷 이름. 배포 버킷과 별도 |
| `EC2_INSTANCE_ID` | 현재 Amazon Linux EC2 ID |
| `CLOUDFRONT_DISTRIBUTION_ID` | CloudFront 배포 ID |
| `PUBLIC_BASE_URL` | `https://실제웹주소` |
| `MODELS_S3_URI` | `s3://모델버킷/chagok/models/v1/` |
| `DEPLOY_CONFIG_VERSION` | 처음에는 `1` |
| `CD_ENABLED` | 첫 검증 전에는 `false` |

DB 비밀번호·JWT 키·Gemini 키는 EC2 환경 파일에 보관합니다. AWS 배포용 키는 위 GitHub Secrets 두 항목으로만 등록합니다.

## 7. 첫 CD를 수동 실행하고 결과 확인

1. Spring·Python·React 기준 저장소의 현재 main CI 전체가 성공했는지 확인합니다. CI 파일 이름/대상 저장소는 `config/sources.json`에 있습니다.
2. GitHub Actions → **CHAGOK AWS production CD** → Run workflow를 선택합니다.
3. 브랜치 **deploy**, `source_component=all`을 선택하고 나머지 입력은 비웁니다.

작성 시점에 Python 저장소의 [현재 main CI](https://github.com/jaeui777/main_project_python/actions/runs/50262856647)는 실패 상태입니다. Python CI가 3.11인데 챗봇에는 3.12 문법이 있으므로 Python 담당자가 `.github/workflows/python-ci.yml`의 `python-version: '3.12'`와 Ruff의 `--target-version py312`를 맞추고 남은 오류를 해결해야 합니다. 현재 실패한 커밋을 배포하도록 우회하지 않습니다. Python 소스/CI 파일은 이번 chagok_deploy 수정에 포함하지 않았습니다.

CD는 다음 순서로 진행합니다.

1. 최신 main SHA와 성공한 소스 CI 확인
2. 같은 SHA 조합으로 Spring–DB 통합 검사
3. GitHub Secrets의 Access Key로 AWS 인증, 이전 성공 버전 조회
4. SSM으로 EC2의 AL2023/x86_64/Python3.12·Java21·환경 파일을 사전 검사
5. GitHub Actions에서 Spring JAR·React 빌드, Amazon Linux 컨테이너에서 Python CPU wheel 해시 선택
6. 버전별 S3 업로드 → SSM으로 EC2에 설치 → systemd 서비스 시작
7. 실제 ONNX `/plate/health` 및 Spring 준비 상태 확인
8. React S3 게시 → CloudFront 무효화 → 공개 웹/API 검사
9. 모두 성공하면 현재 성공 버전 기록, 실패하면 직전 관리 버전 복구

이때 Docker는 **GitHub Actions의 검증/의존성 선택 도구**로만 사용합니다. EC2에 Docker를 설치할 필요는 없습니다. EC2는 JAR와 Python venv를 systemd로 실행합니다.

EC2에서 확인합니다.

```bash
sudo systemctl status chagok-spring chagok-python --no-pager
sudo journalctl -u chagok-spring -u chagok-python -n 100 --no-pager
curl -sS http://127.0.0.1:8000/plate/health
curl -i http://127.0.0.1:8080/auth/user
readlink -f /opt/chagok/current
```

Python은 ONNX 준비 완료 응답, 익명 Spring 요청은 JSON 401/403이 정상입니다. 공개 `/backend/auth/user`도 같은 형식이어야 합니다. 모델 파일·DB·API 키가 잘못되어 시작하지 못하면 배포는 실패 처리됩니다. 현재 앱 전체의 영상 정답률까지 검증하는 테스트는 아닙니다.

## 8. 자동 배포 활성화

첫 CD와 실제 로그인·대표 영상 요청을 확인한 뒤 GitHub Variable `CD_ENABLED=true`로 바꿉니다. 이후 각 main CI 성공 버전을 약 5분마다 자동 수집해 deploy 브랜치 CD를 호출합니다. 소스 SHA를 직접 입력할 필요가 없습니다. GitHub 스케줄은 지연될 수 있습니다.

운영 환경 파일이나 모델 버전만 변경했다면 `DEPLOY_CONFIG_VERSION`을 증가시키고 `all`로 수동 CD를 한 번 실행합니다. 이미 같은 소스/설정/모델 버전이 배포되어 있으면 CD는 변경을 생략합니다.

문제가 생기면 `CD_ENABLED=false`로 새 자동 요청을 중단하고 GitHub 실패 단계·SSM 명령 상태·EC2 로그를 확인합니다. 실행 중인 배포를 강제 취소하면 복구가 중단될 수 있으므로 상태를 먼저 확인합니다. 첫 배포에는 이전 관리 버전이 없다는 점도 유의합니다.
