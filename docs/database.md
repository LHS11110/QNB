# QNB 데이터베이스: RDS 연결, 테이블 구조, 주요 SQL

QNB의 앱 데이터는 PostgreSQL 또는 MySQL에 저장합니다. 지금 운영 환경은 PostgreSQL(Aurora `frelog` 클러스터)을 쓰고, MySQL로 바꿀 준비가 되어 있습니다.

- 앱 데이터: 계정, 세션, 채팅, 일정, 정리, 공동 편집 등.
- 범주형 DB(`.cat` 파일이 만드는 계정별 테이블)는 계속 PostgreSQL에 둡니다. 지연 외래 키(`DEFERRABLE INITIALLY DEFERRED`), 계정별 스키마, 뷰를 쓰기 때문입니다.

## 저장 구조

```
요청 처리 ──SQL──▶ 인메모리 SQLite (tmpfs, QNB_DATABASE)
                    │ 트리거가 바뀐 행을 _qnb_changes에 기록
                    ▼ 0.5초마다 (QNB_FLUSH_INTERVAL)
               앱 DB 미러: MySQL 또는 PostgreSQL (클라우드 RDS 또는 로컬 컨테이너)
```

- **읽고 쓰는 곳:** 앱은 모든 SQL을 메모리의 SQLite에 실행합니다(`qnb/store.py`의 `store.database()`).
- **영구 저장:** 바뀐 행은 0.5초 간격으로 RDS의 같은 이름 테이블에 upsert/delete 합니다(`qnb/memdb.py`의 write-behind).
- **컨테이너가 새로 시작할 때:** RDS에서 테이블, 행, 인덱스, 트리거를 메모리로 다시 채웁니다(hydrate).
- **어느 DB를 쓸지:** 클라우드(RDS)와 로컬 중 한쪽만 씁니다. 시작할 때 RDS가 설정되어 있고 연결되면 RDS를, 아니면 로컬을 씁니다(`qnb/dbbackend.py`).
- **SQL 방언:** PostgreSQL과 MySQL의 차이는 `qnb/appdb.py`의 `PostgresDialect`와 `MySQLDialect`에 모여 있습니다.

## 1. AWS RDS 연결: 소스 코드와 설정

### 설정 (`.env` → `compose.yaml` → 웹 컨테이너 환경 변수)

| 변수 | 의미 |
|---|---|
| `QNB_PERSISTENCE` | `postgres`(기본) 또는 `mysql`: 앱 DB 종류 |
| `QNB_CLOUD_MYSQL_URL` | RDS MySQL 연결 URL (`mysql`일 때) |
| `QNB_CLOUD_POSTGRES_DSN` | RDS PostgreSQL DSN (`postgres`일 때, 그리고 MySQL로 옮길 때 원본) |
| `QNB_CLOUD_CATDB_DSN` | 범주형 DB(PostgreSQL). 클라우드 앱 DB와 함께 설정해야 합니다 |
| `QNB_LOCAL_MYSQL_URL`, `QNB_LOCAL_POSTGRES_DSN`, `QNB_LOCAL_CATDB_DSN` | 로컬 컨테이너(Unix 소켓). 기본값이 있습니다 |

MySQL URL 형식은 다음과 같습니다. 비밀번호의 특수문자는 URL 인코딩합니다.

```
mysql://qnb:<password>@<cluster>.cluster-xxxx.ap-northeast-2.rds.amazonaws.com:3306/qnb?ssl_ca=/etc/ssl/rds/global-bundle.pem
```

- **TLS:** `deploy/rds/global-bundle.pem`(RDS 루트 CA)이 컨테이너의 `/etc/ssl/rds/`에 읽기 전용으로 마운트됩니다. `ssl_ca`가 있으면 인증서 체인과 호스트 이름을 모두 검증합니다. PostgreSQL의 `sslmode=verify-full`과 같은 수준입니다.
- **네트워크:** 웹 컨테이너는 Compose의 `rds` 네트워크로 외부 RDS에 나갑니다.

### 연결 코드 (`qnb/appdb.py`)

```python
def parse_mysql_url(url):
    parts = urlsplit(url)                       # mysql://user:pass@host:port/db?ssl_ca=…
    query = {k: v[-1] for k, v in parse_qs(parts.query).items()}
    args = {"host": parts.hostname or "localhost", "port": parts.port or 3306,
            "user": unquote(parts.username or ""), "password": unquote(parts.password or ""),
            "database": unquote(parts.path.lstrip("/")) or "qnb", "charset": "utf8mb4"}
    if query.get("unix_socket"):
        args["unix_socket"] = query["unix_socket"]
    if query.get("ssl_ca"):                     # verify-full과 같은 수준의 검증
        args["ssl"] = {"ca": query["ssl_ca"]}
        args["ssl_verify_cert"] = True
        args["ssl_verify_identity"] = query.get("ssl_verify_identity", "true") != "false"
    return args

class MySQLDialect(PostgresDialect):
    def connect(self, dsn, timeout=5):
        conn = pymysql.connect(**parse_mysql_url(dsn), connect_timeout=timeout,
                               read_timeout=60, write_timeout=60, autocommit=True)
        with conn.cursor() as cursor:           # 값을 잘라 내거나 바꾸지 않도록 엄격 모드
            cursor.execute("SET SESSION sql_mode = 'STRICT_ALL_TABLES,NO_ZERO_DATE,ONLY_FULL_GROUP_BY'")
        return conn
```

클라우드와 로컬 중 어느 쪽을 쓸지는 `qnb/dbbackend.py`가 정합니다.

- `cloud_backend()`는 환경 변수에서 RDS 연결 정보를 만듭니다.
- `select()`는 양쪽에 연결해 보고 `backend_meta`의 `epoch`를 비교해 최신 데이터가 있는 쪽을 고릅니다.

### RDS MySQL 준비와 전환 절차

1. **인스턴스 만들기:** RDS MySQL 8.0.19 이상 또는 Aurora MySQL 3.x를 만들고, 보안 그룹에서 이 호스트의 3306 접근을 허용합니다.
2. **DB와 사용자 만들기:** 마스터 사용자로 [`deploy/rds/init-mysql.sql`](../deploy/rds/init-mysql.sql)을 실행합니다(실행 명령은 파일 머리말에 있습니다).
   - `qnb` 데이터베이스를 `utf8mb4_bin`으로 만듭니다.
   - SSL 필수인 `qnb` 사용자를 만들고, `qnb.*`에만 권한을 줍니다.
3. **설정:** `.env`에 `QNB_PERSISTENCE=mysql`과 `QNB_CLOUD_MYSQL_URL=...`을 넣습니다. `QNB_CLOUD_CATDB_DSN`은 그대로 둡니다.
4. **재시작:** `docker compose up -d --build web`. 첫 시작 때 MySQL이 비어 있으면 앱 데이터를 PostgreSQL에서 MySQL로 자동으로 옮깁니다(`memdb.bootstrap`).
   - 원본은 같은 쪽의 PostgreSQL입니다. 클라우드 PostgreSQL에 연결되면 거기서, 아니면 로컬에서 가져옵니다.
   - 가장 최신 데이터가 있는 클라우드 PostgreSQL에 연결할 수 없으면, 옛 데이터로 옮기지 않고 기다립니다.
   - PostgreSQL은 건드리지 않습니다.
5. **되돌리기:** `QNB_PERSISTENCE=postgres`로 바꾸면 PostgreSQL로 돌아갑니다. 단, MySQL에서 바뀐 내용은 PostgreSQL로 옮겨지지 않습니다.

RDS 없이 MySQL을 쓰려면 `docker compose --profile mysql up -d`로 로컬 `mysql` 컨테이너(8.4)를 함께 띄웁니다. 이 컨테이너는 네트워크 없이 Unix 소켓으로만 접근할 수 있습니다.

## 2. 테이블 구조와 ERD

### 미러 테이블

MySQL에서는 연결한 데이터베이스(`qnb`)에, PostgreSQL에서는 `qnb_store` 스키마에 다음 테이블이 있습니다.

| 테이블 | 내용 |
|---|---|
| `backend_meta` | `id`(=1), `epoch`, `superseded`, `updated_at`: 클라우드와 로컬 중 어느 쪽이 최신인지 기록 |
| `_sqlite_schema` | `name`, `type`, `tbl`, `ord`, `sql`: 메모리 DB의 원래 DDL(테이블, 인덱스, 트리거). 시작할 때 그대로 다시 실행 |
| 앱 테이블 37개 | SQLite 테이블과 같은 이름. 기본 키 `_rowid BIGINT`(SQLite rowid)와 같은 이름의 열 |

SQLite 열 타입은 다음과 같이 바뀝니다.

| SQLite | MySQL | PostgreSQL |
|---|---|---|
| `INTEGER` | `BIGINT` | `BIGINT` |
| `TEXT` | `LONGTEXT` | `TEXT` |
| `REAL` | `DOUBLE` | `DOUBLE PRECISION` |
| `BLOB` / 타입 없음 | `LONGBLOB` | `BYTEA` |
| 그 밖 | `DECIMAL(65,30)` | `NUMERIC` |

- **테이블 옵션 (MySQL):** `ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin`. 이모지까지 저장되고, SQLite처럼 대소문자를 구분해 비교합니다.
- **제약 조건:** 미러에는 기본 키만 있습니다. 외래 키, `UNIQUE`, `CHECK`는 메모리의 SQLite가 검사합니다. 미러로 다시 채울 때 원래 DDL로 되살아납니다.
- **새 열:** 코드가 SQLite에 열을 추가하면, 다음 시작 때 `ensure_mirror`가 미러에도 같은 열을 추가합니다.

### 앱 테이블 (영역별)

`*`는 기본 키입니다.

| 영역 | 테이블과 주요 열 |
|---|---|
| 계정·인증 | `accounts`(id\*, email UNIQUE, password, vm_id, email_verified), `account_profiles`(account_id\*, nickname, tag), `sessions`(token_hash\*, account_id, expires, workspace_owner_id), `account_mfa`, `passkeys`(credential_id\*), `auth_challenges`(token\*), `email_verifications`, `qr_login_sessions`(code\*), `mcp_tokens`(id\*, account_id, token_hash), `account_agent_keys`(account_id\*, provider), `app_secrets`(name\*) |
| 워크스페이스 | `workspace_invites`(id\*, owner_id, invitee_email, status) |
| 채팅 | `chat_categories`(owner_id\*, id\*), `chat_channels`(owner_id\*, id\*, category_id), `chat_messages`(id\*, owner_id, channel_id, account_id, text, attachments), `chat_files`(owner_id\*, id\*), `chat_category_seeds` |
| 일정 | `planner_projects`(id\*, owner_id), `planner_tasks`(id\*, owner_id, project_id, assignee_id, status, position), `planner_events`(id\*, owner_id, project_id, start, end) |
| 증명·Lean | `theorems`(account_id\*, node_id\*, name, content_hash, dependencies), `theorem_statements`(account_id\*, statement_key\*, node_id), `workspace_axioms`(account_id\*, name\*), `lean_archives`(account_id\*, id\*), `lean_archive_statements`, `lean_symbols`(account_id\*, name\*, archive_id\*), `function_verifications`(owner_id\*, path\*, function_key\*, status), `proof_sync_queue`(sequence\*), `proof_sync_offsets`(consumer\*) |
| 에이전트 검토 | `agent_reviews`(id\*, owner, reviewer, state, revision), `review_steps`(task\*, position\*), `review_feedback`(id\*, task), `review_capacity`(owner\*, reviewer\*), `agent_workflows`(id\*, owner_id) |
| 공동 편집 | `staged_docs`(owner_id\*, path\*, doc_id UNIQUE, snapshot, disk_text), `staged_doc_updates`(doc_id\*, seq\*, data), `staged_files`(이전 방식, 시작할 때 비워짐) |

### ERD

`accounts`가 중심입니다. `owner_id`는 워크스페이스 소유자의 계정 ID입니다. 다른 사용자를 초대하면 그 사람도 소유자의 워크스페이스 데이터를 함께 씁니다.

```mermaid
erDiagram
    accounts ||--o| account_profiles : "프로필"
    accounts ||--o{ sessions : "로그인 세션"
    accounts ||--o{ sessions : "workspace_owner_id"
    accounts ||--o| account_mfa : "TOTP"
    accounts ||--o{ passkeys : "패스키"
    accounts ||--o| email_verifications : "메일 인증"
    accounts ||--o{ qr_login_sessions : "QR 로그인"
    accounts ||--o{ mcp_tokens : "MCP 토큰"
    accounts ||--o{ account_agent_keys : "AI 키"
    accounts ||--o{ workspace_invites : "초대(owner)"
    accounts ||--o{ chat_categories : "owner"
    accounts ||--o{ chat_channels : "owner"
    accounts ||--o{ chat_messages : "owner / 작성자"
    accounts ||--o{ chat_files : "owner / 업로더"
    accounts ||--o{ planner_projects : "owner"
    accounts ||--o{ planner_tasks : "owner"
    accounts ||--o{ planner_events : "owner"
    accounts ||--o{ theorems : "증명"
    theorems ||--o{ theorem_statements : "진술 지문"
    accounts ||--o{ workspace_axioms : "공리"
    accounts ||--o{ lean_archives : "Lean 아카이브"
    lean_archives ||--o| lean_archive_statements : "진술"
    lean_archives ||--o{ lean_symbols : "기호"
    accounts ||--o{ function_verifications : "owner / 검증자"
    accounts ||--o{ agent_reviews : "owner / reviewer"
    agent_reviews ||--o{ review_steps : "단계"
    agent_reviews ||--o{ review_feedback : "피드백"
    accounts ||--o{ review_capacity : "owner / reviewer"
    accounts ||--o{ agent_workflows : "owner"
    accounts ||--o{ staged_docs : "owner"
    staged_docs ||--o{ staged_doc_updates : "doc_id (Yjs 업데이트)"

    accounts {
        BIGINT id PK
        LONGTEXT email UK
        LONGTEXT password
        BIGINT vm_id
        BIGINT email_verified
    }
    sessions {
        LONGTEXT token_hash PK
        BIGINT account_id FK
        BIGINT expires
        BIGINT workspace_owner_id FK
    }
    chat_messages {
        BIGINT id PK
        BIGINT owner_id FK
        LONGTEXT channel_id
        BIGINT account_id FK
        LONGTEXT text
    }
    theorems {
        BIGINT account_id PK
        LONGTEXT node_id PK
        LONGTEXT name
        LONGTEXT content_hash
        LONGTEXT dependencies
    }
    staged_docs {
        BIGINT owner_id PK
        LONGTEXT path PK
        LONGTEXT doc_id UK
        LONGTEXT snapshot
        LONGTEXT disk_text
    }
    staged_doc_updates {
        LONGTEXT doc_id PK
        BIGINT seq PK
        LONGTEXT data
    }
```

- **ERD의 기준:** 관계는 메모리 SQLite의 외래 키 기준입니다.
- **기본 키:** 위 표와 ERD의 기본 키는 SQLite에서의 키입니다. RDS 미러에서는 모든 테이블의 기본 키가 `_rowid`이고, 원래 키는 일반 열로 저장됩니다.
- **외래 키가 없는 테이블:** `app_secrets`, `auth_challenges`, `proof_sync_queue`, `proof_sync_offsets`, `staged_doc_updates`는 외래 키가 없습니다. 이 중 `staged_doc_updates`는 `doc_id` 값으로 `staged_docs`를 가리킵니다(ERD에 표시).

## 3. 실제로 쓰는 주요 SQL

### 앱이 메모리 SQLite에 실행하는 SQL

**로그인 세션 확인:** 모든 API 요청마다 실행합니다(`qnb/app.py`의 `session_context`). 쿠키 토큰의 SHA-256 해시로 찾습니다.

```sql
SELECT a.*, COALESCE(ap.nickname, '') AS nickname, COALESCE(ap.tag, '') AS tag, s.workspace_owner_id
FROM accounts a
JOIN sessions s ON a.id = s.account_id
LEFT JOIN account_profiles ap ON ap.account_id = a.id
WHERE s.token_hash = ? AND s.expires > ?;
```

**MCP 토큰 인증:** `qnb/store.py`의 `authenticate_mcp_token`입니다. 토큰마다 계정 하나가 정해지므로, 화면 캡처나 편집기 상태 같은 요청은 이 계정의 IDE 탭으로만 갑니다.

```sql
SELECT a.*, COALESCE(ap.nickname, '') AS nickname, t.id AS token_id
FROM mcp_tokens t
JOIN accounts a ON a.id = t.account_id
LEFT JOIN account_profiles ap ON ap.account_id = a.id
WHERE t.token_hash = ?;
UPDATE mcp_tokens SET last_used_at = unixepoch() WHERE id = ?;
```

**공유 워크스페이스 권한:** `resolve_workspace`입니다. 다른 사람의 워크스페이스는 초대를 수락한 경우에만 쓸 수 있습니다.

```sql
SELECT o.id AS owner_id, o.email AS owner_email, o.vm_id
FROM workspace_invites w JOIN accounts o ON o.id = w.owner_id
WHERE w.owner_id = ? AND w.invitee_email = ? AND w.status = 'accepted';
```

**채팅:** `qnb/channels.py`입니다.

```sql
INSERT INTO chat_messages (owner_id, channel_id, account_id, nickname, tag, text, attachments) VALUES (?, ?, ?, ?, ?, ?, ?);
SELECT id, account_id, nickname, tag, text, attachments, created_at FROM chat_messages
WHERE owner_id = ? AND channel_id = ? [AND id < ?] ORDER BY id DESC LIMIT 100;  -- 이전 기록은 id < ?로 이어서
```

**공동 편집:** `qnb/collab.py`입니다. 편집 하나가 짧은 행 하나이고, 파일 전체를 다시 쓰지 않습니다.

```sql
-- 편집마다: Yjs 업데이트만 추가
INSERT INTO staged_doc_updates (doc_id, seq, data) VALUES (?, ?, ?);
-- 200개 또는 256 KiB마다, 그리고 저장할 때: 스냅샷으로 합치기
BEGIN IMMEDIATE;
UPDATE staged_docs SET snapshot = ?, updated_at = unixepoch() WHERE owner_id = ? AND path = ?;
DELETE FROM staged_doc_updates WHERE doc_id = ?;
COMMIT;
```

### 미러에 실행하는 SQL (MySQL 기준, `qnb/appdb.py`와 `qnb/memdb.py`)

**시작할 때: 미러 테이블 만들기와 열 추가.** 컨테이너 여러 개가 동시에 시작해도 한 번에 하나만 실행하도록 이름 잠금을 겁니다.

```sql
SELECT GET_LOCK('qnb_48105003', 60);
CREATE TABLE IF NOT EXISTS `_sqlite_schema` (name VARCHAR(255) PRIMARY KEY, type VARCHAR(16) NOT NULL,
    tbl VARCHAR(255) NOT NULL, ord INTEGER NOT NULL, `sql` LONGTEXT NOT NULL)
    ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
CREATE TABLE IF NOT EXISTS `accounts` (_rowid BIGINT PRIMARY KEY) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
SELECT column_name FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = %s;
ALTER TABLE `accounts` ADD COLUMN `email` LONGTEXT;          -- 미러에 없는 열만
DELETE FROM `_sqlite_schema`;
INSERT INTO `_sqlite_schema` (name, type, tbl, ord, `sql`) VALUES (%s, %s, %s, %s, %s);
SELECT RELEASE_LOCK('qnb_48105003');
```

**0.5초마다: 바뀐 행 쓰기.** 한 번에 최대 500행을 트랜잭션 하나로 씁니다. 처음 보는 행은 넣고, 있는 행은 갱신합니다.

```sql
START TRANSACTION;
INSERT INTO `chat_messages` (_rowid, `id`, `owner_id`, `channel_id`, `account_id`, `nickname`, `text`, `created_at`, `tag`, `attachments`)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) AS new
ON DUPLICATE KEY UPDATE `id` = new.`id`, `owner_id` = new.`owner_id`, /* …모든 열… */ `attachments` = new.`attachments`;
DELETE FROM `chat_messages` WHERE _rowid IN (%s, %s);        -- 메모리에서 지워진 행
COMMIT;
```

**시작할 때: 메모리 다시 채우기.** 행을 버퍼에 모으지 않는 커서로 1000행씩 읽습니다.

```sql
SELECT name, type, tbl, `sql` FROM `_sqlite_schema` ORDER BY ord;
SELECT _rowid, `id`, `email`, `password`, `vm_id`, `email_verified`, `email_verified_at` FROM `accounts` ORDER BY _rowid;
```

**클라우드와 로컬 중 최신 쪽 기록:** `qnb/dbbackend.py`입니다.

```sql
INSERT INTO `backend_meta` (id, epoch, superseded, updated_at) VALUES (1, %s, %s, CURRENT_TIMESTAMP(6)) AS new
ON DUPLICATE KEY UPDATE epoch = new.epoch, superseded = new.superseded, updated_at = new.updated_at;
SELECT epoch, superseded FROM `backend_meta` WHERE id = 1;
```

PostgreSQL에서는 같은 일을 다음과 같이 합니다.

| MySQL | PostgreSQL |
|---|---|
| `GET_LOCK` | `pg_advisory_xact_lock(n)` |
| `INSERT … AS new ON DUPLICATE KEY UPDATE` | `INSERT … ON CONFLICT (_rowid) DO UPDATE SET c = excluded.c` |
| `DELETE … WHERE _rowid IN (…)` | `DELETE … WHERE _rowid = ANY(%s)` |
| 버퍼 없는 커서 | 서버 측 커서 |
