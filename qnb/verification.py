"""Function-level verification backed by Lean.

A function counts as verified only while all of this holds:

* it is bound to exactly one Lean theorem, and that theorem to no other function (enforced by the
  ``function_verifications`` table: primary key per function, unique per theorem);
* the Lean file passed the kernel check and the theorem is among the accepted declarations, which
  excludes ``sorry`` and every axiom beyond ``propext``, ``Classical.choice`` and ``Quot.sound``;
* neither the function's source nor the Lean file changed since that check (content hashes).

Changing the function means its proof has to be re-confirmed (``stale-code``). Changing the Lean file
triggers a background re-check, after which the open IDEs are told to refresh (``stale-lean`` meanwhile).
"""

import hashlib
import logging
import re
import secrets
import threading

from . import branchcheck, runtime, store
from .runtime import RequestError

LOG = logging.getLogger(__name__)
LEAN_NAME = re.compile(r"^[A-Za-z_Ͱ-Ͽἀ-῿][\w'.Ͱ-Ͽἀ-῿!?]*$")
MAX_CODE = 256 * 1024

_rechecks = set()
_recheck_lock = threading.Lock()


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalized(lines):
    """Function text without trailing spaces and blank lines, so re-indenting blank lines does not count."""
    return "\n".join(line.rstrip() for line in lines if line.strip())


def functions_in(code, language, path=""):
    """Functions of a source file: stable key, display name, lines and content hash."""
    lang = branchcheck.language_for(language, path)
    if lang is None or not isinstance(code, str) or len(code) > MAX_CODE:
        return []
    try:
        if lang == "python":
            fns = branchcheck.PythonFrontend(code).functions()
        else:
            fns = branchcheck.BraceFrontend(code, lang).functions()
    except (branchcheck.AnalysisError, RecursionError, branchcheck.ParseFail):
        return []
    lines = code.split("\n")
    out = []
    seen = {}
    for fn in fns:
        if fn.get("module"):
            continue
        params = ",".join((p.get("type") or p["name"]).replace(" ", "") for p in fn["params"])
        key = f"{fn['name']}({params})"
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1:
            key = f"{key}#{seen[key]}"
        start = fn.get("startLine", fn["line"])
        out.append({
            "key": key, "name": fn["name"], "line": fn["line"], "startLine": start, "endLine": fn["endLine"],
            "hash": sha(normalized(lines[start - 1:fn["endLine"]])),
        })
    return out


def _lean_text(read_file, lean_path):
    try:
        return read_file(lean_path)
    except RequestError:
        return None


def status(owner_id, path, code, language, read_file, *, recheck=None):
    """Verification state of every function in ``code`` (the current text of ``path``)."""
    path = runtime.path(path)
    functions = functions_in(code, language, path)
    bindings = {row["functionKey"]: row for row in store.verifications_for_path(owner_id, path)}
    lean_cache = {}
    out = []
    for fn in functions:
        row = bindings.pop(fn["key"], None)
        item = dict(fn, state="unbound", verified=False, lean=None, message="", checkedAt=None)
        if row:
            item["lean"] = {"path": row["leanPath"], "decl": row["leanDecl"]}
            item["checkedAt"] = row["checkedAt"]
            item["message"] = row["message"]
            if row["leanPath"] not in lean_cache:
                lean_cache[row["leanPath"]] = _lean_text(read_file, row["leanPath"])
            lean_text = lean_cache[row["leanPath"]]
            if row["status"] != "verified":
                item["state"] = "failed"
            elif row["functionHash"] != fn["hash"]:
                item["state"] = "stale-code"
                item["message"] = "검증 후 함수가 바뀌었습니다. Lean 정리가 여전히 이 함수에 대응하는지 확인하고 다시 검증하세요."
            elif lean_text is None:
                item["state"] = "missing-lean"
                item["message"] = f"Lean 파일 {row['leanPath']}을(를) 찾을 수 없습니다."
            elif sha(lean_text) != row["leanHash"]:
                item["state"] = "stale-lean"
                item["message"] = "검증 후 Lean 파일이 바뀌어 다시 검사하는 중입니다."
                if recheck is not None:
                    recheck(row, lean_text)
            else:
                item["state"] = "verified"
                item["verified"] = True
        out.append(item)
    orphans = [{"key": key, "name": row["functionName"], "lean": {"path": row["leanPath"], "decl": row["leanDecl"]}}
               for key, row in bindings.items()]
    return {"path": path, "functions": out, "orphans": orphans}


def check_theorem(vm_id, owner_id, lean_path, lean_text, decl):
    """Run Lean on the file; (passed, message). Passing means the file compiles and ``decl`` is accepted."""
    runtime.configure_disk(vm_id)
    lookup = lambda name: store.lookup_declaration(owner_id, name)
    code, output, rows, _names, definitions, _entries, _imported = runtime.check_lean(
        vm_id, lean_path, lean_text, 0, secrets.token_hex(24), lookup,
    )
    output = (output or "").strip()
    if code != 0:
        return False, "Lean 검사 실패\n" + output[:3000]
    accepted = [row["name"] for row in rows]
    match = [n for n in accepted if n == decl or n.endswith("." + decl)]
    if not match:
        defined = [row["name"] for row in definitions]
        if any(n == decl or n.endswith("." + decl) for n in defined):
            return False, f"{decl}은(는) 정리(theorem)가 아니라 정의입니다. 함수의 성질을 증명하는 정리를 연결하세요."
        reason = ""
        if output:
            reason = "\n" + output[:2000]
        return False, (f"{lean_path}에서 통과한 정리 {decl}을(를) 찾지 못했습니다. sorry · 허용되지 않은 공리를 "
                       f"쓰거나 이름이 다른지 확인하세요." + reason)
    if len(match) > 1:
        return False, f"{decl}에 해당하는 정리가 여러 개입니다({', '.join(match)}). 전체 이름을 쓰세요."
    return True, f"Lean 검사 통과 · {match[0]}"


def verify(owner_id, vm_id, account_id, path, function, lean_path, lean_decl, read_file):
    """Bind ``function`` of ``path`` to ``lean_decl`` in ``lean_path`` and check it with Lean now."""
    path = runtime.path(path)
    lean_path = runtime.path(lean_path)
    if not lean_path.endswith(".lean"):
        raise RequestError("검증에 쓸 Lean 파일(.lean) 경로가 필요합니다.")
    if not isinstance(lean_decl, str) or not LEAN_NAME.match(lean_decl.strip()) or len(lean_decl) > 300:
        raise RequestError("Lean 정리 이름이 올바르지 않습니다.")
    lean_decl = lean_decl.strip()
    code = read_file(path)
    language = branchcheck.language_for(None, path)
    if language is None:
        raise RequestError("함수 검증은 Python · C/C++ · Java · JavaScript · Rust 파일에서 사용할 수 있습니다.")
    functions = functions_in(code, language, path)
    if not isinstance(function, str) or not function:
        raise RequestError("검증할 함수를 지정하세요.")
    chosen = [f for f in functions if f["key"] == function] or [f for f in functions if f["name"] == function] \
        or [f for f in functions if f["name"].split(".")[-1].split("::")[-1] == function]
    if not chosen:
        raise RequestError(f"{path}에서 함수 {function}을(를) 찾지 못했습니다.", 404)
    if len(chosen) > 1:
        raise RequestError(f"{function} 함수가 여러 개입니다. 키로 지정하세요: " + ", ".join(f["key"] for f in chosen), 409)
    fn = chosen[0]
    lean_text = read_file(lean_path)
    passed, message = check_theorem(vm_id, owner_id, lean_path, lean_text, lean_decl)
    record = {
        "path": path, "functionKey": fn["key"], "functionName": fn["name"], "functionHash": fn["hash"],
        "leanPath": lean_path, "leanDecl": lean_decl, "leanHash": sha(lean_text),
        "status": "verified" if passed else "failed", "message": message, "verifiedBy": account_id,
    }
    store.save_verification(owner_id, record)
    return {"function": fn["key"], "name": fn["name"], "line": fn["line"], "verified": passed,
            "state": "verified" if passed else "failed", "lean": {"path": lean_path, "decl": lean_decl},
            "message": message}


def unbind(owner_id, path, function):
    path = runtime.path(path)
    rows = store.verifications_for_path(owner_id, path)
    match = [r for r in rows if r["functionKey"] == function] or [r for r in rows if r["functionName"] == function]
    if len(match) != 1:
        raise RequestError("연결을 해제할 함수를 찾지 못했습니다." if not match else "함수 키로 지정하세요.", 404)
    return store.delete_verification(owner_id, path, match[0]["functionKey"])


def schedule_recheck(owner_id, vm_id, row, lean_text, on_done):
    """Re-run Lean once per (theorem, Lean file version) after the Lean file changed."""
    key = (owner_id, row["leanPath"], row["leanDecl"], sha(lean_text))
    with _recheck_lock:
        if key in _rechecks:
            return
        _rechecks.add(key)
        if len(_rechecks) > 2000:
            _rechecks.clear()
            _rechecks.add(key)

    def run():
        try:
            passed, message = check_theorem(vm_id, owner_id, row["leanPath"], lean_text, row["leanDecl"])
            store.save_verification(owner_id, {
                "path": row["path"], "functionKey": row["functionKey"], "functionName": row["functionName"],
                "functionHash": row["functionHash"], "leanPath": row["leanPath"], "leanDecl": row["leanDecl"],
                "leanHash": sha(lean_text), "status": "verified" if passed else "failed", "message": message,
                "verifiedBy": row.get("verifiedBy"),
            })
            on_done(row["path"])
        except Exception:  # pragma: no cover - VM unavailable etc.; the next status request retries
            LOG.exception("Lean re-check of %s failed", row["leanDecl"])
            with _recheck_lock:
                _rechecks.discard(key)

    threading.Thread(target=run, name="qnb-verify-recheck", daemon=True).start()
