# QNB 데이터베이스 아키텍처: AWS RDS 연결, 테이블 구조·ERD, 주요 SQL

QNB는 앱 데이터와 범주형 DB를 모두 MySQL에 저장합니다. 운영 환경은 AWS Aurora MySQL `qed-notebook` 클러스터(MySQL 8.0.42)를 사용하며, 클라우드가 설정되지 않았거나 연결할 수 없는 개발·장애 상황에서는 로컬 `mysql:8.4` 컨테이너로 전환할 수 있습니다.

- **앱 데이터 (데이터베이스 `qnb`, 사용자 `qnb`):** 계정, 인증, 세션, 워크스페이스 초대, 채팅·파일, 플래너, Lean 증명·아카이브·함수 검증, 에이전트 검토·워크플로우, 실시간 공동 편집 상태.
- **범주형 DB (데이터베이스 `qnb_<계정ID>_<이름>`, 사용자 `qnb_catalog`):** `.cat` 파일과 Category Theory 셀이 `in <데이터베이스>`로 물질화하는 계정별 관계형 데이터베이스. 구현은 [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py)입니다.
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
  - [2.3 전체 테이블 상세 명세](#23-전체-테이블-상세-명세)
- [3. 실제 사용되는 주요 SQL문](#3-실제-사용되는-주요-sql문)
  - [3.1 앱 런타임 SQL (인메모리 SQLite)](#31-앱-런타임-sql-인메모리-sqlite)
  - [3.2 RDS MySQL 앱 미러 동기화 SQL](#32-rds-mysql-앱-미러-동기화-sql)
  - [3.3 RDS MySQL 범주형 DB SQL](#33-rds-mysql-범주형-db-sql)
  - [3.4 RDS 초기 프로비저닝 SQL](#34-rds-초기-프로비저닝-sql)

---

## 전체 저장 구조

앱 요청은 웹 컨테이너 내부 `tmpfs`에 올라간 인메모리 SQLite([`qnb/store.py`](../qnb/store.py))가 직접 처리하고, 변경 캡처 트리거가 기록한 행만 백그라운드 스레드([`qnb/memdb.py`](../qnb/memdb.py))가 0.5초 간격으로 RDS MySQL의 미러 테이블에 write-behind 합니다.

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
    CAT_MYSQL -->|PyMySQL + TLS global-bundle.pem| RDS_CAT["AWS RDS Aurora MySQL (qnb_<계정>_<이름>, qnb_catalog)"]
```

- **어느 쪽 MySQL을 쓸지:** [`qnb/dbbackend.py`](../qnb/dbbackend.py)가 기동 시 클라우드(RDS)와 로컬에 모두 연결해 보고 `backend_meta` 테이블의 `epoch`를 비교해 최신 데이터를 가진 한쪽만 선택합니다. 앱 DB와 범주형 DB는 항상 같은 쪽에 둡니다.
- **Cold start (컨테이너 재시작):** [`memdb.bootstrap()`](../qnb/memdb.py#L259-L287)가 RDS `_sqlite_schema`의 원래 DDL과 모든 미러 테이블 행을 메모리 SQLite로 복원(hydrate)합니다.
- **Warm restart (Gunicorn 워커 재시작):** 메모리 SQLite의 `_qnb_meta`에 선택된 백엔드가 남아 있으므로 재하이드레이션 없이 기존 메모리를 그대로 유지합니다.
- **정상 종료:** Gunicorn `--graceful-timeout=25`와 `atexit.register(memdb.shutdown)`으로 대기 중인 `_qnb_changes`를 RDS에 모두 기록한 뒤 종료합니다.

#### 데이터 영역별 저장 위치 (파일 직접 저장 vs DB)

| 데이터 영역 | 저장 방식 / 위치 | 구현 근거 |
|---|---|---|
| 앱 관계형 데이터 (계정, 세션, 채팅 메타·텍스트, 플래너, 정리, 리뷰, Yjs 스냅샷) | `tmpfs`(RAM) 위 SQLite + 0.5초마다 RDS MySQL(`qnb`)에 write-behind | [`qnb/memdb.py`](../qnb/memdb.py), [`qnb/appdb.py`](../qnb/appdb.py) |
| 레거시 디스크 SQLite (`/data/qnb.sqlite3`) | 앱이 직접 사용하지 않음. 최초 1회 임포트 후 `*.imported-<시각>`으로 백업 이름 변경 | [`memdb._import_legacy()`](../qnb/memdb.py#L246-L256) |
| 채팅 첨부 파일 바이너리 | Docker 볼륨 `/data/chat-files/<owner_id>/<file_id>`에 파일 직접 저장 (DB `chat_files`에는 메타데이터만) | [`qnb/channels.py`](../qnb/channels.py#L123-L248) |
| 워크스페이스 소스·노트북·Git 파일 | 계정별 Cloud Hypervisor VM 디스크(`/workspace`)에 저장 (열어 편집 중인 문서만 `staged_docs`에 임시 스테이징) | [`qnb/collab.py`](../qnb/collab.py), [`qnb/runtime.py`](../qnb/runtime.py) |
| 범주형 DB 인스턴스·이주 이력 | RDS MySQL(`qnb_<계정>_<이름>`)에 직접 저장 | [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py) |
| 증명 의존 그래프 | Neo4j(`neo4j-data` 볼륨)에 투영 | [`qnb/memdb.py`](../qnb/memdb.py#L207-L227) |

---

## 1. AWS RDS 연결 소스코드 및 설정

### 1.1 환경 변수 및 Docker Compose 설정

#### 환경 변수 일람

| 변수 | 기본값 / 예시 | 역할 |
|---|---|---|
| `QNB_PERSISTENCE` | `mysql` (`compose.yaml` 고정) | 영구 저장 활성화 여부. `mysql`만 지원하며 비우거나 `off`면 메모리만 사용(테스트용) |
| `QNB_CLOUD_MYSQL_URL` | `mysql://qnb:<pw>@<endpoint>:3306/qnb?ssl_ca=/etc/ssl/rds/global-bundle.pem` | RDS 앱 DB(`qnb`) 연결 URL. 비밀번호 특수문자는 URL 인코딩 |
| `QNB_CLOUD_CATDB_URL` | `mysql://qnb_catalog:<pw>@<endpoint>:3306/?ssl_ca=/etc/ssl/rds/global-bundle.pem` | RDS 범주형 DB 연결 URL. 계정별 DB를 동적 지정하므로 경로의 DB 이름 생략 |
| `QNB_LOCAL_MYSQL_URL` | `mysql://qnb:${QNB_LOCAL_MYSQL_PASSWORD:-qnb-local}@localhost/qnb?unix_socket=/var/run/mysqld/mysqld.sock` | 로컬 폴백 앱 DB URL (Unix 소켓) |
| `QNB_LOCAL_CATDB_URL` | `mysql://qnb_catalog:${QNB_LOCAL_CATALOG_PASSWORD:-qnb-catalog-local}@localhost/?unix_socket=/var/run/mysqld/mysqld.sock` | 로컬 폴백 범주형 DB URL (Unix 소켓) |
| `QNB_CATDB_URL` | `""` | 앱 전체 기동(`dbbackend`) 없이 단독 테스트/CLI 도구에서 범주형 DB만 붙을 때 사용 |
| `QNB_DATABASE` | `/var/lib/qnb-memory/qnb.sqlite3` | 인메모리 SQLite(`tmpfs`) 파일 경로 |
| `QNB_LEGACY_DATABASE` | `/data/qnb.sqlite3` | 최초 1회 기존 디스크 SQLite를 임포트할 때 참조하는 경로 |
| `QNB_FLUSH_INTERVAL` | `0.5` | `_qnb_changes` → RDS MySQL flush 주기(초) |
| `QNB_DB_ALLOW_STALE` | `0` | `1`이면 최신 데이터가 RDS에 있고 RDS가 불통일 때에도 로컬 데이터로 강제 기동 |
| `QNB_DB_RESOLVE` | `""` | RDS에 비관리 데이터가 있고 로컬도 데이터를 가질 때 충돌 해소(`local` 또는 `cloud`) |

> 클라우드의 `QNB_CLOUD_MYSQL_URL`과 `QNB_CLOUD_CATDB_URL`은 반드시 함께 설정하거나 함께 비워야 합니다. 한쪽만 설정하면 [`dbbackend.cloud_backend()`](../qnb/dbbackend.py#L57-L61)가 기동 시 `RuntimeError`를 발생시킵니다.

#### `.env` 설정 예시 (운영 RDS)

```dotenv
QNB_CLOUD_MYSQL_URL=mysql://qnb:<url-encoded-password>@<cluster>.cluster-xxxx.ap-northeast-2.rds.amazonaws.com:3306/qnb?ssl_ca=/etc/ssl/rds/global-bundle.pem
QNB_CLOUD_CATDB_URL=mysql://qnb_catalog:<url-encoded-password>@<cluster>.cluster-xxxx.ap-northeast-2.rds.amazonaws.com:3306/?ssl_ca=/etc/ssl/rds/global-bundle.pem
```

#### Docker Compose 및 컨테이너 런타임 설정 ([`compose.yaml`](../compose.yaml), [`Dockerfile`](../Dockerfile), [`requirements.txt`](../requirements.txt))

- **MySQL 드라이버 ([`requirements.txt`](../requirements.txt)):** `PyMySQL==1.2.4`
- **TLS 인증서 마운트:** 저장소의 [`deploy/rds/global-bundle.pem`](../deploy/rds/global-bundle.pem) (AWS RDS 루트 CA 번들)을 웹 컨테이너의 `/etc/ssl/rds/global-bundle.pem`에 읽기 전용(`read_only: true`)으로 바인드 마운트합니다.
- **네트워크 분리:** `web` 서비스만 외부 인터넷으로 나가는 `rds` 네트워크에 연결되며, `graph`(Neo4j)는 `internal: true`, 로컬 `mysql`은 `network_mode: none`과 `--skip-networking`으로 Unix 소켓(`mysql-socket` 볼륨)을 통해서만 접근할 수 있습니다.
- **종료 유예 시간:** `stop_grace_period: 30s`(`compose.yaml`)와 Gunicorn `--graceful-timeout=25`(`Dockerfile`)로 종료 시 마지막 flush를 보장합니다.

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

`parse_mysql_url()`은 환경 변수 URL을 `PyMySQL` 연결 인자로 변환합니다. `ssl_ca`가 있으면 인증서 체인 검증(`ssl_verify_cert=True`)과 RDS 호스트명 검증(`ssl_verify_identity=True`)을 함께 켭니다.

> **Python 3.13 + PyMySQL 1.2 주의사항:** 웹 컨테이너(Python 3.13)는 Authority Key Identifier가 없는 자체 서명 인증서를 거부합니다(RDS `global-bundle.pem`은 정상 통과). 또한 PyMySQL 1.2는 `ssl={"ca": ...}` 딕셔너리 형태를 `ssl_verify_*`와 함께 쓰면 CA를 무시하므로, 반드시 키워드 인자 `ssl_ca=`로 전달해야 합니다.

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

`dbbackend.select()`는 시작 시 RDS와 로컬 MySQL에 각각 `timeout=4`로 접속(`probe`)하고 `backend_meta`를 확인해 어느 쪽을 사용할지 결정합니다.

```python
# qnb/dbbackend.py (57~85행, 129~186행 핵심)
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
| 연결 가능 | 연결 불가 또는 로컬이 더 오래됨(`superseded` 또는 `epoch <= cloud_epoch`) | RDS 선택. 로컬에 연결됐으면 `epoch` 기록 후 `superseded = TRUE` 표시 |
| 연결 가능 | 로컬이 더 최신(`!superseded && lm.epoch > cloud_epoch`, 미러 데이터 존재) | `copy_backend(local, cloud)`로 앱 미러와 범주형 DB 전체를 RDS에 복사한 뒤 `epoch + 1`로 RDS 전환 |
| 연결 가능 (`cm is None`, 비관리 데이터 보유) | 로컬이 더 최신 | 자동 덮어쓰기 거부하고 대기. 운영자가 `QNB_DB_RESOLVE=local` 또는 `cloud` 지정 시 진행 |
| 연결 불가(설정됨) | 로컬이 `superseded = TRUE` (최신 데이터가 RDS에 있음) | 오래된 로컬 데이터로 서비스하지 않고 5초마다 재시도하며 대기(`QNB_DB_ALLOW_STALE=1`이면 예외로 로컬 기동) |
| 미설정 또는 연결 불가 | 로컬이 최신 또는 초기 상태 | 로컬 `mysql` 컨테이너 선택 |

#### 3) 범주형 DB 연결 — [`qnb/catdb_store.py`](../qnb/catdb_store.py#L17-L25), [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py#L55-L62)

범주형 DB는 `dbbackend.active().catdb_dsn`(테스트·도구 단독 실행 시 `QNB_CATDB_URL`)을 사용하며, 한 연결로 `qnb_<계정>_<이름>` 스키마 여러 개를 다루므로 `default_database=None`으로 접속합니다.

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

#### 4) 앱 기동 시퀀스 및 Write-Behind 재연결 — [`qnb/app.py`](../qnb/app.py#L40-L49), [`qnb/memdb.py`](../qnb/memdb.py#L325-L391)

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

- 실행 중 RDS 연결이 끊기면 `memdb._run()`이 연결을 닫고 5초 후 재연결해 밀린 `_qnb_changes`를 이어서 반영합니다.
- 현재 연결된 백엔드(`cloud` / `local`), 대기 중인 변경 수(`pendingChanges`), 마지막 flush 시각(`lastFlushAgo`), 오류(`lastError`)는 로그인 후 `GET /api/storage/status`([`qnb/app.py`](../qnb/app.py#L1061-L1063))로 조회합니다.

### 1.3 RDS 초기 프로비저닝과 사용자 권한 격리

새 RDS MySQL(8.0.19+) 또는 Aurora MySQL(3.x) 인스턴스를 만들 때는 보안 그룹에서 호스트의 TCP `3306` 접근을 허용한 뒤, 마스터 사용자로 [`deploy/rds/init-mysql.sql`](../deploy/rds/init-mysql.sql)을 1회 실행합니다.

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
- 로컬 `mysql` 컨테이너는 `MYSQL_DATABASE=qnb`, `MYSQL_USER=qnb`를 이미지가 만들고, [`deploy/mysql/init-local.sh`](../deploy/mysql/init-local.sh)가 `qnb_catalog` 사용자와 `` `qnb\_%`.* `` 권한을 초기화합니다.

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
| `INTEGER` 등 `INT` 포함 | `BIGINT` | `MemDB`에서 정수/rowid 손실 없이 저장 |
| `TEXT`, `CHAR`, `CLOB` 포함 | `LONGTEXT` | `utf8mb4_bin` 콜레이션으로 SQLite와 동일하게 대소문자·이모지 구분 |
| `REAL`, `FLOA`, `DOUB` 포함 | `DOUBLE` | 부동소수점 |
| `BLOB` 또는 타입 미지정 | `LONGBLOB` | 바이너리 |
| 그 밖의 타입 | `DECIMAL(65,30)` | SQLite NUMERIC affinity 대응 |

- **제약 조건:** 미러 테이블에는 `_rowid BIGINT PRIMARY KEY`만 두고 `FOREIGN KEY`·`UNIQUE`·`CHECK`는 두지 않습니다. 모든 제약 검사는 인메모리 SQLite가 담당하며, `_sqlite_schema`에 원본 DDL(`table`, `index`, `trigger`, `view`)을 순서(`ord`)와 함께 보관해 재기동 시 그대로 복원합니다.
- **자동 스키마 확장:** 코드가 SQLite에 새 테이블이나 열을 추가하면 다음 기동 때 `memdb.ensure_mirror()`가 미러에 `CREATE TABLE` 또는 `ALTER TABLE ... ADD COLUMN`을 자동 실행합니다.

---

### 2.2 ERD (전체 개요 및 도메인별 상세)

> **읽기 안내:** 아래 ERD의 관계와 `PK`/`FK`/`UK` 표기는 **인메모리 SQLite 스키마 기준**입니다. RDS MySQL 미러에서는 모든 37개 앱 테이블이 `_rowid BIGINT PK`를 가지며, 아래의 원래 `PK` 열들은 일반 열로 미러링됩니다. `app_secrets`, `auth_challenges`, `proof_sync_queue`, `proof_sync_offsets`는 외래 키 없는 독립/시스템 테이블입니다.

#### 전체 앱 DB 관계 개요 ERD

```mermaid
erDiagram
    accounts ||--o| account_profiles : "1:1 프로필·핸들"
    accounts ||--o{ sessions : "로그인 세션"
    accounts ||--o{ sessions : "workspace_owner_id"
    accounts ||--o| account_mfa : "TOTP MFA"
    accounts ||--o{ passkeys : "WebAuthn 패스키"
    accounts ||--o| email_verifications : "이메일 인증"
    accounts ||--o{ qr_login_sessions : "QR 승인 계정"
    accounts ||--o{ mcp_tokens : "CLI MCP 토큰"
    accounts ||--o| account_agent_keys : "암호화 Gemini 키"
    accounts ||--o{ workspace_invites : "워크스페이스 초대"

    accounts ||--o{ chat_categories : "owner"
    accounts ||--o| chat_category_seeds : "초기 시드 플래그"
    accounts ||--o{ chat_channels : "owner"
    chat_categories ||--o{ chat_channels : "논리 참조 category_id"
    accounts ||--o{ chat_messages : "owner / 작성자"
    chat_channels ||--o{ chat_messages : "논리 참조 channel_id"
    accounts ||--o{ chat_files : "owner / 업로더"

    accounts ||--o{ planner_projects : "owner"
    accounts ||--o{ planner_tasks : "owner"
    planner_projects ||--o{ planner_tasks : "논리 참조 project_id"
    accounts ||--o{ planner_events : "owner"
    planner_projects ||--o{ planner_events : "논리 참조 project_id"

    accounts ||--o{ theorems : "증명 선언"
    theorems ||--o{ theorem_statements : "명제 지문 중복 제거"
    accounts ||--o{ workspace_axioms : "워크스페이스 공리"
    accounts ||--o{ lean_archives : "Lean 복원 아카이브"
    lean_archives ||--o| lean_archive_statements : "아카이브 명제 AST"
    lean_archives ||--o{ lean_symbols : "심볼 색인"
    accounts ||--o{ function_verifications : "함수↔Lean 1:1 검증"

    accounts ||--o{ agent_reviews : "owner / reviewer"
    agent_reviews ||--o{ review_steps : "세부 단계"
    agent_reviews ||--o{ review_feedback : "재작업·이해 이력"
    accounts ||--o{ review_capacity : "동시 작업 한도"
    accounts ||--o{ agent_workflows : "에이전트 배선도"

    accounts ||--o{ staged_docs : "Yjs 공동 편집"
    staged_docs ||--o{ staged_doc_updates : "논리 참조 doc_id"
    accounts ||--o{ staged_files : "레거시 Automerge(비워짐)"
```

#### 도메인 A. 계정 · 인증 · 워크스페이스 ERD

```mermaid
erDiagram
    accounts ||--o| account_profiles : "account_id"
    accounts ||--o{ sessions : "account_id"
    accounts ||--o{ sessions : "workspace_owner_id"
    accounts ||--o| account_mfa : "account_id"
    accounts ||--o{ passkeys : "account_id"
    accounts ||--o| email_verifications : "account_id"
    accounts ||--o{ qr_login_sessions : "account_id"
    accounts ||--o{ mcp_tokens : "account_id"
    accounts ||--o| account_agent_keys : "account_id"
    accounts ||--o{ workspace_invites : "owner_id"

    accounts {
        INTEGER id PK
        TEXT email UK "UNIQUE NOT NULL"
        TEXT password
        INTEGER vm_id UK "UNIQUE NOT NULL"
        INTEGER email_verified "DEFAULT 1/0"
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
        INTEGER workspace_owner_id FK "-> accounts.id"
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
    email_verifications {
        INTEGER account_id PK "FK -> accounts.id"
        TEXT code_hash
        TEXT token_hash UK
        INTEGER expires
        INTEGER attempts
        INTEGER sent_at
        TEXT send_log
    }
    qr_login_sessions {
        TEXT code PK
        TEXT poll_secret
        INTEGER account_id FK "-> accounts.id"
        TEXT status "pending|approved|consumed"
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
    }
    workspace_invites {
        INTEGER id PK
        INTEGER owner_id FK "-> accounts.id, UK(owner_id, invitee_email)"
        TEXT invitee_email
        TEXT status "pending|accepted|declined"
        INTEGER created_at
    }
```

#### 도메인 B. 채팅 · 플래너(일정) ERD

```mermaid
erDiagram
    accounts ||--o{ chat_categories : "owner_id"
    accounts ||--o| chat_category_seeds : "owner_id"
    accounts ||--o{ chat_channels : "owner_id"
    chat_categories ||--o{ chat_channels : "category_id"
    accounts ||--o{ chat_messages : "owner_id / account_id"
    chat_channels ||--o{ chat_messages : "channel_id"
    accounts ||--o{ chat_files : "owner_id / account_id"

    accounts ||--o{ planner_projects : "owner_id"
    accounts ||--o{ planner_tasks : "owner_id"
    planner_projects ||--o{ planner_tasks : "project_id"
    accounts ||--o{ planner_events : "owner_id"
    planner_projects ||--o{ planner_events : "project_id"

    chat_categories {
        INTEGER owner_id PK "FK -> accounts.id"
        TEXT id PK
        TEXT name
        INTEGER position
    }
    chat_channels {
        INTEGER owner_id PK "FK -> accounts.id"
        TEXT id PK
        TEXT name
        TEXT kind "text|voice"
        TEXT category_id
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
    planner_projects {
        TEXT id PK
        INTEGER owner_id FK "-> accounts.id"
        TEXT name
        TEXT color
        TEXT status
        TEXT start_date
        TEXT end_date
    }
    planner_tasks {
        TEXT id PK
        INTEGER owner_id FK "-> accounts.id"
        TEXT project_id
        TEXT title
        TEXT status
        TEXT priority
        INTEGER assignee_id
        REAL position
        TEXT tags
    }
    planner_events {
        TEXT id PK
        INTEGER owner_id FK "-> accounts.id"
        TEXT project_id
        TEXT title
        TEXT start
        TEXT end
        INTEGER all_day
    }
```

#### 도메인 C. Lean 증명 · 함수 검증 · 에이전트 검토 · 공동 편집 ERD

```mermaid
erDiagram
    accounts ||--o{ theorems : "account_id"
    theorems ||--o{ theorem_statements : "(account_id, node_id)"
    accounts ||--o{ workspace_axioms : "account_id"
    accounts ||--o{ lean_archives : "account_id"
    lean_archives ||--o| lean_archive_statements : "(account_id, archive_id)"
    lean_archives ||--o{ lean_symbols : "(account_id, archive_id)"
    accounts ||--o{ function_verifications : "owner_id / verified_by"

    accounts ||--o{ agent_reviews : "owner / reviewer"
    agent_reviews ||--o{ review_steps : "task"
    agent_reviews ||--o{ review_feedback : "task"
    accounts ||--o{ review_capacity : "owner / reviewer"
    accounts ||--o{ agent_workflows : "owner_id"

    accounts ||--o{ staged_docs : "owner_id"
    staged_docs ||--o{ staged_doc_updates : "doc_id"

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
    lean_archives {
        INTEGER account_id PK "FK -> accounts.id"
        TEXT id PK
        TEXT source
        TEXT prerequisites
        TEXT bindings
    }
    lean_archive_statements {
        INTEGER account_id PK "FK -> lean_archives"
        TEXT archive_id PK "FK -> lean_archives"
        TEXT statements
    }
    lean_symbols {
        INTEGER account_id PK "FK -> lean_archives"
        TEXT name PK
        TEXT archive_id PK "FK -> lean_archives"
        TEXT short_name
    }
    function_verifications {
        INTEGER owner_id PK "FK -> accounts.id"
        TEXT path PK
        TEXT function_key PK
        TEXT lean_path UK "UK(owner_id, lean_path, lean_decl)"
        TEXT lean_decl UK
        TEXT status "verified|failed"
        INTEGER verified_by FK "-> accounts.id"
    }
    agent_reviews {
        INTEGER id PK
        INTEGER owner FK "-> accounts.id"
        INTEGER reviewer FK "-> accounts.id"
        TEXT path
        TEXT state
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
    staged_docs {
        INTEGER owner_id PK "FK -> accounts.id"
        TEXT path PK
        TEXT doc_id UK
        TEXT disk_etag
        TEXT disk_text
        TEXT snapshot
        INTEGER chunked
    }
    staged_doc_updates {
        TEXT doc_id PK
        INTEGER seq PK
        TEXT data
    }
```

#### 도메인 D. 범주형 DB ERD (`qnb_<계정ID>_<DB명>`, MySQL)

예시는 [`examples/categorical-database.cat`](../examples/categorical-database.cat)의 `Emp` 스키마(`Employee`, `Department`, 순환 외래 키 `manager` / `worksIn` / `secretary`) 기준입니다.

```mermaid
erDiagram
    "I.Department" ||--o{ "I.Employee" : "worksIn"
    "I.Employee" ||--o{ "I.Employee" : "manager"
    "I.Employee" ||--o{ "I.Department" : "secretary"
    "_qnb_instances" ||--|{ "I.Employee" : "definition이 스키마·행 수 기술"
    "_qnb_instances" ||--o{ "_qnb_migrations" : "Δ/Σ/Π 이주 이력 기록"

    "I.Employee" {
        VARCHAR_512 id PK
        VARCHAR_512 manager FK "-> I.Employee.id"
        VARCHAR_512 worksIn FK "-> I.Department.id"
        LONGTEXT name
        BIGINT salary
    }
    "I.Department" {
        VARCHAR_512 id PK
        VARCHAR_512 secretary FK "-> I.Employee.id"
        LONGTEXT title
    }
    "_qnb_instances" {
        VARCHAR_255 instance PK
        VARCHAR_255 schema_name
        JSON definition
        VARCHAR_64 origin
        JSON row_counts
        TIMESTAMP_6 updated_at
    }
    "_qnb_migrations" {
        BIGINT id PK "AUTO_INCREMENT"
        TEXT source_db
        TEXT source_instance
        TEXT source_schema
        TEXT target_instance
        TEXT target_schema
        TEXT operator "Δ|Σ|Π"
        JSON mapping_def
        JSON summary
        TIMESTAMP_6 created_at
    }
```

---

### 2.3 전체 테이블 상세 명세

#### 1) 미러 메타 · 인메모리 SQLite 내부 테이블

| 위치 | 테이블 | 열 (타입 · 제약) | 용도 | 소스 |
|---|---|---|---|---|
| MySQL `qnb` | `backend_meta` | `id INTEGER PRIMARY KEY CHECK (id = 1)`, `epoch BIGINT NOT NULL`, `superseded BOOLEAN NOT NULL DEFAULT FALSE`, `updated_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)` | 클라우드(RDS)와 로컬 중 어느 쪽이 최신인지 `epoch`와 `superseded` 기록 | [`qnb/appdb.py`](../qnb/appdb.py#L150-L155) |
| MySQL `qnb` | `_sqlite_schema` | `name VARCHAR(255) PRIMARY KEY`, `type VARCHAR(16) NOT NULL`, `tbl VARCHAR(255) NOT NULL`, `ord INTEGER NOT NULL`, `` `sql` LONGTEXT NOT NULL `` | 메모리 SQLite의 원본 DDL(`table`, `index`, `trigger`, `view`)과 실행 순서 보관 | [`qnb/appdb.py`](../qnb/appdb.py#L164-L167) |
| SQLite 전용 | `_qnb_changes` | `seq INTEGER PRIMARY KEY`, `tbl TEXT NOT NULL`, `rid INTEGER NOT NULL` | 캡처 트리거가 기록하는 변경 `(테이블, rowid)` 큐. flush 완료 후 삭제 | [`qnb/memdb.py`](../qnb/memdb.py#L191) |
| SQLite 전용 | `_qnb_meta` | `key TEXT PRIMARY KEY`, `value TEXT` | 선택된 백엔드 이름(`backend`), 최초 레거시 임포트 플래그(`push_all`) 보관 | [`qnb/memdb.py`](../qnb/memdb.py#L234) |

#### 2) 계정 · 인증 · 보안 (11개, [`qnb/store.py`](../qnb/store.py), [`qnb/identity.py`](../qnb/identity.py))

| 테이블 | 열 (SQLite 타입 · 제약) | 보조 인덱스 | 설명 |
|---|---|---|---|
| `accounts` | `id INTEGER PRIMARY KEY AUTOINCREMENT`, `email TEXT UNIQUE NOT NULL`, `password TEXT NOT NULL`, `vm_id INTEGER NOT NULL UNIQUE`, `email_verified INTEGER NOT NULL DEFAULT 1` *(신규 가입 시 0 삽입)*, `email_verified_at INTEGER` | — | 계정 및 전용 VM ID. 미러 시 `BIGINT`/`LONGTEXT` |
| `account_profiles` | `account_id INTEGER PRIMARY KEY REFERENCES accounts(id)`, `nickname TEXT NOT NULL DEFAULT ''`, `tag TEXT` | `account_profiles_handle` (`UNIQUE` on `(lower(nickname), tag)`) | `닉네임#4자리태그` 핸들 |
| `sessions` | `token_hash TEXT PRIMARY KEY`, `account_id INTEGER NOT NULL REFERENCES accounts(id)`, `expires INTEGER NOT NULL`, `workspace_owner_id INTEGER REFERENCES accounts(id)` | `sessions_account(account_id)`, `sessions_expires(expires)` | 쿠키 세션 토큰의 SHA-256 해시 및 현재 선택된 워크스페이스 소유자 |
| `account_mfa` | `account_id INTEGER PRIMARY KEY REFERENCES accounts(id)`, `secret TEXT NOT NULL`, `enabled INTEGER NOT NULL DEFAULT 0`, `recovery_hashes TEXT NOT NULL DEFAULT '[]'`, `updated_at INTEGER NOT NULL DEFAULT (unixepoch())` | — | TOTP 시크릿 및 복구 코드 해시 목록(JSON) |
| `passkeys` | `credential_id TEXT PRIMARY KEY`, `account_id INTEGER NOT NULL REFERENCES accounts(id)`, `label TEXT NOT NULL`, `public_key TEXT NOT NULL`, `sign_count INTEGER NOT NULL DEFAULT 0`, `created_at INTEGER NOT NULL DEFAULT (unixepoch())` | `passkeys_account(account_id)` | WebAuthn 패스키 공개키 및 서명 카운터 |
| `auth_challenges` | `token TEXT PRIMARY KEY`, `kind TEXT NOT NULL`, `account_id INTEGER`, `challenge TEXT NOT NULL`, `expires INTEGER NOT NULL` | `auth_challenges_expires(expires)` | WebAuthn / MFA 1회용 챌린지(TTL 300초) |
| `email_verifications` | `account_id INTEGER PRIMARY KEY REFERENCES accounts(id)`, `code_hash TEXT NOT NULL`, `token_hash TEXT NOT NULL UNIQUE`, `expires INTEGER NOT NULL`, `attempts INTEGER NOT NULL DEFAULT 0`, `sent_at INTEGER NOT NULL`, `send_log TEXT NOT NULL DEFAULT ''` | — | HMAC-SHA256으로 해시된 6자리 코드·링크 토큰 및 발송 제한 로그 |
| `qr_login_sessions` | `code TEXT PRIMARY KEY`, `poll_secret TEXT NOT NULL`, `account_id INTEGER REFERENCES accounts(id)`, `status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','consumed'))`, `expires INTEGER NOT NULL` | `qr_login_sessions_expires(expires)` | 모바일 QR 로그인 세션(TTL 180초) |
| `mcp_tokens` | `id INTEGER PRIMARY KEY AUTOINCREMENT`, `account_id INTEGER NOT NULL REFERENCES accounts(id)`, `label TEXT NOT NULL`, `token_hash TEXT UNIQUE NOT NULL`, `token_prefix TEXT NOT NULL`, `created_at INTEGER NOT NULL DEFAULT (unixepoch())`, `last_used_at INTEGER` | `mcp_tokens_account(account_id)` | CLI 에이전트용 Bearer 토큰 해시 (`qnb_mcp_*`) |
| `account_agent_keys` | `account_id INTEGER PRIMARY KEY REFERENCES accounts(id)`, `provider TEXT NOT NULL DEFAULT 'google-genai'`, `key_ciphertext TEXT NOT NULL DEFAULT ''`, `key_hint TEXT NOT NULL DEFAULT ''`, `default_model TEXT NOT NULL DEFAULT 'gemini-flash-latest'`, `updated_at INTEGER NOT NULL DEFAULT (unixepoch())` | — | Fernet/HMAC으로 암호화된 계정별 Gemini API 키 및 기본 모델 |
| `app_secrets` | `name TEXT PRIMARY KEY`, `value TEXT NOT NULL` | — | `QNB_SECRET_KEY` 미지정 시 자동 생성·보관하는 내부 마스터 키(`agent_key_master`, `email_verification_pepper`) |

#### 3) 공유 워크스페이스 (1개, [`qnb/store.py`](../qnb/store.py#L35-L43))

| 테이블 | 열 (SQLite 타입 · 제약) | 보조 인덱스 | 설명 |
|---|---|---|---|
| `workspace_invites` | `id INTEGER PRIMARY KEY AUTOINCREMENT`, `owner_id INTEGER NOT NULL REFERENCES accounts(id)`, `invitee_email TEXT NOT NULL`, `status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','accepted','declined'))`, `created_at INTEGER NOT NULL DEFAULT (unixepoch())`, `UNIQUE (owner_id, invitee_email)` | `workspace_invites_email(invitee_email, status)` | 소유자의 이메일 초대 및 수락 상태 |

#### 4) 채팅 · 파일 (5개, [`qnb/channels.py`](../qnb/channels.py#L54-L121))

| 테이블 | 열 (SQLite 타입 · 제약) | 보조 인덱스 | 설명 |
|---|---|---|---|
| `chat_categories` | `owner_id INTEGER NOT NULL REFERENCES accounts(id)`, `id TEXT NOT NULL`, `name TEXT NOT NULL`, `position INTEGER NOT NULL DEFAULT 0`, `created_at INTEGER NOT NULL DEFAULT (unixepoch())`, `PRIMARY KEY (owner_id, id)` | — | 워크스페이스별 채널 카테고리 |
| `chat_category_seeds` | `owner_id INTEGER PRIMARY KEY REFERENCES accounts(id)` | — | 기본 카테고리(`cat-text`, `cat-voice`) 1회 시드 완료 여부 |
| `chat_channels` | `owner_id INTEGER NOT NULL REFERENCES accounts(id)`, `id TEXT NOT NULL`, `name TEXT NOT NULL`, `kind TEXT NOT NULL CHECK (kind IN ('text','voice'))`, `created_at INTEGER NOT NULL DEFAULT (unixepoch())`, `category_id TEXT`, `position INTEGER NOT NULL DEFAULT 0`, `PRIMARY KEY (owner_id, id)` | — | 텍스트·음성 채널 목록 |
| `chat_messages` | `id INTEGER PRIMARY KEY AUTOINCREMENT`, `owner_id INTEGER NOT NULL REFERENCES accounts(id)`, `channel_id TEXT NOT NULL`, `account_id INTEGER NOT NULL REFERENCES accounts(id)`, `nickname TEXT NOT NULL`, `text TEXT NOT NULL`, `created_at INTEGER NOT NULL DEFAULT (unixepoch())`, `tag TEXT NOT NULL DEFAULT ''`, `attachments TEXT NOT NULL DEFAULT '[]'` | `chat_messages_channel(owner_id, channel_id, id)` | 채팅 메시지 및 첨부 파일 ID 배열(JSON) |
| `chat_files` | `owner_id INTEGER NOT NULL REFERENCES accounts(id)`, `id TEXT NOT NULL`, `account_id INTEGER NOT NULL REFERENCES accounts(id)`, `name TEXT NOT NULL`, `mime TEXT NOT NULL`, `kind TEXT NOT NULL DEFAULT 'file'`, `size INTEGER NOT NULL`, `received INTEGER NOT NULL DEFAULT 0`, `complete INTEGER NOT NULL DEFAULT 0`, `created_at INTEGER NOT NULL DEFAULT (unixepoch())`, `PRIMARY KEY (owner_id, id)` | `chat_files_incomplete(owner_id, complete, created_at)` | 청크 업로드 메타데이터(실제 바이트는 `/data/chat-files/<owner_id>/<id>`) |

#### 5) 플래너 · 일정 (3개, [`qnb/planner.py`](../qnb/planner.py#L15-L65))

| 테이블 | 열 (SQLite 타입 · 제약) | 보조 인덱스 | 설명 |
|---|---|---|---|
| `planner_projects` | `id TEXT PRIMARY KEY`, `owner_id INTEGER NOT NULL REFERENCES accounts(id)`, `name TEXT NOT NULL`, `color TEXT NOT NULL DEFAULT '#4338CA'`, `description TEXT NOT NULL DEFAULT ''`, `status TEXT NOT NULL DEFAULT 'active'`, `start_date TEXT`, `end_date TEXT`, `created_at INTEGER NOT NULL DEFAULT (unixepoch())`, `updated_at INTEGER NOT NULL DEFAULT (unixepoch())` | `planner_projects_owner(owner_id)` | 워크스페이스 프로젝트 |
| `planner_tasks` | `id TEXT PRIMARY KEY`, `owner_id INTEGER NOT NULL REFERENCES accounts(id)`, `project_id TEXT`, `title TEXT NOT NULL`, `description TEXT NOT NULL DEFAULT ''`, `status TEXT NOT NULL DEFAULT 'todo'`, `priority TEXT NOT NULL DEFAULT 'medium'`, `assignee_id INTEGER`, `start_date TEXT`, `due_date TEXT`, `position REAL NOT NULL DEFAULT 0`, `tags TEXT NOT NULL DEFAULT '[]'`, `created_by INTEGER`, `created_at INTEGER NOT NULL DEFAULT (unixepoch())`, `updated_at INTEGER NOT NULL DEFAULT (unixepoch())`, `completed_at INTEGER` | `planner_tasks_owner(owner_id, status, position)`, `planner_tasks_project(owner_id, project_id)` | 칸반 작업 카드 |
| `planner_events` | `id TEXT PRIMARY KEY`, `owner_id INTEGER NOT NULL REFERENCES accounts(id)`, `project_id TEXT`, `title TEXT NOT NULL`, `description TEXT NOT NULL DEFAULT ''`, `start TEXT NOT NULL`, `end TEXT`, `all_day INTEGER NOT NULL DEFAULT 1`, `color TEXT`, `created_by INTEGER`, `created_at INTEGER NOT NULL DEFAULT (unixepoch())`, `updated_at INTEGER NOT NULL DEFAULT (unixepoch())` | `planner_events_owner(owner_id, start)`, `planner_events_project(owner_id, project_id)` | 캘린더 일정 |

#### 6) Lean 증명 · 함수 검증 · 그래프 동기화 (9개, [`qnb/store.py`](../qnb/store.py))

| 테이블 | 열 (SQLite 타입 · 제약) | 보조 인덱스 / 트리거 | 설명 |
|---|---|---|---|
| `theorems` | `account_id INTEGER NOT NULL REFERENCES accounts(id)`, `node_id TEXT NOT NULL`, `name TEXT NOT NULL`, `content_hash TEXT NOT NULL`, `source TEXT NOT NULL`, `path TEXT NOT NULL`, `dependencies TEXT NOT NULL`, `saved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP`, `PRIMARY KEY (account_id, node_id)` | 인덱스 `theorem_name(account_id, name)`, 트리거 `queue_theorems_insert` | 검증된 Lean 정리 원본, SHA-256 해시, 의존성 JSON |
| `theorem_statements` | `account_id INTEGER NOT NULL`, `statement_key TEXT NOT NULL`, `node_id TEXT NOT NULL`, `PRIMARY KEY (account_id, statement_key)`, `FOREIGN KEY (account_id, node_id) REFERENCES theorems(account_id, node_id)` | — | 정규화된 명제 AST 지문 기반 정리 중복 제거 매핑 |
| `workspace_axioms` | `account_id INTEGER NOT NULL REFERENCES accounts(id)`, `node_id TEXT NOT NULL`, `name TEXT NOT NULL`, `content_hash TEXT NOT NULL`, `source TEXT NOT NULL`, `dependencies TEXT NOT NULL DEFAULT '[]'`, `created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP`, `PRIMARY KEY (account_id, name)`, `UNIQUE (account_id, node_id)` | — | 워크스페이스 등록 공리 |
| `lean_archives` | `account_id INTEGER NOT NULL REFERENCES accounts(id)`, `id TEXT NOT NULL`, `source TEXT NOT NULL`, `prerequisites TEXT NOT NULL`, `bindings TEXT NOT NULL`, `PRIMARY KEY (account_id, id)` | 트리거 `queue_lean_archives_insert` | 선언 복원용 Lean 소스·선행 아카이브·이름 바인딩 |
| `lean_archive_statements` | `account_id INTEGER NOT NULL`, `archive_id TEXT NOT NULL`, `statements TEXT NOT NULL`, `PRIMARY KEY (account_id, archive_id)`, `FOREIGN KEY (account_id, archive_id) REFERENCES lean_archives(account_id, id)` | 트리거 `queue_lean_archive_statements_insert` | 아카이브 내 커널 확정 명제 AST 및 스팬 |
| `lean_symbols` | `account_id INTEGER NOT NULL`, `name TEXT NOT NULL`, `short_name TEXT NOT NULL`, `archive_id TEXT NOT NULL`, `PRIMARY KEY (account_id, name, archive_id)`, `FOREIGN KEY (account_id, archive_id) REFERENCES lean_archives(account_id, id)` | 인덱스 `lean_symbol_short_name(account_id, short_name)`, 트리거 `queue_lean_symbols_insert` | 전체/짧은 선언 이름 → 아카이브 ID 색인 |
| `function_verifications` | `owner_id INTEGER NOT NULL REFERENCES accounts(id)`, `path TEXT NOT NULL`, `function_key TEXT NOT NULL`, `function_name TEXT NOT NULL`, `function_hash TEXT NOT NULL`, `lean_path TEXT NOT NULL`, `lean_decl TEXT NOT NULL`, `lean_hash TEXT NOT NULL`, `status TEXT NOT NULL CHECK (status IN ('verified','failed'))`, `message TEXT NOT NULL DEFAULT ''`, `verified_by INTEGER REFERENCES accounts(id)`, `checked_at INTEGER NOT NULL DEFAULT (unixepoch())`, `PRIMARY KEY (owner_id, path, function_key)`, `UNIQUE (owner_id, lean_path, lean_decl)` | — | 소스 함수 ↔ Lean 정리 1:1 검증 결과 |
| `proof_sync_queue` | `sequence INTEGER PRIMARY KEY`, `table_name TEXT NOT NULL`, `row_key TEXT NOT NULL`, `queued_at INTEGER NOT NULL DEFAULT (unixepoch())` | `proof_sync_queue_table(table_name, sequence)` | 4개 `PROOF_TABLES`에 `AFTER INSERT` 시 적재되는 Neo4j 투영 큐 |
| `proof_sync_offsets` | `consumer TEXT PRIMARY KEY`, `sequence INTEGER NOT NULL` | — | 소비자(`neo4j`)별 마지막 투영 시퀀스 오프셋 |

#### 7) 에이전트 검토 · 워크플로우 (5개, [`qnb/store.py`](../qnb/store.py#L132-L190))

| 테이블 | 열 (SQLite 타입 · 제약) | 보조 인덱스 | 설명 |
|---|---|---|---|
| `agent_reviews` | `id INTEGER PRIMARY KEY`, `owner INTEGER NOT NULL REFERENCES accounts(id)`, `reviewer INTEGER NOT NULL REFERENCES accounts(id)`, `path TEXT NOT NULL`, `requirement TEXT NOT NULL`, `baseline TEXT NOT NULL`, `lean_path TEXT NOT NULL`, `theorem TEXT NOT NULL`, `state TEXT NOT NULL DEFAULT 'queued'`, `understanding TEXT NOT NULL DEFAULT 'unrated'`, `worker TEXT`, `lease INTEGER`, `revision INTEGER NOT NULL DEFAULT 0`, `report TEXT`, `feedback TEXT NOT NULL DEFAULT ''` | `agent_reviews_queue(owner, reviewer, state, id)` | 파일 단위 MCP 에이전트 작업·검토 상태 머신 |
| `review_steps` | `task INTEGER NOT NULL REFERENCES agent_reviews(id)`, `position INTEGER NOT NULL`, `instruction TEXT NOT NULL`, `result TEXT`, `PRIMARY KEY (task, position)` | — | 작업별 세부 수행 단계와 기록된 결과 |
| `review_feedback` | `id INTEGER PRIMARY KEY`, `task INTEGER NOT NULL REFERENCES agent_reviews(id)`, `revision INTEGER NOT NULL`, `action TEXT NOT NULL`, `value TEXT NOT NULL`, `recorded INTEGER NOT NULL` | `review_feedback_task(task, id)` | 검토자 동작(`understanding`, `rework`, `approve`) 감사 로그 |
| `review_capacity` | `owner INTEGER NOT NULL REFERENCES accounts(id)`, `reviewer INTEGER NOT NULL REFERENCES accounts(id)`, `capacity INTEGER NOT NULL`, `PRIMARY KEY (owner, reviewer)` | — | 워크스페이스·검토자별 동시 처리 한도(기본 2, 최대 5) |
| `agent_workflows` | `id TEXT PRIMARY KEY`, `owner_id INTEGER NOT NULL REFERENCES accounts(id)`, `name TEXT NOT NULL`, `description TEXT NOT NULL DEFAULT ''`, `spec_json TEXT NOT NULL`, `created_at INTEGER NOT NULL DEFAULT (unixepoch())`, `updated_at INTEGER NOT NULL DEFAULT (unixepoch())` | `agent_workflows_owner(owner_id, updated_at)` | 범주론적 멀티-에이전트 배선도 정의 JSON |

#### 8) 실시간 공동 편집 (3개, [`qnb/store.py`](../qnb/store.py#L85-L121))

| 테이블 | 열 (SQLite 타입 · 제약) | 설명 |
|---|---|---|
| `staged_docs` | `owner_id INTEGER NOT NULL REFERENCES accounts(id)`, `path TEXT NOT NULL`, `vm_id INTEGER NOT NULL`, `doc_id TEXT NOT NULL UNIQUE`, `file_id TEXT NOT NULL`, `disk_etag TEXT NOT NULL`, `disk_resource_id TEXT NOT NULL DEFAULT ''`, `disk_text TEXT NOT NULL`, `snapshot TEXT NOT NULL`, `chunked INTEGER NOT NULL DEFAULT 0`, `updated_at INTEGER NOT NULL DEFAULT (unixepoch())`, `PRIMARY KEY (owner_id, path)` | 열린 파일의 기준 디스크 본문(`disk_text`)과 Yjs 상태 스냅샷(`snapshot`) |
| `staged_doc_updates` | `doc_id TEXT NOT NULL`, `seq INTEGER NOT NULL`, `data TEXT NOT NULL`, `PRIMARY KEY (doc_id, seq)` | 스냅샷 이후 누적된 Yjs 증분 업데이트(200개 또는 256 KiB마다 컴팩션) |
| `staged_files` | `owner_id INTEGER NOT NULL REFERENCES accounts(id)`, `path TEXT NOT NULL`, `vm_id INTEGER NOT NULL`, `file_id TEXT NOT NULL`, `disk_etag TEXT NOT NULL`, `disk_resource_id TEXT NOT NULL DEFAULT ''`, `disk_text TEXT NOT NULL`, `staged_text TEXT NOT NULL`, `automerge_b64 TEXT NOT NULL`, `dirty INTEGER NOT NULL DEFAULT 0`, `updated_at INTEGER NOT NULL DEFAULT (unixepoch())`, `PRIMARY KEY (owner_id, path)` | 이전 Automerge 기반 스테이징 테이블(기동 시 `recover_orphaned_staging()`이 남은 데이터를 디스크에 flush 후 삭제) |

#### 9) 범주형 DB 객체 (`qnb_<계정ID>_<DB명>`, [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py))

| 객체 | 구조 및 타입 | 설명 |
|---|---|---|
| `I.<Entity>` (엔티티 테이블) | `id VARCHAR(512) PRIMARY KEY`, FK 열 `<fk> VARCHAR(512) NOT NULL` (`CONSTRAINT qnbfk_<hex> FOREIGN KEY (<fk>) REFERENCES I.<Target>(id)`), 속성 열(`String→LONGTEXT`, `Int→BIGINT`, `Float→DOUBLE`, `Bool→BOOLEAN`) | 인스턴스 `I`의 엔티티별 실체 테이블. 테이블명 최대 64자(`MAX_IDENTIFIER`) |
| `I$violations` (뷰) | `equation CHAR`, `entity CHAR`, `row_id VARCHAR(512)`, `lhs CHAR`, `rhs CHAR` | 스키마의 모든 경로 등식(`eq`) 위반 행을 `NOT (lhs <=> rhs)`로 계산하는 뷰 |
| `_qnb_instances` (카탈로그) | `instance VARCHAR(255) PRIMARY KEY`, `schema_name VARCHAR(255) NOT NULL`, `definition JSON NOT NULL`, `origin VARCHAR(64) NOT NULL`, `row_counts JSON NOT NULL`, `updated_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)` | 저장된 인스턴스의 스키마 정의(JSON), 기원(`literal`/`migrate` 등), 행 수 |
| `_qnb_migrations` (이주 이력) | `id BIGINT AUTO_INCREMENT PRIMARY KEY`, `source_db TEXT NOT NULL`, `source_instance TEXT NOT NULL`, `source_schema TEXT NOT NULL`, `target_instance TEXT NOT NULL`, `target_schema TEXT NOT NULL`, `operator TEXT NOT NULL`, `mapping_def JSON NOT NULL`, `summary JSON NOT NULL`, `created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)` | `migrate` 문장 및 `/api/catdb/migrate`의 Δ/Σ/Π 스키마 이주 이력 |

---

## 3. 실제 사용되는 주요 SQL문

### 3.1 앱 런타임 SQL (인메모리 SQLite)

#### 1) 회원가입 · VM ID 순차 배정 · 세션 생성 ([`qnb/app.py`](../qnb/app.py#L407-L425), [`start_session`](../qnb/app.py#L261-L272))

```sql
-- signup(): 이메일 중복 확인, 예약된 VM ID 범위에서 다음 ID 채번, 계정 및 기본 프로필 생성
BEGIN IMMEDIATE;
SELECT 1 FROM accounts WHERE email = ?;
SELECT COALESCE(MAX(vm_id) + 1, ?) FROM accounts;
INSERT INTO accounts (email, password, vm_id, email_verified) VALUES (?, ?, ?, 0);
INSERT INTO account_profiles (account_id, nickname, tag) VALUES (?, ?, ?);

-- start_session(): 만료 세션 정리 및 새 세션 발급 (토큰은 SHA-256 해시로만 저장)
DELETE FROM sessions WHERE expires <= ?;
DELETE FROM sessions WHERE token_hash = ?;
INSERT INTO sessions (token_hash, account_id, expires, workspace_owner_id) VALUES (?, ?, ?, ?);
```

#### 2) 로그인 세션 인증 ([`qnb/app.py:session_context`](../qnb/app.py#L162-L175))

모든 브라우저 API 요청의 `before_request`에서 실행되며, `qnb_session` 쿠키의 SHA-256 해시로 유효 세션을 조회합니다.

```sql
SELECT a.*, COALESCE(ap.nickname, '') AS nickname, COALESCE(ap.tag, '') AS tag, s.workspace_owner_id
FROM accounts a
JOIN sessions s ON a.id = s.account_id
LEFT JOIN account_profiles ap ON ap.account_id = a.id
WHERE s.token_hash = ? AND s.expires > ?;
```

#### 3) 이메일 인증 코드 발급 및 토큰 링크 검증 ([`qnb/identity.py`](../qnb/identity.py#L146-L209))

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

#### 4) MCP 토큰 인증 및 사용 시각 갱신 ([`qnb/store.py:authenticate_mcp_token`](../qnb/store.py#L808-L828))

```sql
SELECT a.*, COALESCE(ap.nickname, '') AS nickname, t.id AS token_id
FROM mcp_tokens t
JOIN accounts a ON a.id = t.account_id
LEFT JOIN account_profiles ap ON ap.account_id = a.id
WHERE t.token_hash = ?;

UPDATE mcp_tokens SET last_used_at = unixepoch() WHERE id = ?;
```

#### 5) 공유 워크스페이스 권한 검증 및 멤버 현황 조회 ([`qnb/store.py`](../qnb/store.py#L341-L403))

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

#### 6) 채팅 메시지 저장 · 커서 페이지네이션 · 파일 쿼터 검사 ([`qnb/channels.py`](../qnb/channels.py#L172-L188))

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

#### 7) 플래너 멤버 및 스냅샷 조회 ([`qnb/planner.py`](../qnb/planner.py#L109-L160))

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

#### 8) Lean 정리 명제 중복 제거 저장 및 선언 복원 ([`qnb/store.py`](../qnb/store.py#L888-L1026))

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

#### 9) 함수 ↔ Lean 정리 1:1 검증 저장 ([`qnb/store.py:save_verification`](../qnb/store.py#L1190-L1218))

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

#### 10) 증명 동기화 트리거 및 Neo4j 투영 큐 소비 ([`qnb/store.py:initialize`](../qnb/store.py#L312-L326), [`qnb/memdb.py:sync_graph`](../qnb/memdb.py#L207-L227))

```sql
-- initialize(): PROOF_TABLES(theorems 등 4개 테이블)별 AFTER INSERT 트리거 생성
CREATE TRIGGER queue_theorems_insert AFTER INSERT ON theorems
BEGIN
    INSERT INTO proof_sync_queue (table_name, row_key)
    VALUES ('theorems', json_array(NEW.account_id, NEW.node_id));
END;

-- sync_graph(): 마지막 오프셋 이후 새로 저장된 theorems 100건 조회 및 오프셋 갱신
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

모든 사용자 테이블(37개)에 대해 `INSERT`/`UPDATE`/`DELETE` 직후 `_qnb_changes`에 `(tbl, rid)`를 남기는 트리거를 설치합니다. 동일 트랜잭션 안에서 실행되므로 롤백된 변경은 큐에 남지 않습니다.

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

여러 컨테이너가 동시에 시작해도 한 번에 하나만 미러 DDL을 손대도록 MySQL 세션 이름 잠금(`GET_LOCK('qnb_48105003', 60)`)을 사용합니다.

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

최대 500개 변경(`BATCH = 500`)을 한 번에 읽어 MySQL 8.0.19+의 row alias 문법(`AS new`)으로 Upsert하고, 메모리에서 사라진 `rowid`는 `DELETE`합니다. MySQL 커밋이 성공한 뒤에야 메모리 SQLite의 `_qnb_changes`를 비웁니다.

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

PyMySQL의 unbuffered cursor(`SSCursor`)로 1,000행 단위 청크 스트리밍을 수행해 대용량 테이블도 메모리 스파이크 없이 복원합니다.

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

구현은 [`qnb/catdb_mysql.py`](../qnb/catdb_mysql.py)에 있습니다. MySQL은 `CREATE`·`DROP`·`RENAME` 같은 DDL 실행 시 암묵적 커밋(implicit commit)이 일어나므로 전체 실행을 단일 트랜잭션으로 묶을 수 없습니다. 따라서 `Session.apply()`는 **기존 테이블 대피(`RENAME TABLE`) → 새 테이블 생성·적재·검증 → 카탈로그만 단일 트랜잭션 기록 → 대피 테이블 삭제** 순서를 따르며, 중간에 실패하면 기록된 `undo` SQL을 역순으로 실행해 원상태로 복구합니다([`tests/test_catdb.py`](../tests/test_catdb.py)의 `test_failed_run_changes_nothing`으로 검증).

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
