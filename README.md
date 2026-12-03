# QNB · Proof Workspace

QNB는 계정별 Cloud Hypervisor VM에서 파일을 편집하고 Lean 4와 Python Jupyter 셀을 실행하는 웹 IDE입니다. Lean에서 검증된 이름 있는 정리의 소스와 SHA-256 해시를 SQLite에 저장하고, Neo4j의 의존 관계를 브라우저에 표시합니다.

## 실행

Linux KVM 호스트에 Docker Compose와 [hypervisor-for-agora](../hypervisor-for-agora)의 런타임 관리자가 필요합니다. 해당 저장소의 **캔버스별 NAT 코드 실행**, **Canvas Jupyter notebooks**, **Lean 4 / Rocq notebook cells** 절차에 따라 게스트 이미지와 관리자를 준비하세요. QNB는 파일 서비스, IPython 커널, Lean **4.10.0**을 포함한 게스트를 사용합니다. 기본 관리자 소켓은 `/run/agora-runtime/manager.sock`이며 웹 컨테이너의 UID/GID는 기존 관리자 소켓 그룹에 맞춘 `10001:10001`입니다.

1. 같은 관리자를 쓰는 배포와 겹치지 않는 VM ID 범위를 확보합니다. 기본 범위는 `1900000000`부터 `1900000031`까지입니다. 다른 범위가 필요하면 시작하기 전에 `QNB_VM_ID_BASE`와 `QNB_VM_ID_COUNT`를 지정합니다.
2. QNB 디렉터리에서 `docker compose up -d --build`를 실행합니다.
3. [http://localhost:8765](http://localhost:8765)에서 가입하고 워크스페이스를 엽니다. 첫 파일 요청에서 VM이 준비되며 이미지 복사와 부팅에 시간이 걸릴 수 있습니다.

| 환경 변수 | 용도 |
| --- | --- |
| `QNB_PORT` | 루프백 웹 포트. 기본값 8765 |
| `QNB_VM_SOCKET_DIR` | 호스트의 관리자 소켓 디렉터리 |
| `QNB_VM_ID_BASE`, `QNB_VM_ID_COUNT` | 계정에 할당할 전용 VM ID 범위 |
| `QNB_VM_DISK_GIB` | VM 최소 디스크 크기. Lean이 포함된 게스트 기본값은 12 GiB |
| `QNB_SECURE_COOKIE` | HTTPS 프록시 뒤에서 실행할 때 `1` 설정 |
| `QNB_CLOUD_POSTGRES_DSN`, `QNB_CLOUD_CATDB_DSN` | 클라우드(RDS)의 앱 DB와 범주형 DB 연결 문자열. 둘 다 설정하거나 둘 다 비웁니다 |
| `QNB_LOCAL_POSTGRES_DSN`, `QNB_LOCAL_CATDB_DSN` | 로컬 PostgreSQL. 기본값은 Compose `postgres`, `catdb` 서비스의 Unix 소켓 |
| `QNB_FLUSH_INTERVAL` | 메모리 DB의 변경을 앱 DB에 쓰는 간격(초). 기본값 0.5 |
| `QNB_PERSISTENCE` | 앱 DB 종류: `postgres`(기본) 또는 `mysql` |
| `QNB_CLOUD_MYSQL_URL`, `QNB_CLOUD_CATDB_URL` | `mysql`일 때 RDS MySQL의 앱 DB와 범주형 DB 연결 URL. 함께 설정합니다 |
| `QNB_LOCAL_MYSQL_URL`, `QNB_LOCAL_CATDB_URL` | `mysql`일 때 로컬 MySQL. 기본값은 Compose `mysql` 서비스의 Unix 소켓 |
| `QNB_DB_ALLOW_STALE` | `1`이면 최신 데이터가 있는 클라우드에 연결할 수 없어도 로컬로 시작합니다 |
| `QNB_DB_RESOLVE` | 양쪽 데이터의 선후를 알 수 없을 때 `local`(로컬→클라우드 복사) 또는 `cloud`(클라우드 유지)로 결정합니다 |

## 데이터 저장 구조

관계형 데이터(계정, 세션, 채팅, 일정, 정리 원본, Lean 복원 아카이브)는 웹 컨테이너의 tmpfs에 있는 **인메모리 SQLite**에서 읽고 씁니다. 모든 변경은 트리거로 기록되어 약 0.5초마다 PostgreSQL의 `qnb_store` 스키마에 쓰이고(write-behind), 컨테이너가 새로 시작하면 PostgreSQL에서 메모리를 다시 채웁니다. 정상 종료 시에는 남은 변경을 모두 쓴 뒤 종료합니다. 컨테이너 전체가 비정상 종료되면 마지막 쓰기 간격 안의 변경은 잃을 수 있습니다.

관계형 DB는 **한쪽에만** 둡니다. 시작할 때 클라우드(RDS)가 설정되어 있고 연결되면 앱 DB와 범주형 DB 모두 클라우드를, 아니면 모두 로컬 PostgreSQL을 사용합니다. 각 쪽의 `qnb_store.backend_meta`가 어느 쪽에 최신 데이터가 있는지 기록합니다.

- 로컬이 더 최신인데 클라우드에 다시 연결되면 로컬 데이터를 `pg_dump`/`pg_restore`로 클라우드에 복사한 뒤 클라우드로 전환합니다.
- 최신 데이터가 클라우드에 있는데 연결할 수 없으면, 오래된 로컬 데이터로 서비스하지 않고 연결될 때까지 기다립니다(`QNB_DB_ALLOW_STALE=1`로 예외).
- 실행 중 PostgreSQL이 끊기면 메모리에서 계속 동작하고, 쓰지 못한 변경은 다시 연결될 때 씁니다.

현재 상태는 로그인 후 `GET /api/storage/status`로 확인합니다(사용 중인 쪽, 대기 중인 변경 수, 마지막 쓰기). 증명 그래프는 Neo4j(`neo4j-data` 볼륨), 채팅 첨부 파일은 `qnb-data` 볼륨의 `/data/chat-files`, 작업 파일은 VM 디스크에 저장됩니다. 예전의 디스크 SQLite(`/data/qnb.sqlite3`)는 처음 시작할 때 한 번 가져온 뒤 `qnb.sqlite3.imported-<시각>`으로 이름을 바꿔 백업으로 남깁니다.

## AWS RDS 사용

1. RDS(PostgreSQL 17 이상, Aurora 포함)를 만들고 보안 그룹에서 이 호스트의 5432 접근을 허용합니다. 마스터 사용자로 [`deploy/rds/init.sql`](deploy/rds/init.sql)을 실행해 `qnb`, `qnb_catalog` 사용자와 데이터베이스를 만듭니다(실행 방법은 파일 머리말 참고).
2. `.env`에 `QNB_CLOUD_POSTGRES_DSN`, `QNB_CLOUD_CATDB_DSN`을 채웁니다. `deploy/rds/global-bundle.pem`(RDS 루트 CA)이 컨테이너의 `/etc/ssl/rds/`에 마운트되어 `sslmode=verify-full`로 서버 인증서를 검증합니다.
3. `docker compose up -d --build web`으로 다시 시작합니다. 로컬 데이터가 더 최신이면 시작할 때 자동으로 RDS로 복사됩니다. RDS를 쓰는 동안에도 `postgres`, `catdb` 서비스는 RDS가 내려간 상태에서 시작할 때를 위해 실행해 둡니다.

### MySQL로 쓰기

`QNB_PERSISTENCE=mysql`로 설정하면 앱 DB와 범주형 DB를 모두 MySQL에 둡니다.

- **RDS:** RDS MySQL 8.0.19 이상 또는 Aurora MySQL 3.x에서 [`deploy/rds/init-mysql.sql`](deploy/rds/init-mysql.sql)을 실행해 사용자 `qnb`, `qnb_catalog`를 만듭니다. 그다음 `.env`에 `QNB_CLOUD_MYSQL_URL`, `QNB_CLOUD_CATDB_URL`을 채웁니다.
- **로컬:** `docker compose --profile mysql up -d`로 `mysql` 컨테이너를 함께 띄웁니다.
- **기존 데이터:** 첫 시작 때 MySQL이 비어 있으면 PostgreSQL의 앱 데이터와 범주형 DB를 자동으로 옮깁니다. PostgreSQL은 그대로 남습니다.

연결 설정, 테이블 구조와 ERD, 주요 SQL은 [docs/database.md](docs/database.md)에 정리했습니다.

## qnb.p-e.kr HTTPS 배포

공용 443 포트는 호스트 Nginx의 SNI 라우터가 사용합니다. QNB는 이 라우터에서 TLS 연결을 받아 루프백의 Compose 웹 서비스로 전달합니다. 아래 설정은 기본 `QNB_PORT=8765`를 사용합니다.

1. `QNB_SECURE_COOKIE=1 docker compose up -d --build`로 시작합니다. 이후 Compose로 다시 배포할 때도 같은 값을 전달하거나 프로젝트의 `.env`에 저장합니다.
2. 다음 명령으로 HTTP 리다이렉트와 인증서 검증 경로를 설정하고 Let's Encrypt 인증서를 발급합니다.

   ```bash
   sudo install -d -m 0755 /var/www/qnb-acme
   sudo install -m 0644 deploy/nginx/qnb-http.conf /etc/nginx/sites-enabled/qnb-http.conf
   sudo nginx -t && sudo systemctl reload nginx
   sudo certbot certonly --webroot -w /var/www/qnb-acme --cert-name qnb.p-e.kr -d qnb.p-e.kr
   ```

3. TLS 가상 호스트와 SNI 경로를 등록합니다. `sudoedit /etc/nginx/streams-enabled/agora-media.conf`로 파일을 열고 `$agora_tls_upstream`의 기존 `map` 블록 안에 다음 `include` 줄을 한 번 추가합니다.

   ```nginx
   include /etc/nginx/snippets/qnb-sni.map;
   ```

   ```bash
   sudo install -m 0644 deploy/nginx/qnb-sni.map /etc/nginx/snippets/qnb-sni.map
   sudo install -m 0644 deploy/nginx/qnb-https.conf /etc/nginx/sites-enabled/qnb-https.conf
   sudo nginx -t && sudo systemctl reload nginx
   curl -I http://qnb.p-e.kr/
   curl -fsS https://qnb.p-e.kr/ -o /dev/null
   ```

   기존 배포에서는 웹 컨테이너를 교체하기 전에 `qnb-https.conf`를 다시 설치하고 Nginx를 리로드합니다. 이 설정이 `/api/vm/ws`의 WebSocket 업그레이드를 전달합니다.

4. 호스트의 Certbot 예약 갱신을 확인하고, 인증서 갱신 시 Nginx가 새 인증서를 읽도록 배포 훅을 추가합니다.

   ```bash
   sudo install -d -m 0755 /etc/letsencrypt/renewal-hooks/deploy
   printf '%s\n' '#!/bin/sh' 'nginx -t && systemctl reload nginx' |
     sudo tee /etc/letsencrypt/renewal-hooks/deploy/qnb-reload-nginx >/dev/null
   sudo chmod 0755 /etc/letsencrypt/renewal-hooks/deploy/qnb-reload-nginx
   sudo certbot renew --cert-name qnb.p-e.kr --dry-run
   ```

## 노트북과 정리

브라우저는 파일 목록 조회, 파일 열기·저장, 파일·폴더 생성·이름 변경·삭제, 셀 실행, Python 환경 준비와 커널 재시작에 `/api/vm/ws`를 사용합니다. 운영 환경에서는 Nginx를 통해 WSS로 연결합니다. 요청 중 연결이 끊기면 중복 작업을 방지하기 위해 자동으로 다시 보내지 않습니다. QNB 서버는 호스트 VM 관리자와 기존 Unix 소켓으로 통신합니다.

큰 파일 전송에는 이 변경이 포함된 `hypervisor-for-agora/runtime/guest/workspace.py`가 필요합니다. 관리자 권한으로 이 파일을 호스트의 `/usr/local/lib/agora-hypervisor/guest/workspace.py`에 설치하면 기존 에이전트 갱신 절차가 정지된 VM의 다음 부팅 때 적용합니다. 실행 중인 VM은 작업을 저장한 뒤 재시작해야 합니다.

- 파일 탐색기에서 UTF-8 파일과 `.ipynb`를 최대 8 MiB까지 열고 저장할 수 있습니다. 128 KiB를 넘는 파일은 96 KiB씩 전송합니다. VM은 모든 조각을 받은 뒤 파일 버전을 확인하고 원본을 한 번에 교체합니다. 연결이 끊기면 처음부터 다시 저장할 수 있습니다.
- **새 노트북**에서 Lean 4 예제를 열고 **실행**을 누릅니다. 각 코드 셀에서 커널을 선택할 수 있습니다. Python의 실행 상태는 같은 파일 경로의 Jupyter 커널에 유지되며 **Python 재시작**으로 초기화할 수 있습니다.
- Python 셀에서 Matplotlib의 `plt.show()`를 호출하면 셀 아래에 그림이 표시됩니다. PNG, JPEG, SVG 이미지 출력을 지원하며, 노트북에 저장된 이미지도 파일을 다시 열 때 표시합니다.
- Lean은 선택한 셀의 코드만 실행합니다. 앞 셀에서 선언한 이름을 사용하려면 해당 셀을 먼저 실행해 DB에 저장하세요. 셀을 옮겨도 실행 순서는 바뀌지 않습니다. 노트북 수준 Lean 커널 메타데이터와 기존 Agora의 `%%lean4` 매직도 인식합니다. Python과 Lean을 섞은 노트북의 셀별 커널 정보는 `qnb_language` 메타데이터에 기록합니다. [Jupyter Notebook 형식](https://nbformat.readthedocs.io/en/latest/format_description.html)
- `identity` 셀을 실행해 저장한 뒤 새 Lean 셀에서 `theorem agrees (n : Nat) : n = n ∧ True := ⟨identity n, True.intro⟩`를 실행하면 `agrees → identity`를 볼 수 있습니다. 그래프는 명제나 증명항이 직접 참조한 정리와 Lean이 수집한 공리 의존성을 표시합니다. 저장된 정리 노드를 선택하면 원본과 해시를 확인할 수 있습니다.
- 해시는 Lean이 보고한 선언 범위의 UTF-8 소스에 대해 계산합니다. 동일 선언과 동일 의존 관계를 다시 검사해도 기록은 중복되지 않습니다. `sorry`나 사용자 정의 공리에 의존하는 정리는 저장 대상에서 제외합니다. 검증은 설치된 Lean 도구체인과 VM에서 가져온 컴파일 모듈을 신뢰합니다.
- 정리와 아카이브를 기록하는 트랜잭션에서 파일 기반 SQLite의 동기화 큐도 갱신합니다. 크기 또는 시간 조건이 충족되면 워커가 전송할 정리와 아카이브 레코드를 SQLite `:memory:` 테이블에 적재하고 PostgreSQL에 배치와 진행 지점을 한 트랜잭션으로 커밋합니다. 기존 레코드도 같은 경로로 동기화되며, 워커가 재시작되거나 DB 연결이 끊기면 디스크 큐에서 미완료 배치를 다시 만들 수 있습니다.
- 같은 계정에서 Lean이 해석한 명제가 동일하면 처음 저장한 정리를 재사용합니다. 연산자 표기, 바인더 이름, 유니버스 이름이 달라도 같은 명제가 될 수 있습니다. 다른 이름은 노트북 복원용 아카이브에 등록되므로 이후 증명에서 참조할 수 있습니다. 로컬 선언에 의존하는 명제는 같은 아카이브 안에서 비교합니다.
- [정리 중복 제거 예제](examples/theorem-deduplication.lean)를 Lean 셀에서 실행하면 새 계정에는 두 정리가 저장되고 그래프에 `qnbReflAndTrue → qnbRefl` 관계가 표시됩니다.
- **정리 그래프**는 편집기에서 열거나 `/proofs` 페이지에서 볼 수 있습니다. 원형 노드의 크기는 연결 수를 나타냅니다. 그래프를 끌어 이동하고 휠이나 버튼으로 확대할 수 있습니다. **최대 노드**와 **최대 깊이**의 기본값은 30개와 3입니다. 기준 정리는 깊이 0으로 세며, 조회 한도로 관계가 생략되면 화면에 표시됩니다.
- 편집기 상단의 **터미널**을 누르면 파일을 열어 둔 채 하단 패널에서 계정 VM의 `/workspace` 셸을 사용할 수 있습니다. 패널을 닫으면 셸이 종료됩니다.
- 왼쪽 패널 위쪽 탭에서 **탐색기**(`Ctrl+Shift+E`), **검색**(`Ctrl+Shift+F`), **Git**(`Ctrl+Shift+G`)을 오갈 수 있습니다.
  - **검색**은 VM의 `/workspace`에서 파일 내용(`grep`)이나 파일 이름(`find`)을 찾습니다. 대/소문자 구분, 단어 단위, 정규식(`grep -E`), 포함할 파일(`*.py, *.lean`), 현재 폴더로 범위 좁히기를 지원하고, 결과를 누르면 그 줄의 일치하는 부분을 선택한 채 파일이 열립니다. `.git`, `node_modules`, 가상환경 폴더는 건너뛰며, 디스크에 저장된 내용을 검색하므로 아직 저장하지 않은 스테이징 편집은 포함되지 않습니다.
  - **Git**은 `/workspace`와 그 아래 복제한 저장소를 찾아 브랜치, 원격 대비 앞/뒤 커밋 수, 스테이징된 변경·변경·추적되지 않는 파일·병합 충돌을 보여 줍니다. 파일을 누르면 diff를 보고, 파일별 또는 한꺼번에 스테이징·스테이징 취소·변경 되돌리기를 할 수 있습니다. 커밋 메시지를 쓰고 `Ctrl+Enter`로 커밋하며(스테이징한 것이 없으면 모두 스테이징할지 묻습니다), 마지막 커밋 수정, 커밋 기록과 커밋별 변경 보기, 브랜치 전환·생성, 가져오기·끌어오기(`--ff-only`)·푸시(업스트림이 없으면 `origin`에 게시)를 지원합니다. 저장소가 없으면 현재 폴더에 `git init`할 수 있습니다.
  - Git 작업은 그 사용자의 터미널과 같은 HOME에서 실행되므로 커밋 작성자와 원격 저장소 인증 정보도 터미널과 같습니다. 인증 정보는 터미널에서 설정하세요. 패널은 비밀번호를 묻지 않고, 상태를 볼 때는 저장소의 훅을 실행하지 않습니다.
- IDE는 파일과 커널 요청에 하나의 WebSocket을 재사용하고 큰 파일은 조각 단위로 전송합니다. 터미널은 전용 WebSocket에서 입력과 VM의 PTY 출력을 실시간으로 주고받습니다.
- 같은 파일을 연 사용자는 각자 자기 편집 커서를 가집니다. 다른 사람의 편집 커서는 항상 그 사람의 색상으로 표시되고 커서 오른쪽 아래에 닉네임이 붙습니다. 마우스 위치는 협업 WebSocket(`/api/collab/ws`)으로 서버에 보내져 같은 워크스페이스의 다른 사용자에게 실시간으로 중계되며 저장되지 않습니다. 마우스가 파일 편집기 위에 있으면 줄과 열도 함께 보내므로 창 크기나 스크롤이 달라도 같은 코드 위에 나타납니다. 다른 사람의 마우스 커서는 **프로필 · 보안 · CLI MCP 설정 → 협업 표시**에서 끌 수 있고, 끄면 서버도 그 브라우저로 마우스 위치를 보내지 않습니다.
- 편집기가 열린 동안 VM의 현재 폴더와 열린 파일을 주기적으로 확인합니다. 터미널에서 생성하거나 삭제한 파일은 탐색기에 자동 반영됩니다. 저장하지 않은 탭에 외부 변경이 생기면 브라우저의 편집 내용을 유지하고 알림을 표시합니다.
- Markdown 셀은 문서로 표시됩니다. **편집**을 누르면 원문과 미리 보기를 함께 볼 수 있으며, **렌더링** 또는 `Shift+Enter`로 문서 보기로 돌아갑니다. 코드 셀에서 `Shift+Enter`는 선택한 Lean 4 또는 Python 커널로 실행합니다. 셀 유형을 바꾸거나, 선택한 셀 아래에 새 셀을 삽입할 수 있습니다.
- Neo4j에는 SQLite에 기록된 기존 정리 참조와 새로 검증한 정리에서 Lean이 수집한 표준 공리 의존성을 반영합니다. 이전에 기록하지 않은 공리 의존성은 해당 노트북을 다시 실행하면 수집됩니다. [Neo4j Query API](https://neo4j.com/docs/query-api/current/query/)

## 저장된 Lean 선언 재사용

Lean이 셀에서 해석할 수 없는 이름을 보고하면 현재 계정의 SQLite 저장 기록을 조회합니다. 정리와 보조 정리는 처음 검증할 때 Lean이 확정한 명제를 저장합니다. 동일한 전체 이름으로 여러 기록이 있으면 최근 저장본을 사용합니다.

다른 셀이나 노트북에서 `identity`를 사용하면 QNB는 저장된 원본을 다시 검사하고, 증명항을 가진 정리로 현재 Lean 환경에 추가합니다. `def`·`abbrev`·`opaque` 같은 정의도 본문과 함께 복원합니다. Lean이 확인할 수 없고 계정 DB에도 없는 이름은 Lean 오류로 반환됩니다. 셀은 기본적으로 `autoImplicit`을 끄므로 변수는 바인더나 `variable`로 명시하세요. 그래프 간선은 기존에 저장된 정리 기록을 가리킵니다.

커널이 확정한 명제가 들어 있지 않은 이전 기록은 원본 노트북을 한 번 실행해 갱신할 수 있습니다. 가져온 Lean 모듈은 실행 VM에서 사용할 수 있어야 합니다.

## 범주형 데이터베이스

`.cat` 파일과 Category Theory 셀에서 [범주형 데이터베이스](https://arxiv.org/abs/1009.1166)를 선언할 수 있습니다. 스키마는 유한 표시 범주이고, 인스턴스는 스키마에서 `Set`으로 가는 함자입니다. 실제 테이블은 QNB의 SQLite나 증명 기록용 PostgreSQL이 아니라 `QNB_CATDB_DSN`으로 지정한 전용 PostgreSQL(Compose의 `catdb` 서비스)에서 생성·관리됩니다. [예제](examples/categorical-database.cat)

```text
database hr                                   -- 저장할 데이터베이스 지정
schema Emp
  entity Employee, Department                 -- 대상 = 테이블
  fk manager : Employee -> Employee           -- 사상 = 외래 키
  fk worksIn : Employee -> Department
  attr name : Employee -> String              -- String · Int · Float · Bool
  eq bossDept : worksIn ∘ manager = worksIn   -- 경로 등식(가환 조건)
instance I : Emp in hr
  Department math { }
  Employee noether { name = "Emmy Noether", manager = noether, worksIn = math }
```

- 블록 본문은 머리 줄보다 들여씁니다. 경로는 범주론 문법과 같이 `g ∘ f`(f 다음 g)와 `id(A)`로 씁니다.
- 인스턴스는 모든 외래 키가 존재하는 행을 가리키는지, 속성 타입이 맞는지, 모든 행이 경로 등식을 만족하는지 검사합니다. 실패하면 해당 행 줄에 오류를 표시합니다.
- 스키마는 범주로 등록되어 도식에 표시되며, 경로 등식은 `rw [Emp.bossDept]`처럼 증명에 쓸 수 있습니다.
- `mapping F : S -> T` 본문에 `entity A -> X`, `fk f -> 경로`, `attr a -> 경로`를 씁니다. 이름과 타입이 같은 항목은 생략할 수 있습니다. 수반 삼중쌍 $\Sigma_F \dashv \Delta_F \dashv \Pi_F$ 에 따라 `delta F I`는 Δ(당김 · 투영), `sigma F I`는 Σ(왼쪽 칸 확장 · Chase), `pi F I`는 Π(오른쪽 칸 확장 · 곱 및 동등 조인)를 계산합니다. Σ와 Π의 표현 가능 대상 체이스가 5000개 원소 안에서 닫히지 않으면 거부합니다.
- 중첩 식 `sigma G (delta F I)` 또는 일급 문장 `migrate hr.I [to hr.J] using sigma G ∘ delta F [in hr]`로 스팬 합성 이주와 제자리 스키마 진화를 실행할 수 있습니다.
- 범주론 시각화 패널의 **✎ 2D 편집** 모드에서 마우스(대상/프레임 드래그, 연결 포트 드래그로 외래 키·함자 매핑 생성, 더블클릭 인라인 편집·추가, 휠 확대/축소)와 키보드(`V` 선택, `S` 스키마, `E` 대상, `F` 외래키, `A` 속성, `Q` 경로 등식 조립, `M` 매핑, `Tab` 순회, 방향키 이동, `Enter` 편집, `Del` 삭제)로 스키마와 함자를 시각적으로 편집하며 `.cat` 코드와 양방향 동기화합니다.
- `instance J : S from hr.I`는 저장된 인스턴스를 불러오며, 저장된 스키마와 선언한 스키마가 다르면 거부합니다. `drop I from hr`는 저장된 테이블을 삭제합니다.

`in <데이터베이스>` 인스턴스는 파일 전체의 검증과 증명이 통과한 경우에만 반영하며, 한 실행의 모든 저장·삭제를 하나의 트랜잭션으로 커밋합니다. 계정과 데이터베이스마다 PostgreSQL 스키마 `qnb_<계정 ID>_<이름>`을 만들고, 인스턴스 `I`의 entity마다 `"I.<Entity>"` 테이블을 둡니다. `id`가 기본 키이고 외래 키 열은 대상 테이블을 참조하는 지연 제약이며 속성은 타입 열입니다. `"I$violations"` 뷰는 경로 등식을 어기는 행을 DB 안에서 다시 계산하므로 외부에서 테이블을 수정한 뒤에도 확인할 수 있습니다. `_qnb_instances` 카탈로그에 스키마 정의와 행 수가 기록되며, `migrate` 및 API 마이그레이션 이력은 `_qnb_migrations` 카탈로그에 함께 기록됩니다. 같은 인스턴스를 다시 저장하면 테이블을 새로 만듭니다.

범주론 시각화의 **저장소 보기**, **⇄ 마이그레이션 스튜디오**, 그리고 아래 API로 저장된 인스턴스와 마이그레이션 이력을 조회·검사·Dry-Run 검증·적용·삭제할 수 있습니다. 반영과 삭제는 워크스페이스 소유자만 할 수 있습니다.

| API | 용도 |
| --- | --- |
| `GET /api/catdb` | 데이터베이스와 인스턴스, 테이블별 행 수 및 최근 마이그레이션 이력 |
| `GET /api/catdb/rows?database=&instance=&entity=&offset=&limit=` | 테이블 행 조회(최대 500행) |
| `GET /api/catdb/check?database=&instance=` | DB 안에서 경로 등식 재검사 |
| `POST /api/catdb/migrate` `{source, sourceDatabase?, sourceInstance, targetDatabase?, targetInstance?, steps, dryRun}` | $\Delta/\Sigma/\Pi$ 및 합성 마이그레이션 Dry-Run 검증(단위 $\eta$/쌍대단위 $\varepsilon$ 진단) 또는 PostgreSQL 반영 |
| `GET /api/catdb/migrations?database=&limit=` | `_qnb_migrations` 마이그레이션 이력 조회 |
| `POST /api/catdb/drop` `{database, instance}` | 인스턴스 테이블 삭제 |

`QNB_PERSISTENCE=mysql`이면 계정과 데이터베이스마다 MySQL 데이터베이스 `qnb_<계정 ID>_<이름>`을 만듭니다(`qnb/catdb_mysql.py`, 구조와 SQL은 [docs/database.md](docs/database.md)). 다른 PostgreSQL을 쓰려면 `QNB_CATDB_DSN`에 libpq 연결 문자열을 지정합니다. 비워 두면 선언과 검사는 동작하지만 `in`·`from`·`drop` 문장은 오류가 됩니다.

## 범주론 기반 멀티-에이전트 오케스트레이션 (Google Gemini API)

Traced Symmetric Monoidal Wiring Diagram / Agentic Operad 기반의 멀티-에이전트 파이프라인을 `/api/agents/*` API와 MCP 도구 `qnb_compile_agent_workflow`로 정적 검증·실행할 수 있습니다 (`qnb/catagents.py`). IDE 오른쪽 패널의 편집 화면은 제거되었습니다.

- **범주론적 조합자**: `Compose`($g \circ f$), `Parallel`($f \otimes g$, `ThreadPoolExecutor` 병렬 실행), `Coproduct`($[f_1, \dots, f_k]$ 조건 분기), `Pullback`($f \times_H g$ 파이버 합의 게이트 및 중재자), `Trace`($\mathrm{Tr}^U$ 유한 피드백 루프), `Lens`(Get-Put / Put-Get / Put-Put 법칙을 정적 검증하는 상태 투영).
- **Polynomial 도구 ($\mathbf{Poly}$) 및 형식 검증기**: Google 공식 `google-genai` SDK를 사용하며, Gemini API의 도구 호출과 JSON Schema 구조화 출력(`response_json_schema`)을 2단계(Phase 1 도구 루프 → Phase 2 공역 JSON 투영)로 안전하게 결합합니다. QNB의 `.cat` 검증기(`cat_verify`), CatDB 조회(`catdb_inspect` / `catdb_migrate_preview`), Z3 분기 분석(`z3_analyze`), 워크스페이스 읽기(`workspace_read`)를 도구 또는 결정론적 게이트로 연결할 수 있습니다.
- **API 키 & 모델 설정**: `POST /api/agents/config`에 계정별 Gemini API 키를 암호화 저장하거나 환경변수(`GEMINI_API_KEY` / `GOOGLE_API_KEY`)를 사용하며, 키 없이도 Dry-Run 시뮬레이션으로 피드백 루프와 배선 동작을 테스트할 수 있습니다.

## MCP 연결 (Codex · Claude Code 등 CLI 에이전트)

QNB MCP 서버는 백엔드 안에서 항상 실행되며 `https://qnb.p-e.kr/mcp`(Streamable HTTP)로 접속합니다. 예전 클라이언트는 `https://qnb.p-e.kr/mcp/sse`(HTTP+SSE)를 씁니다. 에이전트는 이 서버로 워크스페이스 파일을 읽고 쓰고, 사용자가 보고 있는 편집기 상태를 읽고, 증명·검증 도구를 부릅니다.

### MCP 토큰

CLI는 브라우저 로그인을 쓸 수 없어서, 계정마다 발급한 **MCP 토큰**을 `Authorization: Bearer <토큰>` 헤더로 보냅니다.

- 로그인한 뒤 오른쪽 위 계정 버튼 → **MCP** 항목에서 이름을 적고 **토큰 발급**을 누릅니다. 원문(`qnb_mcp_…`)은 이때 한 번만 보이고, 서버에는 해시만 저장됩니다.
- 토큰은 발급한 계정의 권한을 그대로 가지며 만료되지 않습니다. 비밀번호처럼 다루고, 노출되면 같은 목록에서 삭제하세요. 목록에서 토큰마다 마지막 사용 시각을 볼 수 있습니다.
- 다른 사람이 공유한 워크스페이스에 접속하려면 헤더 `X-QNB-Workspace-Owner: <소유자 ID>`를 추가합니다.

### 자동 등록

계정 → **MCP**의 **자동 등록**에서 토큰을 복사하지 않고 바로 등록할 수 있습니다. 각 도구가 공식으로 제공하는 방법만 쓰며, 도구나 스크립트가 등록 전에 확인을 받습니다. 등록할 때마다 새 MCP 토큰이 발급되고 목록에서 언제든 삭제할 수 있습니다.

- **VS Code에 설치 / Cursor에 설치**: 편집기의 MCP 설치 링크(`vscode:mcp/install`, `cursor://anysphere.cursor-deeplink/mcp/install`)를 엽니다. 편집기가 서버 정보를 보여 주고 설치 여부를 묻습니다.
- **터미널 한 줄로 등록** (macOS · Linux · WSL): 10분 동안 한 번만 쓸 수 있는 등록 코드가 들어간 명령이 나옵니다.

  ```bash
  curl -fsSL https://qnb.p-e.kr/mcp-install.sh | sh -s -- ABCD-EFGH
  ```

  스크립트는 설치된 Claude Code · Codex CLI · Gemini CLI · VS Code를 찾아 무엇을 할지 보여 주고, 확인을 받은 뒤 코드를 새 토큰으로 바꿔 각 도구의 `mcp add` 명령(VS Code는 `code --add-mcp`)으로 등록합니다. 명령줄에는 코드만 들어가므로 셸 기록에 토큰이 남지 않습니다. Codex는 `codex mcp add`로 서버를 추가한 뒤 `~/.codex/config.toml`(`CODEX_HOME`을 쓰면 그 아래)의 해당 서버 항목에 `Authorization` 헤더를 넣고 파일 권한을 600으로 바꿉니다. 그래서 환경변수 없이도 터미널, IDE 확장, 데스크톱 앱 어디서 Codex를 시작하든 토큰이 전달됩니다. 잘못된 코드는 접속 주소마다 10분에 10번까지만 시도할 수 있습니다.

### Codex

아래 예시는 Codex CLI 0.173.0에서 확인했습니다. 가장 쉬운 방법은 위 [자동 등록](#자동-등록)의 터미널 한 줄 명령입니다. 직접 등록할 때는 둘 중 하나를 고르세요.

**방법 A. 설정 파일에 헤더로 저장 (권장, 자동 등록과 같은 방식)**

`codex mcp add`에는 헤더 옵션이 없으므로 서버를 추가한 뒤 `~/.codex/config.toml`에 `http_headers` 표를 덧붙입니다.

```bash
codex mcp add qnb --url https://qnb.p-e.kr/mcp
cat >> ~/.codex/config.toml <<'EOF'

[mcp_servers.qnb.http_headers]
Authorization = "Bearer qnb_mcp_…"
EOF
chmod 600 ~/.codex/config.toml
```

**방법 B. 환경변수로 전달**

토큰 원문이 설정 파일에 남지 않는 대신, Codex를 시작하는 **모든** 환경에 변수가 있어야 합니다. 변수가 없으면 Codex는 오류 없이 토큰 없이 접속하므로 QNB 도구가 보이지 않습니다. IDE 확장이나 데스크톱 앱처럼 `~/.bashrc`를 읽지 않는 곳에서 시작하면 이렇게 되기 쉽습니다.

```bash
echo 'export QNB_MCP_TOKEN="qnb_mcp_…"' >> ~/.bashrc   # zsh는 ~/.zshrc
source ~/.bashrc
codex mcp add qnb --url https://qnb.p-e.kr/mcp --bearer-token-env-var QNB_MCP_TOKEN
```

**확인**

```bash
codex mcp list
# Name  Url                     Bearer Token Env Var  Status   Auth
# qnb   https://qnb.p-e.kr/mcp  -                     enabled  Bearer token
codex mcp get qnb      # 방법 A: http_headers: Authorization=*****
```

**다른 사람이 공유한 워크스페이스에 접속할 때**

같은 헤더 표에 소유자 ID를 추가합니다.

```toml
[mcp_servers.qnb.http_headers]
Authorization = "Bearer qnb_mcp_…"
X-QNB-Workspace-Owner = "<소유자 ID>"
```

**사용 예**

```bash
codex "qnb_editor_context로 내가 IDE에서 보고 있는 파일과 선택한 코드를 읽고 설명해 줘"
codex "qnb_list_files로 워크스페이스 루트를 보여 주고, /main.py를 qnb_read_staged_file로 읽어 줘"
```

**제거**

```bash
codex mcp remove qnb   # 헤더 표도 함께 지워집니다
```

이전 버전의 Codex는 원격 HTTP 서버를 지원하지 않거나, 설정 맨 위에 `experimental_use_rmcp_client = true`가 필요할 수 있습니다. 예전 자동 등록 스크립트가 셸 설정에 넣은 `QNB_MCP_TOKEN` 줄과 `~/.config/qnb/mcp-token`은 더 이상 필요 없으니 지워도 됩니다.

### Claude Code

```bash
claude mcp add --transport http qnb https://qnb.p-e.kr/mcp --header "Authorization: Bearer qnb_mcp_…"
```

### 연결 확인과 문제 해결

- `curl https://qnb.p-e.kr/mcp/health`로 서버 상태를 봅니다. 401이 나오면 토큰이 없거나 틀린 것입니다. Codex에서 QNB 도구가 보이지 않으면 `codex mcp get qnb`에 `http_headers: Authorization=*****`가 있는지 보고, 방법 B를 쓴다면 Codex를 시작한 환경에 `QNB_MCP_TOKEN`이 있는지 확인하세요.
- 서버는 `initialize` 응답의 `instructions`로 사용 규칙을 알려 주고, 도구 설명에도 같은 규칙을 넣습니다.

### 사용자 IDE 따라가기: 이벤트 · 편집기 상태 · 화면 캡처

IDE 탭마다 백엔드와 **암호화된 전용 WebSocket**(`/api/agentlink/ws`, 프로토콜 `qnb-agentlink/1`)을 하나씩 엽니다. 이 연결로 파일 열기·닫기·탭 전환, 커서 이동, 드래그 선택, 스크롤, 창 포커스 이벤트와 편집기 상태가 실시간으로 올라옵니다. 백엔드는 이를 계정별로 모아 두고 MCP 도구가 응답할 때 사용합니다. 다른 계정에는 보이지 않습니다.

| 도구 | 반환 |
| --- | --- |
| `qnb_editor_context` | 지금 보고 있는 파일, 커서와 그 줄, 선택 영역과 텍스트, 화면에 보이는 코드, 열린 파일, 연결된 탭(`link.tabs`) |
| `qnb_editor_wait_for_change` | 편집기 상태가 바뀔 때까지 대기(최대 30초) |
| `qnb_editor_events` | `since_seq` 이후 이벤트(`file_open` · `file_close` · `file_focus` · `cursor` · `selection` · `scroll` · `window_focus` · `window_blur` · `visibility` · `view` · `link_open` · `link_close` · `capture_*`). `kinds` · `path` · `session_id`로 거르고, `wait_seconds`를 주면 롱 폴링 |
| `qnb_capture_screen` | 브라우저에 지금 화면을 캡처하라고 요청하고 결과를 MCP 이미지로 반환(`format` jpeg/png/webp, `max_width`) |

화면 캡처는 사용자 허락이 필요합니다. 기본값은 **물어보기**입니다. 요청이 오면 화면 오른쪽 아래에 *이번만 허용 / 항상 허용 / 거부* 알림이 뜨고 25초 안에 답하지 않으면 거부로 처리합니다. 캡처한 뒤에는 "에이전트가 화면을 캡처했습니다"가 잠깐 표시됩니다. 허용 방식은 오른쪽 아래 🔒 표시를 눌러 바꿉니다. 알림과 🔒 표시는 캡처에 찍히지 않습니다. 캡처 이미지는 2 MiB 안에 들어가도록 브라우저가 화질과 크기를 줄입니다.

**암호화**: 브라우저는 로그인 쿠키로 `POST /api/agentlink/ticket`을 호출해 60초짜리 1회용 티켓과 32바이트 비밀값을 받습니다. 티켓은 계정, 워크스페이스, 로그인 세션에 묶이며 MCP 토큰으로는 받을 수 없습니다. 이어서 ECDH P-256 임시 키를 교환하고, HKDF-SHA256(salt = 티켓 비밀값, info = 핸드셰이크 기록 해시)로 방향별 AES-256-GCM 키를 만듭니다. 이후 모든 프레임은 `순번 8바이트 ‖ 암호문+태그` 형식의 바이너리이며, 순번이 정확히 다음 번호가 아니거나 인증에 실패하면 연결을 끊습니다. 재전송, 순서 뒤바뀜, 반사, 변조가 모두 이 단계에서 막힙니다. 운영 환경에서는 이 위에 nginx의 TLS(`wss://`)가 한 겹 더 있습니다.

## 코드 의존성 그래프

상단의 **코드 의존성** 또는 탐색기 하단의 **코드 의존성 그래프**를 누르면 VM 워크스페이스의 Python(`.py`), C++(`.c`, `.cc`, `.cpp`, `.cxx`, `.h`, `.hpp` 등), Java(`.java`) 소스를 분석해 다음 관계를 그래프로 표시합니다. 분석 경로에 폴더나 파일 하나를 지정할 수 있으며 기본값은 현재 탐색기 폴더입니다.

| 노드 | 의미 |
| --- | --- |
| 파일 (사각형) | 소스 파일 |
| 클래스 (마름모) | Python 클래스, C++ `class`/`struct`/`enum`, Java 클래스·인터페이스·열거형·레코드 |
| 함수 (원) | 함수, 메서드, 생성자 |
| 변수 (작은 원) | 모듈/네임스페이스 전역 변수, 클래스 필드, `self.x` 인스턴스 속성, 열거형 상수 |

간선은 `import`(Python `import`, C++ `#include`, Java `import`와 같은 패키지), 호출, 읽기, 쓰기, 상속, 포함/선언을 구분합니다. Python은 표준 `ast` 모듈로 분석하고 지역 변수가 전역 이름을 가리는 경우를 고려합니다. C++과 Java는 주석과 문자열을 제거한 뒤 중괄호 구조와 토큰 패턴으로 선언과 참조를 추정하므로, 매크로나 템플릿 메타프로그래밍, 타입 추론이 필요한 `obj.method()` 호출은 일부 놓칠 수 있습니다. 같은 이름의 메서드가 프로젝트에 하나뿐이면 수신 객체의 타입을 모르더라도 연결합니다. C++ 헤더의 선언과 소스의 정의는 하나의 노드로 합쳐집니다.

언어·노드·관계 필터와 **선택 노드 주변만** 보기로 큰 그래프를 좁힐 수 있고, 노드를 선택하면 들어오고 나가는 의존 관계를 확인하고 정의 위치의 파일을 바로 열 수 있습니다. 한 번에 최대 400개 파일, 4 MiB까지 분석하며 `.git`, `node_modules`, `__pycache__`, `build`, `target` 같은 폴더와 숨김 폴더는 건너뜁니다.

## 에이전트 작업 검토

시각화 패널의 **명령 센터**에서 기존 파일 경로와 요구사항을 등록합니다. 등록 시점의 파일이 비교 기준입니다. 증명이 필요한 경우 Lean 파일과 정리 이름을 함께 지정합니다.

1. 같은 계정·워크스페이스에 연결된 CLI 에이전트가 `qnb_review_claim`을 호출해 작업을 가져옵니다. 처리 한도는 기본 2이며 작업 중·검토 대기 항목마다 1, 학습 중인 검토에는 2를 계산합니다. 15분 동안 갱신하지 않은 배정은 다음 요청에서 다시 배정할 수 있습니다.
2. 에이전트가 작업 파일과 필요한 증명을 수정하고 `qnb_review_submit {id}`를 호출합니다. 서버는 지정된 정리의 Lean 검사 결과를 기록하고 기준본과 제출 파일의 차이를 계산합니다. 이 검사는 지정된 수학 정리를 대상으로 하며, 코드와 정리의 대응은 검토자가 확인합니다.
3. **새로 고침**을 누르면 위험 신호가 많은 검토가 먼저 표시됩니다. Python은 구문 트리와 반환식·호출·조건식·예외 변경을 비교합니다. 지원 언어는 함수 시그니처와 본문 변경도 표시하며 모든 파일에서 줄 단위 Diff를 볼 수 있습니다. **현재 파일 실행·시각화**는 IDE의 코드 실행기나 좌표계로 연결됩니다.
4. 검토자는 **더 학습하기** 또는 **이해함**을 직접 기록합니다. 필요하면 사유와 함께 재작업을 요청합니다. 승인은 제출본과 지정 증명이 그대로이고, 지정한 정리가 통과했으며, 이해를 확인한 경우에 가능합니다. 승인 대상은 파일 스냅샷입니다. 수정 사항은 이미 워크스페이스에 있고 배포는 별도입니다.

명령 센터의 **요구사항으로 단계 초안 만들기**는 현재 동작 확인, 요구사항의 각 줄, 결과 검증을 편집 가능한 단계로 만듭니다. CLI는 배정 응답의 단계 순서대로 `qnb_review_step {id, position, result}`를 호출합니다. 단계별 결과는 작업 카드에 표시되고 재작업 시 다시 진행합니다.

**검증 결과와 변경 보기**는 등록 시점과 제출 시점의 파일을 나란히 보여 줍니다. **현재 폴더의 Git 변경 트리**는 탐색기 폴더 아래의 수정·삭제·추가 등 Git 변경을 경로별로 표시합니다. 실행 기록의 이전·다음 버튼으로 코드 상태나 Lean 목표를 되짚을 수 있고, **튜토리얼**에서는 실습과 퀴즈로 개념을 확인할 수 있습니다.

## Lean 함수 검증

시각화 패널의 **함수 검증** 탭에서 함수 하나를 Lean 정리 하나와 연결하면 서버가 Lean으로 검사하고, 정리가 `sorry`나 허용되지 않은 공리 없이 통과하면 편집기의 함수 정의 바로 위에 초록색 ✓가 표시됩니다. 함수와 정리는 1대1로만 연결되며, 함수나 Lean 파일이 바뀌면 다시 검사해야 체크가 돌아옵니다. MCP 에이전트도 `qnb_verify_function` · `qnb_function_verifications`로 같은 작업을 할 수 있고, `qnb_editor_context`나 `qnb://editor/context` 리소스로 사용자가 보고 있는 파일 · 커서 · 선택 영역을 실시간으로 읽습니다.

예제를 VM 워크스페이스에 복사해 열어 보세요.

| 예제 | 내용 |
| --- | --- |
| [examples/verification/arith.py](examples/verification/arith.py) + [Arith.lean](examples/verification/Arith.lean) | `clamp` · `abs_diff` · `max3` · `sum_to`(반복문 불변식) · `gcd`(유클리드 반복문 = `Nat.gcd`)와 짝을 이루는 정리 |
| [examples/verification/bounds.rs](examples/verification/bounds.rs) + [RustSpecs.lean](examples/verification/RustSpecs.lean) | overflow 없는 Rust 함수를 Int/Nat으로 모델링한 정리 (Python 쪽과 다른 정리 → 1대1) |
| [examples/verification/Failing.lean](examples/verification/Failing.lean) | `sorry` 때문에 검증이 실패하는 예와 고친 증명 |

Lean 예제는 코어 Lean 4(Mathlib 없음)로 증명했고, `QNB_TEST_LEAN`을 지정하면 같은 테스트가 Lean으로 컴파일합니다.

## 검사

```bash
python3 -m unittest discover -s tests -v
QNB_TEST_CATDB_DSN="host=127.0.0.1 port=5432 dbname=qnb_catalog user=qnb_catalog" \
  python3 -m unittest tests.test_catdb -v
QNB_TEST_LEAN=/usr/local/lib/agora-hypervisor/guest/proof-tools/lean/bin/lean \
  python3 -m unittest discover -s tests -v
node --check qnb/static/app.js
docker compose config --quiet
```

구현은 `hypervisor-for-agora/runtime`의 관리자·워크스페이스·노트북 프로토콜과 IRADE의 증명 기록 흐름을 참고합니다.
