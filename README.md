# CHAGOK 배포 관리

각 소스 저장소의 CI가 성공한 **현재 main 커밋**을 모아 통합 검사한 뒤 AWS에 배포합니다. 소스 저장소와 SHA를 매번 입력할 필요가 없습니다. AWS 리소스는 이 저장소에서 생성하지 않습니다.

현재 배포 대상은 **Amazon Linux 2023 / x86_64 EC2**입니다. [EC2 설정부터 자동 배포까지 단계별 실행 안내](docs/amazon-linux-setup.md)를 먼저 따라 진행합니다. `CD_ENABLED`를 설정하지 않으면 자동 CD는 실행되지 않으며, 필요한 AWS 설정이 없으면 접근 전에 중단됩니다.

**모델 준비를 미루고 React 화면부터 배포하려면 [새 Web 버킷 연결 및 웹 우선 배포 안내](docs/web-first-deploy.md)를 따릅니다.** 같은 CD에서 `deployment_scope=web`을 선택하면 React의 성공한 현재 main CI만 확인하고 S3·CloudFront에 화면을 배포합니다. EC2·모델·Spring–DB 통합 검사는 실행하지 않습니다. `deployment_scope=all`은 기존 전체 배포이며 자동 수집도 전체 배포를 요청합니다. 웹부터 준비하는 동안에는 `CD_ENABLED=false`를 유지합니다.

**그다음 모델 없이 로그인부터 사용하려면 [Spring·RDS 우선 배포 안내](docs/spring-first-deploy.md)를 진행합니다.** `deployment_scope=spring`은 Spring의 성공한 현재 main CI만 선택해 JAR를 EC2에 배포합니다. 최초 DB·관리자 등록과 운영 환경 설정 명령을 제공하며, React·Python·모델은 배포하지 않습니다. 별도 도메인이 없는 초기 시연용 HTTP 원본 설정과 운영용 HTTPS 전환을 구분해 안내합니다.

```mermaid
flowchart LR
  S[각 소스 저장소 main push] --> C[소스 CI와 재사용 통합 CI]
  C --> P[성공한 최신 main 자동 확인]
  P --> D[deploy 브랜치 CD]
  D --> I[동일 SHA 조합으로 통합 검사]
  I --> B[Spring JAR · Python 번들 · React 빌드]
  B --> A[GitHub Secrets로 AWS 인증]
  A --> E[S3 버전 보관 → SSM → EC2]
  E --> W[React S3 갱신 → CloudFront 무효화]
  W --> H[외부 경로 검사 → 성공 버전 기록]
```

실제 워크플로에서는 S3의 이전 버전을 확인하기 위해 빌드 전에 GitHub Secrets의 배포용 Access Key로 AWS 인증을 받습니다. 같은 소스·배포 설정·모델 버전이 이미 배포되어 있으면 빌드와 서버 변경을 생략합니다.

파일의 역할은 다음과 같습니다.

| 파일 | 역할 |
|---|---|
| [.github/workflows/ci.yml](.github/workflows/ci.yml) | 배포 스크립트 테스트·워크플로 검사, 성공한 소스 CI 자동 수집 |
| [.github/workflows/integration-latest.yml](.github/workflows/integration-latest.yml) | 기존 소스 CI의 재사용 호출 유지, 정확한 소스 조합의 Spring–PostgreSQL·가입·로그인·지점 조회 검사 |
| [.github/workflows/cd.yml](.github/workflows/cd.yml) | deploy 브랜치에서 실행하는 실제 AWS 배포 |
| [config/sources.json](config/sources.json) | 각 구성 요소의 기준 저장소와 기본 CI 파일 이름 |
| [scripts/release.py](scripts/release.py) | 최신 main 및 성공한 push CI 확인, 배포 버전 계산, CD 자동 요청 |
| [scripts/aws_deploy.py](scripts/aws_deploy.py) | S3 업로드·SSM 호출·CloudFront 갱신·외부 검사·복구 |
| [scripts/deploy_web.py](scripts/deploy_web.py) | 모델·EC2 없이 React만 배포하고 별도의 웹 성공 버전 기록 |
| [scripts/deploy_spring.py](scripts/deploy_spring.py) | Spring 단독 SSM 배포·공개 API 확인·이전 Spring 버전 복구 |
| [scripts/package_spring.py](scripts/package_spring.py) | AI 모델·Python·React 없이 실행 JAR만 패키징 |
| [scripts/setup_spring_database.py](scripts/setup_spring_database.py) | EC2에서 비밀 환경값·최초 DB·관리자 등록·DDL 모드 설정 |
| [scripts/deploy_backend.py](scripts/deploy_backend.py) | EC2의 버전 전환·모델 준비 확인·이전 버전 복구 |
| [infra/](infra/) | Amazon Linux 초기 설정, systemd, NGINX, 환경 변수 예시 |
| [scripts/resolve_dependencies.py](scripts/resolve_dependencies.py) | Amazon Linux 안에서 CPU wheel 버전·해시·플랫폼 선택 |
| [docs/amazon-linux-setup.md](docs/amazon-linux-setup.md) | 현재 EC2에서 자동 배포까지 실행 순서 |
| [docs/web-first-deploy.md](docs/web-first-deploy.md) | 새 비공개 Web S3·기존 CloudFront 연결 및 React 우선 배포 |
| [docs/spring-first-deploy.md](docs/spring-first-deploy.md) | EC2·RDS 연결부터 모델 없는 관리자 로그인까지 실행 순서 |
| [tests/](tests/) | 잘못된 버전 배포 차단·무결성·실패 처리 회귀 테스트 |

## 1. 기존 소스 CI 연결

기존 Java·Python·React·Flutter CI는 그대로 아래 재사용 워크플로를 호출할 수 있습니다.

```yaml
integration:
  needs: check
  uses: ericj706/chagok_deploy/.github/workflows/integration-latest.yml@main
  with:
    source_component: spring # 저장소에 맞게 python/react/flutter
    source_repository: ${{ github.repository }}
    source_ref: ${{ github.sha }}
  permissions:
    contents: read
```

자동 수집은 deploy 저장소의 `ci.yml`이 약 5분 간격으로 GitHub API를 조회하는 방식입니다. GitHub 스케줄 상황에 따라 지연될 수 있습니다. 현재 기준 저장소는 아래와 같으며, 변경하려면 `config/sources.json`을 수정합니다. 공개 저장소를 대상으로 하므로 다른 저장소에 PAT를 추가할 필요가 없습니다.

| 구성 요소 | 기준 저장소 | 확인하는 workflow |
|---|---|---|
| Spring | limjunhee/chagok_java | java-ci.yml |
| Python | jaeui777/main_project_python | python-ci.yml |
| React | jaeui777/main_project_react | react-ci.yml |
| Flutter | ericj706/chagok_flutter | flutter-ci.yml |

각 소스 저장소의 PR·main CI는 계속 필요합니다. deploy 저장소가 그 CI 코드를 대신 실행하는 것은 아닙니다. 자동 수집은 Spring·Python·React의 **현재 main SHA에 해당하는 push CI 전체 성공**을 확인합니다. 실패·진행 중이거나 PR에서만 성공한 커밋은 배포하지 않습니다. 이후 CD에서 그 SHA 조합으로 통합 검사를 다시 합니다.

Flutter는 모바일 클라이언트이므로 소스 버전은 기록하되 EC2·웹 S3 배포 대상에는 포함하지 않습니다. 앱 배포는 별도의 Android/iOS 서명·스토어 배포 과정입니다. Flutter 단독 변경은 이 AWS CD를 실행시키지 않습니다. 배포 후 Flutter의 API 주소는 `https://서비스주소/backend`로 설정합니다.

## 2. AWS에서 먼저 준비할 것

아래 목록은 **전체 배포(`all`)** 기준입니다. 웹 우선 배포(`web`)에는 Web S3·Deploy S3·CloudFront·배포 사용자 권한만 준비하면 됩니다. EC2와 모델은 이후 전체 배포 때 준비합니다.

초기 Spring 단독 배포(`spring`)에는 EC2·RDS·Deploy S3와 기존 CloudFront API 동작을 준비합니다. `sudo bash infra/bootstrap-ec2.sh --spring-only`로 Java 21·배포용 Python 3.12 도구·PostgreSQL 클라이언트와 Spring 서비스만 준비할 수 있습니다. AI 서버·모델·Redis는 로그인에 필요하지 않습니다.

| 리소스 | 준비 내용 |
|---|---|
| EC2 | Amazon Linux 2023 **x86_64**, Corretto Java 21, Python 3.12, 충분한 CPU·RAM·디스크, SSM Agent online |
| RDS PostgreSQL | 운영 스키마·초기 관리자 준비, EC2에서만 DB 포트 접근 |
| 배포 S3 | 비공개 버킷. 버전별 JAR·Python·React 사본 및 현재 성공 버전 보관 |
| React S3 | 위 버킷과 별도. 비공개 REST origin과 CloudFront OAC 연결 |
| 모델 S3 prefix | 수정하지 않는 버전 경로. 예: `s3://모델버킷/chagok/models/v1/` |
| CloudFront | 기본 경로 `/*` → React S3, `/backend/*` → EC2 NGINX |
| EC2 HTTPS origin | 별도 도메인·TLS 인증서·NGINX. CloudFront → origin HTTPS 연결 |
| IAM | GitHub 배포용 IAM 사용자, EC2 인스턴스 역할 |

Spring과 Python은 같은 EC2의 `127.0.0.1:8080`, `127.0.0.1:8000`에서 실행합니다. 외부로 8080·8000을 열지 않습니다. Spring이 RDS에 연결하고, AI 요청은 내부 FastAPI로 전달합니다. Redis·고객 업로드 S3는 해당 애플리케이션 기능과 설정을 별도로 연결해야 하며 이 CD에서 생성하지 않습니다.

CloudFront의 `/backend/*`는 캐시를 끄고 모든 메서드·쿼리·Authorization·쿠키를 전달해야 합니다. `/*`는 React 정적 파일입니다. React Router 직접 접근을 위한 SPA fallback을 구성하되, `/backend/*` API 오류를 index.html로 바꾸지 않도록 구분합니다. SSE와 영상 분석의 처리 시간·업로드 용량에 맞게 CloudFront 및 NGINX 제한도 설정합니다.

이 CD는 React를 다음 값으로 빌드합니다.

```text
VITE_API_URL=/backend
VITE_WOOK_API_URL=/backend
VITE_WOOK_MANAGEMENT_API_URL=/backend
```

NGINX는 `/backend/login_admin`을 Spring의 `/login_admin`으로 전달합니다. [infra/nginx-backend.conf](infra/nginx-backend.conf)를 HTTPS server 블록 안에 포함하고 `sudo nginx -t` 후 반영합니다. TLS나 기존 NGINX 설정을 스크립트가 덮어쓰지 않습니다.

## 3. IAM과 GitHub Access Key 인증

현재 계정 환경에서는 OIDC 공급자 등록 대신 배포 전용 IAM 사용자의 Access Key를 사용합니다. EC2와 GitHub의 권한은 각각 준비합니다.

- EC2 인스턴스 역할: `AmazonSSMManagedInstanceCore`와 배포·모델 S3 prefix의 ListBucket/GetObject 권한을 연결합니다. EC2에는 배포용 Access Key를 복사하지 않습니다.
- GitHub 배포 사용자 `chagok-github-deploy`: 배포·웹 S3의 ListBucket/GetObject/PutObject/GetObjectTagging/PutObjectTagging, 지정 EC2와 AWS-RunShellScript 문서의 ssm:SendCommand, ssm:GetCommandInvocation/CancelCommand, 지정 CloudFront distribution의 CreateInvalidation/GetInvalidation 권한을 부여합니다.
- 해당 사용자의 Access Key ID와 Secret Access Key를 이 저장소의 **Actions Repository Secrets**에 등록합니다. 이름은 `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`입니다. Variables나 소스 코드에 저장하지 않습니다.
- 비밀 키는 채팅·로그에 공개하지 않고, 정기적으로 교체합니다. 발급할 때 배포에 필요한 리소스와 작업만 허용합니다.
- S3에 SSE-KMS를 사용하면 해당 IAM 사용자와 EC2 역할에 필요한 KMS 키 권한도 추가합니다.

워크플로는 `configure-aws-credentials`에 두 Secret을 전달합니다. OIDC 공급자, GitHub용 역할 신뢰 정책, `AWS_ROLE_ARN`, `id-token: write`는 현재 인증 방식에 사용하지 않습니다. Secret이 빠지면 plan 단계에서 설정할 이름을 안내하고 중단합니다. 이 확인은 Secret 값 대신 존재 여부만 사용합니다.

공식 참고: [AWS credentials action](https://github.com/aws-actions/configure-aws-credentials#non-oidc-authentication-options), [IAM Access Key 관리](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_credentials_access-keys.html), [SSM 명령 상태](https://docs.aws.amazon.com/systems-manager/latest/userguide/monitor-commands.html).

## 4. EC2 1회 초기 설정

SSM 인스턴스 역할을 연결하고 EC2에서 deploy 브랜치를 가져온 다음 실행합니다. bootstrap은 `dnf`로 Corretto 21·Python 3.12·AWS CLI v2·SSM Agent·NGINX를 설치합니다. 자세한 명령과 콘솔 설정은 [Amazon Linux 실행 안내](docs/amazon-linux-setup.md)에 있습니다.

```bash
sudo bash infra/bootstrap-ec2.sh
sudoedit /etc/chagok/spring.env
sudoedit /etc/chagok/python.env
```

스크립트는 Java·Python venv·NGINX 패키지, `chagok` 실행 사용자, systemd 서비스를 준비합니다. Amazon Linux 기본 `python3`(3.9)는 변경하지 않으며 SSM/venv 생성에 `python3.12`를 명시합니다. Spring은 `/opt/chagok/runtime/java/bin/java`로 Java 21을 사용합니다. 현재 단계에는 JAR가 없어도 됩니다. 실제 비밀값은 EC2의 root 전용 환경 파일에 작성합니다. `.env.example`은 예시이며 `REPLACE_` 값이 남아 있으면 배포를 중단합니다. 기존 환경 파일은 보존합니다. EC2는 의존성 설치·토크나이저 다운로드를 위한 외부 HTTPS 접근이 필요합니다.

Spring은 운영 RDS 주소·계정·비밀번호, JWT 비밀키를 설정해야 합니다. HTTPS 관리자 로그인용 `AUTH_COOKIE_SECURE=true`, 배포용 `APP_CORS_ALLOW_LOCALHOST=false`, 실제 웹 주소용 `APP_CORS_ALLOWED_ORIGIN`도 예시에 포함했습니다. Flutter Web을 별도 도메인에서 운영한다면 Spring의 해당 CORS 허용 출처를 별도로 추가해야 합니다.

운영 실행에는 `ddl-auto=validate`, `sql.init.mode=never`를 강제합니다. **테이블 생성이나 샘플 SQL 실행은 하지 않습니다.** 배포 전 운영 스키마를 적용하고, 이후 스키마 변경은 별도 마이그레이션으로 관리합니다. DB 변경은 이 파이프라인의 자동 롤백 대상이 아닙니다.

예외는 모델 준비 전 **최초 Spring 단독 설치**입니다. 이때만 환경 파일의 `SPRING_JPA_HIBERNATE_DDL_AUTO=update`로 새 테이블을 만들 수 있습니다. 최초 관리자 등록 후 `setup_spring_database.py lock-schema`와 서비스 재시작으로 `validate`로 고정합니다. `create`·`create-drop`은 단독 배포에서도 차단하고, 전체 배포는 `validate`만 허용합니다. 샘플 SQL은 항상 자동 실행하지 않습니다.

## 5. AI 모델과 현재 소스의 준비 사항

모델 S3 prefix 아래 파일 구조는 다음과 같습니다. 경로의 대소문자와 한글 이름을 유지합니다.

```text
model/
  slot.onnx
  car_seg.onnx
  car_obb.onnx
  yolo26l-seg.onnx
  model.onnx
  model.onnx.data
  plate/
    plate_yolo.onnx
    plate_ocr.onnx
    ocr_chars.json
```

별도 모델 버킷 없이 기존 Deploy 버킷의 `models/v1/` 아래에 위 `model/` 폴더를 업로드해도 됩니다. 이 경우 `MODELS_S3_URI=s3://실제Deploy버킷이름/models/v1/`로 설정합니다. 전체 배포(`all`)가 모델을 EC2 릴리스의 `models/`에 내려받고 Python 프로젝트의 `model/` 경로로 연결합니다. `web`·`spring` 배포는 모델을 내려받지 않습니다. 번호판 세 파일은 현재 Python의 `Service/plate_paths.py`가 사용하는 `model/plate/`에 있어야 하며, 같은 배포 묶음의 파일을 사용합니다.

`model.onnx`와 `model.onnx.data`는 현재 통합 AppStart가 챗봇 임베딩 모델도 import하기 때문에 필요합니다. 모델을 교체할 때는 기존 prefix를 덮어쓰지 말고 새 버전 경로를 만듭니다. 이전 배포는 자기 모델 사본을 유지합니다. Python 의존성은 CD의 공식 Amazon Linux 2023 컨테이너에서 Python 3.12 CPU wheel을 해시와 버전으로 고정해 번들에 넣습니다. Ubuntu runner에서 선택한 glibc 의존 wheel을 그대로 보내지 않습니다. 번들에 OS·CPU·Python·glibc 정보를 함께 넣고 EC2에서 플랫폼과 wheel 해시를 검사하며 설치합니다. Docker는 CI/CD 검사에 사용하며 EC2에 설치할 필요는 없습니다. 새 소스 릴리스가 새 의존성을 선택할 수 있으므로 장기적으로 소스 저장소 자체의 lock 파일도 관리하는 것이 좋습니다.

**작성 시점의 소스에서 발견한 배포 전 해결 사항:**

- 최신 `Service/chatbot_service.py`는 `CHATBOT_DB_HOST/PORT/NAME/USER/PASSWORD` 환경 변수를 읽습니다. 예시 파일에 추가했으므로 실제 RDS 값과 pgvector·챗봇 스키마를 준비합니다. import 단계에서 임베딩 모델, Gemini 클라이언트와 DB 연결을 초기화하는 구조는 남아 있어 모델·키·DB 모두 준비되어야 시작할 수 있습니다.
- Python 기본 CI는 3.11인데 새 챗봇에 3.12 문법이 있어 검사 환경을 맞출 필요가 있습니다. 이 배포 런타임과 컨트롤러 테스트는 3.12입니다. CI가 실패한 main은 자동 수집 단계에서 차단됩니다.
- 현재 공유 통합 CI는 Spring–DB 경로 검사입니다. **번호판 인식 정확도나 전체 React→Spring→Python 영상 기능 검증이 끝났다는 의미는 아닙니다.** 실모델 `/plate/health` 확인은 EC2 배포 후 준비 상태 검사에 포함됩니다. 대표 영상의 정답 비교 테스트는 별도로 추가해야 합니다.

## 6. GitHub 설정값 입력

`chagok_deploy → Settings → Secrets and variables → Actions → Variables`에 다음을 등록합니다. 비밀번호·JWT 키는 여기에 넣지 않습니다.

웹 우선 배포에는 `AWS_REGION`, `DEPLOY_BUCKET`, `WEB_BUCKET`, `CLOUDFRONT_DISTRIBUTION_ID`, `PUBLIC_BASE_URL` 다섯 값만 필수입니다. `MODELS_S3_URI`와 `EC2_INSTANCE_ID`는 전체 배포 전에 등록합니다.

Spring 단독 배포에는 `AWS_REGION`, `DEPLOY_BUCKET`, `EC2_INSTANCE_ID`, `PUBLIC_BASE_URL`이 필수이며 `MODELS_S3_URI`는 필요하지 않습니다. `source_component=all`로 두면 Spring 저장소와 SHA를 자동 선택합니다. 자동 수집은 여전히 `all`을 실행하므로 이 단계에서는 `CD_ENABLED=false`를 유지합니다.

| Variable | 값 |
|---|---|
| `CD_ENABLED` | 준비 중에는 없거나 `false`, 최종 활성화 때 `true` |
| `AWS_REGION` | 사용할 AWS 리전 |
| `DEPLOY_BUCKET` | 배포 보관용 S3 버킷 이름 |
| `WEB_BUCKET` | React 파일용 S3 버킷 이름 |
| `EC2_INSTANCE_ID` | 배포할 EC2 ID |
| `CLOUDFRONT_DISTRIBUTION_ID` | CloudFront 배포 ID |
| `PUBLIC_BASE_URL` | `https://서비스주소` (경로·끝 슬래시 없이) |
| `MODELS_S3_URI` | 위 구조의 모델들이 있는 버전별 S3 prefix |
| `DEPLOY_CONFIG_VERSION` | 선택. 기본 `1`. 운영 환경 파일을 바꾼 뒤 재배포할 때 증가 |

**Secrets** 탭에는 다음 두 개를 별도로 등록합니다.

| Repository Secret | 값 |
|---|---|
| `AWS_ACCESS_KEY_ID` | 배포 전용 IAM 사용자의 Access Key ID |
| `AWS_SECRET_ACCESS_KEY` | 같은 키 쌍의 Secret Access Key |

수집 job의 GITHUB_TOKEN에는 `actions: write`를 선언했습니다. 조직/저장소의 Actions 정책에서도 이를 허용해야 합니다. GitHub 토큰의 workflow_dispatch 호출은 새 CD 실행을 만들 수 있습니다.

모델 prefix·운영 환경 값만 바꾸고 소스 커밋을 바꾸지 않았다면 `DEPLOY_CONFIG_VERSION`을 올리고 수동 CD를 한 번 실행합니다. 자동 수집은 소스 CI 완료 시간과 배포 설정 커밋 변경을 기준으로 실행 요청을 줄입니다.

## 7. 첫 실행과 자동화 활성화

1. 위 리소스·권한·환경 파일·스키마·모델을 준비하고 Python 배포 전 해결 사항을 반영합니다.
2. 세 런타임 소스 저장소의 현재 main CI가 모두 성공했는지 확인합니다.
3. `Actions → CHAGOK AWS production CD → Run workflow`에서 **deploy 브랜치**, `deployment_scope=all`, `source_component=all`을 선택합니다. 나머지 입력은 비웁니다. React만 먼저 배포할 때는 [웹 우선 배포 안내](docs/web-first-deploy.md)에 따라 `deployment_scope=web`을 선택합니다.
4. 통합 검사, 빌드, SSM, 모델 준비, CloudFront 갱신, 공개 경로 검사가 모두 성공하는지 확인합니다.
5. GitHub Variable `CD_ENABLED=true`로 바꾸면 이후 새 main CI 성공 버전을 약 5분 간격으로 자동 수집합니다.

실제 소스는 각 프로젝트의 main에 있고, deploy 브랜치는 **배포 방법을 정의하는 코드**를 보관합니다. main/deploy에 앱 소스를 복사하지 않습니다. 배포 설정을 변경한 후에는 main의 검사 결과를 확인하고 deploy로 반영합니다. 두 브랜치를 강제 덮어쓰기하지 않고 fast-forward/merge로 이력을 보존합니다.

## 8. 성공 판단과 실패 복구

- Spring 단독 배포는 기존 백엔드 상태인 `current/release.json`에 `deployment_scope=spring`을 기록합니다. 웹 상태는 건드리지 않습니다. 이후 첫 전체 배포가 실패하면 이 Spring 릴리스와 해당 준비 상태 검사로 복구합니다. 전체 배포 완료 뒤 Spring 단독 모드로 되돌리는 것은 차단하며, 이후 갱신에는 `all`을 사용합니다.
- 빌드 전 SSM으로 Amazon Linux 2023/x86_64/Python 3.12·Java 21·비밀 환경 파일 준비를 확인합니다.
- EC2는 버전별 디렉터리에 JAR·Python venv·모델을 설치하고 `/opt/chagok/current` 심볼릭 링크를 전환합니다. 기존 관리 버전은 `/opt/chagok/previous`로 남깁니다.
- `/plate/health`가 실 ONNX 모델 준비를 반환하고 Spring `/auth/user`가 익명 요청에 정상 JSON 401/403을 반환해야 준비 완료입니다.
- React는 해시된 assets를 먼저, index.html을 마지막에 올립니다. 이전 assets는 열린 탭과 롤백을 위해 남깁니다. CloudFront 무효화 완료를 기다립니다.
- 공개 URL의 React 릴리스 메타데이터 및 `/backend/auth/user`의 Spring JSON 오류 형식까지 확인합니다. 모든 단계가 끝나야 `s3://DEPLOY_BUCKET/current/release.json`을 새 성공 버전으로 갱신합니다.
- 웹 우선 배포의 성공 상태는 `current/web-release.json`에 별도로 저장합니다. 전체 배포의 `current/release.json`을 덮어쓰지 않습니다. 웹 복구에는 현재 Web 버킷·CloudFront에 해당하는 두 기록 중 가장 최근 성공 버전을 사용합니다. Web 버킷을 교체하면 새 버킷에서는 첫 배포로 취급합니다.
- 실패하면 직전 **이 파이프라인으로 관리된** 백엔드와 React 버전을 복구합니다. EC2 준비 검사 실패는 원격 스크립트에서도 즉시 복구합니다. 첫 배포에는 이전 버전이 없으므로 백엔드는 중지할 수 있으나 이전 웹 화면을 복원할 수는 없습니다.
- GitHub 실행을 강제로 취소하거나 EC2/네트워크 자체가 장애이면 자동 복구를 보장할 수 없습니다. SSM 명령 상태와 `journalctl -u chagok-python -u chagok-spring`을 확인합니다. 배포 이력 S3와 현재/이전 EC2 디렉터리를 먼저 확인한 뒤 복구합니다.

EC2의 `/opt/chagok/releases`는 배포 잠금을 잡은 상태에서 자동 정리합니다. 새 백엔드 파일을 받기 전과 배포 명령 종료 시, `current`와 `previous`가 가리키지 않는 관리 대상 폴더(`<24자리 release ID>.<8자리 임시 이름>`)를 삭제합니다. 설치·모델 준비 실패나 정상 복구 후 남은 폴더도 정리하며, 성공한 배포의 현재·직전 버전은 보존합니다. 두 링크가 같은 폴더를 가리키는 경우에도 해당 폴더는 유지합니다.

참조 링크를 안전하게 확인할 수 없으면 삭제하지 않습니다. 관리 대상 형식이 아닌 폴더·파일과 심볼릭 링크는 정리 대상에서 제외합니다. 이전 버전 복구 자체가 실패하면 종료 시 정리를 건너뛰고 조사할 파일을 남깁니다. 강제 종료·EC2 장애로 종료 처리가 실행되지 못한 폴더는 다음 백엔드 배포 시작 시 정리합니다. `/etc/chagok` 환경 파일, 런타임, S3의 배포·모델 사본은 이 정리 대상에 포함되지 않습니다.

## 정리한 기존 항목

중복 실험용 `spring-ci.yml`, 고정 SHA 검사만 하던 `release-check.yml`, `deploy/release.yml`을 제거했습니다. 기존 통합 CI의 파일 이름과 호출 인자는 유지했습니다. 병합이 끝나 고유 커밋이 없는 `ci/integration-api`, `ci/release-manifest`, `ci/spring-db`, `integration-latest` 브랜치를 제거하고 main/deploy를 유지합니다.

로컬 검증:

```bash
python -m unittest discover -s tests -v
bash -n infra/bootstrap-ec2.sh tests/check_amazon_linux.sh
actionlint -shellcheck= -pyflakes= .github/workflows/*.yml
```

Amazon Linux 검증은 `ci.yml`의 별도 job에서 실제 RPM 설치, 같은 OS에서 회귀 테스트, venv/SSL/공유 라이브러리, 작은 의존성의 해시 고정 설치를 검사합니다.
