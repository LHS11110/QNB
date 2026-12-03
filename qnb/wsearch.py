"""Workspace search for the IDE's left panel: file names (``find``) and file contents (``grep``).

Runs in the workspace VM like every other file operation. The query only ever reaches the shell as a
:func:`shlex.quote`-d argument (after ``-e`` / as a ``find`` pattern), and output is capped because the
VM returns at most 64 KiB per program. Searches the files on the VM disk: unsaved edits that are still
staged in the collaboration buffer are not included.
"""

import base64
import re
from shlex import quote

from . import runtime
from .runtime import RequestError

WORKSPACE = "/workspace"
OUTPUT_LIMIT = 44000
MAX_QUERY = 200
MAX_FILE_RESULTS = 300
MAX_LINE_RESULTS = 600
PER_FILE = 50
LINE_CHARS = 400
SKIP_DIRS = (".git", ".python", ".local", ".cache", ".npm-global", ".qnb-e2e", "node_modules", ".venv",
             "venv", "__pycache__", ".mypy_cache", ".pytest_cache", ".ipynb_checkpoints")
INCLUDE = re.compile(r"^[A-Za-z0-9*?._-]{1,40}$")
MARK = re.compile(r"@@out (\d+) ([A-Za-z0-9+/=]*)@@")


def _query(value):
    if not isinstance(value, str) or not value.strip():
        raise RequestError("검색어를 입력하세요.")
    if len(value) > MAX_QUERY or "\0" in value or "\n" in value:
        raise RequestError(f"검색어는 한 줄, {MAX_QUERY}자까지 쓸 수 있습니다.")
    return value


def _includes(value):
    if value in (None, ""):
        return []
    if not isinstance(value, str):
        raise RequestError("파일 필터가 올바르지 않습니다.")
    items = [item.strip() for item in value.split(",") if item.strip()]
    if len(items) > 8 or not all(INCLUDE.match(item) for item in items):
        raise RequestError("파일 필터는 *.py, *.lean 처럼 쉼표로 구분해 8개까지 쓸 수 있습니다.")
    return items


def _scope(folder):
    folder = runtime.path(folder if isinstance(folder, str) else "/")
    return folder, WORKSPACE + ("" if folder == "/" else folder)


def _run(vm_id, command):
    script = (f"data=$({command} 2>/dev/null | head -c {OUTPUT_LIMIT} | base64 -w0; exit \"${{PIPESTATUS[0]}}\"); "
              "printf '@@out %s %s@@\\n' \"$?\" \"$data\"\n")
    result = runtime.vm(vm_id, {"language": "bash", "code": script})
    if "exitCode" not in result:
        raise RequestError("VM에서 검색할 수 없습니다. 실행 중인 프로그램이 끝난 뒤 다시 시도하세요.", 503)
    if result.get("timedOut"):
        raise RequestError("검색 시간이 초과되었습니다. 범위를 좁혀 보세요.", 504)
    match = MARK.search(result.get("output", ""))
    if not match:
        raise RequestError("검색 결과를 읽지 못했습니다.", 502)
    raw = base64.b64decode(match.group(2))
    return int(match.group(1)), raw.decode("utf-8", "replace"), len(raw) >= OUTPUT_LIMIT


def _to_ws(path):
    if path == WORKSPACE:
        return "/"
    return path[len(WORKSPACE):] if path.startswith(WORKSPACE + "/") else None


def _glob_literal(text):
    return re.sub(r"([*?\[\]\\])", r"\\\1", text)


def find_files(vm_id, query, folder="/"):
    """Files whose name (or, when the query has a '/', path) contains ``query``, case-insensitively."""
    query = _query(query).strip()
    folder, root = _scope(folder)
    prune = " -o ".join(f"-name {quote(name)}" for name in SKIP_DIRS)
    test = "-ipath" if "/" in query else "-iname"
    pattern = quote("*" + _glob_literal(query) + "*")
    command = (f"timeout 20 find {quote(root)} \\( {prune} \\) -prune -o -type f {test} {pattern} -print "
               f"| head -n {MAX_FILE_RESULTS + 1}")
    _, text, _ = _run(vm_id, command)
    paths = [p for p in (_to_ws(line) for line in text.splitlines()) if p]
    lowered = query.lower()
    # exact name first, then names starting with the query, then shorter paths
    paths.sort(key=lambda p: (p.rsplit("/", 1)[-1].lower() != lowered,
                              not p.rsplit("/", 1)[-1].lower().startswith(lowered), len(p), p))
    more = len(paths) > MAX_FILE_RESULTS
    return {"mode": "files", "query": query, "folder": folder, "files": paths[:MAX_FILE_RESULTS], "more": more}


def grep(vm_id, query, folder="/", *, regex=False, case=False, word=False, include=None):
    """Lines containing ``query`` (fixed string unless ``regex``), grouped by file."""
    query = _query(query)
    folder, root = _scope(folder)
    flags = ["-rnIH", "-Z", "--color=never", f"-m{PER_FILE}", "-E" if regex else "-F"]
    if not case:
        flags.append("-i")
    if word:
        flags.append("-w")
    flags += [f"--exclude-dir={name}" for name in SKIP_DIRS]
    flags += [f"--include={item}" for item in _includes(include)]
    command = (f"timeout 25 grep {' '.join(quote(f) for f in flags)} -e {quote(query)} -- {quote(root)} "
               f"| head -n {MAX_LINE_RESULTS + 1} | cut -c1-{LINE_CHARS + 300}")
    rc, text, truncated = _run(vm_id, command)
    if rc == 2 and not text:
        raise RequestError("정규식이 올바르지 않거나 검색할 수 없는 폴더입니다." if regex else "검색할 수 없는 폴더입니다.")
    matcher = _matcher(query, regex, case, word)
    files, order, total = {}, [], 0
    lines = text.split("\n")
    if truncated and lines:
        lines = lines[:-1]
    for line in lines:
        name, sep, rest = line.partition("\0")
        number, sep2, content = rest.partition(":")
        if not sep or not sep2 or not number.isdigit():
            continue
        path = _to_ws(name)
        if not path:
            continue
        total += 1
        if total > MAX_LINE_RESULTS:
            break
        if path not in files:
            files[path] = []
            order.append(path)
        col, length = matcher(content)
        files[path].append({"line": int(number), "col": col, "length": length, "text": content[:LINE_CHARS]})
    return {
        "mode": "content", "query": query, "folder": folder,
        "results": [{"path": path, "matches": files[path]} for path in order],
        "matchCount": min(total, MAX_LINE_RESULTS), "more": truncated or total > MAX_LINE_RESULTS,
    }


def _utf16(text):
    return len(text.encode("utf-16-le")) // 2


def _matcher(query, regex, case, word):
    """Column (UTF-16 units, like the editor) and length of the first match on a line."""
    pattern = query if regex else re.escape(query)
    if word:
        pattern = r"(?<!\w)(?:" + pattern + r")(?!\w)"
    try:
        compiled = re.compile(pattern, 0 if case else re.IGNORECASE)
    except re.error:
        compiled = None

    def find(content):
        found = compiled.search(content) if compiled else None
        if not found:
            return 0, 0
        return _utf16(content[:found.start()]), _utf16(found.group(0))

    return find
