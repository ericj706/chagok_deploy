# 새 Web 버킷 연결 후 React 화면부터 배포하기

이번 순서는 **새 비공개 Web S3 → 기존 CloudFront 연결 → GitHub Actions 웹 배포**입니다. 기존 Deploy 버킷은 배포 사본을 보관하는 용도로 그대로 사용합니다. 모델 저장·EC2 백엔드 배포는 이후 진행합니다. 기존 Web 버킷은 삭제하지 않습니다.

```mermaid
flowchart LR
  R[React main의 성공한 CI] --> G[GitHub Actions: deployment_scope=web]
  G --> D[Deploy S3: 버전별 빌드 보관]
  D --> W[새 Web S3: React 정적 파일]
  U[브라우저] --> C[기존 CloudFront]
  C -->|OAC| W
```

## 1. 새 Web S3 버킷 생성

AWS 콘솔의 **S3 → 버킷 만들기**에서 다음과 같이 설정합니다.

| 항목 | 값 |
|---|---|
| 리전 | 기존 프로젝트 리전과 동일 |
| 버킷 유형 | 범용 |
| 버킷 이름 | 사용 가능한 이름. 예: `chagok-web-계정고유값` |
| 객체 소유권 | ACL 비활성화 |
| 퍼블릭 액세스 차단 | 네 항목 모두 켬 |
| 기본 암호화 | SSE-S3 |

버킷을 생성합니다. 정적 웹 사이트 호스팅은 활성화하지 않습니다. CloudFront의 OAC가 일반 S3 원본에 접근하는 방식입니다.

## 2. 기존 CloudFront의 웹 원본 변경

1. **CloudFront → 기존 배포 → 원본(Origins)**으로 이동합니다.
2. 기존 React용 S3 원본을 선택하고 **편집**합니다.
3. 원본 도메인에서 **새 Web 버킷**을 선택합니다. S3 웹 사이트 엔드포인트 대신 일반 S3 도메인을 사용합니다.
4. **원본 경로(Origin path)는 비웁니다.**
5. 원본 액세스는 **Origin access control settings / OAC**를 선택합니다. OAC가 없으면 이 화면에서 생성하고 **요청에 항상 서명**하도록 설정합니다.
6. 저장합니다. EC2용 원본과 `/backend/*` 동작은 유지합니다.
7. **동작(Behaviors)**의 기본 동작 `Default (*)`이 방금 수정한 웹 원본을 사용하고, 뷰어 프로토콜 정책이 **HTTP를 HTTPS로 리디렉션**인지 확인합니다.
8. **설정(Settings) → 편집 → 기본 루트 객체(Default root object)**에 `index.html`을 입력합니다. 앞에 `/`를 붙이지 않습니다.

## 3. 새 버킷에 CloudFront 읽기 권한 부여

CloudFront 원본 편집 후 표시되는 **S3 버킷 정책 복사** 기능으로 정책을 복사합니다. **S3 → 새 Web 버킷 → 권한 → 버킷 정책 → 편집**에 붙여 넣고 저장합니다.

복사 기능을 찾기 어려우면 다음 형식에 새 버킷 이름·AWS 계정 ID·기존 CloudFront 배포 ID를 넣습니다. 이것은 IAM 사용자 정책이 아니라 **새 Web 버킷의 버킷 정책**입니다.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "AllowCloudFrontRead",
      "Effect": "Allow",
      "Principal": { "Service": "cloudfront.amazonaws.com" },
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::NEW_WEB_BUCKET/*",
      "Condition": {
        "StringEquals": {
          "AWS:SourceArn": "arn:aws:cloudfront::ACCOUNT_ID:distribution/DISTRIBUTION_ID"
        }
      }
    }
  ]
}
```

퍼블릭 액세스 차단은 계속 켭니다. CloudFront의 설정 배포가 완료될 때까지 기다립니다.

공식 참고: [비공개 S3 원본과 OAC](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-restricting-access-to-s3.html), [기본 루트 객체](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/DefaultRootObject.html).

## 4. GitHub 배포 사용자의 새 버킷 접근 허용

1. **IAM → 정책 → chagok-deploy-permissions → 편집 → JSON**으로 이동합니다.
2. 기존 Web 버킷을 가리키는 `arn:aws:s3:::기존버킷`과 `arn:aws:s3:::기존버킷/*`를 새 버킷 이름으로 교체합니다.
3. **새 버전으로 저장**합니다. 사용자 `chagok-github-deploy`에 연결한 같은 정책을 편집하므로 다시 연결할 필요는 없습니다.

기존 Deploy 버킷과 CloudFront 권한은 유지합니다. 이 CD는 Web 버킷과 Deploy 버킷에 ListBucket 및 객체 GetObject/PutObject/GetObjectTagging/PutObjectTagging을 사용하고, 기존 CloudFront 배포에 CreateInvalidation/GetInvalidation을 사용합니다. 앞 단계의 OAC 읽기 정책과 이번 GitHub 업로드 권한은 별개입니다.

## 5. GitHub 설정값 입력

**chagok_deploy → Settings → Secrets and variables → Actions → Variables**에서 다음을 설정합니다.

| Variable | 입력할 값 |
|---|---|
| `AWS_REGION` | 사용 중인 AWS 리전. 예: `ap-northeast-2` |
| `DEPLOY_BUCKET` | 기존 Deploy 버킷 **이름만** |
| `WEB_BUCKET` | 방금 만든 Web 버킷 **이름만** |
| `CLOUDFRONT_DISTRIBUTION_ID` | 기존 CloudFront 배포 **ID** |
| `PUBLIC_BASE_URL` | `https://기존CloudFront도메인` (경로·끝 슬래시 없이) |
| `CD_ENABLED` | `false` |

Secrets에 이미 등록한 `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`는 그대로 사용합니다. 웹 우선 배포에는 `MODELS_S3_URI`·`EC2_INSTANCE_ID`가 필요하지 않습니다. 모델용 빈 값이나 임시 주소를 만들지 않아도 됩니다.

## 6. 웹 우선 배포 실행

1. **Actions → CHAGOK AWS production CD → Run workflow**를 엽니다.
2. 아래와 같이 선택합니다.

   | 입력 | 값 |
   |---|---|
   | Branch | `deploy` |
   | `deployment_scope` | `web` |
   | `source_component` | `all` |
   | `source_repository` | 비움 |
   | `source_ref` | 비움 |

3. **Run workflow**를 누릅니다.

현재 기준 React 저장소는 `jaeui777/main_project_react`입니다. 저장소 설정 `config/sources.json`에서 가져오며, 현재 main SHA의 `react-ci.yml` push 실행 전체가 성공한 경우만 배포합니다. SHA를 직접 입력하지 않습니다. Spring/Python의 최신 CI와 deploy 저장소의 별도 전체 통합 검사·SSM·모델 검사는 이 모드에서 기다리지 않습니다. React CI 자체에 연결된 기존 통합 검사는 React CI 성공 조건에 포함됩니다.

실행 순서는 **React CI 성공 버전 선택 → npm 빌드 → Deploy S3에 버전 보관 → Web S3에 배포 → CloudFront 캐시 무효화 → 공개 루트의 릴리스 표시 확인**입니다. 이 마지막 확인은 CD의 배포 확인 단계입니다. 실제 실행을 누르기 전에는 AWS 배포나 테스트가 실행되지 않습니다.

성공 후 `PUBLIC_BASE_URL`로 접속하면 React 화면을 볼 수 있습니다. **로그인·주차 조회·영상 분석 API는 Spring/Python 배포와 CloudFront의 `/backend/*` 연결이 완료되어야 동작합니다.** React는 API 주소를 `/backend`로 빌드합니다.

웹 성공 상태는 Deploy 버킷의 `current/web-release.json`에 저장합니다. 전체 배포의 백엔드 성공 기록을 덮어쓰지 않습니다. 재배포 실패 시 같은 Web 버킷·CloudFront의 직전 관리 버전이 있으면 복구하고, 새 버킷의 첫 배포에는 복원할 이전 화면이 없습니다.

## 7. 전체 자동 배포는 이후 활성화

모델을 준비하기 전에 로그인부터 사용하려면 [Spring·RDS 우선 배포 안내](spring-first-deploy.md)에 따라 `deployment_scope=spring`을 실행합니다. 기존 Web 버킷의 React 파일은 유지하고 EC2 백엔드만 추가합니다.

자동 수집은 기존대로 **전체 배포(`all`)**를 요청하므로 지금은 `CD_ENABLED=false`를 유지합니다. 모델·RDS·EC2 환경 파일과 백엔드 origin 준비를 끝낸 뒤 [Amazon Linux 전체 배포 안내](amazon-linux-setup.md)에 따라 `deployment_scope=all`을 한 번 실행하고 자동화를 활성화합니다.
