"""One-line MCP auto-registration for agent CLIs.

The signed-in user asks for a short pairing code in the browser and runs

    curl -fsSL https://<host>/mcp-install.sh | sh -s -- ABCD-EFGH

The script (:func:`install_script`) finds the agent CLIs installed on that machine, shows what it
will do, asks for confirmation, trades the code for a new MCP token (single use, valid
:data:`CODE_TTL` seconds) and registers the server with each CLI through that CLI's own official
``mcp add`` command. The token never appears in the command line the user pastes, so it does not
end up in shell history, and nothing is written behind any tool's back: each CLI manages its own
configuration. The one exception is Codex: ``codex mcp add`` can only point at an environment
variable for the token, and an agent started from an IDE, a desktop app or a fresh shell often does
not have that variable, in which case Codex silently connects without credentials. So after
``codex mcp add`` the script adds the documented ``http_headers`` table for that server to Codex's
``config.toml`` (and ``codex mcp remove`` deletes it again).
"""

import re
import secrets
import threading
import time

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I: easy to read aloud and retype
CODE_LENGTH = 8
CODE_TTL = 600.0
MAX_PENDING_PER_ACCOUNT = 5
FAILURE_WINDOW = 600.0
MAX_FAILURES_PER_CLIENT = 10
MAX_FAILURES_GLOBAL = 300
HOST_LABEL = re.compile(r"[^A-Za-z0-9._ -]")
SAFE_ORIGIN = re.compile(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?$")


class PairingError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def normalize(code):
    return re.sub(r"[\s-]", "", code or "").upper() if isinstance(code, str) else ""


def display(code):
    return f"{code[:4]}-{code[4:]}"


class PairingStore:
    def __init__(self, ttl=CODE_TTL):
        self.ttl = ttl
        self._lock = threading.Lock()
        self._codes = {}
        self._failures = {}  # client key -> [timestamps]

    def _expire(self, now):
        for code in [c for c, e in self._codes.items() if now - e["issued"] > self.ttl]:
            self._codes.pop(code, None)
        for key in list(self._failures):
            self._failures[key] = [t for t in self._failures[key] if now - t < FAILURE_WINDOW]
            if not self._failures[key]:
                self._failures.pop(key)

    def issue(self, account_id, workspace_owner_id):
        now = time.monotonic()
        with self._lock:
            self._expire(now)
            mine = sorted((e["issued"], c) for c, e in self._codes.items() if e["account_id"] == account_id)
            for _, code in mine[:max(0, len(mine) - MAX_PENDING_PER_ACCOUNT + 1)]:
                self._codes.pop(code, None)
            code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
            self._codes[code] = {"account_id": account_id, "workspace_owner_id": workspace_owner_id, "issued": now}
        return {"code": display(code), "expiresIn": int(self.ttl)}

    def redeem(self, code, client_key):
        """Consume a code; returns its entry. Failed attempts are rate limited per client and overall."""
        now = time.monotonic()
        code = normalize(code)
        with self._lock:
            self._expire(now)
            total = sum(len(v) for v in self._failures.values())
            if len(self._failures.get(client_key, ())) >= MAX_FAILURES_PER_CLIENT or total >= MAX_FAILURES_GLOBAL:
                raise PairingError("잘못된 코드를 너무 많이 입력했습니다. 10분 뒤에 다시 시도하세요.", 429)
            entry = self._codes.pop(code, None) if len(code) == CODE_LENGTH else None
            if entry is None:
                self._failures.setdefault(client_key, []).append(now)
                raise PairingError("유효하지 않거나 만료된 등록 코드입니다. 브라우저에서 새 코드를 받으세요.", 404)
        return entry

    def reset_for_tests(self):
        with self._lock:
            self._codes.clear()
            self._failures.clear()


pairings = PairingStore()


def host_label(value):
    cleaned = HOST_LABEL.sub("", value if isinstance(value, str) else "").strip()[:32]
    return f"터미널 자동 등록 · {cleaned}" if cleaned else "터미널 자동 등록"


def install_script(origin):
    if not SAFE_ORIGIN.match(origin or ""):
        raise PairingError("서버 주소를 확인할 수 없습니다.", 400)
    return INSTALL_SCRIPT.replace("__QNB_ORIGIN__", origin)


INSTALL_SCRIPT = r"""#!/bin/sh
# QNB MCP auto-registration
#
#   curl -fsSL __QNB_ORIGIN__/mcp-install.sh | sh -s -- <pairing code> [--yes] [--name qnb]
#
# Registers the QNB MCP server (__QNB_ORIGIN__/mcp) with the agent CLIs installed on this machine,
# using only each CLI's own documented command:
#   Claude Code : claude mcp add --transport http --scope user ...
#   Codex CLI   : codex mcp add <name> --url ..., then [mcp_servers.<name>.http_headers] in config.toml
#   Gemini CLI  : gemini mcp add --scope user --transport http ...
#   VS Code     : code --add-mcp '{...}'
# It lists what it will do and asks before changing anything. The pairing code from the browser is
# single use and expires after 10 minutes; it is exchanged for a new MCP token that you can revoke
# at any time in QNB (account → MCP).
set -eu

ORIGIN="__QNB_ORIGIN__"
NAME="qnb"
CODE=""
YES=0
while [ $# -gt 0 ]; do
  case "$1" in
    -y|--yes) YES=1 ;;
    --name) shift; NAME="${1:-qnb}" ;;
    -h|--help) printf '사용법: curl -fsSL %s/mcp-install.sh | sh -s -- <등록 코드> [--yes] [--name qnb]\n' "$ORIGIN"; exit 0 ;;
    *) CODE="$1" ;;
  esac
  shift
done

say() { printf '%s\n' "$*"; }
fail() { printf 'QNB: %s\n' "$*" >&2; exit 1; }
has() { command -v "$1" >/dev/null 2>&1; }

case "$NAME" in *[!A-Za-z0-9_-]*|"") fail "서버 이름은 영문, 숫자, -, _ 만 쓸 수 있습니다." ;; esac
[ -n "$CODE" ] || fail "등록 코드가 필요합니다. QNB 계정 → MCP → '터미널 한 줄로 등록'에서 명령을 복사하세요."
has curl || fail "curl이 필요합니다."

CODEX_CONFIG="${CODEX_HOME:-$HOME/.codex}/config.toml"

# `codex mcp add` only knows --bearer-token-env-var, which fails silently whenever Codex is started
# without that variable. Add the documented static header table for the server instead.
codex_header() {
  [ -f "$CODEX_CONFIG" ] && grep -q "^\[mcp_servers\.$1\]" "$CODEX_CONFIG" || return 1
  grep -q "^\[mcp_servers\.$1\.http_headers\]" "$CODEX_CONFIG" && return 1
  chmod 600 "$CODEX_CONFIG"
  printf '\n[mcp_servers.%s.http_headers]\nAuthorization = "Bearer %s"\n' "$1" "$2" >> "$CODEX_CONFIG"
  codex mcp get "$1" 2>/dev/null | grep -q "http_headers: Authorization=" || return 1
}

TARGETS=""
has claude && TARGETS="$TARGETS claude"
has codex && TARGETS="$TARGETS codex"
if has gemini && gemini mcp add --help 2>&1 | grep -q -- "--header"; then TARGETS="$TARGETS gemini"; fi
if has code && code --help 2>&1 | grep -q -- "--add-mcp"; then TARGETS="$TARGETS vscode"; fi

if [ -z "$TARGETS" ]; then
  say "등록할 수 있는 에이전트 CLI를 찾지 못했습니다 (claude, codex, gemini, code)."
  say "직접 등록하려면 QNB에서 MCP 토큰을 발급받아 다음 주소를 쓰세요: $ORIGIN/mcp"
  exit 1
fi

say "QNB MCP 서버 '$NAME' ($ORIGIN/mcp)를 다음 도구에 등록합니다:"
for t in $TARGETS; do
  case "$t" in
    claude) say "  - Claude Code (사용자 범위, 같은 이름의 기존 등록은 교체)" ;;
    codex) say "  - Codex CLI (토큰은 ${CODEX_CONFIG}의 http_headers에 저장, 파일 권한 600)" ;;
    gemini) say "  - Gemini CLI (사용자 범위)" ;;
    vscode) say "  - VS Code (사용자 MCP 설정)" ;;
  esac
done

if [ "$YES" -ne 1 ]; then
  if [ -r /dev/tty ]; then
    printf '계속할까요? [y/N] '
    read -r answer </dev/tty || answer=""
  else
    answer=""
  fi
  case "$answer" in y|Y|yes|YES) ;; *) say "취소했습니다. 코드는 사용되지 않았습니다."; exit 1 ;; esac
fi

HOST_NAME=$(hostname 2>/dev/null | tr -cd 'A-Za-z0-9._-' | cut -c1-32)
RESPONSE=$(curl -fsS -X POST -H "Content-Type: application/json" \
  -d "{\"code\":\"$(printf '%s' "$CODE" | tr -cd 'A-Za-z0-9-')\",\"host\":\"$HOST_NAME\"}" \
  "$ORIGIN/api/mcp-pairing/redeem") || fail "코드를 확인하지 못했습니다. 코드가 만료됐거나 이미 쓰였다면 브라우저에서 새 코드를 받으세요."
TOKEN=$(printf '%s' "$RESPONSE" | sed -n 's/.*"token": *"\(qnb_mcp_[A-Za-z0-9_-]*\)".*/\1/p')
[ -n "$TOKEN" ] || fail "서버 응답에서 토큰을 찾지 못했습니다."
URL="$ORIGIN/mcp"
OK=""
FAILED=""

for t in $TARGETS; do
  case "$t" in
    claude)
      claude mcp remove "$NAME" --scope user >/dev/null 2>&1 || true
      if claude mcp add --transport http --scope user "$NAME" "$URL" --header "Authorization: Bearer $TOKEN" >/dev/null; then
        OK="$OK Claude-Code"; else FAILED="$FAILED Claude-Code"; fi ;;
    codex)
      codex mcp remove "$NAME" >/dev/null 2>&1 || true
      if codex mcp add "$NAME" --url "$URL" >/dev/null 2>&1 && codex_header "$NAME" "$TOKEN"; then
        OK="$OK Codex"
      else
        codex mcp remove "$NAME" >/dev/null 2>&1 || true
        FAILED="$FAILED Codex"
      fi ;;
    gemini)
      gemini mcp remove "$NAME" >/dev/null 2>&1 || true
      if gemini mcp add --scope user --transport http --header "Authorization: Bearer $TOKEN" "$NAME" "$URL" >/dev/null; then
        OK="$OK Gemini-CLI"; else FAILED="$FAILED Gemini-CLI"; fi ;;
    vscode)
      if code --add-mcp "{\"name\":\"$NAME\",\"type\":\"http\",\"url\":\"$URL\",\"headers\":{\"Authorization\":\"Bearer $TOKEN\"}}" >/dev/null; then
        OK="$OK VS-Code"; else FAILED="$FAILED VS-Code"; fi ;;
  esac
done

say ""
[ -n "$OK" ] && say "등록 완료:$OK"
[ -n "$FAILED" ] && say "등록 실패:$FAILED (위 오류를 확인하세요)"
say "토큰 관리: $ORIGIN 의 계정 → MCP (이 기기용 토큰을 언제든 삭제할 수 있습니다)"
[ -z "$FAILED" ]
"""
