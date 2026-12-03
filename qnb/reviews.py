"""Human review queue for file-scoped MCP tasks. Snapshots come from the workspace."""
import ast
import difflib
import json
import time

from . import runtime, store, verification
from .runtime import RequestError


def text_arg(value, limit=2000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise RequestError(f"1~{limit}자의 텍스트가 필요합니다.")
    return value.strip()


def snapshot(read, path):
    source = read(path)
    if not isinstance(source, str) or len(source.encode()) > 128 * 1024:
        raise RequestError("검토할 텍스트 파일은 128 KiB까지 지원합니다.")
    return source


def create(owner, reviewer, args, read):
    path = runtime.path(args.get("path"))
    requirement = text_arg(args.get("requirement"))
    lean = args.get("leanPath") or ""
    theorem = args.get("theorem") or ""
    if lean or theorem:
        lean, theorem = runtime.path(lean), text_arg(theorem, 256)
        if not lean.endswith(".lean"):
            raise RequestError("검증할 .lean 파일을 지정하세요.")
    steps = args.get("steps", [])
    if not isinstance(steps, list) or len(steps) > 24:
        raise RequestError("세부 단계는 최대 24개입니다.")
    steps = [text_arg(step, 500) for step in steps]
    before = snapshot(read, path)
    with store.database() as db:
        task = db.execute("""INSERT INTO agent_reviews(owner,reviewer,path,requirement,baseline,lean_path,theorem)
            VALUES(?,?,?,?,?,?,?)""", (owner, reviewer, path, requirement, before, lean, theorem)).lastrowid
        db.executemany("INSERT INTO review_steps(task,position,instruction) VALUES(?,?,?)",
                       [(task, i, step) for i, step in enumerate(steps, 1)])
        return task


def steps_for(db, task):
    return [dict(row) for row in db.execute(
        "SELECT position,instruction,result FROM review_steps WHERE task=? ORDER BY position", (task,))]


def finish_step(scope, worker, args):
    with store.database() as db:
        db.execute("BEGIN IMMEDIATE")
        task = task_row(db, scope, args.get("id"))
        if task["state"] != "running" or task["worker"] != worker or task["lease"] <= time.time():
            raise RequestError("현재 세션에 배정된 작업이 아닙니다.", 409)
        steps = steps_for(db, task["id"])
        step = next((s for s in steps if s["result"] is None), None)
        if not step or type(args.get("position")) is not int or step["position"] != args["position"]:
            raise RequestError("현재 단계 번호를 확인하세요.", 409)
        db.execute("UPDATE review_steps SET result=? WHERE task=? AND position=?",
                   (text_arg(args.get("result")), task["id"], step["position"]))
        db.execute("UPDATE agent_reviews SET lease=? WHERE id=?", (int(time.time()) + 900, task["id"]))
        return {"nextStep": next((s for s in steps if s["position"] > step["position"]), None)}


def capacity(db, scope):
    row = db.execute("SELECT capacity FROM review_capacity WHERE owner=? AND reviewer=?", scope).fetchone()
    return row[0] if row else 2


def board(scope):
    with store.database() as db:
        rows = db.execute("""SELECT id,path,requirement,state,understanding,revision,feedback,lean_path,theorem,report
            FROM agent_reviews WHERE owner=? AND reviewer=? ORDER BY id DESC""", scope)
        items = []
        for row in rows:
            item = dict(row)
            report = json.loads(item.pop("report") or "{}")
            item["risk"] = report.get("risk", 0)
            item["steps"] = steps_for(db, row["id"])
            items.append(item)
        return {"capacity": capacity(db, scope), "tasks": items}


def claim(scope, worker):
    now = int(time.time())
    with store.database() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""UPDATE agent_reviews SET state='queued',worker=NULL WHERE owner=?
                   AND state='running' AND lease<=?""", (scope[0], now))
        base = " FROM agent_reviews WHERE owner=? AND reviewer=?"
        task = db.execute("SELECT *" + base + " AND state='running' AND worker=?", (*scope, worker)).fetchone()
        if not task:
            load = db.execute("SELECT COALESCE(SUM(CASE WHEN understanding='learning' THEN 2 ELSE 1 END),0)"
                              + base + " AND state IN ('running','review')", scope).fetchone()[0]
            if load >= capacity(db, scope):
                return {"state": "paused", "reason": "검토 중인 작업이 처리 한도에 도달했습니다."}
            task = db.execute("SELECT *" + base + """ AND state='queued' AND NOT EXISTS
                (SELECT 1 FROM agent_reviews b WHERE b.owner=agent_reviews.owner AND b.path=agent_reviews.path
                 AND b.state IN ('review','running')) ORDER BY id LIMIT 1""", scope).fetchone()
        if not task:
            return {"state": "idle"}
        db.execute("UPDATE agent_reviews SET state='running',worker=?,lease=? WHERE id=?", (worker, now+900, task["id"]))
        return {k: task[k] for k in ("id", "path", "requirement", "feedback", "lean_path", "theorem")} | {
            "steps": steps_for(db, task["id"]), "state": "running", "next": "세부 단계가 있으면 순서대로 수행하고 qnb_review_step으로 결과를 기록하세요. 파일을 수정하고 qnb_review_submit에 id를 제출하세요. 15분 이내에 claim으로 임대를 갱신할 수 있습니다."}


def python_operations(tree):
    operations = {}
    for item in ast.walk(tree):
        if isinstance(item, ast.Return):
            kind, expr = "반환식", item.value
        elif isinstance(item, ast.Call):
            kind, expr = "호출", item.func
        elif isinstance(item, (ast.If, ast.IfExp, ast.While)):
            kind, expr = "조건식", item.test
        elif isinstance(item, ast.Raise):
            kind, expr = "예외", item.exc
        else:
            continue
        value = ast.unparse(expr) if expr else ""
        key = (kind, value)
        operations[key] = operations.get(key, 0) + 1
    return operations


def changes(before, after, path):
    reasons = []
    semantic = "함수 선언과 텍스트 비교"
    behavior = []
    if path.endswith(".py"):
        try:
            trees = [ast.parse(s) for s in (before, after)]
            previous, current = map(python_operations, trees)
            for key in sorted(previous.keys() | current.keys()):
                delta = current.get(key, 0) - previous.get(key, 0)
                if delta:
                    behavior.append({"kind": key[0], "expression": key[1], "delta": delta})
            semantic = "Python 구문 트리 변경" if ast.dump(trees[0]) != ast.dump(trees[1]) else "Python 구문 트리 동일"
        except (SyntaxError, RecursionError, ValueError):
            reasons.append("Python 구문 트리를 비교할 수 없음")
    old, new = [{f["key"]: f["hash"] for f in verification.functions_in(s, None, path)} for s in (before, after)]
    symbols = [{"name": k, "change": "추가" if k not in old else "삭제" if k not in new else "수정"}
               for k in sorted(old.keys() | new.keys()) if old.get(k) != new.get(k)]
    if any(item["kind"] in ("예외", "조건식") for item in behavior):
        reasons.append("예외 또는 조건식 변경")
    if old.keys() - new.keys():
        reasons.append("함수 삭제 또는 시그니처 변경")
    if len(symbols) >= 3:
        reasons.append("여러 함수에 걸친 변경")
    diff = "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(), "이전", "제출", lineterm=""))
    if before != after and not diff:
        diff = "줄 끝 문자 변경"
    return {"semantic": semantic, "behavior": behavior, "symbols": symbols, "diff": diff, "reasons": reasons}


def task_row(db, scope, task_id):
    if type(task_id) is not int:
        raise RequestError("작업 번호가 필요합니다.")
    row = db.execute("SELECT * FROM agent_reviews WHERE owner=? AND reviewer=? AND id=?", (*scope, task_id)).fetchone()
    if not row:
        raise RequestError("작업을 찾을 수 없습니다.", 404)
    return row


def submit(scope, worker, task_id, workspace, read):
    with store.database() as db:
        row = task_row(db, scope, task_id)
        if any(step["result"] is None for step in steps_for(db, task_id)):
            raise RequestError("세부 단계의 결과를 모두 기록하세요.", 409)
    if row["state"] != "running" or row["worker"] != worker or row["lease"] <= time.time():
        raise RequestError("현재 세션에 배정된 작업을 먼저 가져오세요.", 409)
    source = snapshot(read, row["path"])
    if source == row["baseline"]:
        raise RequestError("요구사항 등록 시점과 동일한 파일입니다.")
    proof = {"state": "미지정"}
    if row["lean_path"]:
        lean = snapshot(read, row["lean_path"])
        ok, message = verification.check_theorem(workspace["vm_id"], scope[0], row["lean_path"], lean, row["theorem"])
        proof = {"state": "통과" if ok else "실패", "message": message, "hash": verification.sha(lean)}
    report = changes(row["baseline"], source, row["path"])
    if proof["state"] != "통과":
        report["reasons"].append("통과한 지정 정리가 없음")
    report.update(submitted=source, proof=proof, hash=verification.sha(source), risk=len(report["reasons"]))
    with store.database() as db:
        count = db.execute("""UPDATE agent_reviews SET state='review',understanding='unrated',report=?,revision=revision+1
            WHERE id=? AND worker=? AND state='running' AND revision=? AND lease>?""",
            (json.dumps(report, ensure_ascii=False), task_id, worker, row["revision"], time.time())).rowcount
        if not count:
            raise RequestError("작업 배정이 변경되었습니다.", 409)
    return {"state": "review", "id": task_id, "proof": proof["state"], "riskReasons": report["reasons"]}


def human(scope, args, read):
    action = args.get("action")
    if action == "create":
        return {"id": create(*scope, args, read)}
    with store.database() as db:
        if action == "capacity":
            n = args.get("capacity")
            if type(n) is not int or not 1 <= n <= 5:
                raise RequestError("처리 한도는 1~5입니다.")
            db.execute("INSERT OR REPLACE INTO review_capacity VALUES(?,?,?)", (*scope, n))
            return {"capacity": n}
        row = task_row(db, scope, args.get("id"))
        report = json.loads(row["report"] or "{}")
        if action == "detail":
            if "submitted" in report:
                old = row["baseline"].splitlines(keepends=True)
                new = report.pop("submitted").splitlines(keepends=True)
                report["comparison"] = {"before": old, "after": new, "groups": list(
                    difflib.SequenceMatcher(None, old, new).get_opcodes())}
            report["history"] = [dict(event) for event in db.execute(
                "SELECT action,value,revision,recorded FROM review_feedback WHERE task=? ORDER BY id", (row["id"],))]
            return report
        if row["state"] != "review" or row["revision"] != args.get("revision"):
            raise RequestError("검토 목록을 새로 고치세요.", 409)
        state, understanding, feedback = row["state"], row["understanding"], row["feedback"]
        if action == "understanding" and args.get("value") in ("learning", "understood"):
            understanding = args["value"]
        elif action == "rework":
            state, feedback = "queued", text_arg(args.get("feedback"))
        elif action == "approve":
            if understanding != "understood" or report["proof"]["state"] == "실패":
                raise RequestError("이해 확인과 지정 정리의 검증 통과가 필요합니다.", 409)
            for path, digest in [(row["path"], report["hash"]), (row["lean_path"], report["proof"].get("hash"))]:
                if path and verification.sha(snapshot(read, path)) != digest:
                    raise RequestError("제출 이후 파일이 바뀌었습니다. 재작업을 요청하세요.", 409)
            state = "approved"
        else:
            raise RequestError("지원하지 않는 검토 동작입니다.")
        if not db.execute("""UPDATE agent_reviews SET state=?,understanding=?,feedback=?,revision=revision+1
                          WHERE id=? AND revision=? AND state='review'""",
                          (state, understanding, feedback, row["id"], row["revision"])).rowcount:
            raise RequestError("검토 상태가 변경되었습니다.", 409)
        if action == "rework":
            db.execute("UPDATE review_steps SET result=NULL WHERE task=?", (row["id"],))
        db.execute("INSERT INTO review_feedback(task,revision,action,value,recorded) VALUES(?,?,?,?,?)",
                   (row["id"], row["revision"], action, feedback if action == "rework" else understanding, int(time.time())))
        return {"state": state}
