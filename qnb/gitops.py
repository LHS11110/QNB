"""Source control for the IDE's Git panel: status, staging, commits, history and sync.

Every operation is one bash program run in the workspace VM (``runtime.vm``). User input never becomes
shell syntax: paths, messages and refs are passed through :func:`shlex.quote`, paths are validated
with :func:`runtime.path` and given to git after ``--``. Each command's output comes back base64
encoded and capped, because the VM returns at most 64 KiB of output per program.

Commands run with the acting user's terminal HOME (``/var/tmp/qnb-home-u<id>``), so commits carry the
same name/e-mail as commits made in that user's terminal, and credentials configured there are used
for push/pull. Read-only commands disable hooks and fsmonitor so that looking at a repository never
runs programs it contains; commit/pull/push behave as they would in the terminal.
"""

import base64
import posixpath
import re
from shlex import quote

from . import runtime
from .runtime import RequestError

WORKSPACE = "/workspace"
OUTPUT_LIMIT = 44000  # raw bytes per section; base64 makes it ~59 KiB, under the VM's 64 KiB
MAX_PATHS = 500
MAX_MESSAGE = 8000
LOG_LIMIT = 100
SECTION = re.compile(r"@@([a-z_]+) (\d+) ([A-Za-z0-9+/=]*)@@")
SHA = re.compile(r"^[0-9a-f]{7,64}$")
BRANCH = re.compile(r"^(?![-/.])(?!.*(?:\.\.|//|@\{|\.lock$|/$|\.$))[A-Za-z0-9._/-]{1,200}$")

READ = ("git -c core.fsmonitor=false -c core.untrackedCache=false -c core.hooksPath=/dev/null "
        "-c safe.directory='*' -c core.quotepath=false --no-optional-locks")
WRITE = "git -c safe.directory='*' -c core.quotepath=false"

PRELUDE = r"""
export GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=/bin/false SSH_ASKPASS=/bin/false GIT_EDITOR=true LC_ALL=C.UTF-8
export GIT_SSH_COMMAND='ssh -o BatchMode=yes -o ConnectTimeout=15'
section() { local name=$1 limit=$2 data rc; shift 2
  data=$("$@" 2>&1 | head -c "$limit" | base64 -w0; exit "${PIPESTATUS[0]}"); rc=$?
  printf '@@%s %s %s@@\n' "$name" "$rc" "$data"; }
"""


def identity(actor_id, name, email):
    """Terminal HOME and git identity for one QNB user (shared with the IDE terminal)."""
    clean = re.sub(r"[\x00-\x1f\x7f$`\"'\\/]", "", name or "").strip()
    clean = re.sub(r"\s+", "_", clean)[:40] or f"user{int(actor_id)}"
    return f"/var/tmp/qnb-home-u{int(actor_id)}", clean, email or f"user{int(actor_id)}@qnb.local"


def _user_env(actor):
    home, name, email = identity(actor["id"], actor.get("name"), actor.get("email"))
    return (
        f"mkdir -p {home} && chmod 700 {home} && export HOME={home} XDG_CONFIG_HOME={home}/.config\n"
        f"{{ git config --global user.name >/dev/null 2>&1 || git config --global user.name {quote(name)}; }}\n"
        f"{{ git config --global user.email >/dev/null 2>&1 || git config --global user.email {quote(email)}; }}\n"
    )


def _repo_dir(repo):
    repo = runtime.path(repo if isinstance(repo, str) else "")
    return repo, WORKSPACE + ("" if repo == "/" else repo)


def _rel_paths(repo, paths):
    """Workspace paths inside ``repo`` → paths relative to the repository root."""
    if not isinstance(paths, list) or not paths or len(paths) > MAX_PATHS:
        raise RequestError("파일을 1개 이상 선택하세요.")
    out = []
    for item in paths:
        path = runtime.path(item)
        if repo == "/":
            rel = path[1:]
        elif path.startswith(repo + "/"):
            rel = path[len(repo) + 1:]
        else:
            raise RequestError("선택한 파일이 이 저장소에 속하지 않습니다.")
        if not rel or rel == ".git" or rel.startswith(".git/"):
            raise RequestError("저장소 내부 파일은 선택할 수 없습니다.")
        out.append(rel)
    return out


def _run(vm_id, script):
    result = runtime.vm(vm_id, {"language": "bash", "code": PRELUDE + script})
    if "exitCode" not in result:
        raise RequestError("VM에서 Git 작업을 실행할 수 없습니다. 실행 중인 프로그램이 끝난 뒤 다시 시도하세요.", 503)
    if result.get("timedOut"):
        raise RequestError("Git 작업 시간이 초과되었습니다.", 504)
    output = result.get("output", "")
    if "@@norepo@@" in output:
        raise RequestError("Git 저장소를 찾을 수 없습니다. 저장소를 다시 선택하세요.", 404)
    sections = {}
    for name, rc, data in SECTION.findall(output):
        try:
            text = base64.b64decode(data).decode("utf-8", "replace")
        except ValueError:
            text = ""
        sections[name] = (int(rc), text)
    return sections


def _enter(repo_dir):
    return (f"cd -- {quote(repo_dir)} 2>/dev/null && {READ} rev-parse --git-dir >/dev/null 2>&1 "
            "|| { echo '@@norepo@@'; exit 0; }\n")


def _check(sections, name, message):
    rc, text = sections.get(name, (1, ""))
    if rc != 0:
        detail = text.strip().splitlines()[-3:] if text.strip() else []
        raise RequestError(message + (": " + " / ".join(detail) if detail else ""), 409)
    return text


# ---------------------------------------------------------------- repositories

def repositories(vm_id):
    """Repositories under /workspace (the root and nested clones), at most 50."""
    script = (
        f"section repos {OUTPUT_LIMIT} sh -c "
        + quote(f"find {WORKSPACE} -maxdepth 5 \\( -name node_modules -o -name .venv -o -name __pycache__ "
                "-o -name .cache -o -name .npm-global \\) -prune -o -name .git -print 2>/dev/null | head -n 50")
        + "\n"
    )
    _, text = _run(vm_id, script).get("repos", (0, ""))
    repos = []
    for line in text.splitlines():
        if not line.endswith("/.git"):
            continue
        root = line[:-len("/.git")]
        if root == WORKSPACE:
            repos.append("/")
        elif root.startswith(WORKSPACE + "/"):
            repos.append(root[len(WORKSPACE):])
    return {"repos": sorted(set(repos), key=lambda p: (p != "/", p))}


# ---------------------------------------------------------------- status

def status(vm_id, repo):
    repo, repo_dir = _repo_dir(repo)
    script = _enter(repo_dir) + "\n".join((
        f"section status {OUTPUT_LIMIT} {READ} status --porcelain=v1 -z -b --untracked-files=all",
        f"section head 4000 {READ} log -1 --format=%H%x00%h%x00%s",
        f"section stash 100 sh -c {quote(READ + ' stash list | wc -l')}",
        f"section merging 10 sh -c {quote('test -f \"$(' + READ + ' rev-parse --git-path MERGE_HEAD)\" && echo 1')}",
    )) + "\n"
    sections = _run(vm_id, script)
    rc, raw = sections.get("status", (1, ""))
    if rc != 0:
        raise RequestError("Git 상태를 읽지 못했습니다: " + raw.strip()[:300], 409)
    parsed = parse_status(raw, repo)
    head_rc, head = sections.get("head", (1, ""))
    parts = head.strip().split("\0") if head_rc == 0 else []
    parsed["head"] = {"sha": parts[0], "short": parts[1], "subject": parts[2]} if len(parts) == 3 else None
    stash = sections.get("stash", (1, "0"))[1].strip()
    parsed["stashes"] = int(stash) if stash.isdigit() else 0
    parsed["merging"] = sections.get("merging", (1, ""))[1].strip() == "1"
    parsed["truncated"] = len(raw.encode()) >= OUTPUT_LIMIT
    return parsed


def parse_status(raw, repo):
    """``git status --porcelain=v1 -z -b`` → branch info and staged / changed / untracked / conflict lists."""
    records = raw.split("\0")
    if len(raw.encode()) >= OUTPUT_LIMIT and records:
        records = records[:-1]  # the last record may have been cut mid-way
    branch, upstream, ahead, behind, detached = "", "", 0, 0, False
    staged, changed, untracked, conflicts = [], [], [], []
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue
        if record.startswith("## "):
            branch, upstream, ahead, behind, detached = _branch(record[3:])
            continue
        if len(record) < 4 or record[2] != " ":
            continue
        x, y, rel = record[0], record[1], record[3:]
        original = None
        if x in "RC":
            original = records[index] if index < len(records) else None
            index += 1
        entry = {"path": _ws_path(repo, rel), "rel": rel}
        if original:
            entry["from"] = original
        if x == "?" and y == "?":
            untracked.append(entry | {"code": "?"})
        elif x == "!" and y == "!":
            continue
        elif "U" in (x, y) or (x, y) in (("A", "A"), ("D", "D")):
            conflicts.append(entry | {"code": x + y})
        else:
            if x != " ":
                staged.append(entry | {"code": x})
            if y != " ":
                changed.append(entry | {"code": y})
    return {
        "repo": repo, "branch": branch, "upstream": upstream, "ahead": ahead, "behind": behind,
        "detached": detached, "staged": staged, "changed": changed, "untracked": untracked,
        "conflicts": conflicts,
    }


def _ws_path(repo, rel):
    joined = posixpath.normpath(posixpath.join(repo, rel.rstrip("/")))
    return joined if joined.startswith("/") else "/" + joined


def _branch(header):
    ahead = behind = 0
    if " [" in header and header.endswith("]"):
        header, _, info = header.partition(" [")
        for part in info[:-1].split(", "):
            word, _, number = part.partition(" ")
            if word == "ahead" and number.isdigit():
                ahead = int(number)
            elif word == "behind" and number.isdigit():
                behind = int(number)
    if header.startswith("No commits yet on "):
        return header[len("No commits yet on "):], "", 0, 0, False
    if header.startswith("HEAD (no branch)"):
        return "HEAD", "", 0, 0, True
    local, _, upstream = header.partition("...")
    return local, upstream, ahead, behind, False


# ---------------------------------------------------------------- index & working tree

def stage(vm_id, repo, paths=None):
    repo, repo_dir = _repo_dir(repo)
    target = " ".join(quote(p) for p in _rel_paths(repo, paths)) if paths is not None else ":/"
    sections = _run(vm_id, _enter(repo_dir) + f"section run 8000 {WRITE} add -A -- {target}\n")
    _check(sections, "run", "스테이징하지 못했습니다")
    return status(vm_id, repo)


def unstage(vm_id, repo, paths=None):
    repo, repo_dir = _repo_dir(repo)
    target = " ".join(quote(p) for p in _rel_paths(repo, paths)) if paths is not None else ":/"
    script = _enter(repo_dir) + (
        f"if {READ} rev-parse --verify -q HEAD >/dev/null; then "
        f"section run 8000 {WRITE} restore --staged -- {target}; "
        f"else section run 8000 {WRITE} rm -r -q --cached -- {target}; fi\n"
    )
    _check(_run(vm_id, script), "run", "스테이징을 취소하지 못했습니다")
    return status(vm_id, repo)


def discard(vm_id, repo, paths, untracked=False):
    """Throw away working-tree changes: tracked files go back to the index, untracked ones are deleted."""
    repo, repo_dir = _repo_dir(repo)
    target = " ".join(quote(p) for p in _rel_paths(repo, paths))
    command = f"{WRITE} clean -f -d -q -- {target}" if untracked else f"{WRITE} restore --worktree -- {target}"
    _check(_run(vm_id, _enter(repo_dir) + f"section run 8000 {command}\n"), "run", "변경 사항을 되돌리지 못했습니다")
    return status(vm_id, repo)


def diff(vm_id, repo, path, staged=False, untracked=False):
    repo, repo_dir = _repo_dir(repo)
    rel = quote(_rel_paths(repo, [path])[0])
    if untracked:
        command = f"{READ} diff --no-index --no-color --no-ext-diff -- /dev/null {rel}"
    else:
        command = f"{READ} diff --no-color --no-ext-diff {'--cached ' if staged else ''}-- {rel}"
    rc, text = _run(vm_id, _enter(repo_dir) + f"section diff {OUTPUT_LIMIT} {command}\n").get("diff", (2, ""))
    if rc not in (0, 1):  # --no-index exits 1 when the files differ
        raise RequestError("변경 내용을 읽지 못했습니다: " + text.strip()[:300], 409)
    return {"path": runtime.path(path), "staged": bool(staged), "diff": text,
            "truncated": len(text.encode()) >= OUTPUT_LIMIT}


# ---------------------------------------------------------------- commits

def commit(vm_id, repo, actor, message, amend=False, stage_all=False):
    repo, repo_dir = _repo_dir(repo)
    if not isinstance(message, str) or not message.strip():
        if not amend:
            raise RequestError("커밋 메시지를 입력하세요.")
        message = None
    elif len(message) > MAX_MESSAGE or "\0" in message:
        raise RequestError(f"커밋 메시지는 {MAX_MESSAGE}자까지 쓸 수 있습니다.")
    args = ["commit", "--cleanup=strip"]
    if amend:
        args.append("--amend")
    args += ["-m", message] if message is not None else ["--no-edit"]
    script = _enter(repo_dir) + _user_env(actor)
    if stage_all:
        script += f"section add 8000 {WRITE} add -A -- :/\n"
    script += f"section run 8000 {WRITE} {' '.join(quote(a) for a in args)}\n"
    sections = _run(vm_id, script)
    if stage_all:
        _check(sections, "add", "변경 사항을 스테이징하지 못했습니다")
    rc, text = sections.get("run", (1, ""))
    if rc != 0:
        if "nothing to commit" in text or "no changes added to commit" in text:
            raise RequestError("커밋할 변경 사항이 없습니다. 먼저 파일을 스테이징하세요.", 409)
        _check(sections, "run", "커밋하지 못했습니다")
    result = status(vm_id, repo)
    result["committed"] = text.strip().splitlines()[0] if text.strip() else ""
    return result


def log(vm_id, repo, skip=0, limit=50):
    repo, repo_dir = _repo_dir(repo)
    skip = skip if type(skip) is int and 0 <= skip <= 1_000_000 else 0
    limit = limit if type(limit) is int and 1 <= limit <= LOG_LIMIT else 50
    fmt = "%H%x1f%h%x1f%an%x1f%ae%x1f%at%x1f%D%x1f%s%x1e"
    command = f"{READ} log --no-color --skip={skip} -n {limit} --format={quote(fmt)}"
    script = _enter(repo_dir) + (
        f"if {READ} rev-parse --verify -q HEAD >/dev/null; then section log {OUTPUT_LIMIT} {command}; "
        "else printf '@@log 0 @@\\n'; fi\n"
    )
    _, text = _run(vm_id, script).get("log", (0, ""))
    commits = []
    for record in text.split("\x1e"):
        fields = record.strip("\n").split("\x1f")
        if len(fields) != 7:
            continue
        sha, short, author, email, at, refs, subject = fields
        commits.append({"sha": sha, "short": short, "author": author, "email": email,
                        "time": int(at) if at.isdigit() else 0, "refs": [r for r in refs.split(", ") if r],
                        "subject": subject})
    return {"repo": repo, "commits": commits, "more": len(commits) == limit}


def show(vm_id, repo, sha):
    repo, repo_dir = _repo_dir(repo)
    if not isinstance(sha, str) or not SHA.match(sha):
        raise RequestError("올바른 커밋 ID가 아닙니다.")
    fmt = "%H%x1f%an%x1f%ae%x1f%at%x1f%B"
    script = _enter(repo_dir) + "\n".join((
        f"section meta 9000 {READ} show -s --no-color --format={quote(fmt)} {sha} --",
        f"section files 12000 {READ} show --no-color --format= --name-status -M {sha} --",
        f"section patch 22000 {READ} show --no-color --no-ext-diff --format= --stat --patch -M {sha} --",
    )) + "\n"
    sections = _run(vm_id, script)
    meta = _check(sections, "meta", "커밋을 찾을 수 없습니다").split("\x1f", 4)
    if len(meta) != 5:
        raise RequestError("커밋 정보를 읽지 못했습니다.", 409)
    files = []
    for line in sections.get("files", (0, ""))[1].splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            files.append({"code": parts[0][:1], "path": _ws_path(repo, parts[-1]), "rel": parts[-1]})
    patch = sections.get("patch", (0, ""))[1]
    return {"sha": meta[0], "author": meta[1], "email": meta[2], "time": int(meta[3]) if meta[3].isdigit() else 0,
            "message": meta[4].strip(), "files": files, "patch": patch, "truncated": len(patch.encode()) >= 22000}


# ---------------------------------------------------------------- branches, init and sync

def branches(vm_id, repo):
    repo, repo_dir = _repo_dir(repo)
    fmt = "%(HEAD)%(refname:short)"
    script = _enter(repo_dir) + f"section run 12000 {READ} branch --no-color --format={quote(fmt)}\n"
    text = _check(_run(vm_id, script), "run", "브랜치 목록을 읽지 못했습니다")
    names, current = [], None
    for line in text.splitlines():
        name = line[1:].strip()
        if not name or name.startswith("("):
            continue
        names.append(name)
        if line.startswith("*"):
            current = name
    return {"branches": names, "current": current}


def checkout(vm_id, repo, branch, create=False):
    repo, repo_dir = _repo_dir(repo)
    if not isinstance(branch, str) or not BRANCH.match(branch):
        raise RequestError("브랜치 이름은 영문, 숫자, . _ - / 만 쓸 수 있습니다.")
    args = ["switch", "-c", branch] if create else ["switch", branch]
    command = f"{WRITE} {' '.join(quote(a) for a in args)}"
    _check(_run(vm_id, _enter(repo_dir) + f"section run 8000 {command}\n"), "run",
           "브랜치를 바꾸지 못했습니다 (커밋하지 않은 변경이 충돌하는지 확인하세요)")
    return status(vm_id, repo)


def init(vm_id, path):
    folder = runtime.path(path)
    target = WORKSPACE + ("" if folder == "/" else folder)
    script = (f"cd -- {quote(target)} 2>/dev/null || {{ echo '@@norepo@@'; exit 0; }}\n"
              f"section run 4000 {WRITE} init -q\n")
    _check(_run(vm_id, script), "run", "저장소를 만들지 못했습니다")
    return status(vm_id, folder)


def sync(vm_id, repo, actor, operation):
    """fetch / pull (fast-forward only) / push with the user's terminal credentials; never prompts."""
    repo, repo_dir = _repo_dir(repo)
    commands = {
        "fetch": f"{WRITE} fetch --prune",
        "pull": f"{WRITE} pull --ff-only",
        "push": f"{WRITE} push",
    }
    if operation not in commands:
        raise RequestError("지원하지 않는 동기화 작업입니다.")
    script = _enter(repo_dir) + _user_env(actor) + f"section run 8000 timeout 90 {commands[operation]}\n"
    if operation == "push":
        # a branch without upstream gets one on its first push, like VS Code's "Publish Branch"
        script = _enter(repo_dir) + _user_env(actor) + (
            f"if {READ} rev-parse --abbrev-ref --symbolic-full-name '@{{u}}' >/dev/null 2>&1; then "
            f"section run 8000 timeout 90 {WRITE} push; else "
            f"section run 8000 timeout 90 {WRITE} push -u origin HEAD; fi\n"
        )
    labels = {"fetch": "가져오기", "pull": "끌어오기", "push": "푸시"}
    text = _check(_run(vm_id, script), "run", labels[operation] + "에 실패했습니다 (원격 저장소 인증은 터미널에서 설정하세요)")
    result = status(vm_id, repo)
    result["output"] = text.strip()[-2000:]
    return result
