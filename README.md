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
| `QNB_FLUSH_INTERVAL` | 메모리 DB의 변경을 PostgreSQL에 쓰는 간격(초). 기본값 0.5 |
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
- IDE는 파일과 커널 요청에 하나의 WebSocket을 재사용하고 큰 파일은 조각 단위로 전송합니다. 터미널은 전용 WebSocket에서 입력과 VM의 PTY 출력을 실시간으로 주고받습니다.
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

다른 PostgreSQL을 쓰려면 `QNB_CATDB_DSN`에 libpq 연결 문자열을 지정합니다. 비워 두면 선언과 검사는 동작하지만 `in`·`from`·`drop` 문장은 오류가 됩니다.

## MCP 연결 (Codex · Claude Code 등 CLI 에이전트)

QNB MCP 서버는 백엔드 안에서 항상 실행되며 `https://qnb.p-e.kr/mcp`(Streamable HTTP)로 접속합니다. 예전 클라이언트는 `https://qnb.p-e.kr/mcp/sse`(HTTP+SSE)를 씁니다. 에이전트는 이 서버로 워크스페이스 파일을 읽고 쓰고, 사용자가 보고 있는 편집기 상태를 읽고, 증명·검증·오케스트레이션 도구를 부릅니다.

### MCP 토큰

CLI는 브라우저 로그인을 쓸 수 없어서, 계정마다 발급한 **MCP 토큰**을 `Authorization: Bearer <토큰>` 헤더로 보냅니다.

- 로그인한 뒤 오른쪽 위 계정 버튼 → **MCP** 항목에서 이름을 적고 **토큰 발급**을 누릅니다. 원문(`qnb_mcp_…`)은 이때 한 번만 보이고, 서버에는 해시만 저장됩니다.
- 토큰은 발급한 계정의 권한을 그대로 가지며 만료되지 않습니다. 비밀번호처럼 다루고, 노출되면 같은 목록에서 삭제하세요. 목록에서 토큰마다 마지막 사용 시각을 볼 수 있습니다.
- 다른 사람이 공유한 워크스페이스에 접속하려면 헤더 `X-QNB-Workspace-Owner: <소유자 ID>`를 추가합니다.

### Codex

```bash
export QNB_MCP_TOKEN="qnb_mcp_…"        # 셸 설정 파일에 넣어 두세요
codex mcp add qnb --url https://qnb.p-e.kr/mcp --bearer-token-env-var QNB_MCP_TOKEN
codex mcp list
```

`~/.codex/config.toml`에 직접 적어도 됩니다.

```toml
[mcp_servers.qnb]
url = "https://qnb.p-e.kr/mcp"
bearer_token_env_var = "QNB_MCP_TOKEN"
# http_headers = { "X-QNB-Workspace-Owner" = "<소유자 ID>" }
```

이전 버전의 Codex는 원격 HTTP 서버를 지원하지 않거나, 맨 위에 `experimental_use_rmcp_client = true`가 필요할 수 있습니다.

### Claude Code

```bash
claude mcp add --transport http qnb https://qnb.p-e.kr/mcp --header "Authorization: Bearer qnb_mcp_…"
```

### 연결 확인과 문제 해결

- `curl https://qnb.p-e.kr/mcp/health`로 서버 상태를 봅니다. 401이 나오면 토큰이 없거나 틀린 것입니다. 에이전트를 실행한 셸에 `QNB_MCP_TOKEN`이 있는지 확인하세요.
- 서버는 `initialize` 응답의 `instructions`로 사용 규칙을 알려 주고, 도구 설명에도 같은 규칙을 넣습니다.
- 도구 목록이 바뀌면 `notifications/tools/list_changed`를 보냅니다. 이 알림을 반영하지 않는 클라이언트는 시작할 때의 목록만 계속 씁니다. 그래서 그 뒤에 만들거나 고친 오케스트레이션의 `orch_…` 도구는 보이지 않거나 옛 계획을 따를 수 있습니다. 그럴 때는 항상 있는 `qnb_orchestration_run {path, orchestration, flow}`을 쓰거나 에이전트를 다시 시작하세요.

## 에이전트 오케스트레이션 (`.orch`)

`.orch` 파일은 노드와 연결로 이루어진 오케스트레이션 그래프입니다. 일반적인 오케스트레이터와 반대로 QNB는 모델 API를 전혀 부르지 않습니다. 플로를 MCP 도구로 부른 **CLI 에이전트가 그래프를 참조해 계획대로 수행**하고, 서버는 결정적인 노드만 처리하면서 다음 할 일을 알려 줍니다.

```
# 고객 문의 처리 (examples/orchestration/support.orch)
orchestration Support
  cache tone = "답은 존댓말로, 세 문장 이내로 쓴다"
  input ticket : text
  route triage = "문의가 버그 신고인지 기능 제안인지 고른다" -> bug, idea
  prompt diagnose = "버그의 원인 후보를 근거와 함께 정리한다"
  web research = "비슷한 기능을 제공하는 사례를 찾아 요약한다"
  database log = "제안을 suggestions 테이블(id, body, created_at)에 저장한다"
  prompt pitch = "사례와 저장 결과를 바탕으로 답변을 쓴다"
  function sign = python agents/support.py:sign
  output show : markdown
  group Careful { diagnose, pitch } = "확실하지 않은 내용은 추측이라고 밝힌다"

  flow handle
    ticket -> triage
    triage.bug -> diagnose -> sign
    triage.idea -> research, log
    research, log -> pitch -> sign
    sign -> show
```

- 한 파일에 `orchestration` 블록을 여러 개 둘 수 있고, `#`은 주석입니다.
- `flow 이름` 아래에 더 들여 써서 연결을 적습니다. `a -> b -> c`는 차례로 잇고, `a -> b, c`는 갈라지며, `a, b -> c`는 모입니다. route·mux의 출구는 `triage.bug`처럼 씁니다.
- 노드는 들어오는 연결이 모두 정해진 뒤에 실행됩니다. 들어온 값이 하나면 그 값을, 여럿이면 `{보낸 노드: 값}`을 받습니다. route·mux가 고르지 않은 출구 뒤의 노드는 다른 입력(예: 기본값이 있는 입력 노드)이 함께 들어와도 건너뜁니다. 여러 갈래가 다시 모이는 노드는 살아 있는 갈래가 하나라도 있으면 실행됩니다. 순환과 입력 노드로 들어가는 연결은 거부됩니다.
- 들어오는 연결이 없는 입력 외 노드는 도구 인자 `input`을 받습니다. 플로의 결과는 끝 노드의 값입니다(끝이 여럿이면 `{노드: 값}`).

| 노드 | 형태 | 수행 |
| --- | --- | --- |
| `prompt` | `prompt p = "지시"` | ★ 에이전트 |
| `route` | `route r = "지시" -> a, b` 또는 `route r = python 파일.py:함수 -> a, b` | 지시문이면 ★ 에이전트가 출구를 고르고, 함수면 반환값(출구 이름 또는 `{port, value}`)으로 서버가 고릅니다 |
| `mux` | `mux m = "지시" -> a, b` | ★ 에이전트. 모든 입력을 기다린 뒤 출구 하나를 고릅니다 |
| `database` | `database d = "지시"` | ★ 에이전트가 SQL을 써서 제출하면 서버가 오케스트레이션 전용 DB에서 실행합니다 |
| `web` | `web w = "지시"` | ★ 에이전트가 웹을 탐색해 결과를 제출합니다 |
| `function` | `function f = python 파일.py:함수` | 서버가 워크스페이스 VM에서 실행합니다(입출력은 JSON). 각 함수는 MCP 도구 `orch_<오케스트레이션>_<함수>`로도 노출됩니다 |
| `tool` | `tool t = qnb_list_files(path = input)` | 서버가 QNB MCP 도구를 호출합니다 (`qnb_editor_wait_for_change`은 제외) |
| `input` | `input x : text \| image \| audio \| pdf \| csv \| file \| json [= file "경로" \| JSON]` | 기본값이 없으면 도구 인자 `inputs.x`로 받습니다. 파일은 MCP 콘텐츠(이미지·오디오·리소스)로 에이전트에게 첨부됩니다 |
| `output` | `output y : markdown \| text \| json \| image \| …` | 지나가는 값을 `display`에 담아 에이전트가 사용자에게 보여 줍니다 |
| `group` | `group G { 노드, … } [= "프리 프롬프트"]` | 안의 ★ 노드는 지시 앞에 프리 프롬프트를 받습니다. 비워 두면 시각화용 묶음입니다 |
| `cache` | `cache c = "텍스트" \| file "경로"` | MCP 세션마다 첫 단계에 한 번만 전달되고 세션이 끝나면 잊힙니다. 도구 인자 `cache_prompt`로 일회용 프롬프트를 줄 수도 있습니다 |

`function`·`tool` 노드와 `route`의 함수는 **플로를 부른 사용자의 권한**으로 실행됩니다.

### CLI에서 쓰기: 플로 = MCP 도구 = 실행 계획

올바른 블록의 플로는 모두 QNB MCP 서버의 도구 `orch_<오케스트레이션>_<플로>`가 됩니다(위 예제는 `orch_Support_handle`). 항상 있는 `qnb_orchestration_run {path, orchestration, flow, inputs}`으로도 같은 플로를 실행할 수 있습니다. `path`를 주면 그 파일의 지금 내용을 먼저 등록합니다.

에이전트에게는 "`/examples/orchestration/support.orch`의 Support 오케스트레이션을 handle 플로로, ticket은 '앱이 멈춰요'로 실행해줘"처럼 요청하면 됩니다.

1. 도구 설명이 곧 계획입니다. 노드를 실행 단계 순서로 적고, 같은 단계 번호는 병렬로 수행할 수 있으며, route 출구마다 이어지는 노드가 적혀 있습니다. `mode: "plan"`으로 부르면 실행하지 않고 계획과 지시·프리 프롬프트만 돌려줍니다.
2. 도구를 부르면 서버가 그래프를 따라가다 ★ 노드에서 멈추고 `status: "waiting"`과 할 일(`steps`)을 돌려줍니다. 병렬 갈래의 노드는 한꺼번에 받습니다.
3. 에이전트는 각 단계를 수행하고 `qnb_orchestration_step {run_id, results}`로 결과를 제출합니다. 각 step에는 바로 채워 보낼 `example`이 있고, 응답의 `next`에 다음 호출이 run_id까지 채워져 나옵니다. 서버는 다음 대기 지점이나 끝(`status: "done"`)까지 진행합니다.
4. 끝나면 에이전트가 `display`(출력 노드)를 사용자에게 보여 주고, `output`이 최종 결과입니다.

자주 틀리는 형식은 서버가 받아 줍니다. 출구를 `output`에 넣은 `{node, output: "bug"}`, 목록 대신 객체 하나, `{노드: 결과}` 꼴이 그렇습니다. 결과 하나라도 형식이 틀리면 아무것도 반영하지 않고, 기다리는 단계와 보낼 형식을 오류로 알려 줍니다. 실행 중의 function 노드는 서버가 실행하므로 에이전트가 `orch_…_<함수>` 도구를 따로 부를 필요는 없습니다. 실행 기록은 6시간 동안 서버 메모리에만 남습니다.

편집기에서 `.orch` 파일을 고치면 잠시 뒤(또는 ▶ 실행 시) 도구 목록이 갱신되고, 연결된 클라이언트에 `notifications/tools/list_changed`가 갑니다. 오류가 있는 블록은 마지막으로 올바르던 버전이 도구로 남습니다.

**데이터베이스 노드의 전용 DB**는 Compose 서비스 `orchdb`입니다. PostgreSQL 16을 소켓으로만 연결하며 네트워크는 없습니다(`QNB_ORCHDB_DSN`).

- 오케스트레이션마다 스키마 `o<소유자>_<이름>`이 생기고, 그 스키마는 워크스페이스 전용 로그인 역할 `qnb_orch_w<소유자>`가 소유합니다.
- 에이전트가 제출한 SQL은 관리자 권한이 아니라 이 역할로 접속해 실행합니다. 한 번에 제출한 문장은 하나의 트랜잭션으로 묶이고, 하나라도 실패하면 전체가 취소됩니다.
- 다른 워크스페이스 스키마 읽기, `SET ROLE`, 역할 생성, `pg_read_file`, `COPY … PROGRAM`, `public` 스키마 쓰기는 모두 권한 오류로 막힙니다.

| 도구 | 용도 |
| --- | --- |
| `qnb_orchestrations {path?}` | 등록된 오케스트레이션과 플로 도구·계획 목록. `path`를 주면 그 파일을 지금 검사해 등록을 갱신 |
| `qnb_orchestration_edit {path, orchestration, operations, dry_run?}` | 그래프 편집: `add_node`/`update_node`/`remove_node`(연결·그룹까지 정리), `add_edge`/`remove_edge`(플로가 없으면 만듦), `add_flow`/`set_flow`/`remove_flow`, `add_group`/`update_group`/`remove_group`, `add_cache`/`remove_cache`, `rename`(쓰이는 곳 모두), `set_layout`. 결과가 올바를 때만 `.orch` 파일에 반영되고 협업 편집기에 바로 보입니다 |
| `qnb_orchestration_run {path?, orchestration, flow?, inputs?, input?, mode?}` | 플로 실행 (`orch_…` 도구와 같음). 도구 목록을 새로 받지 않는 클라이언트용이며, `path`를 주면 최신 파일로 실행 |
| `qnb_orchestration_step {run_id, results}` | 대기 중인 ★ 단계의 결과 제출. `output`(값), `route`(route·mux의 출구), `sql`(database 노드) |
| `qnb_orchestration_db {orchestration, path?, sql?}` | 오케스트레이션 전용 DB 스키마 보기 / SQL 실행 |

### 그래프 편집기

`.orch` 파일을 열면 시각화 패널의 **⛓ 오케스트레이션** 탭에 그래프가 그려집니다. 그래프에서 고친 내용은 같은 편집 연산으로 서버에서 검사된 뒤 파일 코드에 바로 반영되고, 코드를 고치면 그래프가 따라 바뀝니다.

- 위쪽 탭에서 플로를 고르고 **＋ 플로**로 새 플로를 만듭니다. 현재 플로에 없는 노드는 흐리게 보입니다.
- **＋ 노드**에서 종류를 골라 추가합니다. 노드를 누르면 오른쪽에서 이름·종류·지시·출구·함수·형식·그룹을 고치거나 지울 수 있습니다.
- 노드 오른쪽 출구(●)에서 다른 노드로 끌면 연결이 생깁니다. route·mux는 출구마다 점이 따로 있습니다. 연결을 눌러 지울 수 있고, 선택한 것은 Delete 키로도 지워집니다.
- 노드를 끌어 옮기면 위치가 파일 끝의 `layout` 행에 저장됩니다. 빈 곳을 끌면 화면이 이동하고, 휠로 확대하며, ⤢로 전체를 봅니다.
- 오른쪽 패널에는 실행 단계(★는 에이전트 수행), MCP 도구 이름, 그룹(점선 상자)과 캐시 프롬프트 편집이 있습니다.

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

## Z3 분기 분석과 Lean 함수 검증

시각화 패널의 **⑂ 분기 분석** 탭은 열린 Python · C/C++ · Java · JavaScript · Rust 파일을 [Z3](https://github.com/Z3Prover/z3)로 분석합니다. 조건문마다 참과 거짓이 각각 가능한지 증명하고 그 입력을 제시하며, 항상 참 · 항상 거짓 · 도달 불가인 조건(죽은 코드)을 표시합니다. 반복문은 반복 횟수, 순위 함수에 의한 종료 증명, 무한 루프가 되는 입력을 보여 주고, 0으로 나누기 · 인덱스 범위 · assert 실패 가능성과 함수의 부수 효과(매개변수 · 필드 · 전역 변경, 입출력, 난수, 외부 호출)도 함께 표시합니다.

함수 카드에서 함수 하나를 Lean 정리 하나와 연결하면 서버가 Lean으로 검사하고, 정리가 `sorry`나 허용되지 않은 공리 없이 통과하면 편집기의 함수 정의 바로 위에 초록색 ✓가 표시됩니다. 함수와 정리는 1대1로만 연결되며, 함수나 Lean 파일이 바뀌면 다시 검사해야 체크가 돌아옵니다. MCP 에이전트도 `qnb_verify_function` · `qnb_function_verifications`로 같은 작업을 할 수 있고, `qnb_editor_context`나 `qnb://editor/context` 리소스로 사용자가 보고 있는 파일 · 커서 · 선택 영역을 실시간으로 읽습니다.

예제를 VM 워크스페이스에 복사해 열어 보세요.

| 예제 | 내용 |
| --- | --- |
| [examples/z3/branches.py](examples/z3/branches.py) | 판정 종류별 예: 둘 다 가능, 항상 참/거짓, 도달 불가, 유한 · 종료 · 무한 반복문, 0으로 나누기, 인덱스 범위 |
| [branches.cpp](examples/z3/branches.cpp) · [Branches.java](examples/z3/Branches.java) · [branches.rs](examples/z3/branches.rs) · [branches.js](examples/z3/branches.js) | 이진 탐색 종료 증명, `unsigned` 음수 불가, 짝수 단계 무한 루프, Collatz `n = 0`, `else if` 소거 등 |
| [examples/verification/arith.py](examples/verification/arith.py) + [Arith.lean](examples/verification/Arith.lean) | `clamp` · `abs_diff` · `max3` · `sum_to`(반복문 불변식) · `gcd`(유클리드 반복문 = `Nat.gcd`)와 짝을 이루는 정리 |
| [examples/verification/bounds.rs](examples/verification/bounds.rs) + [RustSpecs.lean](examples/verification/RustSpecs.lean) | overflow 없는 Rust 함수를 Int/Nat으로 모델링한 정리 (Python 쪽과 다른 정리 → 1대1) |
| [examples/verification/Failing.lean](examples/verification/Failing.lean) | `sorry` 때문에 검증이 실패하는 예와 고친 증명 |

Z3 예제의 `[z3: …]` 주석은 분석기가 내놓아야 하는 판정이며 `tests/test_examples.py`가 확인합니다. Lean 예제는 코어 Lean 4(Mathlib 없음)로 증명했고, `QNB_TEST_LEAN`을 지정하면 같은 테스트가 Lean으로 컴파일합니다.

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
