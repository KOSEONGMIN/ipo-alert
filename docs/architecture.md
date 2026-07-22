# 상세 아키텍처

[← README로 돌아가기](../README.md)

이 문서는 IPO Alert Service의 내부 설계를 설명합니다. 데이터 소스 실명, 수집 셀렉터, 추천 판단 기준, 실제 운영 도메인·포트는 비공개이며 해당 위치에 `[비공개]`로 표시했습니다.

## 1. 전체 구성

두 개의 컨테이너로 구성됩니다. 프론트 컨테이너의 nginx가 유일한 진입점이고, 백엔드는 컨테이너 네트워크 안에서만 접근됩니다.

```mermaid
flowchart TB
    subgraph host["운영 호스트 (Docker Compose)"]
        subgraph fe["ipo-frontend"]
            NG["nginx<br/>정적 파일 + /api 프록시"]
        end
        subgraph be["ipo-backend"]
            UV["uvicorn (FastAPI)"]
            SCH["APScheduler (in-process)"]
            SEL["headless Chrome"]
        end
        VOL[("볼륨 마운트<br/>SQLite DB / .env")]
    end
    U["브라우저 / PWA"] --> NG
    NG -->|"/api/* 재작성 후 프록시"| UV
    UV --- VOL
    SCH -->|"내부 HTTP"| UV
    UV --> SEL
```

설계 포인트:

- **DB와 설정은 볼륨 마운트** — 이미지를 새로 pull 해도 데이터와 시크릿이 유지됩니다. 시크릿(`.env`)은 이미지에 절대 굽지 않습니다.
- **스케줄러가 자기 서버의 HTTP 엔드포인트를 호출** — 수집 로직을 함수로 직접 부르지 않고 내부 HTTP로 트리거합니다. 스케줄러 실행, 관리자 수동 트리거, 테스트가 전부 같은 코드 경로(엔드포인트)를 지나가므로 동작 차이가 생길 수 없습니다.
- **프론트는 상대 경로 `/api`만 사용** — 개발에서는 Vite dev proxy가, 운영에서는 nginx가 같은 재작성 규칙으로 중계합니다. 클라이언트 코드에 서버 주소가 등장하지 않아 어떤 네트워크에서 접속해도 설정이 필요 없습니다.

## 2. 데이터 모델

```mermaid
erDiagram
    IPO ||--o{ UNDERWRITER_COMPETITION : "1:N (cascade delete)"
    IPO {
        int id PK
        string company_name UK
        string subscription_start_date "YYYY.MM.DD 문자열"
        string subscription_end_date "YYYY.MM.DD 문자열"
        string listing_date
        string confirmed_offering_price "오버플로 방지용 문자열"
        float competition_rate "일반 청약 경쟁률"
        float institutional_competition_rate "기관 경쟁률"
        string underwriter_info "JSON: 증권사별 배정 수량"
        bool is_spac
    }
    UNDERWRITER_COMPETITION {
        int id PK
        int ipo_id FK
        string underwriter_name
        float competition_rate
        float proportional_rate
        int application_count
        datetime recorded_at "naive UTC 저장"
    }
    USER {
        int id PK
        string fcm_token UK
        bool is_active "죽은 토큰은 삭제 대신 비활성화"
    }
```

의도적인 결정 두 가지:

- **날짜를 문자열로 저장** — 소스가 주는 날짜는 "미정", "예정" 같은 비정형 값이 섞여 있습니다. 수집 시점에 zero-padded `YYYY.MM.DD`로 정규화해 저장하면(불가능하면 빈 문자열), SQLite 문자열 대소 비교만으로 "청약 중 판정"과 "정리 대상 판정"이 안전하게 동작합니다. 정규화 코드는 [code-samples/scraper_pipeline.py](../code-samples/scraper_pipeline.py) 참고.
- **타임스탬프는 naive UTC** — DB에는 UTC로 통일 저장하고, API 직렬화 시 `+00:00` 오프셋을 명시한 ISO 문자열로 내보냅니다. 프론트의 `new Date()`가 보는 사람의 시간대로 정확히 변환합니다. 반대로 "오늘이 마감일인가" 같은 달력 판정은 항상 `ZoneInfo("Asia/Seoul")` 기준입니다.

## 3. 수집 파이프라인

서로 성격이 다른 두 소스를 씁니다.

| | 소스 A [비공개] | 소스 B [비공개] |
|---|---|---|
| 제공 데이터 | 청약 일정, 공모가, 주관사·배정 수량, 확정 기관 경쟁률 | 청약 기간 중 증권사별 실시간 경쟁률 |
| 수집 방식 | headless Chrome (JS 렌더링 필요) | HTTP API + 일부 DOM 파싱 |
| 수집 주기 | 매일 새벽 1회 | 장중 정시 + 마감일 집중 |

파이프라인의 안정성 장치:

- **병합 시 기존 값 보존** — 소스 A가 특정 필드를 빈 값으로 주는 날이 있습니다. "빈 값으로는 기존 값을 덮어쓰지 않는다"는 규칙을 필드별로 적용해, 한 소스의 일시적 결손이 데이터를 지우지 못하게 했습니다.
- **종목 식별자 3단 폴백** — 두 소스는 같은 회사를 다르게 표기합니다(스팩주가 특히 심함. 예: `OO스팩13호` vs `OO제13호스팩`). 예외 맵 → 자동완성 API 정확 일치 → 숫자·브랜드 중심 퍼지 매칭 → DOM 검색 순으로 폴백합니다. 골격은 [code-samples/scraper_pipeline.py](../code-samples/scraper_pipeline.py) 참고.
- **수집 단위 격리** — 종목 하나의 파싱 실패는 해당 종목만 건너뛰고 배치 전체를 살립니다. 모든 단계가 로그를 남기므로 실패 지점을 실시간 로그 패널에서 바로 확인할 수 있습니다.

## 4. 스케줄링 설계

APScheduler cron 잡을 3계층으로 나눴습니다. 구체적 시각 일부는 [비공개]입니다.

| 계층 | 주기 | 역할 |
|---|---|---|
| 일일 배치 | 매일 새벽 | 전체 목록 갱신 / 오래된 데이터 정리 (상장 후 N일 경과 시 삭제) |
| 장중 추적 | 평일 장중 정시 | 청약 진행 중인 종목만 경쟁률 갱신 |
| 마감일 집중 | 마감 임박 시간대, 분 단위 | 수집 간격을 좁혀 최신 경쟁률 확보 → 최종 수집 후 추천 알림 발송 |

마감일 알림은 "크롤링 완료를 기다렸다가, 목표 시각과 완료 시각 중 늦은 쪽에 발송"하는 구조입니다. 크롤링이 빨리 끝나면 목표 시각까지 기다려 마감에 최대한 가깝게, 오래 걸리면 완료 즉시 발송해 데이터 신선도를 우선합니다. 구체적 시각과 증권사 선정 기준은 [비공개: 추천 판단 로직]입니다.

**단일 실행 보장** — uvicorn reload 워커나 재시작 겹침으로 스케줄러가 프로세스마다 뜨면 알림이 중복 발송됩니다. `fcntl` 배타적 파일 락으로 첫 프로세스만 스케줄러를 등록하게 했습니다. 상세는 [code-samples/scheduler_reliability.py](../code-samples/scheduler_reliability.py)와 README의 트러블슈팅 1번 참고.

## 5. 알림 파이프라인

```mermaid
sequenceDiagram
    participant SCH as 스케줄러
    participant API as FastAPI
    participant DB as SQLite
    participant FCM as FCM
    participant SW as Service Worker (PWA)

    SCH->>API: 마감일 최종 수집 트리거 (내부 HTTP, 완료까지 블로킹)
    API->>DB: 증권사별 경쟁률 저장
    SCH->>SCH: [비공개] 발송 시각 조정
    SCH->>DB: 활성 구독 토큰 조회
    SCH->>FCM: 멀티캐스트 발송 (추천 증권사 포함)
    FCM-->>SCH: 토큰별 성공/실패 응답
    SCH->>DB: UNREGISTERED 토큰 비활성화 (자체 정화)
    FCM->>SW: 웹 푸시 전달
    SW->>SW: 백그라운드 알림 표시
```

클라이언트 쪽에서 신경 쓴 부분:

- **환경 사전 판정** — HTTPS 여부, Notification/PushManager API 존재, iOS 홈 화면 설치 여부를 먼저 검사해서 "왜 알림이 안 되는지"를 사용자 언어로 안내합니다.
- **서비스 워커 레이스 해결** — 등록 직후 바로 FCM 토큰을 요청하면 활성화 전이라 간헐적으로 실패합니다. `navigator.serviceWorker.ready`를 명시적으로 기다린 뒤 요청하도록 순서를 강제했습니다.
- **포그라운드 알림 폴백** — 앱이 열려 있을 때는 FCM이 알림을 자동 표시하지 않으므로 직접 띄우는데, `new Notification()`이 조용히 실패하는 모바일 환경이 있어 서비스 워커의 `showNotification()`을 우선 사용하고 실패 시 폴백합니다.

코드는 [code-samples/push-client.ts](../code-samples/push-client.ts), [code-samples/fcm_token_lifecycle.py](../code-samples/fcm_token_lifecycle.py) 참고.

## 6. 관리자 도구와 보안

- **fail-closed 관리자 인증** — 수집 트리거, 구독 초기화 같은 관리자 API는 헤더 기반 키 인증을 거칩니다. 핵심은 키가 **설정되어 있지 않으면 관리자 API 전체가 403으로 비활성화**된다는 점입니다. "기본 비밀번호로 열려 있는" 상태가 원천적으로 불가능합니다.

```python
def check_admin_key(x_admin_key: str = Header(None)):
    admin_key = os.getenv("ADMIN_KEY")
    # 키 미설정 = 관리자 API 비활성화 (추측 가능한 기본값 금지)
    if not admin_key:
        raise HTTPException(status_code=403, detail="Admin API disabled")
    if x_admin_key != admin_key:
        raise HTTPException(status_code=403, detail="Invalid Admin Key")
```

- **실시간 로그 패널 (SSE)** — 서버의 stdout을 Tee로 감싸 모든 `print()` 출력을 구독자 큐에 복제하고, SSE 엔드포인트가 이를 브라우저로 스트리밍합니다. 배포된 컨테이너의 크롤링 진행 상황을 SSH 없이 관전할 수 있습니다. 느린 구독자는 유실을 허용해(bounded queue) 로그 패널이 서버를 절대 느리게 만들지 않습니다. 전체 코드: [code-samples/log_stream.py](../code-samples/log_stream.py)

<!-- 📸 IMAGE-04 -->
> 🖼️ **[여기에 이미지 삽입: 관리자 실시간 로그 패널]**
> - 권장: 수집 트리거 직후 로그가 실시간으로 흘러가는 모습의 GIF (10초 이내)
> - 주의: 로그에 종목명 외 토큰·키·도메인이 보이면 해당 프레임 제외
> - 파일 위치: `images/04-log-panel.png` → 삽입 후 `![로그 패널](images/04-log-panel.png)` 로 교체

- **시크릿 관리** — FCM 서비스 계정 자격 증명과 관리자 키는 전부 환경 변수로 주입합니다. 저장소·이미지에는 어떤 시크릿도 포함되지 않으며, `.env`는 볼륨 마운트로만 컨테이너에 들어갑니다.

## 7. 배포 파이프라인

```mermaid
flowchart LR
    DEV["git push (main)"] --> GA["GitHub Actions<br/>backend/frontend 병렬 빌드"]
    GA --> REG["컨테이너 레지스트리 (GHCR)"]
    REG --> OPS["운영 호스트<br/>docker compose pull && up -d"]
```

- 프론트 이미지는 **멀티스테이지 빌드**(node 빌드 → nginx 서빙)로 최종 이미지에 node가 포함되지 않습니다.
- 백엔드 이미지는 python-slim에 headless Chrome을 설치합니다. Selenium 수집 때문에 이미지가 무거워지는 것이 현재 트레이드오프이며, 개선 방향은 아래 참고.
- DB(SQLite 파일)와 `.env`는 호스트 볼륨이므로 이미지 교체와 데이터 수명이 완전히 분리됩니다.

## 8. 한계와 개선 방향

솔직한 현재 상태입니다.

- **Selenium 의존** — 소스 A 수집이 headless Chrome을 요구해 이미지가 크고 수집이 느립니다. 렌더링된 데이터의 원 API를 역추적해 HTTP 수집으로 전환하는 것이 다음 목표입니다.
- **SQLite 동시성** — 현재 트래픽(개인·소수 사용자)에서는 문제가 없지만, 사용자가 늘면 쓰기 락 경합이 생깁니다. 그 시점의 선택지는 PostgreSQL 이전입니다.
- **스케줄러와 앱의 결합** — 스케줄러가 앱 프로세스 안에 살고 있어 앱 재시작이 곧 스케줄러 재시작입니다. 파일 락으로 중복은 막았지만, 장기적으로는 스케줄러를 별도 컨테이너로 분리하는 편이 깔끔합니다.
