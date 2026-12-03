# QNB 데이터베이스 아키텍처: AWS RDS 연결, 테이블 구조·ERD, 주요 SQL

QNB는 앱 데이터와 범주형 DB를 모두 MySQL에 저장합니다. 운영 환경은 AWS Aurora MySQL `qed-notebook` 클러스터(MySQL 8.0.42)를 사용하며, 클라우드가 설정되지 않았거나 연결할 수 없는 개발·장애 상황에서는 로컬 `mysql:8.4` 컨테이너로 자동 전환할 수 있습니다.

- **앱 데이터 (데이터베이스 `qnb`, 사용자 `qnb`):** 계정, 인증, 세션, 워크스페이스 초대, 채팅·파일 메타, 플래너, Lean 증명·아카이브·함수 검증, 에이전트 검토·워크플로우, 실시간 공동 편집 상태를 저장합니다. 요청 처리 속도를 위해 컨테이너 `tmpfs` 위 인메모리 SQLite에서 읽고 쓰며, 변경분만 0.5초마다 RDS에 write-behind 합니다.
- **범주형 DB (데이터베이스 `qnb_<계정ID>_<이름>`, 사용자 `qnb_catalog`):** `.cat` 파일과 Category Theory 셀이 `in <데이터베이스>`로 물질화하는 계정별 관계형 데이터베이스입니다. 인메모리 미러를 거치지 않고 MySQL(RDS 또는 로컬)에 직접 DDL/DML을 실행합니다. 구현은 [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py)입니다.
- **PostgreSQL → MySQL 이관 이력:**
  - 2026-12-03 13:49(UTC)에 RDS PostgreSQL(`frelog` 클러스터)에서 Aurora MySQL로 이관했습니다(이관 당시 앱 데이터 266행, 범주형 인스턴스 5개 / 계정 2개).
  - 같은 날 PostgreSQL 지원 코드를 제거해 MySQL을 유일한 영구 관계형 저장소로 사용합니다. 이관 전 백업은 호스트의 `~/backups/qnb-rds-postgres-2026-12-03/`에 남아 있습니다(`qnb.dump`, `qnb_catalog.dump`).

## 목차

- [전체 저장 구조](#전체-저장-구조)
- [1. AWS RDS 연결 소스코드 및 설정](#1-aws-rds-연결-소스코드-및-설정)
  - [1.1 환경 변수 및 Docker Compose 설정](#11-환경-변수-및-docker-compose-설정)
  - [1.2 실제 RDS 연결 Python 소스코드](#12-실제-rds-연결-python-소스코드)
  - [1.3 RDS 초기 프로비저닝과 사용자 권한 격리](#13-rds-초기-프로비저닝과-사용자-권한-격리)
- [2. DB 테이블 구조 및 ERD](#2-db-테이블-구조-및-erd)
  - [2.1 데이터베이스 구성과 SQLite → MySQL 매핑 규칙](#21-데이터베이스-구성과-sqlite--mysql-매핑-규칙)
  - [2.2 ERD (전체 개요 및 도메인별 상세)](#22-erd-전체-개요-및-도메인별-상세)
  - [2.3 전체 테이블 상세 명세 (컬럼 행렬)](#23-전체-테이블-상세-명세-컬럼-행렬)
- [3. 실제 사용되는 주요 SQL문](#3-실제-사용되는-주요-sql문)
  - [3.1 앱 런타임 SQL (인메모리 SQLite)](#31-앱-런타임-sql-인메모리-sqlite)
  - [3.2 RDS MySQL 앱 미러 동기화 SQL](#32-rds-mysql-앱-미러-동기화-sql)
  - [3.3 RDS MySQL 범주형 DB SQL](#33-rds-mysql-범주형-db-sql)
  - [3.4 RDS 초기 프로비저닝 SQL](#34-rds-초기-프로비저닝-sql)

---

## 전체 저장 구조

QNB는 **지연 없는 요청 처리**와 **관계형 영속성**을 동시에 얻기 위해 2계층 저장 구조를 사용합니다. 앱 요청(HTTP/WebSocket)은 웹 컨테이너 내부 RAM(`tmpfs`)에 올라간 인메모리 SQLite([`qnb/store.py`](../qnb/store.py))가 직접 처리하고, 변경 캡처 트리거가 기록한 행(`_qnb_changes`)만 백그라운드 스레드([`qnb/memdb.py`](../qnb/memdb.py))가 0.5초 간격으로 RDS MySQL의 미러 테이블에 write-behind 합니다.

```mermaid
flowchart LR
    REQ["Flask / WebSocket 요청 (qnb/app.py)"] -->|읽기·쓰기 SQL| SQLITE["인메모리 SQLite (tmpfs: QNB_DATABASE)"]
    SQLITE -->|AFTER INSERT/UPDATE/DELETE 트리거| CHG["_qnb_changes (변경 행 rowid 큐)"]
    CHG -->|0.5초마다 배치 500행| FLUSH["Write-Behind 스레드 (qnb/memdb.py)"]
    FLUSH -->|PyMySQL + TLS global-bundle.pem| DIALECT["MySQL 연결 계층 (qnb/appdb.py)"]
    DIALECT -->|우선 선택: 클라우드| RDS_APP["AWS RDS Aurora MySQL (qnb, 사용자 qnb)"]
    DIALECT -.->|미설정/장애 폴백: Unix 소켓| LOCAL_APP["로컬 mysql:8.4 컨테이너 (qnb)"]

    SQLITE -->|AFTER INSERT 트리거| PSQ["proof_sync_queue"]
    PSQ -->|sync_graph 100행 배치| NEO4J["Neo4j 증명 의존 그래프"]

    CAT_REQ[".cat 실행 / CatDB API"] --> CAT_STORE["URL 선택 (qnb/catdb_store.py)"]
    CAT_STORE --> CAT_MYSQL["범주형 저장소 (qnb/catdb_mysql.py)"]
    CAT_MYSQL -->|PyMySQL + TLS global-bundle.pem| RDS_CAT["AWS RDS Aurora MySQL (qnb_{계정}_{이름}, qnb_catalog)"]
```

- **단일 진실 원천 (Split-Brain 방지):** [`qnb/dbbackend.py`](../qnb/dbbackend.py)가 기동 시 클라우드(RDS)와 로컬에 모두 연결해 보고 `backend_meta` 테이블의 `epoch`와 `superseded` 플래그를 비교해 최신 데이터를 가진 **한쪽만** 선택합니다. 앱 DB와 범주형 DB는 항상 같은 쪽에 둡니다.
- **Cold start (컨테이너 재시작):** [`memdb.bootstrap()`](../qnb/memdb.py#L261-L289)가 RDS `_sqlite_schema`의 원래 DDL과 모든 미러 테이블 행을 메모리 SQLite로 복원(hydrate)합니다.
- **Warm restart (Gunicorn 워커 재시작):** 메모리 SQLite의 `_qnb_meta`에 선택된 백엔드가 남아 있으므로 재하이드레이션 없이 기존 메모리(`tmpfs`)를 그대로 이어 사용합니다.
- **정상 종료:** [`compose.yaml`](../compose.yaml#L62)의 `stop_grace_period: 30s`, [`Dockerfile`](../Dockerfile#L29)의 Gunicorn `--graceful-timeout=25`, 그리고 `atexit.register(memdb.shutdown)`으로 대기 중인 `_qnb_changes`를 RDS에 모두 기록한 뒤 종료합니다. 컨테이너가 강제 종료(`SIGKILL`)되면 최대 `QNB_FLUSH_INTERVAL`(기본 0.5초) 이내의 미반영 변경만 유실될 수 있습니다.

#### 데이터 영역별 저장 위치 (파일 직접 저장 vs DB)

| 데이터 영역 | 저장 방식 / 위치 | 동작 및 내구성 설명 | 구현 근거 |
|---|---|---|---|
| 앱 관계형 데이터 (계정, 세션, 채팅 메타·텍스트, 플래너, 정리, 리뷰, Yjs 스냅샷) | `tmpfs`(RAM) 위 SQLite + 0.5초마다 RDS MySQL(`qnb`)에 write-behind | 요청 시에는 메모리 속도(μs~ms)로 SQL을 처리하고, `memdb`가 비동기 영구 반영 | [`qnb/memdb.py`](../qnb/memdb.py), [`qnb/appdb.py`](../qnb/appdb.py) |
| 레거시 디스크 SQLite (`/data/qnb.sqlite3`) | 앱이 직접 쓰지 않음 (마이그레이션 백업 전용) | 최초 1회 임포트 후 `*.imported-<시각>`으로 이름을 바꾸고 이후 사용하지 않음 | [`memdb._import_legacy()`](../qnb/memdb.py#L248-L258) |
| 채팅 첨부 파일 바이너리 | Docker 볼륨 `/data/chat-files/<owner_id>/<file_id>`에 파일 직접 저장 | DB `chat_files`에는 메타데이터만 두고, 최대 50 MiB 청크 업로드는 디스크에 기록 | [`qnb/channels.py`](../qnb/channels.py#L124-L249) |
| 워크스페이스 소스·노트북·Git 파일 | 계정별 Cloud Hypervisor VM 디스크(`/workspace`) | 열어 편집 중인 문서만 `staged_docs`/`staged_doc_updates`에 Yjs 상태로 임시 보관 | [`qnb/collab.py`](../qnb/collab.py), [`qnb/runtime.py`](../qnb/runtime.py) |
| 범주형 DB 인스턴스·이주 이력 | RDS MySQL(`qnb_<계정>_<이름>`)에 직접 저장 | SQLite 미러를 거치지 않고 `qnb_catalog` 계정이 RDS에 직접 테이블·뷰 생성 | [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py) |
| 증명 의존 그래프 | Neo4j(`neo4j-data` 볼륨)에 투영 | `proof_sync_queue`에 쌓인 `theorems` 변경을 100건 단위로 Cypher `MERGE` 반영 | [`memdb.sync_graph()`](../qnb/memdb.py#L207-L228) |

---

## 1. AWS RDS 연결 소스코드 및 설정

### 1.1 환경 변수 및 Docker Compose 설정

#### 환경 변수 일람

| 변수 | 기본값 / 예시 | 역할 및 동작 |
|---|---|---|
| `QNB_PERSISTENCE` | `mysql` (`compose.yaml` 고정) | 영구 저장 활성화 여부. `mysql`만 지원하며 비우거나 `off`면 메모리만 사용(테스트용). `postgres` 등 다른 값은 기동 즉시 오류 |
| `QNB_CLOUD_MYSQL_URL` | `mysql://qnb:<pw>@<endpoint>:3306/qnb?ssl_ca=/etc/ssl/rds/global-bundle.pem` | RDS 앱 DB(`qnb`) 연결 URL. 비밀번호의 `@`, `:`, `/` 등 특수문자는 반드시 URL 인코딩 |
| `QNB_CLOUD_CATDB_URL` | `mysql://qnb_catalog:<pw>@<endpoint>:3306/?ssl_ca=/etc/ssl/rds/global-bundle.pem` | RDS 범주형 DB 연결 URL. 계정별 DB(`qnb_<계정>_<이름>`)를 동적 지정하므로 경로에 DB 이름 생략 |
| `QNB_LOCAL_MYSQL_URL` | `mysql://qnb:${QNB_LOCAL_MYSQL_PASSWORD:-qnb-local}@localhost/qnb?unix_socket=/var/run/mysqld/mysqld.sock` | 로컬 폴백 앱 DB URL (Unix 소켓) |
| `QNB_LOCAL_CATDB_URL` | `mysql://qnb_catalog:${QNB_LOCAL_CATALOG_PASSWORD:-qnb-catalog-local}@localhost/?unix_socket=/var/run/mysqld/mysqld.sock` | 로컬 폴백 범주형 DB URL (Unix 소켓) |
| `QNB_CATDB_URL` | `""` | 앱 전체 기동(`dbbackend`) 없이 단독 테스트/CLI 도구에서 범주형 DB만 붙을 때 사용 |
| `QNB_DATABASE` | `/var/lib/qnb-memory/qnb.sqlite3` | 인메모리 SQLite(`tmpfs`) 파일 경로 (Dockerfile 기본 `/data/qnb.sqlite3`를 Compose가 RAM 경로로 덮어씀) |
| `QNB_LEGACY_DATABASE` | `/data/qnb.sqlite3` | 미러가 비어 있는 최초 1회 기존 디스크 SQLite를 임포트할 때 참조하는 경로 |
| `QNB_FLUSH_INTERVAL` | `0.5` | `_qnb_changes` → RDS MySQL write-behind 주기(초) |
| `QNB_DB_ALLOW_STALE` | `0` | `1`이면 최신 데이터가 RDS에 있고 RDS가 불통일 때에도 로컬 데이터로 강제 기동(이후 RDS 복구 시 로컬이 승격) |
| `QNB_DB_RESOLVE` | `""` | RDS에 비관리 데이터가 있고 로컬도 데이터를 가질 때 자동 덮어쓰기를 멈추고 운영자 결정을 기다릴 때 사용(`local` 또는 `cloud`) |

> 클라우드의 `QNB_CLOUD_MYSQL_URL`과 `QNB_CLOUD_CATDB_URL`은 반드시 함께 설정하거나 함께 비워야 합니다. 한쪽만 설정하면 [`dbbackend.cloud_backend()`](../qnb/dbbackend.py#L57-L61)가 기동 시 `RuntimeError`를 발생시킵니다.

#### `.env` 설정 예시 (운영 RDS)

```dotenv
QNB_CLOUD_MYSQL_URL=mysql://qnb:<url-encoded-password>@<cluster>.cluster-xxxx.ap-northeast-2.rds.amazonaws.com:3306/qnb?ssl_ca=/etc/ssl/rds/global-bundle.pem
QNB_CLOUD_CATDB_URL=mysql://qnb_catalog:<url-encoded-password>@<cluster>.cluster-xxxx.ap-northeast-2.rds.amazonaws.com:3306/?ssl_ca=/etc/ssl/rds/global-bundle.pem
```

전체 환경 변수 템플릿은 저장소 루트의 [`.env.example`](../.env.example)에 정리되어 있습니다.

#### Docker Compose 및 컨테이너 런타임 설정 ([`compose.yaml`](../compose.yaml), [`Dockerfile`](../Dockerfile), [`requirements.txt`](../requirements.txt))

- **MySQL 드라이버 ([`requirements.txt`](../requirements.txt)):** `PyMySQL==1.2.4` (순수 Python MySQL 드라이버; C 확장 의존 없이 `python:3.13-slim`에서 실행).
- **TLS 인증서 마운트:** 저장소의 [`deploy/rds/global-bundle.pem`](../deploy/rds/global-bundle.pem) (AWS RDS 전 리전 루트 CA 번들)을 웹 컨테이너의 `/etc/ssl/rds/global-bundle.pem`에 읽기 전용(`read_only: true`)으로 바인드 마운트합니다.
- **네트워크 격리:** `web` 서비스만 외부 RDS로 나가는 `rds` 네트워크에 연결됩니다. `graph`(Neo4j)는 `internal: true`, 로컬 `mysql`은 `network_mode: none` + `--skip-networking`으로 설정해 호스트나 외부에서 TCP로 접근할 수 없고 공유 볼륨 `mysql-socket`(`/var/run/mysqld/mysqld.sock`)으로만 통신합니다.
- **종료 시 Flush 유예:** `stop_grace_period: 30s`(`compose.yaml`)가 Gunicorn `--graceful-timeout=25`(`Dockerfile`)보다 5초 길어, 컨테이너 종료 시 `memdb.shutdown()`이 남은 변경을 RDS에 flush할 시간을 확보합니다.

```yaml
# compose.yaml (28~80행 발췌)
services:
  web:
    environment:
      QNB_PERSISTENCE: mysql
      QNB_DATABASE: /var/lib/qnb-memory/qnb.sqlite3
      QNB_LEGACY_DATABASE: /data/qnb.sqlite3
      QNB_CHAT_FILES: /data/chat-files
      QNB_FLUSH_INTERVAL: "${QNB_FLUSH_INTERVAL:-0.5}"
      QNB_CLOUD_MYSQL_URL: "${QNB_CLOUD_MYSQL_URL:-}"
      QNB_LOCAL_MYSQL_URL: "${QNB_LOCAL_MYSQL_URL:-mysql://qnb:${QNB_LOCAL_MYSQL_PASSWORD:-qnb-local}@localhost/qnb?unix_socket=/var/run/mysqld/mysqld.sock}"
      QNB_CLOUD_CATDB_URL: "${QNB_CLOUD_CATDB_URL:-}"
      QNB_LOCAL_CATDB_URL: "${QNB_LOCAL_CATDB_URL:-mysql://qnb_catalog:${QNB_LOCAL_CATALOG_PASSWORD:-qnb-catalog-local}@localhost/?unix_socket=/var/run/mysqld/mysqld.sock}"
      QNB_DB_ALLOW_STALE: "${QNB_DB_ALLOW_STALE:-0}"
      QNB_DB_RESOLVE: "${QNB_DB_RESOLVE:-}"
    tmpfs:
      - /var/lib/qnb-memory:size=512m,uid=10001,gid=10001,mode=0700
    volumes:
      - qnb-data:/data
      - mysql-socket:/var/run/mysqld
      - type: bind
        source: ./deploy/rds/global-bundle.pem
        target: /etc/ssl/rds/global-bundle.pem
        read_only: true
    networks: [frontend, graph, rds]
    stop_grace_period: 30s
  mysql:
    image: mysql:8.4
    command: ["mysqld", "--skip-networking", "--character-set-server=utf8mb4", "--collation-server=utf8mb4_bin"]
    volumes:
      - ./deploy/mysql/init-local.sh:/docker-entrypoint-initdb.d/qnb-catalog.sh:ro
      - mysql-data:/var/lib/mysql
      - mysql-socket:/var/run/mysqld
    network_mode: none
```

### 1.2 실제 RDS 연결 Python 소스코드

#### 1) MySQL URL 파싱 및 TLS/세션 연결 — [`qnb/appdb.py`](../qnb/appdb.py#L37-L101)

`parse_mysql_url()`은 환경 변수 URL을 `PyMySQL` 연결 인자로 변환합니다. `ssl_ca` 쿼리 파라미터가 있으면 CA 인증서 체인 검증(`ssl_verify_cert=True`)과 RDS 호스트명 검증(`ssl_verify_identity=True`)을 함께 활성화해 중간자 공격(MITM)을 막습니다. `MySQLDialect.connect()`는 모든 연결마다 `STRICT_ALL_TABLES,NO_ZERO_DATE,ONLY_FULL_GROUP_BY` 모드를 켜서 SQLite와 달리 값이 조용히 잘리거나 `0000-00-00` 같은 비정상 값으로 변환되는 일을 방지합니다.

> **Python 3.13 + PyMySQL 1.2 주의사항:** 웹 컨테이너(Python 3.13)는 Authority Key Identifier 확장이 없는 자체 서명 인증서를 거부합니다(AWS RDS `global-bundle.pem`은 정상 통과). 또한 PyMySQL 1.2에서는 `ssl={"ca": ...}` 딕셔너리 형태를 `ssl_verify_*`와 함께 넘기면 CA 경로가 무시되므로, 반드시 키워드 인자 `ssl_ca=`로 전달해야 합니다.

```python
# qnb/appdb.py (37~101행)
def parse_mysql_url(url, default_database="qnb"):
    parts = urlsplit(url)
    if parts.scheme not in ("mysql", "mysql+pymysql"):
        raise ValueError("MySQL 연결 URL은 mysql://로 시작해야 합니다.")
    query = {k: v[-1] for k, v in parse_qs(parts.query).items()}
    args = {
        "host": parts.hostname or "localhost",
        "port": parts.port or 3306,
        "user": unquote(parts.username or ""),
        "password": unquote(parts.password or ""),
        "database": unquote(parts.path.lstrip("/")) or default_database,
        "charset": "utf8mb4",
    }
    if query.get("unix_socket"):
        args["unix_socket"] = query["unix_socket"]
    if query.get("ssl_ca"):
        # verify the certificate chain and the host name
        # keyword form: PyMySQL 1.2 ignores the CA of an ssl={"ca": …} dict combined with ssl_verify_*
        args["ssl_ca"] = query["ssl_ca"]
        args["ssl_verify_cert"] = True
        args["ssl_verify_identity"] = query.get("ssl_verify_identity", "true") != "false"
    return args


class MySQLDialect:
    name = "mysql"
    label = "MySQL"
    ROWID = "_rowid"
    TABLE_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin"

    def connect(self, dsn, timeout=5, default_database="qnb"):
        conn = self._pymysql.connect(
            **parse_mysql_url(dsn, default_database),
            connect_timeout=timeout,
            read_timeout=60,
            write_timeout=60,
            autocommit=True,
        )
        with conn.cursor() as cursor:  # strict: never silently truncate or coerce a value
            cursor.execute("SET SESSION sql_mode = 'STRICT_ALL_TABLES,NO_ZERO_DATE,ONLY_FULL_GROUP_BY'")
        return conn

    @contextmanager
    def transaction(self, conn, lock=None):
        if lock is not None:
            got = self.execute(conn, "SELECT GET_LOCK(%s, 60)", (f"qnb_{lock}",)).fetchone()[0]
            if got != 1:
                raise self._pymysql.OperationalError(f"lock qnb_{lock} not acquired")
        try:
            conn.begin()
            try:
                yield conn
            except BaseException:
                conn.rollback()
                raise
            conn.commit()
        finally:
            if lock is not None:
                self.execute(conn, "SELECT RELEASE_LOCK(%s)", (f"qnb_{lock}",))
```

#### 2) 클라우드(RDS) vs 로컬 백엔드 자동 선택 및 승격 — [`qnb/dbbackend.py`](../qnb/dbbackend.py#L57-L186)

`dbbackend.select()`는 시작 시 RDS와 로컬 MySQL에 각각 `timeout=4`로 접속(`probe`)해 `backend_meta` 테이블을 보장한 뒤 `epoch`와 `superseded` 값을 비교해 어느 쪽을 사용할지 결정합니다. 이 덕분에 RDS 장애 시 로컬로 임시 운영하다가 RDS가 복구되면 자동으로 로컬 데이터를 RDS로 승격할 수 있고, 반대로 최신 데이터가 RDS에 있는데 RDS가 잠시 불통일 때 빈 로컬 DB로 덮어쓰는 사고도 막습니다.

```python
# qnb/dbbackend.py (57~85행)
def cloud_backend():
    app, cat = _env("MYSQL_URL", LOCAL_MYSQL, "cloud"), _env("CATDB_URL", LOCAL_MYSQL_CATDB, "cloud")
    if bool(app) != bool(cat):
        raise RuntimeError("QNB_CLOUD_MYSQL_URL과 QNB_CLOUD_CATDB_URL은 함께 설정해야 합니다 (관계형 DB는 한쪽에만 둡니다).")
    return Backend("cloud", app, cat) if app else None

def probe(backend):
    if backend is None:
        return None
    d = appdb.MYSQL
    try:
        conn = connect(backend.app_dsn, timeout=4)
        with d.transaction(conn, lock=appdb.LOCK_META):
            d.create_meta(conn)
        return conn
    except (d.Error, OSError, ValueError) as error:
        LOG.warning("%s unreachable: %s", backend.name, ...)
        return None
```

| RDS 상태 | 로컬 MySQL 상태 | 동작 (`dbbackend.select()`) |
|---|---|---|
| 연결 가능 | 연결 불가 또는 로컬이 더 오래됨(`superseded` 또는 `epoch <= cloud_epoch`) | RDS 선택. 로컬에 연결됐으면 RDS `epoch`를 기록한 뒤 `superseded = TRUE` 표시 |
| 연결 가능 | 로컬이 더 최신(`!superseded && lm.epoch > cloud_epoch`, 미러 데이터 존재) | `copy_backend(local, cloud)`로 앱 미러와 범주형 DB 전체를 RDS에 복사한 뒤 `epoch + 1`로 RDS 전환 |
| 연결 가능 (`cm is None`, 비관리 데이터 보유) | 로컬이 더 최신 | 양쪽 데이터의 선후를 추측하지 않고 5초마다 대기. 운영자가 `QNB_DB_RESOLVE=local` 또는 `cloud` 지정 시 진행 |
| 연결 불가(설정됨) | 로컬이 `superseded = TRUE` (최신 데이터가 RDS에 있음) | 오래된 로컬 데이터로 서비스하지 않고 5초마다 재시도하며 대기(`QNB_DB_ALLOW_STALE=1`이고 로컬 미러 데이터가 있을 때만 예외로 로컬 기동) |
| 미설정 또는 연결 불가 | 로컬이 최신 또는 초기 상태 | 로컬 `mysql` 컨테이너 선택 (`superseded = FALSE`) |

#### 3) 범주형 DB 연결 — [`qnb/catdb_store.py`](../qnb/catdb_store.py#L17-L25), [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py#L55-L62)

범주형 DB는 `dbbackend.active().catdb_dsn`(앱 부트스트랩 없이 실행하는 테스트·CLI 도구는 `QNB_CATDB_URL`)을 사용합니다. 한 연결로 계정마다 여러 개의 `qnb_<계정>_<이름>` 스키마를 다루므로 `default_database=None`으로 접속하며, 복잡한 경로 등식 뷰(`I$violations`) 조회가 DB 서버를 점유하지 않도록 세션마다 `max_execution_time = 15000`(15초)을 강제합니다.

```python
# qnb/catdb_store.py (17~25행)
def dsn():
    from . import dbbackend
    backend = dbbackend.active()
    if backend is not None:
        return backend.catdb_dsn
    return os.environ.get("QNB_CATDB_URL", "").strip()

# qnb/catdb_mysql.py (55~62행)
def connect(url):
    try:
        conn = appdb.MYSQL.connect(url, timeout=5, default_database=None)
        with conn.cursor() as cursor:
            cursor.execute("SET SESSION max_execution_time = 15000")  # SELECTs; like statement_timeout
        return conn
    except appdb.MYSQL.Error as exc:
        raise StoreError(f"범주형 데이터베이스에 연결하지 못했습니다: {exc}") from exc
```

#### 4) 앱 기동 시퀀스 및 Write-Behind 재연결 — [`qnb/app.py`](../qnb/app.py#L40-L49), [`qnb/memdb.py`](../qnb/memdb.py#L327-L393)

```python
# qnb/app.py (40~49행)
if memdb.enabled():
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("qnb").setLevel(logging.INFO)
    memdb.bootstrap()  # 1) RDS 또는 로컬 선택 후 _sqlite_schema + 미러 행으로 tmpfs SQLite 채우기
store.initialize()     # 2) 앱 스키마·보조 테이블·인덱스·증명 동기화 트리거 생성/보정
channels.initialize()
planner.initialize()
if memdb.enabled():
    memdb.start()      # 3) ensure_mirror()로 새 테이블·열을 RDS에 반영, 캡처 트리거 설치, flush 스레드 시작
collab.staging.recover_orphaned_staging()
```

- 실행 중 RDS 연결이 끊겨도 요청 처리는 인메모리 SQLite에서 정상 계속되며, `memdb._run()` 스레드가 연결을 닫고 5초 대기 후 재연결해 `_qnb_changes`에 쌓인 변경을 밀린 순서대로 반영합니다.
- 현재 연결된 백엔드(`cloud` / `local`), 대기 중인 변경 수(`pendingChanges`), 마지막 flush 경과 시간(`lastFlushAgo`), 오류(`lastError`)는 로그인 후 `GET /api/storage/status`([`qnb/app.py`](../qnb/app.py#L1061-L1063))로 조회합니다.

### 1.3 RDS 초기 프로비저닝과 사용자 권한 격리

새 RDS MySQL(8.0.19+) 또는 Aurora MySQL(3.x) 인스턴스를 만들 때는 보안 그룹에서 호스트의 TCP `3306` 접근을 허용한 뒤, 마스터 사용자로 [`deploy/rds/init-mysql.sql`](../deploy/rds/init-mysql.sql)을 1회 실행합니다. 재실행해도 안전하며(`CREATE DATABASE IF NOT EXISTS`, `CREATE/ALTER USER`), 기존 데이터베이스는 유지한 채 비밀번호와 권한만 갱신합니다.

```bash
docker run --rm -i -v "$PWD/deploy/rds:/rds:ro" mysql:8.4 mysql \
  --host=<rds-endpoint>.rds.amazonaws.com --port=3306 --user=<master-user> -p \
  --ssl-mode=VERIFY_IDENTITY --ssl-ca=/rds/global-bundle.pem \
  --init-command="SET @qnb_password = '<app password>', @catalog_password = '<catalog password>'" \
  < deploy/rds/init-mysql.sql
```

| 사용자 | 권한 범위 | 부여 권한 | TLS 강제 |
|---|---|---|---|
| `qnb` | `qnb.*` | `SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX` | `REQUIRE SSL` |
| `qnb_catalog` | `` `qnb\_%`.* `` | 위 권한 + `REFERENCES, CREATE VIEW, SHOW VIEW` | `REQUIRE SSL` |

- SQL 패턴 `` `qnb\_%` ``에서 `\_`는 리터럴 `_`이므로 `qnb` 자체 데이터베이스에는 매칭되지 않습니다. 따라서 `qnb`와 `qnb_catalog` 계정은 서로의 데이터베이스에 접근할 수 없습니다(실제 RDS에서 검증 완료).
- 로컬 `mysql` 컨테이너는 `MYSQL_DATABASE=qnb`, `MYSQL_USER=qnb`를 공식 이미지가 만들고, [`deploy/mysql/init-local.sh`](../deploy/mysql/init-local.sh)가 `qnb_catalog` 사용자와 `` `qnb\_%`.* `` 권한을 초기화합니다.

---

## 2. DB 테이블 구조 및 ERD

### 2.1 데이터베이스 구성과 SQLite → MySQL 매핑 규칙

| 저장소 / DB | 테이블·객체 구성 | 비고 |
|---|---|---|
| RDS MySQL `qnb` (앱 미러) | **총 39개 테이블**: 메타 테이블 2개(`backend_meta`, `_sqlite_schema`) + 앱 미러 테이블 37개 | 기본 키 `_rowid BIGINT` + 원본 열. `ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin` |
| 인메모리 SQLite (`QNB_DATABASE`) | 앱 테이블 37개 + 내부 테이블 2개(`_qnb_changes`, `_qnb_meta`) + 캡처 트리거 111개(`_qnb_capture_<table>_{insert,update,delete}`) | 모든 `FK`, `UNIQUE`, `CHECK` 제약과 보조 인덱스 검사 수행 |
| RDS MySQL `qnb_<계정ID>_<이름>` (범주형 DB) | 카탈로그 테이블 2개(`_qnb_instances`, `_qnb_migrations`) + 동적 테이블 `I.<Entity>` + 동적 뷰 `I$violations` | 계정·선언 `database`마다 독립된 MySQL 스키마 생성 |

#### 앱 미러 열 타입 변환 규칙 ([`MySQLDialect.column_type`](../qnb/appdb.py#L122-L133))

| SQLite 선언 타입 | MySQL 미러 타입 | 비고 |
|---|---|---|
| `INTEGER` 등 `INT` 포함 | `BIGINT` | 64비트 정수/타임스탬프/rowid 손실 없이 저장 |
| `TEXT`, `CHAR`, `CLOB` 포함 | `LONGTEXT` | `utf8mb4_bin` 콜레이션으로 SQLite와 동일하게 대소문자·이모지 바이트 단위 비교 |
| `REAL`, `FLOA`, `DOUB` 포함 | `DOUBLE` | 배정밀도 부동소수점 |
| `BLOB` 또는 타입 미지정 | `LONGBLOB` | 바이너리 |
| 그 밖의 타입 | `DECIMAL(65,30)` | SQLite NUMERIC affinity 대응 |

- **제약 조건:** 미러 테이블에는 `_rowid BIGINT PRIMARY KEY`만 두고 `FOREIGN KEY`·`UNIQUE`·`CHECK`는 두지 않습니다. 모든 제약 검사는 인메모리 SQLite가 담당하며, `_sqlite_schema`에 원본 DDL(`table`, `index`, `trigger`, `view`)을 실행 순서(`ord`)와 함께 보관해 재기동 시 그대로 복원합니다.
- **자동 스키마 확장:** 코드가 SQLite에 새 테이블이나 열을 추가하면 다음 기동 때 `memdb.ensure_mirror()`가 미러에 `CREATE TABLE` 또는 `ALTER TABLE ... ADD COLUMN`을 자동 실행합니다.

---

### 2.2 ERD (전체 개요 및 도메인별 상세)

> **읽기 안내 및 표기 범례**
> - **기준 스키마:** 아래 ERD의 관계와 `PK`/`FK`/`UK` 표기는 **인메모리 SQLite 스키마 기준**입니다. RDS MySQL 미러에서는 모든 37개 앱 테이블이 `_rowid BIGINT PK`를 가지며, 아래의 원래 `PK` 열들은 일반 열로 미러링됩니다.
> - **선 모양:** **실선(`--`)**은 SQLite 물리 `FOREIGN KEY` 제약이 걸린 관계, **점선(`..`)**은 외래 키 제약 없이 애플리케이션·트리거·뷰가 논리적으로 연결하는 관계입니다.
> - **카디널리티:** `||` = 필수(1), `|o` = 선택(0..1, `NULL` 허용), `o|` = 0..1, `o{` = 0..N.

#### 전체 앱 DB 관계 개요 (도메인별 맵)

37개 앱 테이블(독립 테이블 포함)과 2개 미러 메타 테이블, 그리고 계정별 범주형 DB의 소속 및 주요 흐름을 한눈에 볼 수 있는 전체 관계 지도입니다.

```mermaid
flowchart TB
    ACC["accounts (중심 계정 · VM 할당)"]

    subgraph G_AUTH["1. 계정 · 인증 · 워크스페이스"]
        PROF["account_profiles"]
        SESS["sessions"]
        MFA["account_mfa"]
        PASS["passkeys"]
        EMAIL["email_verifications"]
        QR["qr_login_sessions"]
        MCP["mcp_tokens"]
        AKEY["account_agent_keys"]
        INV["workspace_invites"]
        CHAL["auth_challenges (독립, TTL 300s)"]
        SEC["app_secrets (독립 마스터 키)"]
    end

    subgraph G_CHAT["2. 채팅 · 플래너"]
        CCAT["chat_categories"]
        CSEED["chat_category_seeds"]
        CCHAN["chat_channels"]
        CMSG["chat_messages"]
        CFILE["chat_files"]
        PPROJ["planner_projects"]
        PTASK["planner_tasks"]
        PEVT["planner_events"]
    end

    subgraph G_PROOF["3. Lean 증명 · 검증 · 그래프 동기화"]
        THM["theorems"]
        THMS["theorem_statements"]
        AXIOM["workspace_axioms"]
        LARC["lean_archives"]
        LARCS["lean_archive_statements"]
        LSYM["lean_symbols"]
        FVER["function_verifications"]
        PSQ["proof_sync_queue"]
        PSO["proof_sync_offsets"]
    end

    subgraph G_COLLAB["4. 에이전트 검토 · 공동 편집"]
        AREV["agent_reviews"]
        RSTEP["review_steps"]
        RFDBK["review_feedback"]
        RCAP["review_capacity"]
        AWF["agent_workflows"]
        SDOC["staged_docs"]
        SDUP["staged_doc_updates"]
        SFIL["staged_files (레거시)"]
    end

    subgraph G_META["5. 저장소 동기화 · 범주형 DB (MySQL)"]
        BMETA["backend_meta"]
        SSCHEMA["_sqlite_schema"]
        CATINST["_qnb_instances"]
        CATMIG["_qnb_migrations"]
        CATENT["I.Entity + I$violations"]
    end

    ACC --> G_AUTH
    ACC --> G_CHAT
    ACC --> G_PROOF
    ACC --> G_COLLAB

    CCAT -.-> CCHAN
    CCHAN -.-> CMSG
    PPROJ -.-> PTASK
    PPROJ -.-> PEVT
    THM --> THMS
    LARC --> LARCS
    LARC --> LSYM
    THM -.->|트리거| PSQ
    PSQ -.-> PSO
    AREV --> RSTEP
    AREV --> RFDBK
    SDOC -.-> SDUP
    CATINST -.-> CATENT
    CATINST -.-> CATMIG
```

#### ERD 1-A. 계정 · 로그인 · 워크스페이스

사용자 가입(`accounts`), 고유 핸들(`account_profiles`), 로그인 세션(`sessions`), 이메일 인증(`email_verifications`), 공유 워크스페이스 초대(`workspace_invites`)의 관계입니다.

```mermaid
erDiagram
    accounts ||--o| account_profiles : "1:1 핸들"
    accounts ||--o{ sessions : "로그인 · 워크스페이스"
    accounts ||--o| email_verifications : "이메일 인증"
    accounts ||--o{ workspace_invites : "owner_id"

    accounts {
        INTEGER id PK
        TEXT email UK "UNIQUE NOT NULL"
        TEXT password
        INTEGER vm_id UK "UNIQUE NOT NULL"
        INTEGER email_verified "0 또는 1"
        INTEGER email_verified_at
    }
    account_profiles {
        INTEGER account_id PK "FK -> accounts.id"
        TEXT nickname
        TEXT tag "UK (lower(nickname), tag)"
    }
    sessions {
        TEXT token_hash PK
        INTEGER account_id FK "-> accounts.id"
        INTEGER expires
        INTEGER workspace_owner_id FK "NULL 허용 -> accounts.id"
    }
    email_verifications {
        INTEGER account_id PK "FK -> accounts.id"
        TEXT code_hash
        TEXT token_hash UK
        INTEGER expires
        INTEGER attempts
        INTEGER sent_at
        TEXT send_log
    }
    workspace_invites {
        INTEGER id PK
        INTEGER owner_id FK "-> accounts.id"
        TEXT invitee_email UK "UK (owner_id, invitee_email)"
        TEXT status "pending, accepted, declined"
        INTEGER created_at
    }
```

#### ERD 1-B. 보안 · MFA · 패스키 · 토큰 · AI 키

2단계 인증(`account_mfa`), WebAuthn 패스키(`passkeys`), 교차 기기 QR 로그인(`qr_login_sessions`), CLI MCP 토큰(`mcp_tokens`), 암호화 Gemini 키(`account_agent_keys`), 그리고 외래 키가 없는 `auth_challenges`·`app_secrets`의 구조입니다.

```mermaid
erDiagram
    accounts ||--o| account_mfa : "TOTP MFA"
    accounts ||--o{ passkeys : "WebAuthn 패스키"
    accounts |o--o{ qr_login_sessions : "승인 시 account_id 설정"
    accounts ||--o{ mcp_tokens : "CLI Bearer 토큰"
    accounts ||--o| account_agent_keys : "암호화 Gemini 키"
    accounts |o..o{ auth_challenges : "account_id (선택적 논리 참조)"

    accounts {
        INTEGER id PK
        TEXT email UK
        INTEGER vm_id UK
    }
    account_mfa {
        INTEGER account_id PK "FK -> accounts.id"
        TEXT secret
        INTEGER enabled
        TEXT recovery_hashes
        INTEGER updated_at
    }
    passkeys {
        TEXT credential_id PK
        INTEGER account_id FK "-> accounts.id"
        TEXT label
        TEXT public_key
        INTEGER sign_count
    }
    qr_login_sessions {
        TEXT code PK
        TEXT poll_secret
        INTEGER account_id FK "NULL 허용 -> accounts.id"
        TEXT status "pending, approved, consumed"
        INTEGER expires
    }
    mcp_tokens {
        INTEGER id PK
        INTEGER account_id FK "-> accounts.id"
        TEXT label
        TEXT token_hash UK
        TEXT token_prefix
        INTEGER last_used_at
    }
    account_agent_keys {
        INTEGER account_id PK "FK -> accounts.id"
        TEXT provider
        TEXT key_ciphertext
        TEXT key_hint
        TEXT default_model
        INTEGER updated_at
    }
    auth_challenges {
        TEXT token PK
        TEXT kind
        INTEGER account_id "NULL 허용"
        TEXT challenge
        INTEGER expires
    }
    app_secrets {
        TEXT name PK
        TEXT value
    }
```

#### ERD 2. 채팅 · 파일

워크스페이스 소유자(`owner_id`) 기준으로 격리된 채팅 카테고리·채널·메시지·첨부 파일 메타데이터 구조입니다. `category_id`와 `channel_id`는 물리 `FOREIGN KEY` 없이 애플리케이션이 무결성을 관리합니다(점선).

```mermaid
erDiagram
    accounts ||--o{ chat_categories : "owner_id"
    accounts ||--o| chat_category_seeds : "1:1 시드 마커"
    accounts ||--o{ chat_channels : "owner_id"
    chat_categories |o..o{ chat_channels : "category_id (NULL 가능)"
    accounts ||--o{ chat_messages : "owner_id, 작성자"
    chat_channels ||..o{ chat_messages : "channel_id"
    accounts ||--o{ chat_files : "owner_id, 업로더"

    accounts {
        INTEGER id PK
        TEXT email UK
        INTEGER vm_id UK
    }
    chat_categories {
        INTEGER owner_id PK "FK -> accounts.id"
        TEXT id PK
        TEXT name
        INTEGER position
        INTEGER created_at
    }
    chat_category_seeds {
        INTEGER owner_id PK "FK -> accounts.id"
    }
    chat_channels {
        INTEGER owner_id PK "FK -> accounts.id"
        TEXT id PK
        TEXT name
        TEXT kind "text, voice"
        TEXT category_id "NULL 허용"
        INTEGER position
    }
    chat_messages {
        INTEGER id PK
        INTEGER owner_id FK "-> accounts.id"
        TEXT channel_id
        INTEGER account_id FK "-> accounts.id"
        TEXT nickname
        TEXT tag
        TEXT text
        TEXT attachments
        INTEGER created_at
    }
    chat_files {
        INTEGER owner_id PK "FK -> accounts.id"
        TEXT id PK
        INTEGER account_id FK "-> accounts.id"
        TEXT name
        TEXT mime
        TEXT kind
        INTEGER size
        INTEGER received
        INTEGER complete
    }
```

#### ERD 3. 플래너 · 일정

워크스페이스 공유 프로젝트·칸반 작업·캘린더 일정입니다. 프로젝트를 삭제해도 작업과 일정이 사라지지 않도록 `project_id`는 `NULL`을 허용하는 점선 참조로 둡니다.

```mermaid
erDiagram
    accounts ||--o{ planner_projects : "owner_id"
    accounts ||--o{ planner_tasks : "owner_id"
    planner_projects |o..o{ planner_tasks : "project_id (삭제 시 NULL)"
    accounts ||--o{ planner_events : "owner_id"
    planner_projects |o..o{ planner_events : "project_id (삭제 시 NULL)"

    accounts {
        INTEGER id PK
        TEXT email UK
        INTEGER vm_id UK
    }
    planner_projects {
        TEXT id PK
        INTEGER owner_id FK "-> accounts.id"
        TEXT name
        TEXT color
        TEXT status "active, paused, done"
        TEXT start_date
        TEXT end_date
    }
    planner_tasks {
        TEXT id PK
        INTEGER owner_id FK "-> accounts.id"
        TEXT project_id "NULL 허용"
        TEXT title
        TEXT status "todo, doing, review, done"
        TEXT priority
        INTEGER assignee_id
        REAL position
        TEXT tags
    }
    planner_events {
        TEXT id PK
        INTEGER owner_id FK "-> accounts.id"
        TEXT project_id "NULL 허용"
        TEXT title
        TEXT start
        TEXT end
        INTEGER all_day
    }
```

#### ERD 4. Lean 증명 · 아카이브 · 함수 검증 · 그래프 동기화

Lean 4 정리(`theorems`)와 명제 중복 제거(`theorem_statements`), 선언 재사용 아카이브(`lean_archives`·`lean_archive_statements`·`lean_symbols`), 소스 함수 1:1 검증(`function_verifications`), 그리고 `AFTER INSERT` 트리거로 연결되는 Neo4j 동기화 큐(`proof_sync_queue`, `proof_sync_offsets`)의 관계입니다.

```mermaid
erDiagram
    accounts ||--o{ theorems : "account_id"
    theorems ||--o{ theorem_statements : "node_id (명제 중복 제거)"
    accounts ||--o{ workspace_axioms : "account_id"
    accounts ||--o{ lean_archives : "account_id"
    lean_archives ||--o| lean_archive_statements : "archive_id"
    lean_archives ||--o{ lean_symbols : "archive_id"
    accounts ||--o{ function_verifications : "owner_id, verified_by"
    theorems ||..o{ proof_sync_queue : "AFTER INSERT 트리거"
    lean_archives ||..o{ proof_sync_queue : "AFTER INSERT 트리거"
    proof_sync_offsets ||..o{ proof_sync_queue : "sequence 소비 추적"

    accounts {
        INTEGER id PK
        TEXT email UK
        INTEGER vm_id UK
    }
    theorems {
        INTEGER account_id PK "FK -> accounts.id"
        TEXT node_id PK
        TEXT name
        TEXT content_hash
        TEXT path
        TEXT dependencies
    }
    theorem_statements {
        INTEGER account_id PK "FK -> theorems.account_id"
        TEXT statement_key PK
        TEXT node_id FK "-> theorems.node_id"
    }
    workspace_axioms {
        INTEGER account_id PK "FK -> accounts.id"
        TEXT node_id UK "UNIQUE (account_id, node_id)"
        TEXT name PK
        TEXT content_hash
        TEXT dependencies
    }
    lean_archives {
        INTEGER account_id PK "FK -> accounts.id"
        TEXT id PK
        TEXT source
        TEXT prerequisites
        TEXT bindings
    }
    lean_archive_statements {
        INTEGER account_id PK "FK -> lean_archives.account_id"
        TEXT archive_id PK "FK -> lean_archives.id"
        TEXT statements
    }
    lean_symbols {
        INTEGER account_id PK "FK -> lean_archives.account_id"
        TEXT name PK
        TEXT archive_id PK "FK -> lean_archives.id"
        TEXT short_name
    }
    function_verifications {
        INTEGER owner_id PK "FK -> accounts.id"
        TEXT path PK
        TEXT function_key PK
        TEXT lean_path UK "UK (owner_id, lean_path, lean_decl)"
        TEXT lean_decl UK
        TEXT status "verified, failed"
        INTEGER verified_by FK "-> accounts.id"
    }
    proof_sync_queue {
        INTEGER sequence PK
        TEXT table_name
        TEXT row_key
        INTEGER queued_at
    }
    proof_sync_offsets {
        TEXT consumer PK
        INTEGER sequence
    }
```

#### ERD 5. 에이전트 검토 · 워크플로우 · 실시간 공동 편집

명령 센터의 검토 작업·단계·피드백·부하 한도와 범주론적 멀티-에이전트 배선도(`agent_workflows`), 그리고 Yjs 실시간 공동 편집(`staged_docs`, `staged_doc_updates`) 구조입니다. *(기동 시 비워지는 레거시 `staged_files`는 아래 2.3절에서 별도 명세합니다.)*

```mermaid
erDiagram
    accounts ||--o{ agent_reviews : "owner, reviewer"
    agent_reviews ||--o{ review_steps : "task"
    agent_reviews ||--o{ review_feedback : "task"
    accounts ||--o{ review_capacity : "owner, reviewer"
    accounts ||--o{ agent_workflows : "owner_id"
    accounts ||--o{ staged_docs : "owner_id"
    staged_docs ||..o{ staged_doc_updates : "doc_id (논리 참조)"

    accounts {
        INTEGER id PK
        TEXT email UK
        INTEGER vm_id UK
    }
    agent_reviews {
        INTEGER id PK
        INTEGER owner FK "-> accounts.id"
        INTEGER reviewer FK "-> accounts.id"
        TEXT path
        TEXT state "queued, running, review, approved"
        TEXT understanding
        TEXT worker
        INTEGER lease
        INTEGER revision
    }
    review_steps {
        INTEGER task PK "FK -> agent_reviews.id"
        INTEGER position PK
        TEXT instruction
        TEXT result
    }
    review_feedback {
        INTEGER id PK
        INTEGER task FK "-> agent_reviews.id"
        INTEGER revision
        TEXT action
        TEXT value
        INTEGER recorded
    }
    review_capacity {
        INTEGER owner PK "FK -> accounts.id"
        INTEGER reviewer PK "FK -> accounts.id"
        INTEGER capacity
    }
    agent_workflows {
        TEXT id PK
        INTEGER owner_id FK "-> accounts.id"
        TEXT name
        TEXT spec_json
        INTEGER updated_at
    }
    staged_docs {
        INTEGER owner_id PK "FK -> accounts.id"
        TEXT path PK
        TEXT doc_id UK
        TEXT disk_etag
        TEXT snapshot
        INTEGER chunked
    }
    staged_doc_updates {
        TEXT doc_id PK
        INTEGER seq PK
        TEXT data
    }
```

#### ERD 6. 범주형 DB (`qnb_{계정ID}_{DB명}`, MySQL)

예시는 [`examples/categorical-database.cat`](../examples/categorical-database.cat)의 `Emp` 스키마(`Employee`, `Department`, 순환 외래 키 `manager` / `worksIn` / `secretary`)와 이를 검증하는 SQL 뷰 `I$violations` 기준입니다.

```mermaid
erDiagram
    _qnb_instances ||..o{ "I.Department" : "definition이 스키마·행 수 기술"
    _qnb_instances ||..o{ "I.Employee" : "definition이 스키마·행 수 기술"
    _qnb_instances ||..o{ _qnb_migrations : "이주 이력 기록"
    "I.Department" ||--o{ "I.Employee" : "worksIn (FK)"
    "I.Employee" ||--o{ "I.Employee" : "manager (자기참조 FK)"
    "I.Employee" ||--o{ "I.Department" : "secretary (상호참조 FK)"
    "I.Employee" ||..o{ "I$violations" : "경로 등식 좌·우변 평가"
    "I.Department" ||..o{ "I$violations" : "경로 등식 좌·우변 평가"

    "I.Employee" {
        VARCHAR id PK "최대 512자"
        VARCHAR manager FK "-> I.Employee.id"
        VARCHAR worksIn FK "-> I.Department.id"
        LONGTEXT name
        BIGINT salary
    }
    "I.Department" {
        VARCHAR id PK "최대 512자"
        VARCHAR secretary FK "-> I.Employee.id"
        LONGTEXT title
    }
    "I$violations" {
        CHAR equation "위반 등식명"
        CHAR entity "시작 엔티티명"
        VARCHAR row_id "위반 행 id"
        CHAR lhs "좌변 평가값"
        CHAR rhs "우변 평가값"
    }
    _qnb_instances {
        VARCHAR instance PK "최대 255자"
        VARCHAR schema_name
        JSON definition
        VARCHAR origin
        JSON row_counts
        TIMESTAMP updated_at "마이크로초(6)"
    }
    _qnb_migrations {
        BIGINT id PK "AUTO_INCREMENT"
        TEXT source_db
        TEXT source_instance
        TEXT source_schema
        TEXT target_instance
        TEXT target_schema
        TEXT operator "delta, sigma, pi"
        JSON mapping_def
        JSON summary
        TIMESTAMP created_at "마이크로초(6)"
    }
```

---

### 2.3 전체 테이블 상세 명세 (컬럼 행렬)

> **공통 컬럼 규칙:** 아래 **앱 테이블 37개**는 RDS MySQL `qnb` 데이터베이스에 미러링될 때 모든 테이블의 첫 번째 컬럼으로 `_rowid BIGINT PRIMARY KEY`가 자동 추가됩니다. RDS 미러에서는 `_rowid`만 기본 키로 두고 나머지 `PK`/`FK`/`UNIQUE`/`CHECK` 제약은 인메모리 SQLite가 직접 검사하며, 원본 DDL은 `_sqlite_schema`에 저장되어 재기동 시 그대로 복원됩니다.

#### 전체 테이블 빠른 색인 (45개 객체)

| 도메인 | 테이블 / 객체 | 저장 위치 | 핵심 역할 |
|---|---|---|---|
| 미러 메타·내부 | `backend_meta` | MySQL `qnb` | 클라우드(RDS) vs 로컬 최신 백엔드 에포크 관리 |
| 미러 메타·내부 | `_sqlite_schema` | MySQL `qnb` | 인메모리 SQLite 원본 DDL(`table`/`index`/`trigger`/`view`) 보관 |
| 미러 메타·내부 | `_qnb_changes` | SQLite 전용 | write-behind 대기 변경 `(테이블, rowid)` 큐 |
| 미러 메타·내부 | `_qnb_meta` | SQLite 전용 | 현재 백엔드 이름 및 레거시 임포트 플래그 보관 |
| 계정·인증·보안 | `accounts` | SQLite ↔ MySQL `qnb` | 사용자 계정, 비밀번호 해시, 전용 VM ID, 이메일 인증 상태 |
| 계정·인증·보안 | `account_profiles` | SQLite ↔ MySQL `qnb` | `닉네임#4자리태그` 고유 핸들 |
| 계정·인증·보안 | `sessions` | SQLite ↔ MySQL `qnb` | 브라우저 로그인 세션 및 선택된 워크스페이스 소유자 |
| 계정·인증·보안 | `account_mfa` | SQLite ↔ MySQL `qnb` | TOTP 2단계 인증 시크릿 및 복구 코드 해시 |
| 계정·인증·보안 | `passkeys` | SQLite ↔ MySQL `qnb` | WebAuthn 패스키 공개키 및 서명 카운터 |
| 계정·인증·보안 | `auth_challenges` | SQLite ↔ MySQL `qnb` | 패스키·MFA 로그인/등록 1회용 챌린지(TTL 300초) |
| 계정·인증·보안 | `email_verifications` | SQLite ↔ MySQL `qnb` | 6자리 인증 코드·링크 토큰 해시 및 재발송 속도 제한 로그 |
| 계정·인증·보안 | `qr_login_sessions` | SQLite ↔ MySQL `qnb` | 모바일 QR 로그인 승인 상태(TTL 180초) |
| 계정·인증·보안 | `mcp_tokens` | SQLite ↔ MySQL `qnb` | CLI 에이전트용 Bearer 토큰 해시 및 마지막 사용 시각 |
| 계정·인증·보안 | `account_agent_keys` | SQLite ↔ MySQL `qnb` | 암호화된 계정별 Gemini API 키 및 기본 모델 설정 |
| 계정·인증·보안 | `app_secrets` | SQLite ↔ MySQL `qnb` | 내부 암호화 마스터 키/페퍼(`QNB_SECRET_KEY` 미지정 시) |
| 공유 워크스페이스 | `workspace_invites` | SQLite ↔ MySQL `qnb` | 워크스페이스 이메일 초대 및 수락/거절 상태 |
| 채팅·파일 | `chat_categories` | SQLite ↔ MySQL `qnb` | 워크스페이스 채널 카테고리 및 정렬 순서 |
| 채팅·파일 | `chat_category_seeds` | SQLite ↔ MySQL `qnb` | 워크스페이스별 기본 카테고리 1회 시드 완료 마커 |
| 채팅·파일 | `chat_channels` | SQLite ↔ MySQL `qnb` | 텍스트/음성 채널 목록 |
| 채팅·파일 | `chat_messages` | SQLite ↔ MySQL `qnb` | 채팅 메시지 본문 및 첨부 파일 ID 목록 |
| 채팅·파일 | `chat_files` | SQLite ↔ MySQL `qnb` | 채팅 첨부 파일 청크 업로드 및 MIME/용량 메타데이터 |
| 플래너·일정 | `planner_projects` | SQLite ↔ MySQL `qnb` | 워크스페이스 프로젝트 메타데이터 |
| 플래너·일정 | `planner_tasks` | SQLite ↔ MySQL `qnb` | 칸반 보드 작업 카드 |
| 플래너·일정 | `planner_events` | SQLite ↔ MySQL `qnb` | 캘린더 일정 항목 |
| Lean 증명·검증 | `theorems` | SQLite ↔ MySQL `qnb` | 검증 통과 Lean 정리 원본, SHA-256 해시, 의존성 목록 |
| Lean 증명·검증 | `theorem_statements` | SQLite ↔ MySQL `qnb` | 정규화 명제 AST 지문 기반 정리 중복 제거 매핑 |
| Lean 증명·검증 | `workspace_axioms` | SQLite ↔ MySQL `qnb` | 워크스페이스 허용 공리 선언 |
| Lean 증명·검증 | `lean_archives` | SQLite ↔ MySQL `qnb` | 다른 노트북에서 선언 재사용을 위한 Lean 스냅샷 아카이브 |
| Lean 증명·검증 | `lean_archive_statements` | SQLite ↔ MySQL `qnb` | 아카이브 내 커널 확정 명제 AST 및 스팬 목록 |
| Lean 증명·검증 | `lean_symbols` | SQLite ↔ MySQL `qnb` | Lean 전체/짧은 이름 → 아카이브 ID 색인 |
| Lean 증명·검증 | `function_verifications` | SQLite ↔ MySQL `qnb` | Python/Rust 등 소스 함수 ↔ Lean 정리 1:1 검증 결과 |
| Lean 증명·검증 | `proof_sync_queue` | SQLite ↔ MySQL `qnb` | Neo4j 투영 대기 큐 (`PROOF_TABLES` INSERT 트리거 적재) |
| Lean 증명·검증 | `proof_sync_offsets` | SQLite ↔ MySQL `qnb` | 소비자(`neo4j`)별 마지막 투영 시퀀스 오프셋 |
| 에이전트 검토 | `agent_reviews` | SQLite ↔ MySQL `qnb` | 파일 단위 MCP 에이전트 검토 작업·임대·상태 머신 |
| 에이전트 검토 | `review_steps` | SQLite ↔ MySQL `qnb` | 검토 작업의 세부 단계 지시 및 에이전트 수행 결과 |
| 에이전트 검토 | `review_feedback` | SQLite ↔ MySQL `qnb` | 검토자 동작(`understanding`, `rework`, `approve`) 감사 이력 |
| 에이전트 검토 | `review_capacity` | SQLite ↔ MySQL `qnb` | 워크스페이스·검토자별 동시 작업 한도(1~5, 기본 2) |
| 에이전트 검토 | `agent_workflows` | SQLite ↔ MySQL `qnb` | 범주론적 멀티-에이전트 배선도 JSON 저장소 |
| 실시간 공동 편집 | `staged_docs` | SQLite ↔ MySQL `qnb` | 열린 파일의 디스크 기준 본문 및 Yjs 상태 스냅샷 |
| 실시간 공동 편집 | `staged_doc_updates` | SQLite ↔ MySQL `qnb` | 스냅샷 이후 누적된 Yjs 증분 업데이트 |
| 실시간 공동 편집 | `staged_files` | SQLite ↔ MySQL `qnb` | 구 Automerge 스테이징(기동 시 flush 후 비워지는 레거시) |
| 범주형 DB | `_qnb_instances` | MySQL `qnb_<n>_<db>` | 저장된 범주형 인스턴스 스키마 정의 및 행 수 카탈로그 |
| 범주형 DB | `_qnb_migrations` | MySQL `qnb_<n>_<db>` | Δ/Σ/Π 스키마 이주 이력 |
| 범주형 DB | `I.<Entity>` *(동적)* | MySQL `qnb_<n>_<db>` | 인스턴스 `I`의 엔티티별 실체 테이블 |
| 범주형 DB | `I$violations` *(뷰)* | MySQL `qnb_<n>_<db>` | 경로 등식(`eq`) 위반 행을 DB 내부에서 재계산하는 뷰 |

---

#### 1) 미러 메타 · 인메모리 SQLite 내부 테이블 (4개)

이 그룹의 4개 테이블은 사용자 비즈니스 데이터가 아니라 **저장소 동기화 엔진 자체의 상태**를 관리합니다. `backend_meta`와 `_sqlite_schema`는 MySQL `qnb` 데이터베이스에만 존재하며, `_qnb_changes`와 `_qnb_meta`는 메모리 SQLite 내부에만 존재하고 MySQL로 미러링되지 않습니다(`memdb.INTERNAL = ("sqlite_", "_qnb_")`).

##### `backend_meta` — 클라우드(RDS) vs 로컬 최신 백엔드 판별 메타
- **역할:** 클라우드(RDS)와 로컬 MySQL 중 어느 쪽이 가장 최근에 쓰기를 수행했는지 단조 증가하는 `epoch`와 `superseded` 플래그로 기록합니다. 기동 시 `dbbackend.select()`가 양쪽 값을 비교해 오래된 쪽으로 서비스하거나 새 데이터를 덮어쓰는 Split-Brain을 막습니다.
- **저장 위치:** MySQL `qnb` 전용 | **소스:** [`qnb/appdb.py`](../qnb/appdb.py#L150-L155)

| 컬럼명 | MySQL 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|
| `id` | `INTEGER` | `PRIMARY KEY`, `CHECK (id = 1)` | — | 단일 행 보장용 고정 식별자 (항상 `1`) |
| `epoch` | `BIGINT` | `NOT NULL` | — | 활성 백엔드가 전환되거나 초기화될 때마다 증가하는 세대 번호 |
| `superseded` | `BOOLEAN` | `NOT NULL` | `FALSE` | 다른 쪽 백엔드가 더 높은 `epoch`로 운영을 인계받았으면 `TRUE` |
| `updated_at` | `TIMESTAMP(6)` | `NOT NULL` | `CURRENT_TIMESTAMP(6)` | 마지막 메타 갱신 시각 (마이크로초 정밀도, UTC) |

##### `_sqlite_schema` — 인메모리 SQLite 원본 DDL 스냅샷
- **역할:** MySQL 미러 테이블에는 외래 키·`UNIQUE`·`CHECK`·보조 인덱스·트리거를 두지 않는 대신, 인메모리 SQLite의 `sqlite_master` 원본 DDL을 그대로 보관합니다. 컨테이너 cold start 시 `memdb.hydrate()`가 이 표를 `ord` 순으로 읽어 메모리 DB 구조와 제약을 100% 복원합니다.
- **저장 위치:** MySQL `qnb` 전용 | **소스:** [`qnb/appdb.py`](../qnb/appdb.py#L164-L167), [`qnb/memdb.py`](../qnb/memdb.py#L93-L100)

| 컬럼명 | MySQL 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|
| `name` | `VARCHAR(255)` | `PRIMARY KEY` | — | SQLite 객체 이름 (`sqlite_master.name`) |
| `type` | `VARCHAR(16)` | `NOT NULL` | — | 객체 유형 (`table`, `index`, `trigger`, `view`) |
| `tbl` | `VARCHAR(255)` | `NOT NULL` | — | 대상 테이블 이름 (`sqlite_master.tbl_name`) |
| `ord` | `INTEGER` | `NOT NULL` | — | 재생 순서 (`table`=0, `index`=1, `trigger`/`view`=2 순 정렬 후 `rowid` 순) |
| `sql` | `LONGTEXT` | `NOT NULL` | — | 원래 SQLite `CREATE ...` DDL 전문 |

##### `_qnb_changes` — Write-Behind 변경 캡처 큐
- **역할:** 37개 앱 테이블에 설치된 111개 캡처 트리거(`_qnb_capture_<table>_{insert,update,delete}`)가 트랜잭션 내부에서 변경된 행의 `(tbl, rid)`를 기록하는 큐입니다. 트랜잭션이 롤백되면 함께 롤백되며, `memdb.flush_once()`가 RDS 커밋을 확인한 뒤에만 삭제합니다.
- **저장 위치:** 인메모리 SQLite 전용 (미러 제외) | **소스:** [`qnb/memdb.py`](../qnb/memdb.py#L189-L196)

| 컬럼명 | SQLite 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|
| `seq` | `INTEGER` | `PRIMARY KEY` | 자동 증가 | 변경 발생 순번 (batch flush 후 `seq <= last`로 일괄 삭제) |
| `tbl` | `TEXT` | `NOT NULL` | — | 변경이 일어난 앱 테이블 이름 |
| `rid` | `INTEGER` | `NOT NULL` | — | 변경된 행의 SQLite `rowid` (`UPDATE` 시 `OLD.rowid`와 `NEW.rowid` 모두 기록) |

##### `_qnb_meta` — 인메모리 런타임 상태 플래그
- **역할:** 동일 컨테이너 안에서 Gunicorn 워커만 재시작(warm restart)됐을 때 이미 메모리에 하이드레이션된 백엔드 선택을 유지하고, 최초 1회 레거시 SQLite 임포트 시 전량 push가 완료됐는지 확인하는 내부 KV 저장소입니다.
- **저장 위치:** 인메모리 SQLite 전용 (미러 제외) | **소스:** [`qnb/memdb.py`](../qnb/memdb.py#L232-L243)

| 컬럼명 | SQLite 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|
| `key` | `TEXT` | `PRIMARY KEY` | — | 메타 키 (`'backend'` = `'cloud'`\|`'local'`, `'push_all'` = `'1'`) |
| `value` | `TEXT` | — | `NULL` | 메타 값 |

---

#### 2) 계정 · 인증 · 보안 (11개)

모든 사용자 식별·인증 수단(비밀번호, 세션 쿠키, TOTP MFA, WebAuthn 패스키, 이메일 인증, QR 로그인, CLI MCP 토큰, 암호화된 Gemini API 키)을 다룹니다. 워크스페이스 소유의 기준점인 `accounts.id`를 다른 모든 도메인이 외래 키로 참조합니다.

##### `accounts` — 사용자 계정 및 전용 VM 할당 마스터
- **역할:** QNB의 최상위 엔티티로, 로그인 이메일, 해시 비밀번호, 계정당 1개 할당되는 Cloud Hypervisor VM 식별자(`vm_id`), 이메일 인증 여부를 저장합니다. 가입 시 `email_verified = 0`으로 생성되며 인증 완료 전에는 일부 API 접근이 제한됩니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` (`_rowid` 추가) | **소스:** [`qnb/store.py`](../qnb/store.py#L19-L24), [`qnb/identity.py`](../qnb/identity.py#L29-L33) | **인덱스:** `email`/`vm_id` 자동 유니크 인덱스

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `id` | `INTEGER` | `BIGINT` | `PRIMARY KEY AUTOINCREMENT` | 자동 증가 | 내부 계정 ID (다른 모든 도메인의 `account_id`/`owner_id` 기준) |
| `email` | `TEXT` | `LONGTEXT` | `UNIQUE NOT NULL` | — | 소문자 정규화된 로그인 이메일 (최대 254자) |
| `password` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | Werkzeug `generate_password_hash` 결과 문자열 |
| `vm_id` | `INTEGER` | `BIGINT` | `UNIQUE NOT NULL` | — | 계정에 할당된 전용 VM ID (`QNB_VM_ID_BASE` ~ `+QNB_VM_ID_COUNT`) |
| `email_verified` | `INTEGER` | `BIGINT` | `NOT NULL` | `1` *(가입 INSERT 시 `0`)* | 이메일 인증 완료 여부 (`0`=미인증, `1`=완료; 기존 계정은 `1`로 마이그레이션) |
| `email_verified_at` | `INTEGER` | `BIGINT` | — | `NULL` | 이메일 인증을 완료한 Unix 타임스탬프(초) |

##### `account_profiles` — 사용자 닉네임 및 고유 태그 핸들
- **역할:** Discord 스타일의 `닉네임#4자리숫자` 핸들을 저장합니다. 닉네임은 중복 가능하지만 `account_profiles_handle` 유니크 인덱스로 `(lower(nickname), tag)` 조합을 전역 유일하게 보장합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L25-L28), [`qnb/identity.py`](../qnb/identity.py#L26-L53) | **인덱스:** `account_profiles_handle` (`UNIQUE` on `(lower(nickname), tag)`)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `account_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY`, `FK -> accounts(id)` | — | 계정 ID (1:1 대응) |
| `nickname` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | 채팅·협업 커서·터미널에 표시되는 닉네임(1~32자) |
| `tag` | `TEXT` | `LONGTEXT` | `UK (lower(nickname), tag)` | `NULL` *(초기화 시 4자리 부여)* | 1000~9999 사이 4자리 숫자 태그 문자열 |

##### `sessions` — 브라우저 로그인 세션 및 활성 워크스페이스 컨텍스트
- **역할:** `qnb_session` HttpOnly 쿠키 토큰의 SHA-256 해시를 저장해 요청마다 로그인 사용자와 현재 작업 중인 워크스페이스를 판별합니다. 원문 토큰은 저장하지 않으며, 만료된 세션(`expires <= now`)은 새 로그인 시 정리됩니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L29-L36) | **인덱스:** `sessions_account(account_id)`, `sessions_expires(expires)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `token_hash` | `TEXT` | `LONGTEXT` | `PRIMARY KEY` | — | 쿠키 세션 토큰의 SHA-256 hex 다이제스트 |
| `account_id` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)` | — | 로그인한 사용자 계정 ID |
| `expires` | `INTEGER` | `BIGINT` | `NOT NULL` | — | 세션 만료 Unix 타임스탬프 (발급 후 7일) |
| `workspace_owner_id` | `INTEGER` | `BIGINT` | `FK -> accounts(id)` | `NULL` | 현재 전환해 보고 있는 워크스페이스 소유자 ID (`NULL`이면 본인) |

##### `account_mfa` — TOTP 2단계 인증 설정
- **역할:** 계정별 TOTP(Time-based OTP) 시크릿 키와 활성화 여부, 일회용 복구 코드 해시 목록을 보관합니다. 이미 `enabled = 1`인 상태에서는 세션 탈취 후 임의 덮어쓰기를 막기 위해 재설정을 거부합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L46-L52)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `account_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY`, `FK -> accounts(id)` | — | 계정 ID |
| `secret` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | Base32 인코딩된 TOTP 공유 비밀키 |
| `enabled` | `INTEGER` | `BIGINT` | `NOT NULL` | `0` | 활성화 여부 (`0`=미활성, `1`=활성) |
| `recovery_hashes` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'[]'` | 사용 가능한 복구 코드 SHA-256 해시의 JSON 배열 |
| `updated_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 설정/복구코드 사용 최종 시각 |

##### `passkeys` — WebAuthn 패스키 자격 증명
- **역할:** FIDO2/WebAuthn 생체·보안키 로그인에 사용되는 공개키와 재전송 방지용 서명 카운터를 저장합니다. 한 계정에 여러 패스키를 등록할 수 있습니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L53-L61) | **인덱스:** `passkeys_account(account_id)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `credential_id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY` | — | WebAuthn Credential ID (Base64URL) |
| `account_id` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)` | — | 패스키 소유 계정 ID |
| `label` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 사용자가 지정한 기기 이름 |
| `public_key` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | COSE/EC2 공개키 JSON 직렬화 문자열 |
| `sign_count` | `INTEGER` | `BIGINT` | `NOT NULL` | `0` | 서명 카운터(증가 여부 검증으로 복제 키 탐지) |
| `created_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 등록 Unix 타임스탬프 |

##### `auth_challenges` — WebAuthn / MFA 1회용 챌린지
- **역할:** 패스키 등록·로그인 및 MFA 중간 단계에서 발급되는 5분(300초) 유효 1회용 챌린지를 보관합니다. `consume_challenge()`가 `BEGIN IMMEDIATE` 안에서 조회 즉시 삭제해 재사용을 차단합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L62-L69) | **인덱스:** `auth_challenges_expires(expires)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `token` | `TEXT` | `LONGTEXT` | `PRIMARY KEY` | — | 클라이언트에 전달하는 챌린지 식별 토큰 |
| `kind` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 챌린지 종류 (`passkey-register`, `passkey-login`, `mfa-login` 등) |
| `account_id` | `INTEGER` | `BIGINT` | — | `NULL` | 대상 계정 ID (비로그인 패스키 발견 시 `NULL` 가능) |
| `challenge` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 난수 챌린지 또는 직렬화된 상태 값 |
| `expires` | `INTEGER` | `BIGINT` | `NOT NULL` | — | 만료 Unix 타임스탬프 |

##### `email_verifications` — 이메일 6자리 인증 코드 및 링크 토큰
- **역할:** 회원가입 또는 재발송 시 생성되는 6자리 코드와 검증 링크 토큰의 HMAC-SHA256 해시(페퍼는 `app_secrets.email_verification_pepper`)를 저장합니다. `attempts`로 오입력 횟수(최대 6회)를 제한하고, `send_log`로 시간당 발송 횟수(최대 5회)를 통제합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/identity.py`](../qnb/identity.py#L35-L43)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `account_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY`, `FK -> accounts(id)` | — | 인증 대기 중인 계정 ID (인증 완료 시 행 삭제) |
| `code_hash` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | HMAC-SHA256으로 해시된 6자리 인증 코드 |
| `token_hash` | `TEXT` | `LONGTEXT` | `UNIQUE NOT NULL` | — | 이메일 인증 링크용 토큰의 HMAC-SHA256 해시 |
| `expires` | `INTEGER` | `BIGINT` | `NOT NULL` | — | 만료 Unix 타임스탬프 (발급 후 30분) |
| `attempts` | `INTEGER` | `BIGINT` | `NOT NULL` | `0` | 코드 검증 실패 누적 횟수 |
| `sent_at` | `INTEGER` | `BIGINT` | `NOT NULL` | — | 최근 메일 발송 시각 (60초 재발송 쿨다운 계산용) |
| `send_log` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | 최근 1시간 내 발송 시각 타임스탬프 CSV 문자열 |

##### `qr_login_sessions` — QR 코드 기반 교차 기기 로그인
- **역할:** PC 브라우저가 `code`와 `poll_secret` 해시를 생성해 QR을 띄우면, 이미 로그인된 모바일 기기가 `/api/auth/qr/approve`로 `account_id`를 채우고 `status='approved'`로 바꿉니다. PC 폴링이 세션을 소모하면 `consumed`로 전환됩니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L70-L77) | **인덱스:** `qr_login_sessions_expires(expires)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `code` | `TEXT` | `LONGTEXT` | `PRIMARY KEY` | — | QR 코드에 담기는 1회용 로그인 코드 |
| `poll_secret` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | PC 폴링 요청자가 같은 세션 개시자인지 확인하는 비밀값의 SHA-256 해시 |
| `account_id` | `INTEGER` | `BIGINT` | `FK -> accounts(id)` | `NULL` | 승인한 모바일 계정의 ID (`pending` 상태에서는 `NULL`) |
| `status` | `TEXT` | `LONGTEXT` | `NOT NULL`, `CHECK (status IN ('pending','approved','consumed'))` | `'pending'` | QR 로그인 진행 상태 |
| `expires` | `INTEGER` | `BIGINT` | `NOT NULL` | — | 만료 Unix 타임스탬프 (180초) |

##### `mcp_tokens` — CLI 에이전트용 MCP Bearer 토큰
- **역할:** Codex, Claude Code, Gemini CLI 등이 `/mcp` 엔드포인트에 접근할 때 쓰는 장기 Bearer 토큰(`qnb_mcp_...`)의 SHA-256 해시를 보관합니다. 원문은 발급 시 1회만 보여주고, 요청이 들어올 때마다 `last_used_at`을 갱신합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L126-L135) | **인덱스:** `mcp_tokens_account(account_id)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `id` | `INTEGER` | `BIGINT` | `PRIMARY KEY AUTOINCREMENT` | 자동 증가 | 토큰 레코드 ID (삭제 시 사용) |
| `account_id` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)` | — | 토큰 발급 계정 ID |
| `label` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 사용자가 지정한 토큰 이름 (최대 48자) |
| `token_hash` | `TEXT` | `LONGTEXT` | `UNIQUE NOT NULL` | — | `qnb_mcp_...` 원문의 SHA-256 해시 |
| `token_prefix` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | UI 목록 식별용 앞 16자 접두어 |
| `created_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 발급 시각 |
| `last_used_at` | `INTEGER` | `BIGINT` | — | `NULL` | 마지막 MCP 인증 시각 |

##### `account_agent_keys` — 암호화된 계정별 Gemini API 키 및 모델 설정
- **역할:** 멀티-에이전트 오케스트레이션(`qnb/catagents.py`)에서 사용자가 등록한 Google Gemini API 키를 Fernet(또는 HMAC+스트림 암호화)으로 암호화해 저장하고 기본 모델 이름을 보관합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L177-L184)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `account_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY`, `FK -> accounts(id)` | — | 계정 ID |
| `provider` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'google-genai'` | AI 제공자 식별자 |
| `key_ciphertext` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | `fernet:...` 또는 `v1:...` 형식의 암호화된 API 키 |
| `key_hint` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | UI 표시용 마스킹 힌트 (예: `AIza…wxyz`) |
| `default_model` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'gemini-flash-latest'` | 에이전트 실행 시 기본 Gemini 모델명 |
| `updated_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 마지막 수정 시각 |

##### `app_secrets` — 내부 암호화 마스터 시크릿 저장소
- **역할:** `QNB_SECRET_KEY` 환경 변수가 비어 있을 때 런타임이 자동 생성한 난수 시크릿(`agent_key_master`, `email_verification_pepper`)을 저장해, 컨테이너가 재시작되더라도 기존에 암호화한 API 키나 발급 중인 인증 코드를 계속 검증할 수 있게 합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L173-L176)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `name` | `TEXT` | `LONGTEXT` | `PRIMARY KEY` | — | 시크릿 용도 이름 |
| `value` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | URL-safe 48바이트 랜덤 문자열 |

---

#### 3) 공유 워크스페이스 (1개)

##### `workspace_invites` — 워크스페이스 협업 초대 및 권한 원장
- **역할:** 워크스페이스 소유자가 다른 사용자를 이메일로 초대하고, 수락(`accepted`) 여부를 기록합니다. `resolve_workspace()`와 `select_workspace()`가 세션 전환 및 파일/채팅/플래너 접근 권한의 단일 판단 근거로 사용하며, 멤버 제거 시 해당 사용자의 `sessions.workspace_owner_id`를 자기 자신으로 되돌립니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L37-L45) | **인덱스:** `workspace_invites_email(invitee_email, status)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `id` | `INTEGER` | `BIGINT` | `PRIMARY KEY AUTOINCREMENT` | 자동 증가 | 초대 레코드 ID |
| `owner_id` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)`, `UNIQUE(owner_id, invitee_email)` | — | 워크스페이스 소유자 계정 ID |
| `invitee_email` | `TEXT` | `LONGTEXT` | `NOT NULL`, `UNIQUE(owner_id, invitee_email)` | — | 초대받은 사용자의 이메일(가입 전에도 초대 가능) |
| `status` | `TEXT` | `LONGTEXT` | `NOT NULL`, `CHECK (status IN ('pending','accepted','declined'))` | `'pending'` | 초대 응답 상태 |
| `created_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 초대 생성/재초대 시각 |

---

#### 4) 채팅 · 파일 (5개)

모든 채팅 데이터는 워크스페이스 소유자(`owner_id`) 기준으로 격리되어, 초대된 협업자도 같은 채널과 히스토리를 공유합니다. 텍스트 메시지와 첨부 파일 메타데이터만 DB에 저장되고, 첨부 파일의 실제 바이트는 `/data/chat-files/<owner_id>/<file_id>`에 직접 기록됩니다.

##### `chat_categories` — 워크스페이스 채널 카테고리
- **역할:** 사이드바에서 텍스트·음성 채널을 묶는 카테고리 폴더 이름과 표시 순서를 저장합니다. 카테고리 삭제 시 하위 채널은 삭제하지 않고 `category_id = NULL`로 미분류 처리합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/channels.py`](../qnb/channels.py#L73-L80)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `owner_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> accounts(id)` | — | 워크스페이스 소유자 ID |
| `id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(2)`, `NOT NULL` | — | 카테고리 ID (`cat-text`, `cat-voice` 등) |
| `name` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 카테고리 표시 이름(1~40자) |
| `position` | `INTEGER` | `BIGINT` | `NOT NULL` | `0` | 정렬 순서 |
| `created_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 생성 Unix 타임스탬프 |

##### `chat_category_seeds` — 기본 카테고리 1회 시드 완료 마커
- **역할:** 워크스페이스가 처음 채팅 레이아웃을 열 때 기본 카테고리(`텍스트 채널`, `음성 채널`)를 한 번만 생성하도록 보장하는 마커 테이블입니다. 사용자가 기본 카테고리를 지웠을 때 재접속 시 다시 살아나는 현상을 방지합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/channels.py`](../qnb/channels.py#L81-L83)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `owner_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY`, `FK -> accounts(id)` | — | 초기 시드가 완료된 워크스페이스 소유자 ID |

##### `chat_channels` — 워크스페이스 텍스트·음성 채널
- **역할:** 워크스페이스별 텍스트 채팅 채널과 WebRTC/바이너리 음성·화면공유 채널의 목록을 저장합니다. 최소 1개 채널은 남도록 마지막 채널 삭제는 애플리케이션에서 거부합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/channels.py`](../qnb/channels.py#L55-L62), [`initialize`](../qnb/channels.py#L109-L121)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `owner_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> accounts(id)` | — | 워크스페이스 소유자 ID |
| `id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(2)`, `NOT NULL` | — | 채널 ID (`general`, `voice` 등) |
| `name` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 채널 이름(1~40자) |
| `kind` | `TEXT` | `LONGTEXT` | `NOT NULL`, `CHECK (kind IN ('text','voice'))` | — | 채널 유형 |
| `created_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 생성 Unix 타임스탬프 |
| `category_id` | `TEXT` | `LONGTEXT` | — | `NULL` | 소속 `chat_categories.id` (미분류 시 `NULL`) |
| `position` | `INTEGER` | `BIGINT` | `NOT NULL` | `0` | 카테고리 내 정렬 순서 |

##### `chat_messages` — 채팅 메시지 본문 및 첨부 목록
- **역할:** 텍스트 채널에 전송된 모든 메시지와 작성 당시의 닉네임·태그 스냅샷, 첨부 파일 메타 JSON을 저장합니다. `chat_messages_channel` 복합 인덱스로 `id < before LIMIT 100` 커서 페이지네이션을 빠르게 처리합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/channels.py`](../qnb/channels.py#L63-L72), [`initialize`](../qnb/channels.py#L109-L121) | **인덱스:** `chat_messages_channel(owner_id, channel_id, id)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `id` | `INTEGER` | `BIGINT` | `PRIMARY KEY AUTOINCREMENT` | 자동 증가 | 메시지 순번 ID (시간순 커서 기준) |
| `owner_id` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)` | — | 워크스페이스 소유자 ID |
| `channel_id` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 대상 채널 ID (`chat_channels.id`) |
| `account_id` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)` | — | 메시지 작성자 계정 ID |
| `nickname` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 전송 시점의 작성자 닉네임 |
| `text` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 메시지 본문 (최대 2,000자) |
| `created_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 전송 Unix 타임스탬프 |
| `tag` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | 전송 시점의 작성자 4자리 태그 |
| `attachments` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'[]'` | 첨부 파일 요약 객체 배열 JSON (최대 10개) |

##### `chat_files` — 채팅 첨부 파일 청크 업로드 및 MIME 메타데이터
- **역할:** 512 KiB 청크 단위로 올라오는 첨부 파일의 진행 상태(`received`), 워크스페이스 1 GiB 용량 한도 합산, 파일 바이트 시그니처(`sniff_type`) 기반 실제 MIME 판별 결과를 저장합니다. 실제 파일 바이트는 `/data/chat-files/<owner_id>/<id>`에 저장됩니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/channels.py`](../qnb/channels.py#L84-L97) | **인덱스:** `chat_files_incomplete(owner_id, complete, created_at)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `owner_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> accounts(id)` | — | 워크스페이스 소유자 ID |
| `id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(2)`, `NOT NULL` | — | 24자리 hex 파일 식별자 |
| `account_id` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)` | — | 업로더 계정 ID |
| `name` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 원본 파일명(1~120자) |
| `mime` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 완료 시 서버가 바이트 헤더로 재검증한 MIME 타입 |
| `kind` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'file'` | UI 렌더링 유형 (`image`, `video`, `audio`, `pdf`, `file`) |
| `size` | `INTEGER` | `BIGINT` | `NOT NULL` | — | 전체 파일 크기(바이트, 최대 50 MiB) |
| `received` | `INTEGER` | `BIGINT` | `NOT NULL` | `0` | 지금까지 디스크에 기록된 누적 바이트 수 |
| `complete` | `INTEGER` | `BIGINT` | `NOT NULL` | `0` | 업로드 완료 여부 (`0`=진행중, `1`=완료) |
| `created_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 업로드 시작 시각 (1시간 지난 미완료 파일은 정리 대상) |

---

#### 5) 플래너 · 일정 (3개)

워크스페이스 소유자(`owner_id`) 단위로 프로젝트, 칸반 작업 카드, 캘린더 일정을 관리합니다. 변경 사항은 채널 WebSocket 허브로 브로드캐스트되어 열린 IDE 탭에 실시간 반영됩니다.

##### `planner_projects` — 워크스페이스 프로젝트
- **역할:** 칸반 작업과 캘린더 일정을 묶는 프로젝트 단위(최대 200개/워크스페이스)를 저장합니다. 프로젝트 삭제 시 연결된 작업·일정은 삭제되지 않고 `project_id = NULL`로 분리됩니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/planner.py`](../qnb/planner.py#L16-L28) | **인덱스:** `planner_projects_owner(owner_id)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY` | — | 16자리 hex 프로젝트 ID |
| `owner_id` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)` | — | 워크스페이스 소유자 ID |
| `name` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 프로젝트 이름 (최대 80자) |
| `color` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'#4338CA'` | `#RRGGBB` 배지 색상 |
| `description` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | 설명 (최대 2,000자) |
| `status` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'active'` | 프로젝트 상태 (`active`, `paused`, `done`) |
| `start_date` | `TEXT` | `LONGTEXT` | — | `NULL` | 시작일 (`YYYY-MM-DD`) |
| `end_date` | `TEXT` | `LONGTEXT` | — | `NULL` | 종료일 (`YYYY-MM-DD`) |
| `created_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 생성 Unix 타임스탬프 |
| `updated_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 수정 Unix 타임스탬프 |

##### `planner_tasks` — 칸반 작업 카드
- **역할:** `todo`/`doing`/`review`/`done` 4단계 칸반 보드의 작업 항목(최대 3,000개/워크스페이스)을 저장합니다. 드래그 앤 드롭 정렬 순서를 위해 `position`에 실수(`REAL`)를 사용하며, `done`으로 전환 시 `completed_at`을 기록합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/planner.py`](../qnb/planner.py#L29-L48) | **인덱스:** `planner_tasks_owner(owner_id, status, position)`, `planner_tasks_project(owner_id, project_id)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY` | — | 16자리 hex 작업 ID |
| `owner_id` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)` | — | 워크스페이스 소유자 ID |
| `project_id` | `TEXT` | `LONGTEXT` | — | `NULL` | 소속 `planner_projects.id` |
| `title` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 작업 제목 (최대 200자) |
| `description` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | 상세 설명 (최대 4,000자) |
| `status` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'todo'` | 상태 (`todo`, `doing`, `review`, `done`) |
| `priority` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'medium'` | 우선순위 (`low`, `medium`, `high`, `urgent`) |
| `assignee_id` | `INTEGER` | `BIGINT` | — | `NULL` | 담당자 계정 ID (워크스페이스 멤버) |
| `start_date` | `TEXT` | `LONGTEXT` | — | `NULL` | 시작일 (`YYYY-MM-DD`) |
| `due_date` | `TEXT` | `LONGTEXT` | — | `NULL` | 마감일 (`YYYY-MM-DD`) |
| `position` | `REAL` | `DOUBLE` | `NOT NULL` | `0` | 칸반 열 내 정렬 순서(부동소수점) |
| `tags` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'[]'` | 태그 문자열 JSON 배열 (최대 10개) |
| `created_by` | `INTEGER` | `BIGINT` | — | `NULL` | 생성자 계정 ID |
| `created_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 생성 Unix 타임스탬프 |
| `updated_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 수정 Unix 타임스탬프 |
| `completed_at` | `INTEGER` | `BIGINT` | — | `NULL` | `done` 상태 진입 시각 (`done`에서 벗어나면 `NULL`) |

##### `planner_events` — 캘린더 일정
- **역할:** 워크스페이스 공유 캘린더 일정(최대 3,000개/워크스페이스)을 저장합니다. 종일 일정(`YYYY-MM-DD`)과 시간 지정 일정(`YYYY-MM-DDTHH:MM`)을 모두 지원합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/planner.py`](../qnb/planner.py#L49-L65) | **인덱스:** `planner_events_owner(owner_id, start)`, `planner_events_project(owner_id, project_id)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY` | — | 16자리 hex 일정 ID |
| `owner_id` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)` | — | 워크스페이스 소유자 ID |
| `project_id` | `TEXT` | `LONGTEXT` | — | `NULL` | 연결된 `planner_projects.id` |
| `title` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 일정 제목 (최대 200자) |
| `description` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | 설명 (최대 2,000자) |
| `start` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 시작 날짜/시각 (`YYYY-MM-DD[THH:MM]`) |
| `end` | `TEXT` | `LONGTEXT` | — | `NULL` | 종료 날짜/시각 |
| `all_day` | `INTEGER` | `BIGINT` | `NOT NULL` | `1` | 종일 일정 여부 (`1`=종일, `0`=시간 지정) |
| `color` | `TEXT` | `LONGTEXT` | — | `NULL` | 사용자 지정 색상(`#RRGGBB`) |
| `created_by` | `INTEGER` | `BIGINT` | — | `NULL` | 생성자 계정 ID |
| `created_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 생성 Unix 타임스탬프 |
| `updated_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 수정 Unix 타임스탬프 |

---

#### 6) Lean 증명 · 함수 검증 · 그래프 동기화 (9개)

Lean 4 셀 실행으로 검증된 정리와 공리를 저장하고, **이름이 달라도 수학적 명제가 동일하면 중복 저장을 방지**(`theorem_statements`)하며, 다른 노트북에서 선언을 가져다 쓸 때 원본 아카이브를 복원(`lean_archives`, `lean_archive_statements`, `lean_symbols`)합니다. 또한 `theorems`가 저장되면 트리거가 `proof_sync_queue`에 기록해 Neo4j 의존 그래프를 비동기 갱신합니다.

##### `theorems` — 검증 완료 Lean 정리 마스터
- **역할:** `sorry`와 비허용 공리 없이 Lean 커널을 통과한 정리의 선언 원문, UTF-8 SHA-256 해시, 참조 의존 정리/공리 목록을 저장합니다. 삽입 시 `queue_theorems_insert` 트리거가 자동으로 `proof_sync_queue`에 투영 작업을 적재합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L198-L209) | **인덱스:** `theorem_name(account_id, name)` | **트리거:** `queue_theorems_insert`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `account_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> accounts(id)` | — | 정리 소유 계정 ID |
| `node_id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(2)`, `NOT NULL` | — | 정리 그래프 노드 고유 ID (해시 기반) |
| `name` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 전체 Lean 선언 이름 |
| `content_hash` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 선언 범위 UTF-8 소스의 SHA-256 해시 |
| `source` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 정리 Lean 소스 원문 |
| `path` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 정리가 검증된 워크스페이스 파일 경로 |
| `dependencies` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 의존하는 정리/공리/외부 선언 객체 배열 JSON |
| `saved_at` | `TEXT` | `LONGTEXT` | `NOT NULL` | `CURRENT_TIMESTAMP` | 저장 UTC 시각 문자열 |

##### `theorem_statements` — 명제 지문 기반 정리 중복 제거 매핑
- **역할:** 바인더 이름·유니버스 레벨 이름·메타데이터를 정규화해 계산한 명제 AST 지문(`statement_key`)을 기존 `theorems.node_id`에 연결합니다. 같은 계정에서 동일한 명제를 다른 이름으로 다시 증명하면 새 노드를 만들지 않고 기존 정리를 재사용합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L864-L873)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `account_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> theorems(account_id, node_id)` | — | 계정 ID |
| `statement_key` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(2)`, `NOT NULL` | — | 정규화된 명제 지문 (로컬 문맥 의존 시 `archive_id` 포함 해시) |
| `node_id` | `TEXT` | `LONGTEXT` | `NOT NULL`, `FK -> theorems(account_id, node_id)` | — | 매핑되는 기존 `theorems.node_id` |

##### `workspace_axioms` — 워크스페이스 사용자 공리
- **역할:** 사용자가 명시적으로 등록한 공리(`axiom`)를 보관하며, 정리 그래프와 다른 셀의 선언 복원 시 함께 참조됩니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L78-L88)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `account_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> accounts(id)` | — | 소유 계정 ID |
| `node_id` | `TEXT` | `LONGTEXT` | `NOT NULL`, `UNIQUE(account_id, node_id)` | — | 그래프 노드 ID (`axiom:...`) |
| `name` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(2)`, `NOT NULL` | — | 공리 선언 이름 |
| `content_hash` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 공리 소스 SHA-256 해시 |
| `source` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 공리 Lean 원문 |
| `dependencies` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'[]'` | 의존 선언 목록 JSON |
| `created_at` | `TEXT` | `LONGTEXT` | `NOT NULL` | `CURRENT_TIMESTAMP` | 등록/갱신 UTC 시각 |

##### `lean_archives` — 선언 복원용 Lean 실행 아카이브
- **역할:** 셀에서 실행한 Lean 문서 전체와 당시 가져온 선행 스냅샷(`prerequisites`), 이름→노드 ID 바인딩(`bindings`)을 저장합니다. 다른 노트북에서 과거 선언 이름을 쓰면 이 아카이브를 꺼내 Lean 환경에 재주입합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L210-L217) | **트리거:** `queue_lean_archives_insert`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `account_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> accounts(id)` | — | 계정 ID |
| `id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(2)`, `NOT NULL` | — | 아카이브 내용(문서·선행·바인딩) SHA-256 해시 ID |
| `source` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 실행 당시 Lean 문서 원문 |
| `prerequisites` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 참조한 선행 선언 스냅샷 목록 JSON |
| `bindings` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 선언 이름 → `theorems.node_id` 매핑 JSON |

##### `lean_archive_statements` — 아카이브 커널 확정 명제 AST
- **역할:** 각 `lean_archives` 안의 정리 스팬(`span`)과 Lean 커널이 확정한 명제 AST(`statement`)를 별도 테이블에 보관합니다. 이전 스냅샷과 동일한 명제·원본인지 검증(`restore_archive_source`)할 때 사용합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L218-L224) | **트리거:** `queue_lean_archive_statements_insert`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `account_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> lean_archives(account_id, id)` | — | 계정 ID |
| `archive_id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(2)`, `NOT NULL`, `FK -> lean_archives(account_id, id)` | — | 대상 아카이브 ID |
| `statements` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | `[{span, statement}, ...]` JSON 배열 |

##### `lean_symbols` — Lean 선언 이름 → 아카이브 색인
- **역할:** Lean 셀에서 미해석 식별자가 나오면 `lookup_declaration()`이 이 색인에서 전체 이름(`name`) 또는 모호하지 않은 짧은 이름(`short_name`)으로 가장 최근 아카이브를 조회합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L225-L233) | **인덱스:** `lean_symbol_short_name(account_id, short_name)` | **트리거:** `queue_lean_symbols_insert`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `account_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> accounts(id), lean_archives(account_id, id)` | — | 계정 ID |
| `name` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(2)`, `NOT NULL` | — | 전체 선언 이름 (예: `MyNs.identity`) |
| `short_name` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 마지막 `.` 뒤의 짧은 이름 (예: `identity`) |
| `archive_id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(3)`, `NOT NULL`, `FK -> lean_archives(account_id, id)` | — | 선언이 정의된 아카이브 ID |

##### `function_verifications` — 소스 함수 ↔ Lean 정리 1:1 검증 매핑
- **역할:** 워크스페이스의 Python/Rust 등 소스 코드 함수 하나와 Lean 정리 선언 하나를 1:1로 바인딩하고 검증 결과(`verified`/`failed`)를 저장합니다. `UNIQUE(owner_id, lean_path, lean_decl)` 제약으로 하나의 Lean 정리가 두 함수에 중복 연결되는 것을 원천 차단합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L157-L172)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `owner_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> accounts(id)` | — | 워크스페이스 소유자 ID |
| `path` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(2)`, `NOT NULL` | — | 소스 코드 파일 경로 |
| `function_key` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(3)`, `NOT NULL` | — | 파일 내 함수 고유 키 |
| `function_name` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 함수 표시 이름 |
| `function_hash` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 함수 본문 해시 (변경 감지용) |
| `lean_path` | `TEXT` | `LONGTEXT` | `NOT NULL`, `UNIQUE(owner_id, lean_path, lean_decl)` | — | 연결된 `.lean` 파일 경로 |
| `lean_decl` | `TEXT` | `LONGTEXT` | `NOT NULL`, `UNIQUE(owner_id, lean_path, lean_decl)` | — | 연결된 Lean 정리 선언 이름 |
| `lean_hash` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 검증 당시 Lean 파일 해시 |
| `status` | `TEXT` | `LONGTEXT` | `NOT NULL`, `CHECK (status IN ('verified','failed'))` | — | 검증 통과 여부 |
| `message` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | Lean 검증기 출력 메시지(최대 4,000자) |
| `verified_by` | `INTEGER` | `BIGINT` | `FK -> accounts(id)` | `NULL` | 검증을 실행한 계정 ID |
| `checked_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 검증 Unix 타임스탬프 |

##### `proof_sync_queue` — Neo4j 그래프 투영 대기 큐
- **역할:** `PROOF_TABLES`(`theorems`, `lean_archives`, `lean_archive_statements`, `lean_symbols`)에 새 행이 삽입될 때 `AFTER INSERT` 트리거가 행 키를 JSON 배열로 적재하는 큐입니다. `memdb.sync_graph()`가 `theorems` 항목을 100개씩 읽어 Neo4j에 투영한 뒤 소비 완료된 `theorems` 행을 삭제합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L305-L330), [`qnb/memdb.py`](../qnb/memdb.py#L207-L228) | **인덱스:** `proof_sync_queue_table(table_name, sequence)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `sequence` | `INTEGER` | `BIGINT` | `PRIMARY KEY` | 자동 증가 | 전역 단조 증가 큐 시퀀스 번호 |
| `table_name` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 원천 테이블명 (`theorems` 등 4개 중 하나) |
| `row_key` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 기본 키 값 JSON 배열 (예: `[1, "node_abc"]`) |
| `queued_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 적재 시각 (`0`이면 초기화 시 백필된 항목) |

##### `proof_sync_offsets` — 그래프 소비자 오프셋
- **역할:** Neo4j 등 외부 그래프 소비자가 `proof_sync_queue`의 몇 번 시퀀스까지 투영을 완료했는지 기록해, 재시작이나 일시 단절 시 중복 없이 이어서 처리하게 합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L300-L303)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `consumer` | `TEXT` | `LONGTEXT` | `PRIMARY KEY` | — | 소비자 식별자 (`'neo4j'`) |
| `sequence` | `INTEGER` | `BIGINT` | `NOT NULL` | — | 마지막으로 투영 커밋한 `proof_sync_queue.sequence` |

---

#### 7) 에이전트 검토 · 워크플로우 (5개)

MCP 에이전트에게 파일 단위 수정과 Lean 증명을 위임하고, 사람이 Diff·위험 신호·증명 통과 여부를 검토해 재작업 또는 승인하는 **명령 센터(`qnb/reviews.py`)**와 범주론적 멀티-에이전트 배선도(`qnb/catagents.py`)를 저장합니다.

##### `agent_reviews` — 파일 단위 에이전트 검토 작업 큐
- **역할:** 등록 시점의 기준 스냅샷(`baseline`), 요구사항, 선택적 Lean 정리 대상을 저장하고 `queued → running → review → approved`(또는 재작업 시 `queued`) 상태 머신을 관리합니다. 15분 임대(`lease`)와 낙관적 잠금(`revision`)으로 다중 에이전트 충돌을 막습니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L136-L143) | **인덱스:** `agent_reviews_queue(owner, reviewer, state, id)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `id` | `INTEGER` | `BIGINT` | `PRIMARY KEY` | 자동 증가 | 검토 작업 ID |
| `owner` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)` | — | 워크스페이스 소유자 ID |
| `reviewer` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)` | — | 검토자 계정 ID |
| `path` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 대상 작업 파일 경로 (동일 파일 동시 작업 차단 기준) |
| `requirement` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 수정 요구사항 텍스트 |
| `baseline` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 작업 등록 시점의 파일 스냅샷 원문(최대 128 KiB) |
| `lean_path` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 연계 검증할 `.lean` 파일 경로 (미지정 시 `''`) |
| `theorem` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 검증할 Lean 정리 이름 (미지정 시 `''`) |
| `state` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'queued'` | 상태 (`queued`, `running`, `review`, `approved`) |
| `understanding` | `TEXT` | `LONGTEXT` | `NOT NULL` | `'unrated'` | 검토자 이해도 (`unrated`, `learning`, `understood`) |
| `worker` | `TEXT` | `LONGTEXT` | — | `NULL` | 현재 작업을 임대한 MCP 세션 ID |
| `lease` | `INTEGER` | `BIGINT` | — | `NULL` | 임대 만료 Unix 타임스탬프 (배정/단계 완료마다 +900초) |
| `revision` | `INTEGER` | `BIGINT` | `NOT NULL` | `0` | 낙관적 동시성 제어 버전 번호 |
| `report` | `TEXT` | `LONGTEXT` | — | `NULL` | 제출본 원문, AST/시그니처 위험 분석, Lean 검사 결과 JSON |
| `feedback` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | 재작업 요청 시 검토자가 남긴 피드백 |

##### `review_steps` — 에이전트 검토 세부 단계
- **역할:** 요구사항에서 추출하거나 사용자가 입력한 체크리스트 단계를 순서(`position`)대로 저장하며, 에이전트가 `qnb_review_step`으로 각 단계의 수행 결과를 채울 때까지 제출(`submit`)을 보류합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L144-L147)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `task` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> agent_reviews(id)` | — | 부모 검토 작업 ID |
| `position` | `INTEGER` | `BIGINT` | `PRIMARY KEY(2)`, `NOT NULL` | — | 1부터 시작하는 단계 순번 |
| `instruction` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 에이전트가 수행할 단계 지시문 |
| `result` | `TEXT` | `LONGTEXT` | — | `NULL` | 에이전트가 보고한 결과 (미완료/재작업 초기화 시 `NULL`) |

##### `review_feedback` — 검토자 판단 감사 이력
- **역할:** 검토자가 기록한 이해도 변경(`understanding`), 재작업 요청(`rework`), 최종 승인(`approve`) 이벤트를 시계열 로그로 보존합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L148-L152) | **인덱스:** `review_feedback_task(task, id)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `id` | `INTEGER` | `BIGINT` | `PRIMARY KEY` | 자동 증가 | 이력 순번 ID |
| `task` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> agent_reviews(id)` | — | 대상 검토 작업 ID |
| `revision` | `INTEGER` | `BIGINT` | `NOT NULL` | — | 동작 시점의 작업 `revision` |
| `action` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 동작 유형 (`understanding`, `rework`, `approve`) |
| `value` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 기록된 상태값 또는 재작업 사유 |
| `recorded` | `INTEGER` | `BIGINT` | `NOT NULL` | — | 기록 Unix 타임스탬프 |

##### `review_capacity` — 검토자별 동시 진행 한도
- **역할:** 워크스페이스·검토자별로 에이전트가 동시에 진행/검토 대기 상태로 둘 수 있는 작업 부하 한도(1~5, 미등록 시 기본 2)를 저장합니다. `understanding = 'learning'` 상태인 검토는 가중치 2로 계산합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L153-L156)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `owner` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> accounts(id)` | — | 워크스페이스 소유자 ID |
| `reviewer` | `INTEGER` | `BIGINT` | `PRIMARY KEY(2)`, `NOT NULL`, `FK -> accounts(id)` | — | 검토자 계정 ID |
| `capacity` | `INTEGER` | `BIGINT` | `NOT NULL` | — | 허용 최대 부하 한도 (1~5) |

##### `agent_workflows` — 범주론적 멀티-에이전트 배선도 정의
- **역할:** `Compose`/`Parallel`/`Coproduct`/`Pullback`/`Trace`/`Lens` 조합자로 구성된 에이전트 파이프라인 명세를 JSON으로 저장·재실행합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L185-L194) | **인덱스:** `agent_workflows_owner(owner_id, updated_at)`

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY` | — | `wf-<12자리 hex>` 워크플로우 ID |
| `owner_id` | `INTEGER` | `BIGINT` | `NOT NULL`, `FK -> accounts(id)` | — | 소유자 계정 ID |
| `name` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 워크플로우 이름 (최대 120자) |
| `description` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | 설명 (최대 500자) |
| `spec_json` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 배선도 정의 JSON (최대 256 KiB) |
| `created_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 생성 Unix 타임스탬프 |
| `updated_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 수정 Unix 타임스탬프 |

---

#### 8) 실시간 공동 편집 (3개)

브라우저 탭과 MCP 에이전트가 같은 파일을 열면 Yjs CRDT 문서(`crdt_daemon.cjs`)가 활성화되고, DB에는 기준 스냅샷(`staged_docs`)과 키 입력 단위 증분 업데이트(`staged_doc_updates`)만 기록해 파일 전체를 매번 덮어쓰지 않습니다. 서버 재시작 시에는 `recover_orphaned_staging()`이 미저장 편집을 VM 디스크에 flush한 뒤 테이블을 비웁니다.

##### `staged_docs` — 열린 파일의 Yjs 스테이징 스냅샷
- **역할:** 현재 열려 있는 파일의 VM 디스크 기준 내용(`disk_text`), 낙관적 저장용 `disk_etag`, 그리고 최근 컴팩션된 Yjs 상태 벡터/스냅샷을 저장합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L106-L119)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `owner_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> accounts(id)` | — | 워크스페이스 소유자 ID |
| `path` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(2)`, `NOT NULL` | — | VM 내 파일 경로 |
| `vm_id` | `INTEGER` | `BIGINT` | `NOT NULL` | — | 대상 VM ID |
| `doc_id` | `TEXT` | `LONGTEXT` | `UNIQUE NOT NULL` | — | Yjs 문서 식별자 (`staged_doc_updates`와 연결) |
| `file_id` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | VM 파일 서비스의 파일 핸들 ID |
| `disk_etag` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 파일 열기/저장 시점의 디스크 ETag |
| `disk_resource_id` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | VM 파일 리소스 ID |
| `disk_text` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | VM 디스크에 마지막으로 확인된 원본 텍스트 |
| `snapshot` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | Base64 인코딩된 Yjs 문서 상태 스냅샷 |
| `chunked` | `INTEGER` | `BIGINT` | `NOT NULL` | `0` | 대용량 청크 전송 필요 여부 (`0`/`1`) |
| `updated_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 스냅샷 갱신 시각 |

##### `staged_doc_updates` — Yjs 증분 업데이트 로그
- **역할:** 스냅샷 이후 발생하는 편집마다 짧은 Yjs 바이너리 업데이트(Base64)만 append합니다. 업데이트가 200개 또는 256 KiB를 넘거나 사용자가 파일을 저장하면 `staged_docs.snapshot`에 병합(`_compact`)하고 이 테이블의 해당 행을 지웁니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L120-L125)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `doc_id` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(1)`, `NOT NULL` | — | 대상 `staged_docs.doc_id` |
| `seq` | `INTEGER` | `BIGINT` | `PRIMARY KEY(2)`, `NOT NULL` | — | 문서 내 1부터 증가하는 업데이트 순번 |
| `data` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | Base64 인코딩된 Yjs 단일 업데이트 |

##### `staged_files` — 이전 Automerge 기반 스테이징 테이블 (레거시)
- **역할:** Yjs 증분 방식으로 전환하기 전 Automerge 전체 문서를 저장하던 테이블입니다. 새 코드는 여기에 쓰지 않으며, 앱 기동 시 `recover_orphaned_staging()`이 남아 있는 미저장 데이터만 VM 디스크에 기록한 뒤 행을 삭제합니다.
- **저장 위치:** 인메모리 SQLite ↔ RDS MySQL `qnb` | **소스:** [`qnb/store.py`](../qnb/store.py#L89-L105), [`qnb/collab.py`](../qnb/collab.py#L420-L440)

| 컬럼명 | SQLite 타입 | MySQL 미러 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|---|
| `owner_id` | `INTEGER` | `BIGINT` | `PRIMARY KEY(1)`, `NOT NULL`, `FK -> accounts(id)` | — | 워크스페이스 소유자 ID |
| `path` | `TEXT` | `LONGTEXT` | `PRIMARY KEY(2)`, `NOT NULL` | — | VM 내 파일 경로 |
| `vm_id` | `INTEGER` | `BIGINT` | `NOT NULL` | — | 대상 VM ID |
| `file_id` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 파일 핸들 ID |
| `disk_etag` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 디스크 ETag |
| `disk_resource_id` | `TEXT` | `LONGTEXT` | `NOT NULL` | `''` | 리소스 ID |
| `disk_text` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 디스크 원문 |
| `staged_text` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | 마지막 스테이징 텍스트 |
| `automerge_b64` | `TEXT` | `LONGTEXT` | `NOT NULL` | — | Base64 인코딩된 Automerge 문서 바이너리 |
| `dirty` | `INTEGER` | `BIGINT` | `NOT NULL` | `0` | 미저장 변경 여부 (`1`이면 기동 시 디스크로 flush) |
| `updated_at` | `INTEGER` | `BIGINT` | `NOT NULL` | `unixepoch()` | 갱신 시각 |

---

#### 9) 범주형 DB 객체 (`qnb_<계정ID>_<DB명>`, MySQL 직접 저장, 4종)

`.cat` 파일에서 `database <이름>`을 선언하고 `instance I : Schema in <이름>` 또는 `migrate ... in <이름>`을 실행하면 `qnb_catalog` 사용자가 MySQL 데이터베이스 `qnb_<계정ID>_<이름>`을 만들고 아래 카탈로그와 동적 테이블·뷰를 생성합니다.

##### `_qnb_instances` — 저장된 범주형 인스턴스 카탈로그
- **역할:** 해당 MySQL 데이터베이스 안에 현재 저장되어 있는 인스턴스 목록, 스키마 JSON 정의(entity/fk/attr/eq), 생성 기원, 엔티티별 행 수를 관리합니다. `instance ... from`으로 인스턴스를 다시 불러올 때 스키마 일치 여부를 검사하는 기준이 됩니다.
- **저장 위치:** MySQL `qnb_<계정ID>_<이름>` (`ENGINE=InnoDB`) | **소스:** [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py#L158-L166)

| 컬럼명 | MySQL 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|
| `instance` | `VARCHAR(255)` | `PRIMARY KEY` | — | 인스턴스 이름 (예: `I`) |
| `schema_name` | `VARCHAR(255)` | `NOT NULL` | — | 인스턴스가 구현하는 `.cat` 스키마 이름 (예: `Emp`) |
| `definition` | `JSON` | `NOT NULL` | — | 스키마의 `entities`, `fks`, `attrs`, `equations` 전체 JSON 정의 |
| `origin` | `VARCHAR(64)` | `NOT NULL` | — | 생성 방식 (`literal`, `delta`, `sigma`, `pi`, `migrate` 등) |
| `row_counts` | `JSON` | `NOT NULL` | — | 엔티티별 저장 행 수 맵 (`{"Employee": 2, "Department": 1}`) |
| `updated_at` | `TIMESTAMP(6)` | `NOT NULL` | `CURRENT_TIMESTAMP(6)` | 마지막 반영 UTC 시각 |

##### `_qnb_migrations` — Δ / Σ / Π 함자 데이터 이주 이력
- **역할:** `migrate` 문장이나 `POST /api/catdb/migrate`로 실행한 함자 데이터 이주(당김 Δ, 왼쪽 칸 확장 Σ, 오른쪽 칸 확장 Π 및 합성 파이프라인)의 원본·대상·매핑 정의·요약 리포트를 감사 로그로 기록합니다.
- **저장 위치:** MySQL `qnb_<계정ID>_<이름>` (`ENGINE=InnoDB`) | **소스:** [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py#L167-L179)

| 컬럼명 | MySQL 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|
| `id` | `BIGINT` | `AUTO_INCREMENT PRIMARY KEY` | 자동 증가 | 이주 이력 순번 ID |
| `source_db` | `TEXT` | `NOT NULL` | — | 원본 `.cat` 데이터베이스 이름 |
| `source_instance` | `TEXT` | `NOT NULL` | — | 원본 인스턴스 이름 |
| `source_schema` | `TEXT` | `NOT NULL` | — | 원본 스키마 이름 |
| `target_instance` | `TEXT` | `NOT NULL` | — | 대상 인스턴스 이름 |
| `target_schema` | `TEXT` | `NOT NULL` | — | 대상 스키마 이름 |
| `operator` | `TEXT` | `NOT NULL` | — | 적용된 함자 연산자 (`delta`, `sigma`, `pi`, 합성 식) |
| `mapping_def` | `JSON` | `NOT NULL` | — | 적용된 스키마 매핑 `F : S -> T` JSON |
| `summary` | `JSON` | `NOT NULL` | — | 이주 결과 요약(행 수 변화, 단위 η/쌍대단위 ε 진단) JSON |
| `created_at` | `TIMESTAMP(6)` | `NOT NULL` | `CURRENT_TIMESTAMP(6)` | 이주 실행 UTC 시각 |

##### `I.<Entity>` *(동적 테이블)* — 인스턴스별 엔티티 실체 테이블
- **역할:** 인스턴스 `I`에 속한 각 `entity`마다 하나씩 동적으로 생성되는 MySQL InnoDB 테이블입니다. 테이블명 길이는 MySQL 식별자 한도(64자)로 제한되며, InnoDB 자동 FK 이름의 56자 제한을 피하기 위해 모든 외래 키 제약에 `qnbfk_<16자리 hex>` 이름을 명시합니다.
- **저장 위치:** MySQL `qnb_<계정ID>_<이름>` (`ENGINE=InnoDB`) | **소스:** [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py#L202-L221)

| 컬럼명 | MySQL 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|
| `id` | `VARCHAR(512)` | `PRIMARY KEY` | — | `.cat` 인스턴스의 행 식별자 (UTF-8 최대 512자, `utf8mb4` 2,048B < InnoDB 3,072B) |
| `<fk>` *(외래 키마다)* | `VARCHAR(512)` | `NOT NULL`, `CONSTRAINT qnbfk_<hex> FOREIGN KEY (<fk>) REFERENCES I.<Target>(id)` | — | 사상 `fk : Source -> Target`에 대응하는 대상 엔티티 `id` 참조 |
| `<attr>` *(속성마다)* | `LONGTEXT` / `BIGINT` / `DOUBLE` / `BOOLEAN` | — | `NULL` | `.cat` 속성 타입 매핑 (`String→LONGTEXT`, `Int→BIGINT`, `Float→DOUBLE`, `Bool→BOOLEAN`) |

##### `I$violations` *(동적 뷰)* — 경로 등식(`eq`) DB 내부 검증 뷰
- **역할:** 스키마의 모든 가환 조건(경로 등식 `lhs = rhs`)을 MySQL `LEFT JOIN` 체인과 NULL-safe 비교(`NOT (lhs <=> rhs)`)로 변환한 SQL 뷰입니다. 인스턴스 저장 직후뿐 아니라 외부 SQL 클라이언트가 테이블을 직접 수정한 뒤에도 `GET /api/catdb/check`로 등식 위반 여부를 DB 안에서 재검사할 수 있습니다.
- **저장 위치:** MySQL `qnb_<계정ID>_<이름>` (`VIEW`) | **소스:** [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py#L112-L128), [`L244-L250`](../qnb/catdb_mysql.py#L244-L250)

| 컬럼명 | MySQL 타입 | 키 / 제약조건 | 기본값 | 상세 설명 |
|---|---|---|---|---|
| `equation` | `CHAR` *(expr)* | — | — | 위반된 경로 등식 이름 (예: `'bossDept'`) |
| `entity` | `CHAR` *(expr)* | — | — | 등식의 시작 엔티티 이름 (예: `'Employee'`) |
| `row_id` | `VARCHAR(512)` | — | — | 경로 등식을 어긴 시작 엔티티 행의 `id` |
| `lhs` | `CHAR` *(expr)* | — | — | 좌변 경로 평가 결과 (대상 `id` 또는 속성 문자열) |
| `rhs` | `CHAR` *(expr)* | — | — | 우변 경로 평가 결과 (`lhs <=> rhs`가 거짓일 때만 행 출력) |

---

## 3. 실제 사용되는 주요 SQL문

### 3.1 앱 런타임 SQL (인메모리 SQLite)

#### 1) 회원가입 · VM ID 순차 배정 · 세션 생성 ([`qnb/app.py`](../qnb/app.py#L407-L425), [`start_session`](../qnb/app.py#L261-L272))

회원가입은 `BEGIN IMMEDIATE`로 쓰기 잠금을 먼저 잡아 이메일 중복 확인과 VM ID 채번(`COALESCE(MAX(vm_id) + 1, VM_BASE)`) 사이의 경쟁 조건을 차단합니다. 세션 토큰은 평문을 저장하지 않고 SHA-256 해시만 저장하며, 로그인할 때마다 만료된 과거 세션을 함께 정리합니다.

```sql
-- signup(): 이메일 중복 확인, 예약된 VM ID 범위에서 다음 ID 채번, 계정 및 기본 프로필 생성
BEGIN IMMEDIATE;
SELECT 1 FROM accounts WHERE email = ?;
SELECT COALESCE(MAX(vm_id) + 1, ?) FROM accounts;
INSERT INTO accounts (email, password, vm_id, email_verified) VALUES (?, ?, ?, 0);
INSERT INTO account_profiles (account_id, nickname, tag) VALUES (?, ?, ?);

-- start_session(): 만료 세션 정리(sessions_expires 인덱스) 및 새 세션 발급
DELETE FROM sessions WHERE expires <= ?;
DELETE FROM sessions WHERE token_hash = ?;
INSERT INTO sessions (token_hash, account_id, expires, workspace_owner_id) VALUES (?, ?, ?, ?);
```

#### 2) 로그인 세션 인증 ([`qnb/app.py:session_context`](../qnb/app.py#L162-L175))

모든 브라우저 API 요청의 `before_request`에서 실행되며, `qnb_session` 쿠키의 SHA-256 해시로 유효 세션을 조회합니다. 단일 조인으로 계정 정보, 프로필 핸들(`nickname`, `tag`), 현재 선택된 워크스페이스 ID까지 한 번에 가져옵니다.

```sql
SELECT a.*, COALESCE(ap.nickname, '') AS nickname, COALESCE(ap.tag, '') AS tag, s.workspace_owner_id
FROM accounts a
JOIN sessions s ON a.id = s.account_id
LEFT JOIN account_profiles ap ON ap.account_id = a.id
WHERE s.token_hash = ? AND s.expires > ?;
```

#### 3) 이메일 인증 코드 발급 및 토큰 링크 검증 ([`qnb/identity.py`](../qnb/identity.py#L146-L209))

재발송 시 새 행을 쌓지 않고 `ON CONFLICT(account_id) DO UPDATE`로 기존 인증 코드·토큰 해시를 교체하고 `attempts`를 0으로 초기화합니다. 링크 또는 6자리 코드 검증에 성공하면 `accounts.email_verified`를 `1`로 바꾸고 `email_verifications` 행을 즉시 삭제합니다.

```sql
-- issue_code(): 재발송 제한 확인 후 6자리 코드·토큰 해시 Upsert
INSERT INTO email_verifications (account_id, code_hash, token_hash, expires, attempts, sent_at, send_log)
VALUES (?, ?, ?, ?, 0, ?, ?)
ON CONFLICT(account_id) DO UPDATE SET
    code_hash = excluded.code_hash,
    token_hash = excluded.token_hash,
    expires = excluded.expires,
    attempts = 0,
    sent_at = excluded.sent_at,
    send_log = excluded.send_log;

-- verify_token() + _mark_verified(): 링크 토큰 검증 후 계정 인증 완료 처리
SELECT v.account_id, v.expires, a.email
FROM email_verifications v JOIN accounts a ON a.id = v.account_id
WHERE v.token_hash = ?;
UPDATE accounts SET email_verified = 1, email_verified_at = unixepoch() WHERE id = ?;
DELETE FROM email_verifications WHERE account_id = ?;
```

#### 4) MCP 토큰 인증 및 사용 시각 갱신 ([`qnb/store.py:authenticate_mcp_token`](../qnb/store.py#L812-L832))

CLI 에이전트 요청의 `Authorization: Bearer qnb_mcp_...` 토큰 해시로 계정을 조회하고 마지막 사용 시각을 갱신합니다. 이어서 `resolve_workspace(..., strict=True)`가 호출되어 `X-QNB-Workspace-Owner` 헤더의 공유 워크스페이스 권한까지 검증합니다.

```sql
SELECT a.*, COALESCE(ap.nickname, '') AS nickname, t.id AS token_id
FROM mcp_tokens t
JOIN accounts a ON a.id = t.account_id
LEFT JOIN account_profiles ap ON ap.account_id = a.id
WHERE t.token_hash = ?;

UPDATE mcp_tokens SET last_used_at = unixepoch() WHERE id = ?;
```

#### 5) 공유 워크스페이스 권한 검증 및 멤버 현황 조회 ([`qnb/store.py`](../qnb/store.py#L345-L407))

세션이 다른 사람의 워크스페이스를 가리키고 있더라도 초대가 취소·삭제되면 즉시 접근이 차단되도록 매 요청마다 `workspace_invites.status = 'accepted'`를 재확인합니다.

```sql
-- resolve_workspace(): 세션의 workspace_owner_id가 현재 계정이 수락한 초대인지 검증
SELECT o.id AS owner_id, o.email AS owner_email, o.vm_id
FROM workspace_invites w
JOIN accounts o ON o.id = w.owner_id
WHERE w.owner_id = ? AND w.invitee_email = ? AND w.status = 'accepted';

-- list_workspaces(): 내 워크스페이스 초대 멤버 및 가입/핸들 정보 조회
SELECT w.invitee_email AS email, w.status, w.created_at,
       EXISTS(SELECT 1 FROM accounts a WHERE a.email = w.invitee_email) AS registered,
       (SELECT p.nickname FROM accounts a JOIN account_profiles p ON p.account_id = a.id
         WHERE a.email = w.invitee_email) AS nickname,
       (SELECT p.tag FROM accounts a JOIN account_profiles p ON p.account_id = a.id
         WHERE a.email = w.invitee_email) AS tag
FROM workspace_invites w
WHERE w.owner_id = ? AND w.status IN ('pending', 'accepted')
ORDER BY CASE w.status WHEN 'accepted' THEN 0 ELSE 1 END, w.invitee_email;
```

#### 6) 채팅 메시지 저장 · 커서 페이지네이션 · 파일 쿼터 검사 ([`qnb/channels.py`](../qnb/channels.py#L172-L192), [`L391-L405`](../qnb/channels.py#L391-L405), [`L486-L496`](../qnb/channels.py#L486-L496))

채팅 이력은 `OFFSET` 대신 `id < ? ORDER BY id DESC LIMIT 100` 커서 방식을 써서 메시지가 쌓여도 일정한 조회 성능을 유지합니다. 파일 업로드는 `chat_files_incomplete` 인덱스로 1시간 넘은 미완료 청크를 먼저 비운 뒤 1 GiB 워크스페이스 쿼터를 검사합니다.

```sql
-- send_message(): 메시지 저장 후 방금 생성된 행 재조회
INSERT INTO chat_messages (owner_id, channel_id, account_id, nickname, tag, text, attachments)
VALUES (?, ?, ?, ?, ?, ?, ?);
SELECT id, account_id, nickname, tag, text, attachments, created_at
FROM chat_messages WHERE id = ?;

-- history(): 최신 100개(또는 id < before 기준 이전 100개) 조회
SELECT id, account_id, nickname, tag, text, attachments, created_at
FROM chat_messages
WHERE owner_id = ? AND channel_id = ? [AND id < ?]
ORDER BY id DESC LIMIT 100;

-- start_upload(): 미완료 업로드 정리 및 워크스페이스 1 GiB 용량 한도 확인
DELETE FROM chat_files WHERE owner_id = ? AND complete = 0 AND created_at < ?;
SELECT COALESCE(SUM(size), 0) FROM chat_files WHERE owner_id = ?;
INSERT INTO chat_files (owner_id, id, account_id, name, mime, size) VALUES (?, ?, ?, ?, ?, ?);
```

#### 7) 플래너 멤버 및 스냅샷 조회 ([`qnb/planner.py`](../qnb/planner.py#L110-L162))

플래너 담당자 선택지(`members()`)는 워크스페이스 소유자와 수락된 초대 멤버만 반환하며 소유자를 맨 위에 정렬합니다.

```sql
-- members(): 소유자와 수락된 초대 멤버 목록(소유자 우선 정렬)
SELECT a.id, a.email,
       COALESCE(NULLIF(p.nickname, ''), substr(a.email, 1, instr(a.email, '@') - 1)) AS nickname,
       COALESCE(p.tag, '') AS tag
FROM accounts a LEFT JOIN account_profiles p ON p.account_id = a.id
WHERE a.id = ?
   OR a.email IN (SELECT invitee_email FROM workspace_invites WHERE owner_id = ? AND status = 'accepted')
ORDER BY a.id = ? DESC, nickname;

-- snapshot(): 프로젝트·작업·일정 일괄 조회
SELECT * FROM planner_projects WHERE owner_id = ? ORDER BY created_at, rowid;
SELECT * FROM planner_tasks WHERE owner_id = ? ORDER BY status, position, created_at;
SELECT * FROM planner_events WHERE owner_id = ? ORDER BY start;
```

#### 8) Lean 정리 명제 중복 제거 저장 및 선언 복원 ([`qnb/store.py`](../qnb/store.py#L892-L1030))

정리를 저장하기 전 먼저 `theorem_statements`에서 정규화된 명제 지문(`statement_key`)을 조회합니다. 이미 같은 명제가 있으면 새 `theorems` 행을 만들지 않고 기존 `node_id`를 `lean_archives.bindings`에만 연결해 그래프 중복 노드를 막습니다.

```sql
-- save_declarations(): 동일 계정 내 동일 명제(statement_key)가 있으면 기존 node_id 재사용
SELECT t.node_id, t.name
FROM theorem_statements s JOIN theorems t USING (account_id, node_id)
WHERE s.account_id = ? AND s.statement_key = ?;

INSERT OR IGNORE INTO theorems (account_id, node_id, name, content_hash, source, path, dependencies)
VALUES (?, ?, ?, ?, ?, ?, ?);
INSERT INTO theorem_statements VALUES (?, ?, ?);
INSERT OR IGNORE INTO lean_archives VALUES (?, ?, ?, ?, ?);
INSERT OR IGNORE INTO lean_archive_statements VALUES (?, ?, ?);
INSERT OR IGNORE INTO lean_symbols VALUES (?, ?, ?, ?);

-- lookup_declaration(): 전체 이름 또는 유일한 short_name으로 최근 아카이브 조회
SELECT s.name, a.source, a.prerequisites, a.bindings, typed.statements
FROM lean_symbols s
JOIN lean_archives a ON a.account_id = s.account_id AND a.id = s.archive_id
JOIN lean_archive_statements typed ON typed.account_id = a.account_id AND typed.archive_id = a.id
WHERE s.account_id = ? AND s.name = ?
ORDER BY s.rowid DESC LIMIT 1;
```

#### 9) 함수 ↔ Lean 정리 1:1 검증 저장 ([`qnb/store.py:save_verification`](../qnb/store.py#L1194-L1222))

같은 Lean 정리가 이미 다른 함수에 바인딩되어 있는지 `NOT (path = ? AND function_key = ?)`로 선제 확인한 뒤, `ON CONFLICT (owner_id, path, function_key) DO UPDATE`로 함수 쪽 이전 연결을 원자적으로 교체합니다.

```sql
-- 다른 함수에 이미 연결된 정리인지 확인
SELECT path, function_name FROM function_verifications
WHERE owner_id = ? AND lean_path = ? AND lean_decl = ? AND NOT (path = ? AND function_key = ?);

INSERT INTO function_verifications
    (owner_id, path, function_key, function_name, function_hash, lean_path, lean_decl, lean_hash,
     status, message, verified_by, checked_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, unixepoch())
ON CONFLICT (owner_id, path, function_key) DO UPDATE SET
    function_name = excluded.function_name, function_hash = excluded.function_hash,
    lean_path = excluded.lean_path, lean_decl = excluded.lean_decl, lean_hash = excluded.lean_hash,
    status = excluded.status, message = excluded.message, verified_by = excluded.verified_by,
    checked_at = excluded.checked_at;
```

#### 10) 증명 동기화 트리거 및 Neo4j 투영 큐 소비 ([`qnb/store.py:initialize`](../qnb/store.py#L316-L330), [`qnb/memdb.py:sync_graph`](../qnb/memdb.py#L207-L228))

`theorems` 등에 새 행이 들어오면 `AFTER INSERT` 트리거가 `proof_sync_queue`에 기본 키를 적재합니다. 백그라운드 `sync_graph()`는 마지막 오프셋 이후 100건씩 Neo4j에 투영한 뒤, 같은 SQLite 트랜잭션 안에서 오프셋을 전진시키고 소비된 `theorems` 큐 행을 삭제해 큐 비대화를 막습니다.

```sql
-- initialize(): PROOF_TABLES(theorems 등 4개 테이블)별 AFTER INSERT 트리거 생성
CREATE TRIGGER queue_theorems_insert AFTER INSERT ON theorems
BEGIN
    INSERT INTO proof_sync_queue (table_name, row_key)
    VALUES ('theorems', json_array(NEW.account_id, NEW.node_id));
END;

-- sync_graph(): 마지막 오프셋 이후 새로 저장된 theorems 100건 조회, 오프셋 갱신 및 소비 행 정리
SELECT sequence FROM proof_sync_offsets WHERE consumer = 'neo4j';
SELECT q.sequence, t.*
FROM proof_sync_queue q
JOIN theorems t ON t.account_id = json_extract(q.row_key, '$[0]')
               AND t.node_id = json_extract(q.row_key, '$[1]')
WHERE q.table_name = 'theorems' AND q.sequence > ?
ORDER BY q.sequence LIMIT 100;

INSERT INTO proof_sync_offsets VALUES ('neo4j', ?)
ON CONFLICT (consumer) DO UPDATE SET sequence = max(sequence, excluded.sequence);
DELETE FROM proof_sync_queue WHERE table_name = 'theorems' AND sequence <= ?;
```

#### 11) 에이전트 검토 작업 배정 및 낙관적 잠금 제출 ([`qnb/reviews.py`](../qnb/reviews.py#L86-L192))

`claim()`은 15분 임대(`lease`)가 지난 작업을 `queued`로 되돌리고, 검토 중 부하(`learning`은 가중치 2)가 한도 미만일 때만 동일 파일(`b.path`)에 진행 중인 다른 작업이 없는 대기 항목 1건을 배정합니다. 제출(`submit()`)은 `worker`·`state`·`revision`·`lease`를 `WHERE` 절에 모두 걸어 중간에 임대가 회수됐거나 상태가 바뀐 경우 덮어쓰기를 거부합니다.

```sql
-- claim(): 만료된 임대 회수, 현재 부하 합산(learning=2, 그 외=1), 동일 파일 충돌 없는 대기 작업 1건 배정
UPDATE agent_reviews SET state='queued', worker=NULL
WHERE owner=? AND state='running' AND lease<=?;

SELECT COALESCE(SUM(CASE WHEN understanding='learning' THEN 2 ELSE 1 END), 0)
FROM agent_reviews WHERE owner=? AND reviewer=? AND state IN ('running','review');

SELECT * FROM agent_reviews
WHERE owner=? AND reviewer=? AND state='queued'
  AND NOT EXISTS (
      SELECT 1 FROM agent_reviews b
      WHERE b.owner=agent_reviews.owner AND b.path=agent_reviews.path AND b.state IN ('review','running')
  )
ORDER BY id LIMIT 1;

UPDATE agent_reviews SET state='running', worker=?, lease=? WHERE id=?;

-- submit(): worker·state·revision·lease 조건으로 낙관적 동시성 제어
UPDATE agent_reviews
SET state='review', understanding='unrated', report=?, revision=revision+1
WHERE id=? AND worker=? AND state='running' AND revision=? AND lease>?;
```

#### 12) 실시간 공동 편집(Yjs) 증분 업데이트 및 스냅샷 컴팩션 ([`qnb/collab.py`](../qnb/collab.py#L344-L363))

키 입력마다 수십~수백 바이트의 Yjs 업데이트만 `staged_doc_updates`에 추가하고, 200개 또는 256 KiB가 쌓이거나 파일 저장 시점에만 `staged_docs.snapshot`으로 합쳐 디스크·메모리 쓰기 증폭을 줄입니다.

```sql
-- _append_update(): 키 입력 등 편집마다 짧은 Yjs 업데이트 행만 추가
INSERT INTO staged_doc_updates (doc_id, seq, data) VALUES (?, ?, ?);

-- _compact(): 200개 또는 256 KiB 누적 시(및 저장 시) 스냅샷으로 합치고 업데이트 큐 비우기
BEGIN IMMEDIATE;
UPDATE staged_docs SET snapshot = ?, updated_at = unixepoch() WHERE owner_id = ? AND path = ?;
DELETE FROM staged_doc_updates WHERE doc_id = ?;
COMMIT;
```

---

### 3.2 RDS MySQL 앱 미러 동기화 SQL

구현은 [`qnb/appdb.py`](../qnb/appdb.py), [`qnb/memdb.py`](../qnb/memdb.py), [`qnb/dbbackend.py`](../qnb/dbbackend.py)에 있습니다.

#### 1) 변경 캡처 트리거 설치 (인메모리 SQLite, [`memdb.install_capture`](../qnb/memdb.py#L189-L196))

모든 사용자 테이블(37개)에 대해 `INSERT`/`UPDATE`/`DELETE` 직후 `_qnb_changes`에 `(tbl, rid)`를 남기는 트리거를 설치합니다. `UPDATE` 시 `OLD.rowid`와 `NEW.rowid`를 둘 다 기록하므로 `rowid` 자체가 바뀌는 드문 SQLite 업데이트도 놓치지 않으며, 동일 트랜잭션 안에서 실행되므로 롤백된 변경은 큐에 남지 않습니다.

```sql
CREATE TABLE IF NOT EXISTS _qnb_changes (seq INTEGER PRIMARY KEY, tbl TEXT NOT NULL, rid INTEGER NOT NULL);

CREATE TRIGGER IF NOT EXISTS "_qnb_capture_accounts_insert" AFTER INSERT ON "accounts"
BEGIN INSERT INTO _qnb_changes (tbl, rid) VALUES ('accounts', NEW.rowid); END;

CREATE TRIGGER IF NOT EXISTS "_qnb_capture_accounts_update" AFTER UPDATE ON "accounts"
BEGIN INSERT INTO _qnb_changes (tbl, rid) VALUES ('accounts', OLD.rowid);
      INSERT INTO _qnb_changes (tbl, rid) VALUES ('accounts', NEW.rowid); END;

CREATE TRIGGER IF NOT EXISTS "_qnb_capture_accounts_delete" AFTER DELETE ON "accounts"
BEGIN INSERT INTO _qnb_changes (tbl, rid) VALUES ('accounts', OLD.rowid); END;
```

#### 2) 기동 시 미러 스키마 동기화 ([`memdb.ensure_mirror`](../qnb/memdb.py#L81-L100), [`qnb/appdb.py`](../qnb/appdb.py#L142-L174))

여러 컨테이너가 동시에 시작해도 한 번에 하나만 미러 DDL을 변경하도록 MySQL 세션 이름 잠금(`GET_LOCK('qnb_48105003', 60)`)을 건 뒤, 누락된 테이블·컬럼만 추가하고 `_sqlite_schema`를 최신 DDL로 교체합니다.

```sql
SELECT GET_LOCK('qnb_48105003', 60);
CREATE TABLE IF NOT EXISTS `_sqlite_schema` (
    name VARCHAR(255) PRIMARY KEY, type VARCHAR(16) NOT NULL,
    tbl VARCHAR(255) NOT NULL, ord INTEGER NOT NULL, `sql` LONGTEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS `accounts` (_rowid BIGINT PRIMARY KEY)
ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

SELECT column_name FROM information_schema.columns
WHERE table_schema = DATABASE() AND table_name = %s;

ALTER TABLE `accounts` ADD COLUMN `email` LONGTEXT;  -- 미러에 없는 열만 추가
DELETE FROM `_sqlite_schema`;
INSERT INTO `_sqlite_schema` (name, type, tbl, ord, `sql`) VALUES (%s, %s, %s, %s, %s);
SELECT RELEASE_LOCK('qnb_48105003');
```

#### 3) 0.5초 Write-Behind 배치 Upsert / Delete ([`memdb.flush_once`](../qnb/memdb.py#L138-L167), [`appdb.upsert_sql`](../qnb/appdb.py#L176-L186))

최대 500개 변경(`BATCH = 500`)을 읽어 MySQL 8.0.19+의 row alias 문법(`AS new` — 기존 `VALUES()` 함수 폐지 대응)으로 Upsert하고, 메모리에서 사라진 `rowid`는 `DELETE`합니다. RDS 트랜잭션 커밋이 성공한 뒤에야 메모리 SQLite의 `_qnb_changes`를 비우므로 네트워크가 잠깐 끊겨도 변경이 유실되지 않습니다.

```sql
-- 메모리 SQLite에서 pending 행 읽기
SELECT seq, tbl, rid FROM _qnb_changes ORDER BY seq LIMIT 500;
SELECT rowid AS _qnb_rowid, * FROM "chat_messages" WHERE rowid IN (?, ...);

-- RDS MySQL에 트랜잭션 1건으로 반영
START TRANSACTION;
INSERT INTO `chat_messages` (_rowid, `id`, `owner_id`, `channel_id`, `account_id`, `nickname`, `text`, `created_at`, `tag`, `attachments`)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) AS new
ON DUPLICATE KEY UPDATE
    `id` = new.`id`, `owner_id` = new.`owner_id`, `channel_id` = new.`channel_id`,
    `account_id` = new.`account_id`, `nickname` = new.`nickname`, `text` = new.`text`,
    `created_at` = new.`created_at`, `tag` = new.`tag`, `attachments` = new.`attachments`;
DELETE FROM `chat_messages` WHERE _rowid IN (%s, %s);
COMMIT;

-- MySQL 커밋 성공 후 메모리 큐 정리
DELETE FROM _qnb_changes WHERE seq <= ?;
```

#### 4) Cold Start 시 메모리 복원(Hydration) ([`memdb.hydrate`](../qnb/memdb.py#L110-L135), [`appdb.stream`](../qnb/appdb.py#L188-L196))

복원 순서는 **테이블 DDL 생성 → `PRAGMA foreign_keys = OFF` 상태에서 원래 `rowid`를 유지하며 행 삽입 → 인덱스·트리거·뷰 재생성**입니다. PyMySQL의 unbuffered cursor(`SSCursor`)로 1,000행 단위 청크 스트리밍을 수행하므로 큰 테이블도 메모리 스파이크 없이 복원됩니다.

```sql
SELECT name, type, tbl, `sql` FROM `_sqlite_schema` ORDER BY ord;
SELECT _rowid, `id`, `email`, `password`, `vm_id`, `email_verified`, `email_verified_at`
FROM `accounts` ORDER BY _rowid;
```

#### 5) 클라우드(RDS) ↔ 로컬 `backend_meta` 에포크 관리 ([`qnb/dbbackend.py`](../qnb/dbbackend.py#L88-L98), [`appdb.write_meta`](../qnb/appdb.py#L157-L162))

```sql
SELECT GET_LOCK('qnb_48105002', 60);
CREATE TABLE IF NOT EXISTS `backend_meta` (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    epoch BIGINT NOT NULL,
    superseded BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
SELECT RELEASE_LOCK('qnb_48105002');

SELECT epoch, superseded FROM `backend_meta` WHERE id = 1;
INSERT INTO `backend_meta` (id, epoch, superseded, updated_at) VALUES (1, %s, %s, CURRENT_TIMESTAMP(6)) AS new
ON DUPLICATE KEY UPDATE epoch = new.epoch, superseded = new.superseded, updated_at = new.updated_at;
```

---

### 3.3 RDS MySQL 범주형 DB SQL

구현은 [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py)에 있습니다. MySQL은 `CREATE`·`DROP`·`RENAME` 같은 DDL 실행 시 암묵적 커밋(implicit commit)이 일어나므로 전체 실행을 단일 트랜잭션으로 묶을 수 없고, 외래 키 검사를 커밋 시점으로 미루는 `DEFERRABLE`도 지원하지 않습니다. 따라서 `Session.apply()`는 다음과 같은 4단계 안전 패턴을 따르며, 중간에 실패하면 기록된 `undo` SQL을 역순으로 실행해 원상태로 되돌립니다([`tests/test_catdb.py`](../tests/test_catdb.py)의 `test_failed_run_changes_nothing`으로 검증):

1. 기존 인스턴스 테이블을 `RENAME TABLE`로 임시 이름(`_qnb_old_*`)으로 대피(외래 키가 새 이름을 따라감).
2. `FOREIGN_KEY_CHECKS = 0` 상태에서 새 테이블을 만들고 500행씩 적재한 뒤, `LEFT JOIN ... WHERE p.id IS NULL` 쿼리로 순환 포함 모든 외래 키 무결성을 전수 검사하고 `I$violations` 뷰로 경로 등식 검증.
3. `_qnb_instances`와 `_qnb_migrations` 카탈로그 변경만 단일 `START TRANSACTION ... COMMIT`으로 원자적 반영.
4. 모든 단계 성공 후 대피해 둔 `_qnb_old_*` 테이블을 `DROP TABLE`.

#### 1) 인스턴스 저장(`instance I : Emp in hr`) 전체 SQL 시퀀스 ([`Session.apply`](../qnb/catdb_mysql.py#L272-L353))

```sql
-- 0) 계정 단위 잠금 및 순환 FK 적재를 위한 제약 일시 해제
SELECT GET_LOCK('qnb_catdb_7', 15);
SET SESSION FOREIGN_KEY_CHECKS = 0;

-- 데이터베이스 및 카탈로그 초기화
CREATE DATABASE IF NOT EXISTS `qnb_7_hr` CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;
CREATE TABLE IF NOT EXISTS `qnb_7_hr`.`_qnb_instances` (
    instance VARCHAR(255) PRIMARY KEY, schema_name VARCHAR(255) NOT NULL,
    definition JSON NOT NULL, origin VARCHAR(64) NOT NULL, row_counts JSON NOT NULL,
    updated_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS `qnb_7_hr`.`_qnb_migrations` (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, source_db TEXT NOT NULL, source_instance TEXT NOT NULL,
    source_schema TEXT NOT NULL, target_instance TEXT NOT NULL, target_schema TEXT NOT NULL,
    operator TEXT NOT NULL, mapping_def JSON NOT NULL, summary JSON NOT NULL,
    created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB;

-- 1) 동일 이름 인스턴스가 이미 있으면 원자적 RENAME으로 대피(외래 키도 바뀐 이름을 따라감)
DROP VIEW IF EXISTS `qnb_7_hr`.`I$violations`;
RENAME TABLE `qnb_7_hr`.`I.Employee` TO `qnb_7_hr`.`_qnb_old_3f9a1b2c3d4e`,
             `qnb_7_hr`.`I.Department` TO `qnb_7_hr`.`_qnb_old_c1d2e3f4a5b6`;

-- 2) 새 테이블 생성 (자동 이름 <table_ibfk_N>의 56자 길이 제한을 피하기 위해 qnbfk_<hex> 명시)
CREATE TABLE `qnb_7_hr`.`I.Employee` (
    id VARCHAR(512) PRIMARY KEY,
    `manager` VARCHAR(512) NOT NULL,
    `worksIn` VARCHAR(512) NOT NULL,
    `name` LONGTEXT,
    `salary` BIGINT,
    CONSTRAINT `qnbfk_8a12f0c3b9e14d20` FOREIGN KEY (`manager`) REFERENCES `qnb_7_hr`.`I.Employee` (id),
    CONSTRAINT `qnbfk_4e7710a2d5c89b31` FOREIGN KEY (`worksIn`) REFERENCES `qnb_7_hr`.`I.Department` (id)
) ENGINE=InnoDB COMMENT='QNB categorical instance I : Emp, entity Employee';

-- 500행씩 배치 적재
INSERT INTO `qnb_7_hr`.`I.Employee` (`id`, `manager`, `worksIn`, `name`, `salary`)
VALUES (%s, %s, %s, %s, %s);

-- 적재 중 꺼 두었던 FK 참조 무결성을 쿼리로 전수 검사
SELECT c.id, c.`worksIn`
FROM `qnb_7_hr`.`I.Employee` c
LEFT JOIN `qnb_7_hr`.`I.Department` p ON p.id = c.`worksIn`
WHERE p.id IS NULL LIMIT 1;

-- 경로 등식 위반 뷰 생성 (NULL-safe 비교 <=> 사용) 및 1건이라도 있으면 실패 처리
CREATE VIEW `qnb_7_hr`.`I$violations` AS
SELECT CAST('bossDept' AS CHAR) AS equation, CAST('Employee' AS CHAR) AS entity, t0.id AS row_id,
       CAST((`t2`.id) AS CHAR) AS lhs, CAST((`t3`.id) AS CHAR) AS rhs
FROM `qnb_7_hr`.`I.Employee` t0
LEFT JOIN `qnb_7_hr`.`I.Employee` `t1` ON `t1`.id = `t0`.`manager`
LEFT JOIN `qnb_7_hr`.`I.Department` `t2` ON `t2`.id = `t1`.`worksIn`
LEFT JOIN `qnb_7_hr`.`I.Department` `t3` ON `t3`.id = `t0`.`worksIn`
WHERE NOT ((`t2`.id) <=> (`t3`.id));

SELECT equation, entity, row_id FROM `qnb_7_hr`.`I$violations` LIMIT 1;

-- 3) 카탈로그와 마이그레이션 이력은 단일 트랜잭션으로 원자적 반영
START TRANSACTION;
DELETE FROM `qnb_7_hr`.`_qnb_instances` WHERE instance = %s;
INSERT INTO `qnb_7_hr`.`_qnb_instances` (instance, schema_name, definition, origin, row_counts)
VALUES (%s, %s, %s, %s, %s);
INSERT INTO `qnb_7_hr`.`_qnb_migrations`
    (source_db, source_instance, source_schema, target_instance, target_schema, operator, mapping_def, summary)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
COMMIT;

-- 4) 모두 성공한 뒤 대피해 둔 옛 테이블 삭제 및 잠금 해제
DROP TABLE IF EXISTS `qnb_7_hr`.`_qnb_old_3f9a1b2c3d4e`;
DROP TABLE IF EXISTS `qnb_7_hr`.`_qnb_old_c1d2e3f4a5b6`;
SET SESSION FOREIGN_KEY_CHECKS = 1;
SELECT RELEASE_LOCK('qnb_catdb_7');
```

> **프로세스 강제 종료 시 잔여물:** 2~3단계 사이에 웹 프로세스 자체가 비정상 종료되면 복구 SQL(`undo`)이 돌지 못해 `_qnb_old_*` 임시 테이블이 남을 수 있습니다.

#### 2) 범주형 DB 조회 · 재검사 · 관리 SQL ([`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py#L378-L492))

```sql
-- overview() / namespaces(): 계정의 범주형 데이터베이스 목록 탐색
SELECT schema_name FROM information_schema.schemata
WHERE schema_name LIKE 'qnb\_7\_%' ORDER BY schema_name;

-- rows(): 엔티티 테이블 페이지네이션 조회 (최대 500행)
SELECT count(*) FROM `qnb_7_hr`.`I.Employee`;
SELECT `id`, `manager`, `worksIn`, `name`, `salary`
FROM `qnb_7_hr`.`I.Employee` ORDER BY id LIMIT %s OFFSET %s;

-- check(): DB 내부에서 경로 등식 재검사
SELECT equation, entity, row_id, lhs, rhs FROM `qnb_7_hr`.`I$violations` LIMIT 200;

-- _read_migrations(): 최근 마이그레이션 이력 조회
SELECT id, source_db, source_instance, source_schema,
       target_instance, target_schema, operator, mapping_def, summary, created_at
FROM `qnb_7_hr`.`_qnb_migrations` ORDER BY id DESC LIMIT %s;
```

---

### 3.4 RDS 초기 프로비저닝 SQL ([`deploy/rds/init-mysql.sql`](../deploy/rds/init-mysql.sql))

MySQL의 `CREATE USER`/`ALTER USER`는 바인드 변수를 직접 받지 못하므로, `--init-command`로 전달한 `@qnb_password`·`@catalog_password`를 `QUOTE()`로 이스케이프해 `PREPARE`/`EXECUTE`로 실행합니다. 변수가 빠지면 `QUOTE(NULL)`이 `NULL` 문자열이 되어 구문이 실패하므로 비밀번호 없는 계정이 실수로 만들어지지 않습니다.

```sql
CREATE DATABASE IF NOT EXISTS qnb CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;

SET @create = CONCAT('CREATE USER IF NOT EXISTS ''qnb''@''%'' IDENTIFIED BY ', QUOTE(@qnb_password), ' REQUIRE SSL');
PREPARE stmt FROM @create; EXECUTE stmt; DEALLOCATE PREPARE stmt;
SET @alter = CONCAT('ALTER USER ''qnb''@''%'' IDENTIFIED BY ', QUOTE(@qnb_password), ' REQUIRE SSL');
PREPARE stmt FROM @alter; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @create = CONCAT('CREATE USER IF NOT EXISTS ''qnb_catalog''@''%'' IDENTIFIED BY ', QUOTE(@catalog_password), ' REQUIRE SSL');
PREPARE stmt FROM @create; EXECUTE stmt; DEALLOCATE PREPARE stmt;
SET @alter = CONCAT('ALTER USER ''qnb_catalog''@''%'' IDENTIFIED BY ', QUOTE(@catalog_password), ' REQUIRE SSL');
PREPARE stmt FROM @alter; EXECUTE stmt; DEALLOCATE PREPARE stmt;

GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX ON qnb.* TO 'qnb'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX, REFERENCES, CREATE VIEW, SHOW VIEW
  ON `qnb\_%`.* TO 'qnb_catalog'@'%';

SELECT user, host, ssl_type FROM mysql.user WHERE user IN ('qnb', 'qnb_catalog');
SHOW GRANTS FOR 'qnb'@'%';
SHOW GRANTS FOR 'qnb_catalog'@'%';
```
