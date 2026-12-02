"""Line-by-line C++ / Java / Rust execution for learning, driven by real debuggers in the VM.

C++  : Multi-file g++ -g -O0 compile, then gdb (Python API) steps line by line,
       stepping out of library code, dereferencing pointers/structs, hiding
       uninitialized declaration slots, catching fatal signals, and expanding
       STL containers via libstdc++ pretty printers.
Rust : rustc -g (debug assertions + overflow checks) builds the crate from main.rs (mod files
       resolved by rustc), then the same gdb driver steps it with rustc's pretty printers for
       String/Vec/VecDeque/HashMap/HashSet/BTreeMap/BTreeSet/Rc/Arc/RefCell, plus its own handling of
       enums (Option/Result/user enums), tuples, Box, Weak, BinaryHeap and LinkedList; panics
       become an exception step with the panic message.
Java : Multi-file javac -g compile, then JDI debugger (QnbJdi) steps line by
       line (excluding JDK classes), captures method return values, collections,
       object graphs, and uncaught exception locations.

Both compress trace JSON via QNBZ: framing to stay well within VM output limits
and build_result() formats steps with variable diffs, explanations, and pipeline status.
"""

import base64
import hashlib
import json
import posixpath
import re
import zlib

from . import runtime
from .runtime import RequestError

MAX_STEPS = 300
RUN_TIMEOUT = 30

GDB_DRIVER = r'''
import json, os, re, itertools
import gdb

STAGE_ROOT = os.path.realpath(os.environ["QNB_STAGE_ROOT"])
ENTRY_REL = os.environ["QNB_ENTRY_REL"]
FILE_MAP = json.loads(os.environ.get("QNB_FILE_MAP", "{}"))
TRACE = open(os.environ["QNB_TRACE"], "w", encoding="utf-8")
OUT = os.environ["QNB_OUT"]
MAX_STEPS = int(os.environ["QNB_MAX_STEPS"])
RUST = os.environ.get("QNB_LANG") == "rust"
MAX_DEPTH = 12 if RUST else 6
RUST_ETC = os.environ.get("QNB_RUST_ETC", "")
# Function-level debugging: break at this location instead of main; lines past these limits are the
# generated harness (argument setup) and stay hidden like library code.
ENTRY_BREAK = os.environ.get("QNB_ENTRY_BREAK", "")
HIDE_AFTER = json.loads(os.environ.get("QNB_HIDE_AFTER", "{}"))

state = {"exit": None, "signal": None, "seq": 0, "steps": 0, "done_signal": False}
seen_vars = set()
src_cache = {}

def on_exit(event):
    state["exit"] = getattr(event, "exit_code", None)
gdb.events.exited.connect(on_exit)

def on_stop(event):
    sig = getattr(event, "stop_signal", None)
    if sig and sig not in ("SIGTRAP", "SIGINT", "SIGSTOP"):
        state["signal"] = sig
gdb.events.stop.connect(on_stop)

def clip(text, n=120):
    return text if len(text) <= n else text[:n - 1] + "…"

def read_line_text(real_path, lineno):
    lines = src_cache.get(real_path)
    if lines is None:
        try:
            with open(real_path, encoding="utf-8", errors="replace") as fp:
                lines = fp.read().splitlines()
        except OSError:
            lines = []
        src_cache[real_path] = lines
    return lines[lineno - 1] if 1 <= lineno <= len(lines) else ""

def user_sal(frame):
    try:
        sal = frame.find_sal()
    except gdb.error:
        return None, None, None
    if sal.symtab is None:
        return None, None, None
    try:
        full = sal.symtab.fullname()
    except gdb.error:
        full = None
    candidate = full or sal.symtab.filename
    real = os.path.realpath(candidate)
    if not (real == STAGE_ROOT or real.startswith(STAGE_ROOT + os.sep)):
        return None, None, None
    rel = os.path.relpath(real, STAGE_ROOT).replace(os.sep, "/")
    if rel in HIDE_AFTER and sal.line > HIDE_AFTER[rel]:
        return None, None, None
    ws_file = FILE_MAP.get(rel) or FILE_MAP.get(ENTRY_REL) or ("/" + rel)
    return sal, ws_file, real

def new_id():
    state["seq"] += 1
    return "obj_%d" % state["seq"]

def collect_addr_names(frames):
    names = {}
    for idx, (frame, sal, _, _) in enumerate(frames):
        fname = func_name(frame)
        try:
            block = frame.block()
        except RuntimeError:
            continue
        while block is not None:
            for sym in block:
                if not (sym.is_variable or sym.is_argument) or sym.name.startswith("__"):
                    continue
                if sym.is_variable and sym.line and sal.line <= sym.line and (idx, fname, sym.name, sym.line) not in seen_vars:
                    continue
                try:
                    addr = sym.value(frame).address
                    if addr is not None and int(addr):
                        names.setdefault(int(addr), sym.name)
                except (gdb.error, RuntimeError):
                    pass
            if block.function is not None:
                break
            block = block.superblock
    return names

RUST_PATH = re.compile(r"\b(?:[a-z_][a-z0-9_]*::)+")
RUST_NOISE = re.compile(r",\s*(?:alloc::alloc::Global|std::collections::hash::map::RandomState)\b")
TUPLE_FIELD = re.compile(r"^__\d+$")
RUST_WRAPPERS = re.compile(r"^(?:core::cell::(?:RefCell|Cell|UnsafeCell)|std::sync::(?:mutex::Mutex|rwlock::RwLock))<")

def rust_name(name):
    return RUST_PATH.sub("", RUST_NOISE.sub("", name or ""))

def rust_brief(info):
    kind = info.get("kind")
    if kind == "prim":
        value = info.get("value")
        if info.get("type") == "str":
            return json.dumps(value, ensure_ascii=False)
        if info.get("type") == "char":
            return "'%s'" % value
        return str(value).lower() if isinstance(value, bool) else str(value)
    if kind == "repr":
        return info.get("text", "")
    return "…"

def rust_children(val):
    viz = gdb.default_visualizer(val)
    if viz is None or not hasattr(viz, "children"):
        return None
    return dict((str(k), v) for k, v in itertools.islice(viz.children(), 8))

def rust_unwrap_cells(val):
    """RefCell<T> / Cell<T> / Mutex<T> → T, collecting wrapper names for the label."""
    wrappers = []
    for _ in range(4):
        name = str(val.type.strip_typedefs())
        if not RUST_WRAPPERS.match(name):
            break
        wrappers.append(rust_name(name).split("<", 1)[0])
        inner = None
        try:
            inner = (rust_children(val) or {}).get("value")
        except (gdb.error, RuntimeError):
            inner = None
        if inner is None:
            try:
                inner = val["value"]
            except (gdb.error, RuntimeError):
                try:
                    inner = val["data"]
                except (gdb.error, RuntimeError):
                    break
        val = inner
        try:
            while str(val.type.strip_typedefs()).startswith("core::cell::UnsafeCell<"):
                val = val["value"]
        except (gdb.error, RuntimeError):
            break
    return val, wrappers

def rust_shared(val, heap, depth, ptr_seen, addr_names, wrappers, strong=None):
    """Rc / Arc / RefCell payloads: refs keep their identity, so nodes shared by two owners connect."""
    info = fmt(val, heap, depth + 1, ptr_seen, addr_names)
    if info.get("kind") == "ref":
        entry = heap.get(info["id"])
        if entry is not None and wrappers and "wrap" not in entry:
            entry["wrap"] = wrappers
            if strong is not None:
                entry["strong"] = strong
        return dict(info, ptr=True) if strong is not None else info
    text = rust_brief(info)
    for name in reversed(wrappers):
        text = "%s(%s)" % (name, text)
    if strong is not None:
        text += " ×%d" % strong
    return {"kind": "repr", "type": "<".join(wrappers), "text": clip(text)}

def rust_linked_list(val, name, heap, depth, ptr_seen, addr_names):
    items, count = [], 0
    try:
        count = int(val["len"])
        node = val["head"]
        for _ in range(min(count, 12)):
            fields = node.type.strip_typedefs().fields()
            if len(fields) < 2 or fields[1].name != "Some":
                break
            ptr = node[fields[1]]["__0"]["pointer"]
            target = ptr.dereference()
            items.append(fmt(target["element"], heap, depth + 1, ptr_seen, addr_names))
            node = target["next"]
    except (gdb.error, gdb.MemoryError, RuntimeError):
        pass
    oid = new_id()
    heap[oid] = {"id": oid, "type": rust_name(name), "length": count, "items": items, "truncated": count > len(items)}
    return {"kind": "ref", "id": oid}

def fmt_rust(val, t, name, heap, depth, ptr_seen, addr_names):
    """Rust-only shapes; None falls through to the shared C++ logic (pretty printers, structs)."""
    code = t.code
    if code == gdb.TYPE_CODE_CHAR:
        n = int(val)
        try:
            return {"kind": "prim", "type": "char", "value": chr(n) if n >= 32 and n != 127 else "\\u{%x}" % n}
        except (ValueError, OverflowError):
            return {"kind": "repr", "type": "char", "text": str(val)}
    if code == gdb.TYPE_CODE_PTR:
        target = t.target().strip_typedefs()
        addr = int(val)
        if addr == 0 or target.code not in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION, gdb.TYPE_CODE_ARRAY, gdb.TYPE_CODE_PTR):
            return None
        if depth >= MAX_DEPTH + 2 or len(heap) >= 90:
            return {"kind": "repr", "type": "pointer", "text": hex(addr)}
        try:
            target_val = val.dereference()
            target_val.fetch_lazy()
        except (gdb.error, gdb.MemoryError, RuntimeError):
            return {"kind": "repr", "type": "pointer", "text": "%s (접근 불가)" % hex(addr)}
        info = fmt(target_val, heap, depth + 1, ptr_seen, addr_names)
        return dict(info, ptr=True) if info.get("kind") == "ref" else info
    if code not in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION):
        return None
    fields = t.fields()
    if depth >= MAX_DEPTH or len(heap) >= 90:
        return {"kind": "repr", "type": name, "text": "…"}
    # enum: an artificial discriminant field, then the active variant
    if len(fields) == 2 and fields[0].name is None and fields[1].name:
        variant = fields[1].name
        inner = val[fields[1]]
        vfields = [f for f in inner.type.strip_typedefs().fields() if f.name]
        short = rust_name(name)
        base = short.split("<", 1)[0]
        if base == "Option" and not vfields:
            return {"kind": "repr", "type": short, "text": "None"}
        if base in ("Option", "Result") and len(vfields) == 1:
            payload = fmt(inner[vfields[0]], heap, depth + 1, ptr_seen, addr_names)
            if base == "Option" and payload.get("kind") == "ref":
                return payload  # Some(node) is drawn as an arrow to the node; None as an empty slot
            if payload.get("kind") == "ref":
                oid = new_id()
                heap[oid] = {"id": oid, "type": "%s::%s" % (base, variant), "length": 1, "fields": [["0", payload]], "truncated": False}
                return {"kind": "ref", "id": oid}
            return {"kind": "repr", "type": short, "text": clip("%s(%s)" % (variant, rust_brief(payload)))}
        if not vfields:
            return {"kind": "repr", "type": short, "text": "%s::%s" % (base, variant)}
        try:
            saddr = int(val.address) if val.address is not None else None
        except (gdb.error, RuntimeError, ValueError):
            saddr = None
        if saddr is not None and (saddr, name) in ptr_seen:
            return {"kind": "ref", "id": ptr_seen[(saddr, name)]}
        oid = new_id()
        if saddr is not None:
            ptr_seen[(saddr, name)] = oid
        out = []
        for f in vfields[:12]:
            label = f.name[2:] if TUPLE_FIELD.match(f.name) else f.name
            try:
                out.append([label, fmt(inner[f], heap, depth + 1, ptr_seen, addr_names)])
            except (gdb.error, gdb.MemoryError):
                continue
        heap[oid] = {"id": oid, "type": "%s::%s" % (base, variant), "length": len(out), "fields": out, "truncated": False}
        return {"kind": "ref", "id": oid}
    if re.match(r"^alloc::(?:rc::Rc|sync::Arc)<", name):
        try:
            kids = rust_children(val) or {}
            inner, wrappers = rust_unwrap_cells(kids["value"])
            strong = int(kids.get("strong", 0))
        except (gdb.error, gdb.MemoryError, RuntimeError, KeyError):
            return {"kind": "repr", "type": name, "text": clip(str(val))}
        kind = "Arc" if "::Arc<" in name else "Rc"
        return rust_shared(inner, heap, depth, ptr_seen, addr_names, [kind] + wrappers, strong)
    if re.match(r"^alloc::(?:rc|sync)::Weak<", name):
        try:
            ptr = val["ptr"]["pointer"]
            addr = int(ptr)
            if addr in (0, (1 << 64) - 1):
                return {"kind": "repr", "type": "Weak", "text": "Weak(비어 있음)"}
            box = ptr.dereference()
            strong_field = box["strong"]
            try:
                strong = int(strong_field["value"]["value"])
            except (gdb.error, RuntimeError):
                strong = int(strong_field["v"]["value"])
            if strong == 0:
                return {"kind": "repr", "type": "Weak", "text": "Weak(해제됨)"}
            inner, _ = rust_unwrap_cells(box["value"] if "rc::" in name else box["data"])
        except (gdb.error, gdb.MemoryError, RuntimeError, KeyError):
            return {"kind": "repr", "type": "Weak", "text": "Weak"}
        info = fmt(inner, heap, depth + 1, ptr_seen, addr_names)
        if info.get("kind") == "ref":
            return dict(info, ptr=True, weak=True)
        return {"kind": "repr", "type": "Weak", "text": clip("Weak(%s)" % rust_brief(info))}
    if RUST_WRAPPERS.match(name):
        inner, wrappers = rust_unwrap_cells(val)
        return rust_shared(inner, heap, depth, ptr_seen, addr_names, wrappers)
    if re.match(r"^core::cell::(?:Ref|RefMut)<", name):
        # a live borrow from RefCell::borrow()/borrow_mut(): show the borrowed value itself
        try:
            inner = val["value"]
            itype = inner.type.strip_typedefs()
            if itype.code == gdb.TYPE_CODE_STRUCT and [f.name for f in itype.fields()] == ["pointer"]:
                inner = inner["pointer"]  # NonNull<T>
            info = fmt(inner, heap, depth + 1, ptr_seen, addr_names)
        except (gdb.error, gdb.MemoryError, RuntimeError):
            return {"kind": "repr", "type": rust_name(name), "text": rust_name(name).split("<", 1)[0]}
        if info.get("kind") == "ref":
            return info
        return {"kind": "repr", "type": rust_name(name), "text": clip("%s(%s)" % (rust_name(name).split("<", 1)[0], rust_brief(info)))}
    if name.startswith("core::cmp::Reverse<"):
        try:
            info = fmt(val["__0"], heap, depth, ptr_seen, addr_names)
        except (gdb.error, RuntimeError):
            return None
        if info.get("kind") == "ref" and info["id"] in heap:
            heap[info["id"]]["type"] = "Reverse<%s>" % rust_name(str(val["__0"].type.strip_typedefs()))
            return info
        return {"kind": "repr", "type": rust_name(name), "text": clip("Reverse(%s)" % rust_brief(info))}
    if name.startswith("alloc::collections::binary_heap::BinaryHeap<"):
        try:
            info = fmt(val["data"], heap, depth + 1, ptr_seen, addr_names)
        except (gdb.error, RuntimeError):
            return None
        if info.get("kind") == "ref" and info["id"] in heap:
            heap[info["id"]]["type"] = rust_name(name)
            heap[info["id"]]["rustHeap"] = True
        return info
    if name.startswith("alloc::collections::linked_list::LinkedList<"):
        return rust_linked_list(val, name, heap, depth, ptr_seen, addr_names)
    if gdb.default_visualizer(val) is not None:
        return None
    named = [f for f in fields if f.name and hasattr(f, "bitpos")]
    if named and name.startswith("(") and all(TUPLE_FIELD.match(f.name) for f in named):
        oid = new_id()
        heap[oid] = {"id": oid, "type": rust_name(name), "length": len(named), "truncated": len(named) > 12,
                     "items": [fmt(val[f], heap, depth + 1, ptr_seen, addr_names) for f in named[:12]]}
        return {"kind": "ref", "id": oid}
    return None

def fmt(val, heap, depth=0, ptr_seen=None, addr_names=None):
    if ptr_seen is None:
        ptr_seen = {}
    if addr_names is None:
        addr_names = {}
    try:
        t = val.type.strip_typedefs()
        if t.code in (gdb.TYPE_CODE_REF, getattr(gdb, "TYPE_CODE_RVALUE_REF", -1)):
            val = val.referenced_value()
            t = val.type.strip_typedefs()
        name = str(t)
        if RUST:
            special = fmt_rust(val, t, name, heap, depth, ptr_seen, addr_names)
            if special is not None:
                return special
        viz = gdb.default_visualizer(val)
        if viz is not None:
            hint = viz.display_hint() if hasattr(viz, "display_hint") else None
            if hint == "string" or not hasattr(viz, "children"):
                text = str(val)
                if hint == "string" and len(text) >= 2 and text[0] == text[-1] == '"':
                    return {"kind": "prim", "type": "str", "value": clip(text[1:-1])}
                return {"kind": "repr", "type": name, "text": clip(text)}
            if depth >= MAX_DEPTH or len(heap) >= 90:
                return {"kind": "repr", "type": name, "text": "…"}
            header = str(viz.to_string() or "")
            length = re.search(r"(?:length|with) (\d+)|size=(\d+)", header)
            if RUST and hint not in ("array", "map"):
                # Ref / RefMut and other wrapper printers: show their value, not a one-item list
                kids = dict((str(k), v) for k, v in itertools.islice(viz.children(), 4))
                if "value" in kids:
                    return fmt(kids["value"], heap, depth, ptr_seen, addr_names)
            vkey = None
            if RUST:
                try:
                    vkey = (int(val.address), name) if val.address is not None else None
                except (gdb.error, RuntimeError, ValueError):
                    vkey = None
                if vkey is not None and vkey in ptr_seen:
                    return {"kind": "ref", "id": ptr_seen[vkey]}
            children = list(itertools.islice(viz.children(), 26 if hint == "map" else 13))
            oid = new_id()
            if vkey is not None:
                ptr_seen[vkey] = oid
            entry = {"id": oid, "type": name, "truncated": False}
            if hint == "map":
                pairs = [(children[i][1], children[i + 1][1]) for i in range(0, len(children) - 1, 2)][:12]
                entry["fields"] = [[clip(str(k).strip('"'), 40), fmt(v, heap, depth + 1, ptr_seen, addr_names)] for k, v in pairs]
                count = int(length.group(1) or length.group(2)) if length else len(pairs)
            else:
                entry["items"] = [fmt(v if isinstance(v, gdb.Value) else gdb.Value(v), heap, depth + 1, ptr_seen, addr_names) for _, v in children[:12]]
                count = int(length.group(1) or length.group(2)) if length else len(children)
            entry["length"] = count
            entry["truncated"] = count > 12
            heap[oid] = entry
            return {"kind": "ref", "id": oid}
        code = t.code
        if code == gdb.TYPE_CODE_BOOL:
            return {"kind": "prim", "type": "bool", "value": bool(val)}
        if code == gdb.TYPE_CODE_INT and name in ("char", "signed char", "unsigned char") and t.sizeof == 1:
            n = int(val)
            return {"kind": "prim", "type": "char", "value": chr(n) if 32 <= n < 127 else "\\x%02x" % (n & 255)}
        if code in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_CHAR):
            return {"kind": "prim", "type": "int", "value": int(val)}
        if code == gdb.TYPE_CODE_FLT:
            f = float(val)
            if f != f or f in (float("inf"), float("-inf")):
                return {"kind": "repr", "type": "float", "text": str(f)}
            return {"kind": "prim", "type": "float", "value": f}
        if code == gdb.TYPE_CODE_ENUM:
            return {"kind": "repr", "type": name, "text": str(val)}
        if code == gdb.TYPE_CODE_PTR:
            target = t.target().strip_typedefs()
            addr = int(val)
            if addr == 0:
                return {"kind": "repr", "type": "pointer", "text": "nullptr"}
            if not RUST and target.code == gdb.TYPE_CODE_INT and target.sizeof == 1:
                try:
                    return {"kind": "prim", "type": "str", "value": clip(val.string(length=200))}
                except (gdb.error, gdb.MemoryError):
                    pass
            if depth >= 8 or len(heap) >= 90:  # linked lists / trees follow pointers deeper
                return {"kind": "repr", "type": "pointer", "text": hex(addr)}
            if target.code in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION):
                if addr in ptr_seen:
                    return {"kind": "ref", "id": ptr_seen[addr], "ptr": True}
                if (addr, str(target)) in ptr_seen:  # a local struct this pointer points at (&n1)
                    return {"kind": "ref", "id": ptr_seen[(addr, str(target))], "ptr": True}
                try:
                    target_val = val.dereference()
                    # Probe memory readability before allocating heap entry
                    target_val.fetch_lazy()
                except (gdb.error, gdb.MemoryError, RuntimeError):
                    return {"kind": "repr", "type": "pointer", "text": "%s (접근 불가)" % hex(addr)}
                oid = new_id()
                ptr_seen[addr] = oid
                ptr_seen[(addr, str(target))] = oid
                fields = []
                readable = True
                for field in target.fields():
                    if getattr(field, "is_base_class", False) or not field.name or not hasattr(field, "bitpos"):
                        continue
                    if len(fields) >= 12:
                        break
                    try:
                        fields.append([field.name, fmt(target_val[field.name], heap, depth + 1, ptr_seen, addr_names)])
                    except (gdb.error, gdb.MemoryError):
                        readable = False
                        break
                if not readable and not fields:
                    ptr_seen.pop(addr, None)
                    ptr_seen.pop((addr, str(target)), None)
                    return {"kind": "repr", "type": "pointer", "text": "%s (접근 불가)" % hex(addr)}
                heap[oid] = {"id": oid, "type": str(target), "length": len(fields), "fields": fields, "truncated": False, "addr": hex(addr)}
                return {"kind": "ref", "id": oid, "ptr": True}
            if target.code in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_FLT, gdb.TYPE_CODE_BOOL, gdb.TYPE_CODE_ENUM):
                try:
                    dval = fmt(val.dereference(), heap, depth + 1, ptr_seen, addr_names)
                    dtxt = dval.get("text") if dval.get("kind") == "repr" else str(dval.get("value"))
                    prefix = ("&" + addr_names[addr]) if addr in addr_names else hex(addr)
                    return {"kind": "repr", "type": "%s*" % target, "text": clip("%s → %s" % (prefix, dtxt))}
                except (gdb.error, gdb.MemoryError):
                    return {"kind": "repr", "type": "pointer", "text": "%s (접근 불가)" % hex(addr)}
            if addr in addr_names:
                return {"kind": "repr", "type": "pointer", "text": "&" + addr_names[addr]}
            return {"kind": "repr", "type": "pointer", "text": hex(addr)}
        if depth >= MAX_DEPTH or len(heap) >= 90:
            return {"kind": "repr", "type": name, "text": "…"}
        if code == gdb.TYPE_CODE_ARRAY:
            low, high = t.range()
            count = high - low + 1
            target = t.target().strip_typedefs()
            if not RUST and target.code == gdb.TYPE_CODE_INT and target.sizeof == 1:
                try:
                    return {"kind": "prim", "type": "str", "value": clip(val.string())}
                except (gdb.error, gdb.MemoryError):
                    pass
            oid = new_id()
            heap[oid] = {"id": oid, "type": name, "length": count,
                         "items": [fmt(val[low + i], heap, depth + 1, ptr_seen, addr_names) for i in range(min(count, 12))], "truncated": count > 12}
            return {"kind": "ref", "id": oid}
        if code in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION):
            # A struct and a pointer to it (Node n1; … &n1) must be one object, so graphs built from
            # local nodes connect. Keyed by (address, type): a first member shares its parent's address.
            try:
                saddr = int(val.address) if val.address is not None else None
            except (gdb.error, RuntimeError, ValueError):
                saddr = None
            if saddr is not None and (saddr, name) in ptr_seen:
                return {"kind": "ref", "id": ptr_seen[(saddr, name)]}
            oid = new_id()
            if saddr is not None:
                ptr_seen[(saddr, name)] = oid
            fields = []
            for field in t.fields():
                if getattr(field, "is_base_class", False) or not field.name or not hasattr(field, "bitpos"):
                    continue
                if len(fields) >= 12:
                    break
                label = field.name[2:] if RUST and TUPLE_FIELD.match(field.name) else field.name
                try:
                    fields.append([label, fmt(val[field.name], heap, depth + 1, ptr_seen, addr_names)])
                except (gdb.error, gdb.MemoryError):
                    continue
            heap[oid] = {"id": oid, "type": name, "length": len(fields), "fields": fields, "truncated": False}
            return {"kind": "ref", "id": oid}
        return {"kind": "repr", "type": name, "text": clip(str(val))}
    except (gdb.error, gdb.MemoryError, RuntimeError, ValueError, OverflowError) as error:
        return {"kind": "repr", "type": "?", "text": clip("<%s>" % error, 60)}

heap_ranges = []

def load_heap_ranges():
    """Anonymous / [heap] mappings of the inferior: owned allocations live there (not .rodata statics
    such as the shared empty-HashMap control group, and not the stack)."""
    del heap_ranges[:]
    try:
        with open("/proc/%d/maps" % gdb.selected_inferior().pid) as fp:
            for line in fp:
                parts = line.split()
                if len(parts) < 5:
                    continue
                path = parts[5] if len(parts) > 5 else ""
                if path not in ("", "[heap]"):
                    continue
                lo, hi = (int(x, 16) for x in parts[0].split("-"))
                heap_ranges.append((lo, hi))
    except (OSError, ValueError, gdb.error):
        pass

def on_heap(addr):
    return any(lo <= addr < hi for lo, hi in heap_ranges)

def heap_pointer(val, depth=0):
    """First pointer to a heap allocation inside a value (raw fields, no pretty printers): the
    identity of what the value owns — a Vec/String buffer, a Box, a HashMap table."""
    if depth > 12:
        return None
    try:
        t = val.type.strip_typedefs()
        if t.code == gdb.TYPE_CODE_PTR:
            addr = int(val)
            return addr if on_heap(addr) else None
        if t.code not in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION):
            return None
        name = str(t)
        if name.startswith(("&", "*")) or re.match(r"^(?:alloc::(?:rc|sync)::Weak|core::marker::)", name):
            return None  # borrowed / raw / weak pointers own nothing
        fields = t.fields()
        if len(fields) == 2 and fields[0].name is None and fields[1].name:
            return heap_pointer(val[fields[1]], depth + 1)  # enum: active variant
        for f in fields[:8]:
            if not f.name or not hasattr(f, "bitpos"):
                continue
            found = heap_pointer(val[f], depth + 1)
            if found is not None:
                return found
    except (gdb.error, gdb.MemoryError, RuntimeError, ValueError, OverflowError):
        return None
    return None

def rc_strong(box):
    strong = box["strong"]
    for path in (("value", "value"), ("v", "value"), ("value",), ("v",)):
        try:
            cur = strong
            for key in path:
                cur = cur[key]
            return int(cur)
        except (gdb.error, RuntimeError):
            continue
    return None

def ref_kind(sym, real):
    """gdb shows thin &T / &mut T as `*mut T`: read the declaration (parameter or let) instead."""
    text = read_line_text(real, sym.line) if real and sym.line else ""
    if sym.name == "self":
        return "mut" if re.search(r"&\s*(?:'\w+\s+)?mut\s+self\b", text) else "ref"
    name = re.escape(sym.name)
    m = re.search(r"\b%s\s*:\s*(&\s*(?:'\w+\s+)?mut\b|&|\*)" % name, text) or \
        re.search(r"\blet\s+(?:mut\s+)?%s\s*(?::\s*(&\s*(?:'\w+\s+)?mut\b|&|\*)|=\s*(&\s*mut\b|&))" % name, text)
    if not m:
        return "ref"
    token = next(g for g in m.groups() if g)
    return "raw" if token.startswith("*") else "mut" if "mut" in token else "ref"

def own_info(value, sym, real=None):
    """Ownership of one Rust local: who it borrows from (&/&mut target address), which heap
    allocation it owns (moves are found later by the same allocation changing hands), or an Rc/Arc
    share with its strong count."""
    try:
        t = value.type.strip_typedefs()
        name = str(t)
        rec = {"d": sym.line or 0}
        try:
            if value.address is not None:
                rec["s"] = hex(int(value.address))
                rec["z"] = t.sizeof
        except (gdb.error, RuntimeError):
            pass
        thin = t.code == gdb.TYPE_CODE_PTR and name.startswith("*mut ")
        if name.startswith("&") or thin:
            rec["k"] = ("mut" if name.startswith("&mut ") else "ref") if not thin else ref_kind(sym, real)
            if rec["k"] == "raw":
                return None
            if t.code == gdb.TYPE_CODE_PTR:
                target = int(value)
            else:  # fat pointer: &[T], &str, &dyn Trait
                target = None
                for field in ("data_ptr", "pointer"):
                    try:
                        target = int(value[field])
                        break
                    except (gdb.error, RuntimeError):
                        continue
            if target:
                rec["t"] = hex(target)
            return rec
        if name.startswith("*") or t.code in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_FLT, gdb.TYPE_CODE_BOOL, gdb.TYPE_CODE_CHAR):
            return None
        if re.match(r"^alloc::(?:rc::Rc|sync::Arc)<", name):
            ptr = value["ptr"]["pointer"]
            rec["k"] = "rc"
            rec["a"] = hex(int(ptr))
            strong = rc_strong(ptr.dereference())
            if strong is not None:
                rec["n"] = strong
            return rec
        rec["k"] = "own"
        addr = heap_pointer(value)
        if addr is not None:
            rec["a"] = hex(addr)
        return rec
    except (gdb.error, gdb.MemoryError, RuntimeError, ValueError, OverflowError, KeyError):
        return None

LET_DEST = re.compile(r"^\s*let\s+(?:mut\s+)?([A-Za-z_]\w*)\s*(?::[^=]+)?=[^=]")

def rust_return_place(frame, sym):
    """rustc describes a local that is the function's return place (`let mut v = Vec::new(); … v`)
    through the hidden return pointer, which gdb loses after the prologue ("optimized out"). When the
    caller is `let x = f(…);`, that return place is x's own slot: read the value there."""
    caller = frame.older()
    if caller is None:
        return None
    sal, _, real = user_sal(caller)
    if sal is None:
        return None
    m = LET_DEST.match(read_line_text(real, sal.line))
    if not m:
        return None
    name = m.group(1)
    try:
        dest = None
        # x's scope only begins after the call returns: probe the blocks just past the return address
        for offset in range(0, 256):
            block = gdb.block_for_pc(caller.pc() + offset)
            while block is not None and dest is None:
                for candidate in block:
                    if candidate.name == name and candidate.is_variable:
                        dest = candidate
                        break
                if block.function is not None:
                    break
                block = block.superblock
            if dest is not None:
                break
        if dest is None:
            return None
        value = dest.value(caller)
        if str(value.type.strip_typedefs()) != str(sym.type.strip_typedefs()):
            return None
        value.fetch_lazy()
        return value
    except (gdb.error, gdb.MemoryError, RuntimeError):
        return None

def frame_locals(frame, depth_idx, fname, line, heap, ptr_seen, addr_names, own=None, real=None):
    out = {}
    try:
        block = frame.block()
    except RuntimeError:
        return out
    scopes = []
    while block is not None:
        scopes.append(block)
        if block.function is not None:
            break
        block = block.superblock
    for scope in reversed(scopes):  # outer first; inner declarations shadow
        for sym in scope:
            if not (sym.is_variable or sym.is_argument) or sym.name.startswith("__"):
                continue
            if RUST and sym.name == "iter" and sym.is_variable:
                try:
                    if re.match(r"^(?:core|alloc|std)::", str(sym.type.strip_typedefs())):
                        continue  # desugared `for` loop iterator
                except (gdb.error, RuntimeError):
                    pass
            if sym.is_variable and sym.line:
                vkey = (depth_idx, fname, sym.name, sym.line)
                if line < sym.line:
                    continue
                if line == sym.line and vkey not in seen_vars:
                    # Declaration line stops before initialization completes; mark for next revisit.
                    seen_vars.add(vkey)
                    continue
                seen_vars.add(vkey)
            try:
                value = sym.value(frame)
                if RUST and value.is_optimized_out:
                    value = rust_return_place(frame, sym) or value
                out[sym.name] = fmt(value, heap, 0, ptr_seen, addr_names)
                if own is not None:
                    info = own_info(value, sym, real)
                    if info is not None:
                        own[sym.name] = info
            except (gdb.error, RuntimeError):
                continue
            if len(out) >= 32:
                return out
    return out

def func_name(frame):
    fn = frame.function()
    name = fn.name if fn is not None else (frame.name() or "?")
    if RUST:
        name = re.sub(r"^qnb_main::", "", name)
        name = re.sub(r"\{impl#\d+\}::", "", name)
        name = re.sub(r"\{closure#(\d+)\}", r"{closure}", name)
        return rust_name(name) or name
    return re.sub(r"\(.*\)$", "", name)

def snapshot():
    frames = []
    frame = gdb.newest_frame()
    while frame is not None:
        sal, ws_file, real = user_sal(frame)
        if sal is not None:
            frames.append((frame, sal, ws_file, real))
        frame = frame.older()
    frames.reverse()
    heap = {}
    stack = []
    ptr_seen = {}
    addr_names = collect_addr_names(frames)
    if RUST:
        load_heap_ranges()
    for idx, (frame, sal, ws_file, real) in enumerate(frames):
        name = func_name(frame)
        own = {} if RUST else None
        entry = {"file": ws_file, "func": name, "line": sal.line,
                 "locals": frame_locals(frame, idx, name, sal.line, heap, ptr_seen, addr_names, own, real)}
        if own:
            entry["own"] = own
        stack.append(entry)
    return stack, heap, frames

RETURN_EXPR = re.compile(r"^\s*return\s+([^;]+?)\s*;")
RUST_RETURN = re.compile(r"^\s*(?:return\s+)?([A-Za-z_][\w.]*(?:\s*[-+*/%]\s*[\w.]+)*)\s*;?\s*$")
RUST_KEYWORDS = {"break", "continue", "loop", "else", "true", "false", "None", "return"}

def rust_return_expr(real_path, line):
    text = read_line_text(real_path, line).split("//", 1)[0]
    following = ""
    for ahead in range(line + 1, line + 4):
        following = read_line_text(real_path, ahead).strip()
        if following:
            break
    stripped = text.strip()
    if not stripped.startswith("return ") and (stripped.endswith(";") or not following.startswith("}")):
        return None
    m = RUST_RETURN.match(text)
    if not m or m.group(1) in RUST_KEYWORDS:
        return None
    return m.group(1).strip()

def eval_return_hint(frame, real_path, line):
    if RUST:
        expr = rust_return_expr(real_path, line)
        if not expr:
            return None
    else:
        text = read_line_text(real_path, line)
        m = RETURN_EXPR.match(text)
        if not m:
            return None
        expr = m.group(1).strip()
    if any(tok in expr for tok in ("(", "++", "--", "=")):
        return None
    try:
        frame.select()
        val = gdb.parse_and_eval(expr)
        if val.is_optimized_out:
            return None
        info = fmt(val, {})
        if RUST and info.get("kind") == "prim":
            return clip(rust_brief(info), 60)
        if info.get("kind") == "prim":
            return clip(json.dumps(info["value"], ensure_ascii=False) if info.get("type") == "str" else str(info["value"]), 60)
        if info.get("kind") == "repr":
            return clip(info.get("text", ""), 60)
    except (gdb.error, RuntimeError):
        return None
    return None

def out_bytes():
    try:
        return os.path.getsize(OUT)
    except OSError:
        return 0

def emit(event, stack, heap, ret=None, sig=None):
    top = stack[-1]
    row = {"event": event, "file": top["file"], "line": top["line"], "func": top["func"],
           "stack": stack, "heap": heap, "out": out_bytes()}
    if ret is not None:
        row["ret"] = ret
    if sig is not None:
        row["signal"] = sig
    TRACE.write(json.dumps(row, ensure_ascii=False) + "\n")
    state["steps"] += 1

def alive():
    try:
        return gdb.selected_inferior().pid != 0 and gdb.selected_thread() is not None
    except gdb.error:
        return False

if RUST and RUST_ETC and os.path.isdir(RUST_ETC):
    # rustc ships pretty printers for String / Vec / VecDeque / HashMap / BTreeMap / Rc / RefCell …
    import sys
    sys.path.insert(0, RUST_ETC)
    try:
        import gdb_lookup
        gdb_lookup.register_printers(gdb.current_progspace())
    except Exception:
        pass

# Rust: no gdb "skip" — stepping over a skipped, partly inlined std call (array into_iter) can lose
# the step and run to the next breakpoint. Library frames are left with "finish" in the loop instead.
# "finish" printing a Rust enum return value can crash gdb 13 ("Recursive internal problem").
SKIPS = ("set print finish off",) if RUST else ("skip -rfu ^std::", "skip -rfu ^__gnu_cxx::", "skip -gfi /usr/include/*")
for command in ("set pagination off", "set confirm off", "set disable-randomization off",
                "set print thread-events off", "set startup-with-shell on") + SKIPS:
    try:
        gdb.execute(command, to_string=True)
    except gdb.error:
        pass
if os.path.exists("/usr/libexec/coreutils/libstdbuf.so"):
    # Unbuffered stdio so output written by a line shows up at that step, not at exit.
    gdb.execute("set environment LD_PRELOAD /usr/libexec/coreutils/libstdbuf.so", to_string=True)
    gdb.execute("set environment _STDBUF_O 0", to_string=True)
if RUST:
    gdb.execute("break %s" % (ENTRY_BREAK or "qnb_main::main"), to_string=True)
    for symbol in ("rust_panic", "std::panicking::rust_panic"):
        try:
            out = gdb.execute("break %s" % symbol, to_string=True)
            if "Breakpoint" in out:
                break
        except gdb.error:
            continue
else:
    gdb.execute("break main", to_string=True)
gdb.execute("run < /dev/null > %s 2> %s" % (OUT, os.environ["QNB_ERR"]), to_string=True)

def return_type(frame):
    try:
        fn = frame.function()
        return fn.type.target().strip_typedefs() if fn is not None else None
    except (gdb.error, RuntimeError, AttributeError):
        return None

def returned_scalar(rtype):
    """Just after `ret`, a scalar result is still in rax / xmm0: read it as the callee's return type."""
    if rtype is None or rtype.sizeof > 8:
        return None
    try:
        if rtype.code in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_BOOL, gdb.TYPE_CODE_CHAR):
            val = gdb.parse_and_eval("$rax").cast(rtype)
        elif rtype.code == gdb.TYPE_CODE_FLT:
            val = gdb.parse_and_eval("$xmm0.v2_double[0]" if rtype.sizeof == 8 else "$xmm0.v4_float[0]")
        else:
            return None
        info = fmt(val, {})
    except (gdb.error, RuntimeError):
        return None
    return clip(rust_brief(info), 60) if info.get("kind") in ("prim", "repr") else None

def called_from(frame, anchor):
    """True when `anchor` is an older frame of `frame` (a call), False after anchor returned."""
    try:
        probe = frame.older()
        for _ in range(400):
            if probe is None:
                return False
            if probe == anchor:
                return True
            probe = probe.older()
    except (gdb.error, RuntimeError):
        pass
    return False

def rust_step():
    """gdb's own `step` runs away in rustc output: returning into the middle of a line that continues
    into compiler-generated "line 0" code makes it step out of the whole function. Step instructions in
    user code instead, stop at the start of a different source line, and `finish` out of library code."""
    anchor = gdb.newest_frame()
    anchor_line = anchor.find_sal().line
    anchor_rtype = return_type(anchor)
    state["rust_ret"] = None
    for _ in range(60000):
        try:
            gdb.execute("stepi", to_string=True)
        except gdb.error:
            return
        if not alive() or state["signal"] or panicking():
            return
        frame = gdb.newest_frame()
        sal, _, _ = user_sal(frame)
        if sal is None:
            if frame.older() is None:
                return
            try:
                gdb.execute("finish", to_string=True)  # library / runtime code: run it to its return
            except gdb.error:
                return
            if not alive() or state["signal"] or panicking():
                return
            continue
        if frame != anchor:
            # Entered a user function (anchor = its header line, stop once the body starts) or returned
            # to the caller (anchor = the calling line, stop at the next line).
            if not called_from(frame, anchor):
                state["rust_ret"] = returned_scalar(anchor_rtype)
            anchor, anchor_line, anchor_rtype = frame, sal.line, return_type(frame)
            continue
        if sal.line == 0 or frame.pc() != sal.pc:
            continue
        if sal.line != anchor_line:
            return

def panicking():
    if not RUST:
        return False
    try:
        frame = gdb.newest_frame()
        for _ in range(4):
            if frame is None:
                break
            fn = frame.function()
            name = fn.name if fn is not None else (frame.name() or "")
            if name.endswith("rust_panic"):  # reached after the panic hook printed its message
                return True
            frame = frame.older()
    except gdb.error:
        pass
    return False

def panic_message():
    try:
        with open(os.environ["QNB_ERR"], encoding="utf-8", errors="replace") as fp:
            text = fp.read()
    except OSError:
        return "panic"
    lines = [ln for ln in text.splitlines() if ln.strip()]
    for index, ln in enumerate(lines):
        if "panicked at" in ln:
            m = re.search(r"panicked at '(.*)', (\S+)$", ln)  # Rust < 1.73: message on the same line
            if m:
                return clip("%s (%s)" % (m.group(1), m.group(2)), 200)
            nxt = lines[index + 1] if index + 1 < len(lines) and not lines[index + 1].startswith("note:") else ""
            return clip(("%s (%s)" % (nxt.strip(), ln.split("panicked at", 1)[1].strip().rstrip(":"))) if nxt else ln, 200)
    return "panic"

previous = last_stack = last_heap = pending_ret = None
while alive() and state["steps"] < MAX_STEPS:
    if panicking():
        stack, heap, _ = snapshot()
        state["panic"] = panic_message()
        if stack:
            emit("exception", stack, heap)
        state["done_signal"] = True
        break
    if state["signal"]:
        stack, heap, _ = snapshot()
        if stack:
            emit("exception", stack, heap, sig=state["signal"])
        state["done_signal"] = True
        break
    frame = gdb.selected_frame()
    sal, _, real = user_sal(frame)
    if sal is None:
        try:
            if frame.older() is None:
                break
            gdb.execute("finish", to_string=True)
        except gdb.error:
            break
        continue
    stack, heap, user_frames = snapshot()
    if state["signal"]:
        emit("exception", stack, heap, sig=state["signal"])
        state["done_signal"] = True
        break
    key = [(f["file"], f["func"], f["line"]) for f in stack]
    if key != previous:
        depth, prev_depth = len(stack), len(previous or [])
        if previous is not None and depth < prev_depth and last_stack is not None:
            emit("return", last_stack[:prev_depth], last_heap, ret=pending_ret)
            pending_ret = None
        emit("call" if depth > prev_depth else "line", stack, heap)
        previous, last_stack, last_heap = key, stack, heap
    hint_ret = eval_return_hint(user_frames[-1][0], real, sal.line) if user_frames else None
    if hint_ret is not None or RUST:
        pending_ret = hint_ret  # Rust: only the line right before the return may name the returned value
    if RUST:
        rust_step()
        if state.get("rust_ret") is not None:
            pending_ret = state["rust_ret"]
        continue
    try:
        gdb.execute("step", to_string=True)
    except gdb.error:
        break

if not state["done_signal"] and last_stack is not None and state["steps"] < MAX_STEPS:
    if state["signal"]:
        stack, heap, _ = snapshot()
        if stack:
            emit("exception", stack, heap, sig=state["signal"])
    elif last_stack:
        emit("return", last_stack, last_heap, ret=pending_ret)

if alive() and not state["signal"]:
    try:
        gdb.execute("delete", to_string=True)
        gdb.execute("continue", to_string=True)
    except gdb.error:
        pass
meta = {"exit": state["exit"]}
if state["signal"]:
    meta["signal"] = state["signal"]
if state.get("panic"):
    meta["panic"] = state["panic"]
TRACE.write(json.dumps(meta) + "\n")
TRACE.close()
'''

JDI_DEBUGGER = r'''
import com.sun.jdi.*;
import com.sun.jdi.connect.*;
import com.sun.jdi.event.*;
import com.sun.jdi.request.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;

public class QnbJdi {
  static PrintWriter trace; static int seq = 0; static long outBytes = 0; static int steps = 0;
  static String sourceName; static int maxSteps;
  static Map<String, String> fileMap = new HashMap<>();
  static String pendingRet = null;
  static final String[] EXCLUDES = {"java.*", "javax.*", "jdk.*", "sun.*", "com.sun.*", "kotlin.*"};

  public static void main(String[] a) throws Exception {
    String mainClass = a[0], classPath = a[1]; sourceName = a[2];
    trace = new PrintWriter(new OutputStreamWriter(new FileOutputStream(a[3]), StandardCharsets.UTF_8));
    FileOutputStream out = new FileOutputStream(a[4]); FileOutputStream err = new FileOutputStream(a[5]);
    maxSteps = Integer.parseInt(a[6]);
    if (a.length > 7) parseMap(a[7]);
    LaunchingConnector connector = Bootstrap.virtualMachineManager().defaultConnector();
    Map<String, Connector.Argument> args = connector.defaultArguments();
    args.get("main").setValue(mainClass);
    args.get("options").setValue("-cp " + classPath + " -Xmx192m -Xss2m -XX:+UseSerialGC -Dfile.encoding=UTF-8");
    VirtualMachine vm = connector.launch(args);
    Process process = vm.process();
    process.getOutputStream().close();
    Thread outPump = pump(process.getInputStream(), out, true), errPump = pump(process.getErrorStream(), err, false);
    EventRequestManager erm = vm.eventRequestManager();
    ClassPrepareRequest prepare = erm.createClassPrepareRequest();
    for (String ex : EXCLUDES) prepare.addClassExclusionFilter(ex);
    prepare.enable();
    ExceptionRequest uncaught = erm.createExceptionRequest(null, false, true);
    for (String ex : EXCLUDES) uncaught.addClassExclusionFilter(ex);
    uncaught.enable();
    boolean stepping = false; List<String> previous = null; String lastStack = null, lastHeap = null; int lastDepth = 0;
    EventQueue queue = vm.eventQueue();
    outer:
    while (true) {
      EventSet set = queue.remove();
      for (Event event : set) {
        if (event instanceof VMDeathEvent || event instanceof VMDisconnectEvent) break outer;
        if (event instanceof ClassPrepareEvent) {
          ReferenceType type = ((ClassPrepareEvent) event).referenceType();
          if (type.name().equals(mainClass)) {
            for (Method m : type.methodsByName("main")) {
              if (m.isStatic() && m.location() != null) erm.createBreakpointRequest(m.location()).enable();
            }
          }
        } else if (event instanceof BreakpointEvent && !stepping) {
          stepping = true;
          ThreadReference thread = ((BreakpointEvent) event).thread();
          StepRequest step = erm.createStepRequest(thread, StepRequest.STEP_LINE, StepRequest.STEP_INTO);
          for (String ex : EXCLUDES) step.addClassExclusionFilter(ex);
          step.enable();
          if (vm.canGetMethodReturnValues()) {
            MethodExitRequest mex = erm.createMethodExitRequest();
            for (String ex : EXCLUDES) mex.addClassExclusionFilter(ex);
            mex.addThreadFilter(thread);
            mex.enable();
          }
          Object[] r = record(thread, previous, lastStack, lastHeap, lastDepth);
          if (r != null) { previous = (List<String>) r[0]; lastStack = (String) r[1]; lastHeap = (String) r[2]; lastDepth = (Integer) r[3]; }
        } else if (event instanceof MethodExitEvent) {
          MethodExitEvent me = (MethodExitEvent) event;
          if (!"void".equals(me.method().returnTypeName()) && resolveLocationFile(me.location()) != null) {
            pendingRet = summarizeReturn(me.returnValue(), me.thread());
          }
        } else if (event instanceof StepEvent) {
          ThreadReference thread = ((StepEvent) event).thread();
          if (steps >= maxSteps) { event.request().disable(); continue; }
          Object[] r = record(thread, previous, lastStack, lastHeap, lastDepth);
          if (r != null) { previous = (List<String>) r[0]; lastStack = (String) r[1]; lastHeap = (String) r[2]; lastDepth = (Integer) r[3]; }
        } else if (event instanceof ExceptionEvent) {
          ExceptionEvent ex = (ExceptionEvent) event;
          ObjectReference exObj = ex.exception();
          String detail = exObj.referenceType().name();
          Field msgField = exObj.referenceType().fieldByName("detailMessage");
          if (msgField != null) {
            Value mv = exObj.getValue(msgField);
            if (mv instanceof StringReference) detail += ": " + ((StringReference) mv).value();
          }
          recordException(ex.thread(), detail);
          trace.println("{\"exception\":" + esc(detail, 200) + "}");
        }
      }
      set.resume();
    }
    if (lastStack != null && steps < maxSteps) {
      emitLine("return", lastLine(lastStack), lastFunc(lastStack), lastFile(lastStack), lastStack, lastHeap, pendingRet);
      pendingRet = null;
    }
    outPump.join(2000); errPump.join(2000);
    int code = process.waitFor();
    trace.println("{\"exit\":" + code + "}");
    trace.close();
  }

  static void parseMap(String jsonText) {
    java.util.regex.Matcher m = java.util.regex.Pattern.compile("\"([^\"]+)\"\\s*:\\s*\"([^\"]+)\"").matcher(jsonText);
    while (m.find()) fileMap.put(m.group(1), m.group(2));
  }

  static String resolveLocationFile(Location l) {
    try {
      String sp = l.sourcePath().replace('\\', '/');
      if (fileMap.containsKey(sp)) return fileMap.get(sp);
    } catch (AbsentInformationException ignored) { }
    try {
      String sn = l.sourceName();
      if (fileMap.containsKey(sn)) return fileMap.get(sn);
      if (sourceName.equals(sn)) return fileMap.getOrDefault(sn, "/" + sn);
    } catch (AbsentInformationException ignored) { }
    return null;
  }

  static String summarizeReturn(Value v, ThreadReference thread) {
    if (v == null) return "null";
    if (v instanceof BooleanValue || v instanceof PrimitiveValue) return v.toString();
    if (v instanceof StringReference) return esc(((StringReference) v).value(), 60);
    if (v instanceof ObjectReference) return keyText(v, thread);
    return String.valueOf(v);
  }

  static volatile long lastOutputAt = 0;

  /* The target is suspended at a step: give the pump thread a moment to copy what was already
   * printed. (available() cannot be used: it blocks on the stream lock held by the pump's read.) */
  static void settleOutput() {
    try {
      Thread.sleep(2);
      long deadline = System.nanoTime() + 30_000_000L;
      while (System.nanoTime() < deadline && System.nanoTime() - lastOutputAt < 5_000_000L) Thread.sleep(1);
    } catch (InterruptedException ignored) { }
  }

  static String keyText(Value k, ThreadReference thread) {
    if (k == null) return "null";
    if (k instanceof StringReference) return ((StringReference) k).value();
    if (k instanceof PrimitiveValue) return k.toString();
    ObjectReference o = (ObjectReference) k;
    Field value = o.referenceType().fieldByName("value");
    if (o.referenceType().name().startsWith("java.lang.") && value != null) return String.valueOf(o.getValue(value));
    Value text = invoke(o, thread, "toString", "()Ljava/lang/String;");
    return text instanceof StringReference ? ((StringReference) text).value() : o.referenceType().name().replaceAll(".*[.$]", "");
  }

  static Thread pump(InputStream in, OutputStream sink, boolean count) {
    Thread t = new Thread(() -> {
      byte[] buf = new byte[8192]; int n;
      try { while ((n = in.read(buf)) > 0) { sink.write(buf, 0, n); sink.flush(); if (count) { synchronized (QnbJdi.class) { outBytes += n; } lastOutputAt = System.nanoTime(); } } }
      catch (IOException ignored) { }
    });
    t.setDaemon(true); t.start(); return t;
  }

  static void recordException(ThreadReference thread, String detail) {
    Object[] res = capture(thread);
    if (res == null) return;
    String stack = (String) res[1], heap = (String) res[2];
    List<Object[]> snap = (List<Object[]>) res[3];
    Object[] top = snap.get(snap.size() - 1);
    emitLine("exception", (Integer) top[1], (String) top[0], (String) top[5], stack, heap, null);
  }

  static Object[] capture(ThreadReference thread) {
    List<Object[]> snap = new ArrayList<>();  // {func, line, this, names, values, file}
    try {
      List<StackFrame> frames = thread.frames();
      for (int i = frames.size() - 1; i >= 0; i--) {
        StackFrame f = frames.get(i);
        Location l = f.location();
        String wsFile = resolveLocationFile(l);
        if (wsFile == null) continue;
        List<String> names = new ArrayList<>(); List<Value> values = new ArrayList<>();
        try {
          List<LocalVariable> vars = f.visibleVariables();
          if (vars.size() > 24) vars = vars.subList(0, 24);
          Map<LocalVariable, Value> got = f.getValues(vars);
          for (LocalVariable v : vars) { names.add(v.name()); values.add(got.get(v)); }
        } catch (AbsentInformationException ignored) { }
        String func = l.declaringType().name().replaceAll(".*[.$]", "") + "." + l.method().name();
        snap.add(new Object[]{func, l.lineNumber(), f.thisObject(), names, values, wsFile});
      }
    } catch (IncompatibleThreadStateException | InvalidStackFrameException e) {
      return null;
    }
    if (snap.isEmpty()) return null;
    List<String> key = new ArrayList<>();
    for (Object[] f : snap) key.add(f[5] + ":" + f[0] + ":" + f[1]);
    Map<ObjectReference, String> seen = new HashMap<>();
    StringBuilder heap = new StringBuilder(), stack = new StringBuilder();
    for (Object[] f : snap) {
      StringBuilder locals = new StringBuilder("{");
      int n = 0;
      if (f[2] != null) { locals.append("\"this\":").append(show((Value) f[2], heap, seen, 0, thread)); n++; }
      List<String> names = (List<String>) f[3]; List<Value> values = (List<Value>) f[4];
      for (int i = 0; i < names.size(); i++) {
        locals.append(n++ > 0 ? "," : "").append(esc(names.get(i), 60)).append(":").append(show(values.get(i), heap, seen, 0, thread));
      }
      stack.append(stack.length() > 0 ? "," : "").append("{\"file\":").append(esc((String) f[5], 240))
          .append(",\"func\":").append(esc((String) f[0], 120)).append(",\"line\":").append(f[1]).append(",\"locals\":").append(locals).append("}}");
    }
    return new Object[]{key, stack.toString(), heap.toString(), snap};
  }

  static Object[] record(ThreadReference thread, List<String> previous, String lastStack, String lastHeap, int lastDepth) {
    Object[] cap = capture(thread);
    if (cap == null) return null;
    List<String> key = (List<String>) cap[0];
    if (key.equals(previous)) return null;
    String stack = (String) cap[1], heap = (String) cap[2];
    List<Object[]> snap = (List<Object[]>) cap[3];
    Object[] top = snap.get(snap.size() - 1);
    int depth = snap.size();
    if (previous != null && depth < lastDepth && lastStack != null) {
      emitLine("return", lastLine(lastStack), lastFunc(lastStack), lastFile(lastStack), lastStack, lastHeap, pendingRet);
      pendingRet = null;
    }
    emitLine(depth > lastDepth ? "call" : "line", (Integer) top[1], (String) top[0], (String) top[5], stack, heap, null);
    return new Object[]{key, stack, heap, depth};
  }

  static int lastLine(String stack) { java.util.regex.Matcher m = java.util.regex.Pattern.compile("\"line\":(\\d+)").matcher(stack); int v = 0; while (m.find()) v = Integer.parseInt(m.group(1)); return v; }
  static String lastFunc(String stack) { java.util.regex.Matcher m = java.util.regex.Pattern.compile("\"func\":\"([^\"]*)\"").matcher(stack); String v = "?"; while (m.find()) v = m.group(1); return v; }
  static String lastFile(String stack) { java.util.regex.Matcher m = java.util.regex.Pattern.compile("\"file\":\"([^\"]*)\"").matcher(stack); String v = "/" + sourceName; while (m.find()) v = m.group(1); return v; }

  static void emitLine(String event, int line, String func, String file, String stack, String heap, String ret) {
    settleOutput();
    long out; synchronized (QnbJdi.class) { out = outBytes; }
    String retPart = ret != null ? ",\"ret\":" + esc(ret, 80) : "";
    trace.println("{\"event\":\"" + event + "\",\"file\":" + esc(file, 240) + ",\"line\":" + line + ",\"func\":" + esc(func, 120)
        + ",\"stack\":[" + stack + "],\"heap\":{" + heap + "},\"out\":" + out + retPart + "}");
    trace.flush();
    steps++;
  }

  static String esc(String s, int limit) {
    StringBuilder b = new StringBuilder("\""); int n = 0;
    for (int i = 0; i < s.length(); i++) { char c = s.charAt(i);
      if (++n > limit) { b.append('…'); break; }
      switch (c) { case '"': b.append("\\\""); break; case '\\': b.append("\\\\"); break; case '\n': b.append("\\n"); break; case '\r': b.append("\\r"); break; case '\t': b.append("\\t"); break;
        default: if (c < 0x20) b.append(String.format("\\u%04x", (int) c)); else b.append(c); } }
    return b.append('"').toString();
  }

  static String prim(String type, String value) { return "{\"kind\":\"prim\",\"type\":\"" + type + "\",\"value\":" + value + "}"; }
  static String repr(String type, String text) { return "{\"kind\":\"repr\",\"type\":" + esc(type, 80) + ",\"text\":" + esc(text, 120) + "}"; }

  static Value invoke(ObjectReference obj, ThreadReference thread, String name, String signature) {
    try {
      Method m = obj.referenceType().methodsByName(name, signature).stream().findFirst().orElse(null);
      if (m == null) { for (Method c : ((ClassType) obj.referenceType()).allMethods()) if (c.name().equals(name) && c.signature().equals(signature)) { m = c; break; } }
      return m == null ? null : obj.invokeMethod(thread, m, Collections.emptyList(), ObjectReference.INVOKE_SINGLE_THREADED);
    } catch (Exception e) { return null; }
  }

  static boolean isA(ReferenceType type, String iface) {
    if (!(type instanceof ClassType)) return false;
    for (InterfaceType i : ((ClassType) type).allInterfaces()) if (i.name().equals(iface)) return true;
    return false;
  }

  static String show(Value v, StringBuilder heap, Map<ObjectReference, String> seen, int depth, ThreadReference thread) {
    if (v == null) return repr("null", "null");
    if (v instanceof BooleanValue) return prim("bool", String.valueOf(((BooleanValue) v).value()));
    if (v instanceof CharValue) return prim("char", esc(String.valueOf(((CharValue) v).value()), 4));
    if (v instanceof IntegerValue || v instanceof LongValue || v instanceof ShortValue || v instanceof ByteValue) return prim("int", v.toString());
    if (v instanceof DoubleValue || v instanceof FloatValue) { double d = ((PrimitiveValue) v).doubleValue(); return Double.isNaN(d) || Double.isInfinite(d) ? repr("float", String.valueOf(d)) : prim("float", String.valueOf(d)); }
    if (v instanceof StringReference) return prim("str", esc(((StringReference) v).value(), 120));
    ObjectReference obj = (ObjectReference) v;
    String type = obj.referenceType().name().replaceAll(".*[.$]", "");
    if (obj.referenceType().name().startsWith("java.lang.") && obj.referenceType() instanceof ClassType) {
      Field value = obj.referenceType().fieldByName("value");
      if (value != null && obj.getValue(value) instanceof PrimitiveValue) return show(obj.getValue(value), heap, seen, depth, thread);
    }
    String known = seen.get(obj);
    if (known != null) return "{\"kind\":\"ref\",\"id\":\"" + known + "\"}";
    if (depth >= 7 || seen.size() >= 90) return repr(type, "…");
    String id = "obj_" + (++seq); seen.put(obj, id);
    StringBuilder items = new StringBuilder(); int n = 0, len; boolean fields = false;
    if (obj instanceof ArrayReference) {
      ArrayReference arr = (ArrayReference) obj; len = arr.length();
      type = arr.referenceType().name().replaceAll(".*[.$]", "");
      for (Value item : arr.getValues(0, Math.min(len, 12))) items.append(n++ > 0 ? "," : "").append(show(item, heap, seen, depth + 1, thread));
    } else if (isA(obj.referenceType(), "java.util.Map")) {
      fields = true;
      Value entries = invoke(obj, thread, "entrySet", "()Ljava/util/Set;");
      Value array = entries instanceof ObjectReference ? invoke((ObjectReference) entries, thread, "toArray", "()[Ljava/lang/Object;") : null;
      len = array instanceof ArrayReference ? ((ArrayReference) array).length() : 0;
      if (array instanceof ArrayReference) for (Value e : ((ArrayReference) array).getValues(0, Math.min(len, 12))) {
        ObjectReference entry = (ObjectReference) e;
        Value k = invoke(entry, thread, "getKey", "()Ljava/lang/Object;"), val = invoke(entry, thread, "getValue", "()Ljava/lang/Object;");
        items.append(n++ > 0 ? "," : "").append("[").append(esc(keyText(k, thread), 40)).append(",").append(show(val, heap, seen, depth + 1, thread)).append("]");
      }
    } else if (isA(obj.referenceType(), "java.util.Collection")) {
      Value array = invoke(obj, thread, "toArray", "()[Ljava/lang/Object;");
      len = array instanceof ArrayReference ? ((ArrayReference) array).length() : 0;
      if (array instanceof ArrayReference) for (Value item : ((ArrayReference) array).getValues(0, Math.min(len, 12))) items.append(n++ > 0 ? "," : "").append(show(item, heap, seen, depth + 1, thread));
    } else {
      fields = true; len = 0;
      for (Field f : obj.referenceType().allFields()) {
        if (f.isStatic() || f.isSynthetic()) continue;
        if (len++ >= 12) continue;
        items.append(n++ > 0 ? "," : "").append("[").append(esc(f.name(), 40)).append(",").append(show(obj.getValue(f), heap, seen, depth + 1, thread)).append("]");
      }
    }
    heap.append(heap.length() > 0 ? "," : "").append("\"").append(id).append("\":{\"id\":\"").append(id).append("\",\"type\":").append(esc(type, 80))
        .append(",\"length\":").append(len).append(fields ? ",\"fields\":[" : ",\"items\":[").append(items).append("],\"truncated\":").append(len > 12).append("}");
    return "{\"kind\":\"ref\",\"id\":\"" + id + "\"}";
  }
}
'''

RUNNER = r'''
import base64, hashlib, json, os, re, shutil, subprocess, tempfile, zlib
cfg = json.loads(zlib.decompress(base64.b64decode(%(cfg)r)).decode())
lang = cfg["language"]
temp_base = "/tmp" if os.path.isdir("/tmp") and os.access("/tmp", os.W_OK) else tempfile.gettempdir()
work = tempfile.mkdtemp(prefix="qnb-step-", dir=temp_base)
stage = os.path.join(work, "src")
os.makedirs(stage, exist_ok=True)
result = {"exitCode": 1, "stdout": "", "stderr": "", "trace": [], "note": "", "sources": {}}
paths = {k: os.path.join(work, k) for k in ("trace.jsonl", "stdout.txt", "stderr.txt")}

CPP_EXTS = {".c", ".cc", ".cpp", ".cxx", ".c++", ".h", ".hh", ".hpp", ".hxx", ".h++", ".ipp", ".tpp"}
CPP_SRCS = {".cc", ".cpp", ".cxx", ".c++"}
SKIP_DIRS = {"build", "target", "out", "node_modules", "__pycache__", "dist"}
MAIN_SIG = re.compile(r"(?:^|\s)(?:int|void|auto)\s+main\s*\(")
STRIP_COMMENTS = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"', re.S)

def clip(text, n=20000):
    return text if len(text) <= n else text[:n] + "\n…(생략)"

def need(tool, message):
    if not shutil.which(tool):
        result["stderr"] = message; result["note"] = "nodebugger"; raise SystemExit

def stage_project():
    file_map = {}
    project_dir = cfg.get("projectDir") or ""
    ws_base = cfg.get("projectWs") or "/"
    if not ws_base.endswith("/"):
        ws_base += "/"
    allowed = CPP_EXTS if lang == "cpp" else {".rs"} if lang == "rust" else {".java"}
    total_bytes, count = 0, 0
    if os.path.isdir(project_dir):
        for root, dirs, files in os.walk(project_dir):
            rel_dir = os.path.relpath(root, project_dir)
            depth = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
            dirs[:] = [d for d in sorted(dirs) if not d.startswith(".") and d not in SKIP_DIRS] if depth < 1 else []
            for fname in sorted(files):
                if fname.startswith(".") or os.path.splitext(fname)[1].lower() not in allowed:
                    continue
                if count >= 32:
                    break
                full = os.path.join(root, fname)
                try:
                    sz = os.path.getsize(full)
                    if sz > 131072 or total_bytes + sz > 524288:
                        continue
                    data = open(full, "r", encoding="utf-8", errors="replace").read()
                except OSError:
                    continue
                rel = fname if rel_dir == "." else (rel_dir.replace(os.sep, "/") + "/" + fname)
                dst = os.path.join(stage, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                open(dst, "w", encoding="utf-8").write(data)
                ws_path = ws_base + rel
                file_map[rel] = ws_path
                result["sources"][ws_path] = data
                total_bytes += sz; count += 1
    entry_rel = cfg["fileName"] if lang in ("cpp", "rust") else (cfg["className"] + ".java")
    entry_ws = cfg.get("filePath") or (ws_base + entry_rel)
    entry_dst = os.path.join(stage, entry_rel)
    os.makedirs(os.path.dirname(entry_dst), exist_ok=True)
    open(entry_dst, "w", encoding="utf-8").write(cfg["source"])
    file_map[entry_rel] = entry_ws
    result["sources"][entry_ws] = cfg["source"]
    return file_map, entry_rel, entry_dst

RUST_MAIN = re.compile(r"(?m)^\s*(?:pub\s+)?fn\s+main\s*\(")
RUST_NOISE = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', re.S)

def rust_crate_root(entry_rel):
    """A module file (graph.rs) has no main: build the crate from main.rs beside it instead."""
    if RUST_MAIN.search(RUST_NOISE.sub(" ", cfg["source"])):
        return entry_rel
    folder = os.path.dirname(entry_rel)
    for name in ("main.rs", "lib.rs"):
        rel = (folder + "/" + name) if folder else name
        if name == "main.rs" and rel != entry_rel and os.path.exists(os.path.join(stage, rel)):
            return rel
    return entry_rel

USER_MAIN = re.compile(r"(?m)^(\s*)(pub(?:\([^)]*\))?\s+)?fn\s+main\s*\(")
SHOW_RET = """    struct __QnbShow<'a, T>(&'a T);
    trait __QnbViaDebug { fn __qnb_show(&self) -> String; }
    impl<'a, T: std::fmt::Debug> __QnbViaDebug for __QnbShow<'a, T> { fn __qnb_show(&self) -> String { format!("{:?}", self.0) } }
    trait __QnbViaAny { fn __qnb_show(&self) -> String; }
    impl<'a, T> __QnbViaAny for &__QnbShow<'a, T> { fn __qnb_show(&self) -> String { String::from("(Debug 미구현 타입)") } }
"""

def line_count(text):
    return len(text.splitlines())

def read_text(path):
    with open(path, encoding="utf-8") as fp:
        return fp.read()

def write_text(path, text):
    with open(path, "w", encoding="utf-8") as fp:
        fp.write(text)

def add_function_harness(entry, entry_rel, root_rel):
    """Function-level debugging: append `__qnb_entry()` to the debugged file — it binds the chosen
    argument expressions (one line each, so a compile error names the parameter), calls the function
    and reports the result on stderr — and make the crate's main call it. The user's own main is
    renamed but kept, so nothing else in the crate changes. Returns {staged rel path: last user line}."""
    entry_path = os.path.join(stage, entry_rel)
    text = read_text(entry_path)
    hide = {entry_rel: line_count(text)}
    if not text.endswith("\n"):
        text += "\n"
    lines = ["#[allow(unused, unused_mut, unused_parens, non_snake_case, non_camel_case_types)]",
             "pub(crate) fn __qnb_entry() {"]
    harness = {}
    args = []
    first = line_count(text) + 1
    if entry.get("self") is not None:
        harness[first + len(lines)] = "self"
        lines.append("    let mut __qnb_self = %%s;" %% entry["self"])
    for index, (name, expr) in enumerate(entry.get("args") or []):
        harness[first + len(lines)] = name
        lines.append("    let __qnb_arg%%d = %%s;" %% (index, expr))
        args.append("__qnb_arg%%d" %% index)
    if entry.get("self") is not None:
        call = "__qnb_self.%%s(%%s)" %% (entry["name"], ", ".join(args))
    elif entry.get("implType"):
        call = "%%s::%%s(%%s)" %% (entry["implType"], entry["name"], ", ".join(args))
    else:
        call = "%%s(%%s)" %% (entry["name"], ", ".join(args))
    harness[first + len(lines)] = "call"
    lines.append("    let __qnb_ret = %%s;" %% call)
    lines.append(SHOW_RET.rstrip("\n"))
    lines.append('    eprintln!("\\u{1}QNB_RET {}", (&__QnbShow(&__qnb_ret)).__qnb_show());')
    lines.append("}")
    text += "\n".join(lines) + "\n"
    if root_rel == entry_rel:
        root_text, root_path = text, entry_path
    else:
        root_path = os.path.join(stage, root_rel)
        root_text = read_text(root_path)
        hide[root_rel] = line_count(root_text)
        if not root_text.endswith("\n"):
            root_text += "\n"
    root_text = USER_MAIN.sub(lambda m: "%%s%%sfn __qnb_user_main(" %% (m.group(1), m.group(2) or ""), root_text, count=1)
    module = ""
    if root_rel != entry_rel:
        rel = os.path.relpath(os.path.join(stage, entry_rel), os.path.dirname(root_path)).replace(os.sep, "/")
        parts = rel[:-3].split("/")
        if parts[-1] == "mod":
            parts.pop()
        module = "crate::" + "::".join(parts) + "::"
    root_text += "fn main() { %%s__qnb_entry(); }\n" %% module
    if root_rel != entry_rel:
        write_text(entry_path, text)
    write_text(root_path, root_text)
    result["harness"] = {"file": cfg.get("filePath"), "lines": {str(k): v for k, v in harness.items()}}
    return hide

def has_main_fn(src_text):
    cleaned = STRIP_COMMENTS.sub(" ", src_text)
    return bool(MAIN_SIG.search(cleaned))

UPGRADE = "VM 이미지에 디버거가 없습니다. 관리자가 deploy/guest/Dockerfile로 VM 이미지를 갱신해야 합니다."
try:
    file_map, entry_rel, src = stage_project()
    if lang == "cpp":
        need("g++", "VM에 g++ 컴파일러가 없습니다.")
        need("gdb", UPGRADE + " (gdb)")
        compile_inputs = [src]
        for rel in sorted(file_map):
            if rel == entry_rel or "/" in rel:
                continue
            if os.path.splitext(rel)[1].lower() in CPP_SRCS:
                cand = os.path.join(stage, rel)
                try:
                    txt = open(cand, encoding="utf-8", errors="replace").read()
                except OSError:
                    continue
                if not has_main_fn(txt):
                    compile_inputs.append(cand)
                    if len(compile_inputs) >= 12:
                        break
        exe = os.path.join(work, "program")
        p = subprocess.run(["g++", "-std=c++17", "-g", "-O0", "-fno-omit-frame-pointer", "-I", stage, "-o", exe, *compile_inputs],
                           capture_output=True, text=True, timeout=90)
        if p.returncode:
            err_msg = p.stderr.replace(stage + "/", cfg.get("projectWs", "/") + ("" if cfg.get("projectWs", "/").endswith("/") else "/"))
            err_msg = err_msg.replace(work + "/", "")
            result["stderr"] = clip(err_msg); result["note"] = "compile"; raise SystemExit
        driver = os.path.join(work, "driver.py")
        open(driver, "w").write(cfg["driver"])
        env = dict(os.environ, QNB_STAGE_ROOT=stage, QNB_ENTRY_REL=entry_rel, QNB_FILE_MAP=json.dumps(file_map),
                   QNB_TRACE=paths["trace.jsonl"], QNB_OUT=paths["stdout.txt"], QNB_ERR=paths["stderr.txt"],
                   QNB_MAX_STEPS=str(cfg["maxSteps"]))
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        cmd = ["timeout", str(cfg["timeout"]), "gdb", "-q", "-batch", "-nx", "-x", driver, exe]
    elif lang == "rust":
        need("rustc", UPGRADE + " (rustc)")
        need("gdb", UPGRADE + " (gdb)")
        root_rel = rust_crate_root(entry_rel)
        hide = add_function_harness(cfg["entry"], entry_rel, root_rel) if cfg.get("entry") else {}
        exe = os.path.join(work, "program")
        p = subprocess.run(["rustc", "--edition", "2021", "-g", "-C", "opt-level=0", "-C", "debug-assertions=on",
                            "-C", "overflow-checks=on", "--crate-name", "qnb_main", "--crate-type", "bin",
                            "-A", "dead_code", "-A", "unused", "-o", exe, os.path.join(stage, root_rel)],
                           capture_output=True, text=True, timeout=120, cwd=stage)
        if p.returncode:
            err_msg = p.stderr.replace(stage + "/", cfg.get("projectWs", "/") + ("" if cfg.get("projectWs", "/").endswith("/") else "/"))
            err_msg = err_msg.replace(work + "/", "")
            result["stderr"] = clip(err_msg); result["note"] = "compile"; raise SystemExit
        sysroot = subprocess.run(["rustc", "--print", "sysroot"], capture_output=True, text=True, timeout=30).stdout.strip()
        driver = os.path.join(work, "driver.py")
        open(driver, "w").write(cfg["driver"])
        env = dict(os.environ, QNB_STAGE_ROOT=stage, QNB_ENTRY_REL=root_rel, QNB_FILE_MAP=json.dumps(file_map),
                   QNB_TRACE=paths["trace.jsonl"], QNB_OUT=paths["stdout.txt"], QNB_ERR=paths["stderr.txt"],
                   QNB_MAX_STEPS=str(cfg["maxSteps"]), QNB_LANG="rust",
                   QNB_RUST_ETC=os.path.join(sysroot, "lib", "rustlib", "etc"), RUST_BACKTRACE="0",
                   QNB_HIDE_AFTER=json.dumps(hide),
                   QNB_ENTRY_BREAK=("%%s:%%d" %% (os.path.join(stage, entry_rel), cfg["entry"]["line"])) if cfg.get("entry") else "")
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        cmd = ["timeout", str(cfg["timeout"]), "gdb", "-q", "-batch", "-nx", "-x", driver, exe]
    else:
        need("javac", UPGRADE + " (JDK)")
        classes = os.path.join(work, "classes"); os.makedirs(classes)
        p = subprocess.run(["javac", "-g", "-encoding", "UTF-8", "-nowarn", "-sourcepath", stage, "-d", classes, src],
                           capture_output=True, text=True, timeout=120)
        if p.returncode:
            err_msg = p.stderr.replace(stage + "/", cfg.get("projectWs", "/") + ("" if cfg.get("projectWs", "/").endswith("/") else "/"))
            err_msg = err_msg.replace(work + "/", "")
            result["stderr"] = clip(err_msg); result["note"] = "compile"; raise SystemExit
        digest = hashlib.sha256(cfg["jdi"].encode()).hexdigest()[:16]
        tool = os.path.join(temp_base, "qnb-jdi-" + digest)
        if not os.path.exists(os.path.join(tool, "QnbJdi.class")):
            staging = tempfile.mkdtemp(prefix="qnb-jdi-build-", dir=temp_base)
            open(os.path.join(staging, "QnbJdi.java"), "w").write(cfg["jdi"])
            p = subprocess.run(["javac", "-nowarn", "-d", staging, os.path.join(staging, "QnbJdi.java")], capture_output=True, text=True, timeout=120)
            if p.returncode:
                result["stderr"] = "디버거를 준비하지 못했습니다.\n" + p.stderr; raise SystemExit
            try:
                os.rename(staging, tool)
            except OSError:
                shutil.rmtree(staging, ignore_errors=True)
        cmd = ["timeout", str(cfg["timeout"]), "java", "-Xmx192m", "-XX:+UseSerialGC", "-cp", tool, "QnbJdi",
               cfg["mainClass"], classes, cfg["className"] + ".java",
               paths["trace.jsonl"], paths["stdout.txt"], paths["stderr.txt"], str(cfg["maxSteps"]), json.dumps(file_map)]
        env = dict(os.environ)
    cwd = cfg["cwd"] if os.path.isdir(cfg["cwd"]) else work
    try:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, cwd=cwd, timeout=cfg["timeout"] + 10)
        debugger_err = p.stderr
        timed_out = p.returncode == 124
    except subprocess.TimeoutExpired:
        debugger_err, timed_out = "", True
    exit_code = None
    if os.path.exists(paths["trace.jsonl"]):
        with open(paths["trace.jsonl"], encoding="utf-8", errors="replace") as fp:
            for line in fp:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if "exit" in item:
                    exit_code = item["exit"]
                    if "signal" in item:
                        result["signal"] = item["signal"]
                    if "panic" in item:
                        result["panic"] = item["panic"]
                elif "exception" in item:
                    result["exception"] = item["exception"]
                else:
                    if "signal" in item and "signal" not in result:
                        result["signal"] = item["signal"]
                    result["trace"].append(item)
    raw = open(paths["stdout.txt"], "rb").read() if os.path.exists(paths["stdout.txt"]) else b""
    err = open(paths["stderr.txt"], encoding="utf-8", errors="replace").read() if os.path.exists(paths["stderr.txt"]) else ""
    ws_base = cfg.get("projectWs", "/") + ("" if cfg.get("projectWs", "/").endswith("/") else "/")
    err = err.replace(stage + "/", ws_base)
    kept = []
    for ln in err.splitlines():
        if ln.startswith("\x01QNB_RET "):
            result["ret"] = clip(ln[len("\x01QNB_RET "):], 2000)
        else:
            kept.append(ln)
    err = "\n".join(kept)
    if result.get("panic"):
        result["panic"] = result["panic"].replace(stage + "/", ws_base)
    if timed_out:
        err += "\n[QNB] 실행 시간 제한(%%d초)을 초과해 중단했습니다." %% cfg["timeout"]
        exit_code = 124
    if result.get("signal") and exit_code in (0, None):
        sig_codes = {"SIGSEGV": 139, "SIGABRT": 134, "SIGFPE": 136, "SIGBUS": 135}
        exit_code = sig_codes.get(result["signal"], 1)
    if exit_code is None and not result["trace"]:
        err += "\n" + debugger_err[-2000:]
    result["exitCode"] = 0 if exit_code in (0, None) and not timed_out and not result.get("exception") and not result.get("signal") else (exit_code or 1)
    result["stdout"] = clip(raw.decode("utf-8", "replace"))
    result["stdoutBytes"] = base64.b64encode(raw[:200000]).decode()
    result["stderr"] = clip(err.strip())
except SystemExit:
    pass
finally:
    shutil.rmtree(work, ignore_errors=True)
payload = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
print("QNBZ:" + base64.b64encode(zlib.compress(payload, 6)).decode("ascii"))
'''


JAVA_CLASS = re.compile(r"\bpublic\s+(?:(?:final|abstract|sealed|strictfp)\s+)*(?:class|interface|enum|record)\s+([A-Za-z_$][\w$]*)")
JAVA_DECL = re.compile(r"\b(?:class|interface|enum|record)\s+([A-Za-z_$][\w$]*)[^{;]*\{")
JAVA_NOISE = re.compile(r'//[^\n]*|/\*.*?\*/|"""(?:\\.|[^\\])*?"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])+\'', re.S)
DIAG_PATTERN = re.compile(r"^([^\s:][^:\n]*):(\d+):(?:(\d+):)?\s*(?:fatal\s+)?error:\s*(.+)$", re.M)
RUST_DIAG = re.compile(r"^error(?:\[(E\d+)\])?:\s*(.+)\n\s*--> ([^\n]+?):(\d+):(\d+)\s*$", re.M)


def _decode_runner_output(text):
    line = (text or "").strip().splitlines()[-1]
    if line.startswith("QNBZ:"):
        raw = zlib.decompress(base64.b64decode(line[5:])).decode("utf-8")
        return json.loads(raw)
    return json.loads(line)


def _java_names(source, file_path):
    """(public top-level class → file name, binary name of the class that declares main)."""
    match = JAVA_CLASS.search(source)
    class_name = match.group(1) if match else re.sub(r"\W", "_", file_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]) or "Main"
    # Blank out comments and literals (same length) so braces can be matched safely.
    code = JAVA_NOISE.sub(lambda m: " " * len(m.group(0)), source)
    spans = []
    for decl in JAVA_DECL.finditer(code):
        open_at = decl.end() - 1
        depth, close_at = 0, len(code)
        for index in range(open_at, len(code)):
            if code[index] == "{":
                depth += 1
            elif code[index] == "}":
                depth -= 1
                if depth == 0:
                    close_at = index
                    break
        spans.append((open_at, close_at, decl.group(1)))
    main = re.search(r"\bstatic\s+(?:final\s+)?(?:public\s+)?void\s+main\s*\(", code)
    if not main:
        return class_name, class_name
    owners = [span for span in spans if span[0] < main.start() < span[1]]
    if not owners:
        return class_name, class_name
    owners.sort(key=lambda span: span[0])  # outermost first
    return class_name, "$".join(name for _, _, name in owners)


def _diagnostics(stderr):
    for match in DIAG_PATTERN.finditer(stderr or ""):
        yield match.group(1), match.group(2), match.group(3), match.group(4).strip()
    for match in RUST_DIAG.finditer(stderr or ""):
        code = f"[{match.group(1)}] " if match.group(1) else ""
        yield match.group(3).strip(), match.group(4), match.group(5), code + match.group(2).strip()


def _parse_compile_errors(stderr, primary_path):
    errors = []
    seen = set()
    for raw_file, line_str, col_str, msg in _diagnostics(stderr):
        if raw_file.startswith("/workspace/"):
            raw_file = raw_file[10:]
        elif not raw_file.startswith("/"):
            raw_dir = posixpath.dirname(primary_path)
            raw_file = posixpath.join(raw_dir if raw_dir != "/" else "", raw_file)
            if not raw_file.startswith("/"):
                raw_file = "/" + raw_file
        line = int(line_str)
        col = int(col_str) if col_str else None
        key = (raw_file, line, msg)
        if key not in seen:
            seen.add(key)
            errors.append({"file": raw_file, "line": line, "column": col, "message": msg[:240]})
        if len(errors) >= 12:
            break
    return errors


def _format_val_brief(val, heap):
    if not isinstance(val, dict):
        return str(val)
    if val.get("kind") == "prim":
        return json.dumps(val.get("value"), ensure_ascii=False) if val.get("type") == "str" else str(val.get("value"))
    if val.get("kind") == "repr":
        return str(val.get("text") or "")
    if val.get("kind") == "ref":
        oid = val.get("id", "")
        entry = (heap or {}).get(oid)
        short_id = oid.replace("obj_", "")
        if entry:
            return f"{entry.get('type', 'obj')}#{short_id} ({entry.get('length', 0)})"
        return f"#{short_id}"
    return str(val)


def compute_step_changes(prev_step, cur_step):
    """Compute human-friendly variable/return/error change chips between adjacent steps."""
    changes = []
    ev = cur_step.get("event")
    if ev == "call":
        changes.append({"kind": "call", "label": f"호출: {cur_step.get('func', '?')}()"})
    elif ev == "return":
        ret = cur_step.get("returnValue")
        changes.append({"kind": "return", "label": f"반환 → {ret}" if ret is not None else f"{cur_step.get('func', '?')}() 종료"})
    elif ev == "exception":
        err = cur_step.get("error") or "예외/시그널 발생"
        changes.append({"kind": "error", "label": err[:60]})

    cur_stack = cur_step.get("stack") or []
    prev_stack = (prev_step or {}).get("stack") or []
    cur_top = cur_stack[-1] if cur_stack else None
    if cur_top:
        cur_locals = cur_top.get("locals") or {}
        prev_locals = {}
        for pf in reversed(prev_stack):
            if pf.get("func") == cur_top.get("func") and pf.get("file", "") == cur_top.get("file", ""):
                prev_locals = pf.get("locals") or {}
                break
        prev_heap = (prev_step or {}).get("heap") or {}
        cur_heap = cur_step.get("heap") or {}
        for name, val in cur_locals.items():
            if len(changes) >= 5:
                break
            cur_s = _format_val_brief(val, cur_heap)
            if name not in prev_locals:
                changes.append({"kind": "new", "label": f"+ {name} = {cur_s}"})
            else:
                prev_s = _format_val_brief(prev_locals[name], prev_heap)
                if cur_s != prev_s:
                    changes.append({"kind": "update", "label": f"{name}: {prev_s} → {cur_s}"})
    return changes


RUST_EXPLAIN = (
    (re.compile(r"^for\s+.+\s+in\s+"), "반복자에서 다음 값을 꺼내 반복"),
    (re.compile(r"^while\s+let\b"), "패턴이 맞는 동안 반복 (while let)"),
    (re.compile(r"^(?:while|loop)\b"), "반복문 조건/진행 확인"),
    (re.compile(r"^(?:if\s+let|let\s+.+\belse\s*\{)"), "패턴 매칭으로 값 꺼내기 (if let)"),
    (re.compile(r"^(?:\}\s*else\s+)?if\b"), "조건 분기 판별"),
    (re.compile(r"^match\b|=\s*match\b"), "match로 enum/패턴 분기"),
    (re.compile(r"\b(?:Rc|Arc)::clone\b|\.clone\(\)"), "값 복제 또는 참조 카운트 증가 (clone)"),
    (re.compile(r"\b(?:Rc|Arc)::new\b"), "참조 카운트로 공유되는 힙 값 생성"),
    (re.compile(r"\bBox::new\b"), "Box로 힙 메모리에 값 할당"),
    (re.compile(r"\.borrow_mut\(\)"), "RefCell 내부 값을 가변으로 빌림 (런타임 대여 검사)"),
    (re.compile(r"\.borrow\(\)"), "RefCell 내부 값을 불변으로 빌림"),
    (re.compile(r"\.take\(\)"), "Option에서 값을 꺼내고 None을 남김 (take)"),
    (re.compile(r"\b(?:vec!|Vec::new|HashMap::new|HashSet::new|VecDeque::new|BTreeMap::new|BTreeSet::new|BinaryHeap::new|LinkedList::new|String::new|with_capacity)"), "표준 라이브러리 컬렉션 생성"),
    (re.compile(r"\.(?:push|push_back|push_front|insert|entry|extend)\b"), "컬렉션에 원소 추가"),
    (re.compile(r"\.(?:pop|pop_front|pop_back|remove|clear|drain)\b"), "컬렉션에서 원소 제거"),
    (re.compile(r"^let\s+mut\b"), "가변(mut) 변수 바인딩"),
    (re.compile(r"^let\b"), "불변 변수 바인딩 (소유권 획득)"),
    (re.compile(r"&mut\s"), "가변 참조(&mut)로 빌려 줌"),
    (re.compile(r"^return\b"), "값을 반환"),
)


def explain_rust(line, code):
    snippet = code.strip()
    for pattern, text in RUST_EXPLAIN:
        if pattern.search(snippet):
            return f"{line}행 {text}: {snippet[:64]}"
    return f"{line}행 실행: {snippet[:64]}" if snippet else f"{line}행 실행"


def explain(event, func, line, code, *, stack=None, ret=None, sig=None, language=None):
    if event == "exception" and language == "rust" and not sig:
        return "panic! 발생: 스레드가 되감기(unwind)를 시작합니다"
    if event == "exception":
        if sig:
            return f"치명적 시그널({sig})로 프로그램이 중단되었습니다 (메모리 접근 또는 연산 오류를 확인하세요)"
        return f"예외가 발생해 실행이 중단되었습니다"
    if event == "call":
        is_recursive = bool(stack and sum(1 for f in stack if f.get("func") == func) >= 2)
        if is_recursive:
            depth = sum(1 for f in stack if f.get("func") == func)
            return f"재귀 호출: {func}() {depth}단계 진입"
        return f"함수 {func}() 호출 진입"
    if event == "return":
        if ret is not None:
            return f"{func}() 실행을 마치고 {ret} 반환"
        return f"{func}() 실행을 마치고 반환합니다"
    if language == "rust":
        return explain_rust(line, code)
    snippet = code.strip()
    if re.match(r"^(?:for|while)\s*\(", snippet):
        return f"{line}행 반복문 조건/진행 확인: {snippet[:64]}"
    if re.match(r"^(?:if|else\s+if|switch)\b", snippet):
        return f"{line}행 조건 분기 판별: {snippet[:64]}"
    if re.search(r"\bnew\b", snippet):
        return f"{line}행 힙 메모리 동적 할당: {snippet[:64]}"
    if "->" in snippet or re.match(r"^\*[\w]+\s*=", snippet):
        return f"{line}행 포인터 역참조 및 멤버 접근: {snippet[:64]}"
    return f"{line}행 실행: {snippet[:64]}" if snippet else f"{line}행 실행"


NOISE_ARG = re.compile(r",\s*(?:std::)?(?:allocator|less|hash|equal_to|char_traits)<")


def pretty_type(name):
    """vector<int, std::allocator<int> > → vector<int>; map<string, int, less<…>, allocator<…>> → map<string, int>."""
    name = name.replace("std::", "").replace("__cxx11::", "")
    while True:
        match = NOISE_ARG.search(name)
        if not match:
            break
        depth, j = 0, match.end() - 1
        while j < len(name):
            depth += {"<": 1, ">": -1}.get(name[j], 0)
            if depth == 0:
                break
            j += 1
        name = name[:match.start()] + name[j + 1:]
    name = re.sub(r"\s+>", ">", name)
    return name.replace("basic_string<char>", "string")


RUST_PATH = re.compile(r"\b(?:[a-z_][a-z0-9_]*::)+")
RUST_NOISE = re.compile(r",\s*(?:alloc::alloc::Global|std::collections::hash::map::RandomState)\b")


def rust_type(name):
    """alloc::vec::Vec<qnb_main::Node, alloc::alloc::Global> → Vec<Node>."""
    return RUST_PATH.sub("", RUST_NOISE.sub("", name or ""))


def _decorate_rust(entry):
    entry["type"] = rust_type(entry.get("type", ""))
    wrappers = entry.pop("wrap", None)
    if wrappers:
        entry["type"] = "".join(w + "<" for w in wrappers) + entry["type"] + ">" * len(wrappers)
    if entry.pop("rustHeap", False):
        entry["heapOrder"] = True


def _stable_ids(stack, heap):
    """Debuggers create fresh object ids at every step; renumber them breadth-first from the variables
    (all direct variables first) so the same variable keeps the same id and a growing structure doesn't
    renumber the next one — the visualizer then only flags values that really changed."""
    is_ref = lambda value: isinstance(value, dict) and value.get("kind") == "ref"
    mapping = {}
    pending = [value for frame in stack for value in frame.get("locals", {}).values()]
    while pending:
        value = pending.pop(0)
        if not is_ref(value) or value.get("id") in mapping:
            continue
        old = value["id"]
        mapping[old] = f"obj_{len(mapping) + 1}"
        entry = heap.get(old)
        if entry:
            pending.extend(entry.get("items") or [])
            pending.extend(item for _, item in entry.get("fields") or [])

    def rename(value):
        if is_ref(value) and value.get("id") in mapping:
            value["id"] = mapping[value["id"]]

    for frame in stack:
        for value in frame.get("locals", {}).values():
            rename(value)
    renamed = {}
    for old, new in mapping.items():
        if old in heap:
            entry = dict(heap[old], id=new)
            for item in entry.get("items") or []:
                rename(item)
            for _, item in entry.get("fields") or []:
                rename(item)
            renamed[new] = entry
    return renamed


def _drop_cleanup_bounces(steps):
    """GCC attributes temporaries' cleanup to the closing brace, so stepping a declaration can visit
    "}" and jump back. Hide those visits; a real end-of-function "}" is followed by a return."""
    kept = []
    for index, step in enumerate(steps):
        following = steps[index + 1] if index + 1 < len(steps) else None
        if (step["event"] == "line" and step["code"].strip() in ("}", "};") and following is not None
                and following["event"] == "line" and following["func"] == step["func"]
                and following.get("file") == step.get("file")
                and len(following["stack"]) == len(step["stack"]) and following["line"] < step["line"]):
            continue
        previous = kept[-1] if kept else None
        if (previous is not None and step["event"] == "line" and previous["event"] == "line"
                and previous["func"] == step["func"] and previous.get("file") == step.get("file")
                and previous["line"] == step["line"]
                and len(previous["stack"]) == len(step["stack"])):
            kept[-1] = step  # same line revisited after a cleanup bounce: keep the latest state
            continue
        kept.append(step)
    for index, step in enumerate(kept):
        step["index"] = index
    return kept


OWN_GRACE = 3  # steps an allocation may go unseen while changing hands (return value, let binding)
OWN_DROP_CALL = re.compile(r"\b(?:std::mem::|mem::)?drop\(\s*([A-Za-z_]\w*)\s*\)")
OWN_FOR_LOOP = re.compile(r"^\s*for\s+.+?\s+in\s+([A-Za-z_]\w*)\s*\{")
OWN_INTO_CALL = re.compile(r"\b([A-Za-z_]\w*)\.(?:push|push_back|push_front|insert|send|push_str_owned)\(([^()]*)\)")


def _explicit_moves(code):
    """Moves into code the debugger does not step (std): `drop(x)` and `list.push(x)` / `map.insert(k, x)`
    hand x's value away while x keeps stale bits, as does `for item in x` (x moves into the loop's
    iterator). Returns {var: receiver variable, "<…>" for a description, or None for drop}."""
    code = code.split("//", 1)[0]
    moves = {m.group(1): None for m in OWN_DROP_CALL.finditer(code)}
    loop = OWN_FOR_LOOP.match(code)
    if loop:
        moves[loop.group(1)] = "<for 반복자>"
    for m in OWN_INTO_CALL.finditer(code):
        for arg in m.group(2).split(","):
            arg = arg.strip()
            if re.fullmatch(r"[A-Za-z_]\w*", arg):
                moves.setdefault(arg, m.group(1))
    return moves


def _frame_instances(steps):
    """A stable id per live stack frame: frames keep their id while the stack prefix is unchanged;
    a "call" step always opens a new frame on top."""
    counter = 0
    previous = []
    result = []
    for step in steps:
        stack = step.get("stack") or []
        ids = []
        for i, frame in enumerate(stack):
            same = (i < len(previous) and previous[i][0] == (frame.get("file"), frame.get("func"))
                    and not (step.get("event") == "call" and i == len(stack) - 1))
            if same and all(ids[j] == previous[j][1] for j in range(i)):
                ids.append(previous[i][1])
            else:
                counter += 1
                ids.append(counter)
        previous = [((f.get("file"), f.get("func")), ids[i]) for i, f in enumerate(stack)]
        result.append(ids)
    return result


def _own_label(stack, index, name):
    func = stack[index].get("func", "?")
    depth = sum(1 for f in stack[:index + 1] if f.get("func") == func)
    return f"{func}{'#' + str(depth) if depth > 1 else ''}::{name}"


def _value_type(value, heap):
    if not isinstance(value, dict):
        return ""
    if value.get("kind") == "ref":
        return (heap.get(value.get("id")) or {}).get("type", "")
    if value.get("kind") == "prim" and value.get("type") == "str":
        return "String"
    return value.get("type", "")


RUST_BORROW_SOURCE = (
    r"\blet\s+(?:mut\s+)?{name}\b[^=]*=\s*&\s*(?:mut\s+)?([A-Za-z_]\w*)",
    r"\bfor\s+[^=]*\b{name}\b[^=]*\s+in\s+&?\s*(?:mut\s+)?([A-Za-z_]\w*)",
    r"\b(?:if|while)\s+let\s+[^=]*\b{name}\b[^=]*=\s*&?\s*(?:mut\s+)?([A-Za-z_]\w*)",
    r"\b{name}\s*=\s*&\s*(?:mut\s+)?([A-Za-z_]\w*)",
    r"\blet\s+(?:mut\s+)?{name}\b[^=]*=\s*([A-Za-z_]\w*)\s*\.",
)


def _borrow_source(text, name):
    """The variable a reference was taken from, read from the line that binds it: `let r = &v[1];`,
    `for x in &items`, `while let Some(n) = cur`, `cur = &node.next;`, `let it = v.iter();`."""
    text = text.split("//", 1)[0]
    for pattern in RUST_BORROW_SOURCE:
        m = re.search(pattern.replace("{name}", re.escape(name)), text)
        if m and m.group(1) not in ("Some", "Ok", "Err", "None", "mut"):
            return m.group(1)
    return None


def _rust_ownership(steps, line_text=lambda file, line: ""):
    """Follow each heap allocation through the variables that own it.

    * move: the same allocation shows up in another variable; the old one keeps stale bits in memory
      and is marked moved (to where it went);
    * return: the owner's frame ends and the allocation reappears in the caller, in the variable bound
      on the calling line (`let a = make();`) or in a parameter of a call made from that line;
    * drop: the owner variable stops holding it in a live frame, or its frame ended without the value
      being returned;
    * borrows (&, &mut) are resolved to the variable or the allocation they point into;
    * Rc / Arc: clones add holders of the same allocation (strong count), drops remove them.

    Adds per-variable state to each frame ("ownState"), events to each step ("ownEvents") and returns
    the path of every allocation."""
    instances = _frame_instances(steps)
    allocs = {}        # address → live allocation record
    paths = []         # every allocation record, in creation order
    stale = {}         # (frame id, var) → {"addr", "to", "alloc"} once moved out

    def int_addr(text):
        try:
            return int(text, 16)
        except (TypeError, ValueError):
            return None

    def add_event(rec, index, kind, text, **extra):
        event = {"step": index, "kind": kind, "alloc": rec["id"], "text": text, **extra}
        rec["path"].append(event)
        steps[index].setdefault("ownEvents", []).append(event)

    def drop(rec, index, why):
        rec["dropped"] = True
        allocs.pop(rec["addr"], None)
        add_event(rec, min(index, len(steps) - 1), "drop", f"{rec['ownerLabel']} 해제 ({why})", **{"from": rec["ownerLabel"]})

    def take(rec, holder, index, kind):
        """Ownership of rec passes to holder = (frame index, decl line, key, label, var, frame id, parent id)."""
        old_key, old_label = rec["owner"], rec["ownerLabel"]
        if old_key is not None and kind == "move":
            stale[old_key] = {"addr": rec["addr"], "to": holder[3], "alloc": rec["id"]}
        text = f"{old_label} → {holder[3]} " + ("이동" if kind == "move" else "반환으로 이동")
        add_event(rec, index, kind, text, **{"from": old_label, "to": holder[3]})
        rec["owner"], rec["ownerLabel"] = holder[2], holder[3]

    for index, step in enumerate(steps):
        stack = step.get("stack") or []
        heap = step.get("heap") or {}
        ids = instances[index]
        live_frames = set(ids)
        # the previous line handed values to std code (drop / push / insert) in a frame still running
        handed = {}
        if index and instances[index - 1] and instances[index - 1][-1] in live_frames:
            for var, receiver in _explicit_moves(steps[index - 1].get("code") or "").items():
                handed[(instances[index - 1][-1], var)] = receiver
        owned, shared, variables = {}, {}, {}
        for fi, frame in enumerate(stack):
            parent = ids[fi - 1] if fi else None
            for name, rec in (frame.get("own") or {}).items():
                key = (ids[fi], name)
                label = _own_label(stack, fi, name)
                variables[key] = (fi, name, label, rec)
                addr = int_addr(rec.get("a"))
                holder = (fi, rec.get("d", 0), key, label, name, ids[fi], parent)
                if key in handed and key not in stale:
                    live = allocs.get(addr) if addr is not None else None
                    if live is None or key not in (live.get("holders") or {live["owner"]: None}):
                        # the move may already have reused x's bits: find what x owned until now
                        live = next((r for r in allocs.values() if key in (r.get("holders") or {r["owner"]: None})), None)
                        addr = live["addr"] if live is not None else addr
                    if live is not None:
                        receiver = handed[key]
                        to = (receiver[1:-1] if receiver.startswith("<") else _own_label(stack, fi, receiver)) if receiver else "drop()"
                        stale[key] = {"addr": addr, "to": to, "alloc": live["id"]}
                        if live.get("shared"):
                            live["holders"].pop(key, None)
                            add_event(live, index, "unshare", f"{label} → {to} 이동, 공유 {len(live['holders'])}개 남음",
                                      **{"from": label, "to": to})
                        elif receiver:
                            live["owner"], live["ownerLabel"], live["contained"] = None, f"{to}의 원소", True
                            add_event(live, index, "move", f"{label} → {to} 안으로 이동", **{"from": label, "to": to})
                        else:
                            live["ownerLabel"] = label
                            drop(live, index, "drop() 호출")
                if rec.get("k") == "own":
                    if key in stale and addr is not None and stale[key]["addr"] != addr:
                        stale.pop(key)  # reassigned after the move
                    if addr is None or key in stale:
                        continue
                    owned.setdefault(addr, []).append(holder)
                elif rec.get("k") == "rc" and addr is not None:
                    if key in stale and stale[key]["addr"] != addr:
                        stale.pop(key)
                    if key not in stale:
                        shared.setdefault(addr, []).append(holder + (rec.get("n"),))
        vtype = lambda h: _value_type(stack[h[0]]["locals"].get(h[4]), heap)

        for addr, holders in owned.items():
            holders.sort(key=lambda h: (h[0], h[1]))
            rec = allocs.get(addr)
            if rec is not None and rec.get("shared"):
                continue
            pend = None
            if rec is not None and rec["owner"] not in {h[2] for h in holders}:
                pend = rec["pending"]
                if pend is None and rec["frame"] not in live_frames:  # owner's frame returned this very step
                    pend = {"since": index, "parent": rec["parent"], "line": rec["parentLine"], "frame": rec["frame"], "scope": False}
            if pend is not None:
                claim = next((h for h in holders if (h[5] == pend["parent"] and h[1] == pend["line"])
                              or (h[6] == pend["parent"] and h[5] > pend["frame"])), None)
                if claim is None:
                    drop(rec, pend["since"], "스코프 종료" if pend["scope"] else "함수 종료")
                    rec = None
                else:
                    rec["pending"] = None
                    take(rec, claim, index, "return")
            if rec is None:
                first = holders[0]
                rec = {"id": len(paths) + 1, "addr": addr, "type": vtype(first), "owner": first[2], "ownerLabel": first[3],
                       "pending": None, "dropped": False, "path": []}
                paths.append(rec)
                allocs[addr] = rec
                add_event(rec, index, "create", f"{first[3]}가 소유" + (f" ({rec['type']})" if rec["type"] else ""), to=first[3])
            for holder in holders:
                if holder[2] != rec["owner"] and holder[2] not in stale:
                    take(rec, holder, index, "move")
            owner = next(h for h in holders if h[2] == rec["owner"])
            rec["frame"], rec["parent"] = owner[5], owner[6]
            rec["parentLine"] = stack[owner[0] - 1].get("line") if owner[0] else None
            rec["seen"] = index
            if not rec["type"]:
                rec["type"] = vtype(owner)

        for addr, holders in shared.items():
            rec = allocs.get(addr)
            if rec is None or not rec.get("shared"):
                holders.sort(key=lambda h: (h[0], h[1]))
                first = holders[0]
                rec = {"id": len(paths) + 1, "addr": addr, "type": vtype(first), "owner": first[2], "ownerLabel": first[3],
                       "pending": None, "dropped": False, "path": [], "shared": True, "holders": {first[2]: first[3]},
                       "strong": first[7]}
                paths.append(rec)
                allocs[addr] = rec
                add_event(rec, index, "create", f"{first[3]}가 소유 (Rc 공유, strong {first[7]})" if first[7] else f"{first[3]}가 소유 (Rc 공유)", to=first[3])
            keys = {h[2]: h for h in holders}
            strong = next((h[7] for h in holders if h[7] is not None), None)
            gone = [k for k in rec["holders"] if k not in keys]
            for key, holder in keys.items():
                if key in rec["holders"]:
                    continue
                if gone and strong is not None and rec["strong"] is not None and strong <= rec["strong"]:
                    src = rec["holders"].pop(gone.pop(0))
                    add_event(rec, index, "move", f"{src} → {holder[3]} 이동 (Rc)", **{"from": src, "to": holder[3]})
                else:
                    add_event(rec, index, "share", f"{holder[3]}가 공유 (strong {strong})" if strong else f"{holder[3]}가 공유",
                              to=holder[3], strong=strong)
                rec["holders"][key] = holder[3]
                rec["owner"], rec["ownerLabel"] = key, holder[3]
            for key in gone:
                label = rec["holders"].pop(key, None)
                if label and rec["holders"]:
                    add_event(rec, index, "unshare", f"{label} 해제, 공유 {len(rec['holders'])}개 남음", **{"from": label})
            rec["strong"] = strong
            rec["seen"] = index

        for rec in list(allocs.values()):
            if rec["seen"] == index or rec.get("contained"):
                continue
            if rec.get("shared"):
                if not rec["holders"] or all(k not in variables for k in rec["holders"]):
                    drop(rec, index, "마지막 Rc 해제")
                continue
            if rec["frame"] in live_frames and rec["owner"] in variables:
                drop(rec, index, "덮어쓰기")
            elif rec["pending"] is None:
                # owner's scope or frame ended: dropped, unless the caller receives it (return value)
                rec["pending"] = {"since": index, "parent": rec["parent"], "line": rec["parentLine"], "frame": rec["frame"],
                                  "scope": rec["frame"] in live_frames}
            elif index - rec["pending"]["since"] > OWN_GRACE:
                drop(rec, rec["pending"]["since"], "스코프 종료" if rec["pending"]["scope"] else "함수 종료")

        # per-variable state at this step
        storage = []
        for key, (fi, name, label, rec) in variables.items():
            lo = int_addr(rec.get("s"))
            if lo is not None:
                storage.append((lo, lo + max(int(rec.get("z") or 1), 1), label, int_addr(rec.get("a"))))
        prev_of = {}
        if index:
            prev_ids = instances[index - 1]
            for pfi, pframe in enumerate(steps[index - 1].get("stack") or []):
                for pname, pstate in (pframe.get("ownState") or {}).items():
                    prev_of[(prev_ids[pfi], pname)] = pstate.get("of")
        borrows = []
        for key, (fi, name, label, rec) in variables.items():
            kind = rec.get("k")
            addr = int_addr(rec.get("a"))
            if key in stale and kind in ("own", "rc"):
                state = {"state": "moved", "to": stale[key]["to"], "alloc": stale[key]["alloc"]}
            elif kind == "own":
                if key in stale:
                    state = {"state": "moved", "to": stale[key]["to"], "alloc": stale[key]["alloc"]}
                elif addr is not None and addr in allocs:
                    state = {"state": "owner", "alloc": allocs[addr]["id"]}
                else:
                    state = {"state": "owner"}
            elif kind == "rc":
                alloc = allocs.get(addr)
                state = {"state": "shared", "strong": rec.get("n"), "alloc": alloc["id"] if alloc else None}
            else:
                state = {"state": "mutborrow" if kind == "mut" else "borrow"}
                target = int_addr(rec.get("t"))
                if target is not None:
                    hit = next(((lab, owned_addr) for lo, hi, lab, owned_addr in storage if lo <= target < hi and lab != label), None)
                    if hit:
                        state["of"] = hit[0]
                        alloc = allocs.get(hit[1]) if hit[1] is not None else None
                    else:
                        alloc = allocs.get(target)
                        if alloc is not None:
                            state["of"] = f"{alloc['ownerLabel']}의 힙 데이터"
                    if alloc is not None:
                        state["alloc"] = alloc["id"]
                borrows.append((key, fi, name, label, kind, rec, state))
            stack[fi].setdefault("ownState", {})[name] = state

        # references the addresses did not explain (into the middle of a buffer, a field of a node):
        # read the binding line, and follow a chain of borrows to the owner
        by_name = {(fi, name): (key, label) for key, (fi, name, label, rec) in variables.items()}
        for key, fi, name, label, kind, rec, state in borrows:
            if "of" in state:
                continue
            source = _borrow_source(line_text(stack[fi].get("file"), rec.get("d", 0)), name)
            hit = by_name.get((fi, source)) if source and source != name else None
            if hit is None:
                continue
            src_state = stack[fi].get("ownState", {}).get(source) or {}
            if src_state.get("state") in ("borrow", "mutborrow") and src_state.get("of"):
                base = src_state["of"]
                if src_state.get("alloc") and not base.endswith("의 힙 데이터"):
                    base += "의 힙 데이터"  # `&r[1]` where r = &v: inside what v owns
                state["of"] = f"{base} ({hit[1]} 경유)"
            elif src_state.get("state") == "owner" and src_state.get("alloc"):
                state["of"] = f"{hit[1]}의 힙 데이터"  # not the variable itself, so inside what it owns
            else:
                state["of"] = hit[1]
            if src_state.get("alloc"):
                state["alloc"] = src_state["alloc"]
        for key, fi, name, label, kind, rec, state in borrows:
            of = state.get("of")
            if of and prev_of.get(key) != of:
                sym = "&mut " if kind == "mut" else "&"
                event = {"step": index, "kind": "borrow", "text": f"{label} = {sym}{of}", "to": label,
                         "from": of, "mut": kind == "mut", "alloc": state.get("alloc")}
                step.setdefault("ownEvents", []).append(event)
                path = paths[state["alloc"] - 1]["path"] if state.get("alloc") else None
                if path is not None and not any(e["kind"] == "borrow" and e["text"] == event["text"] for e in path):
                    path.append(event)  # a loop re-borrowing every iteration shows once in the path

    last = steps[-1] if steps else {}
    returned = last.get("event") == "return" and last.get("returnValue") not in (None, "", "()")
    # which pending value is the outermost function's result: the variable its tail expression or
    # `return x;` names (`best` at the end of the body), else the only candidate
    tail_line = re.compile(r"^\s*(?:return\s+)?(?:Some\(|Ok\()?([A-Za-z_]\w*)\)?\s*;?\s*$")
    texts = [st.get("code") or "" for st in steps if len(st.get("stack") or []) == 1]
    if last.get("line"):  # rustc rarely stops on the tail expression itself: read the lines above the final `}`
        for back in range(1, 6):
            text = line_text(last.get("file"), last["line"] - back).strip()
            if text and text != "}":
                texts.append(text)
                break
    tails = {m.group(1) for text in texts for m in [tail_line.match(text)] if m}
    candidates = [r for r in allocs.values() if r.get("pending") is not None and r.get("parent") is None]
    named = [r for r in candidates if r["owner"] and r["owner"][1] in tails]
    result_rec = named[0] if named else candidates[0] if len(candidates) == 1 else None
    for rec in list(allocs.values()):
        if rec.get("pending") is None:
            continue
        if returned and rec is result_rec:
            # the outermost traced function handed it back to its (untraced) caller
            add_event(rec, len(steps) - 1, "return", f"{rec['ownerLabel']} → 호출자에게 반환",
                      **{"from": rec["ownerLabel"], "to": "호출자"})
            continue
        drop(rec, rec["pending"]["since"], "스코프 종료" if rec["pending"]["scope"] else "함수 종료")
    for step in steps:
        for frame in step.get("stack") or []:
            frame.pop("own", None)
    return [{"id": rec["id"], "type": rec["type"], "shared": bool(rec.get("shared")),
             "path": sorted(rec["path"], key=lambda e: e["step"])} for rec in paths]

def _build_pipeline(language, note, exit_code, steps, compile_errors):
    compiler_label = {"cpp": "g++ -g 컴파일", "rust": "rustc -g 컴파일"}.get(language, "javac -g 컴파일")
    debugger_label = "JDI 한 줄 추적" if language == "java" else "GDB 한 줄 추적"
    if note == "nodebugger":
        return [
            {"id": "compile", "label": compiler_label, "status": "error", "detail": "도구 없음"},
            {"id": "trace", "label": debugger_label, "status": "idle", "detail": "대기"},
            {"id": "memory", "label": "스택·힙 분석", "status": "idle", "detail": "대기"},
        ]
    if note == "compile":
        detail = f"오류 {len(compile_errors)}건" if compile_errors else "컴파일 실패"
        return [
            {"id": "compile", "label": compiler_label, "status": "error", "detail": detail},
            {"id": "trace", "label": debugger_label, "status": "idle", "detail": "중단"},
            {"id": "memory", "label": "스택·힙 분석", "status": "idle", "detail": "중단"},
        ]
    max_heap = max((len(s.get("heap") or {}) for s in steps), default=0)
    return [
        {"id": "compile", "label": compiler_label, "status": "ok", "detail": "성공"},
        {"id": "trace", "label": debugger_label, "status": "ok" if exit_code == 0 else "error",
         "detail": f"{len(steps)}단계" if exit_code == 0 else f"{len(steps)}단계 · 중단"},
        {"id": "memory", "label": "스택·힙 분석", "status": "ok", "detail": f"힙 객체 {max_heap}개"},
    ]


def build_result(data, code, file_path, language, entry_spec=None):
    sources = dict(data.get("sources") or {})
    sources.setdefault(file_path, code)
    source_lines = {p: txt.splitlines() for p, txt in sources.items()}
    stdout_bytes = base64.b64decode(data.get("stdoutBytes") or "") if data.get("stdoutBytes") else data.get("stdout", "").encode()
    steps = []
    edges = {}
    for index, item in enumerate(data.get("trace", [])[:MAX_STEPS]):
        step_file = item.get("file") or file_path
        line = item.get("line", 0)
        lines = source_lines.get(step_file) or source_lines.get(file_path, [])
        text = lines[line - 1] if 1 <= line <= len(lines) else ""
        stack = [{
            "file": f.get("file") or file_path,
            "func": f.get("func", "?"),
            "line": f.get("line", 0),
            "locals": f.get("locals", {}),
            **({"own": f["own"]} if f.get("own") else {}),
        } for f in item.get("stack", [])]
        if item.get("event") == "call" and len(stack) >= 2:
            key = (stack[-2]["file"], stack[-2]["func"], stack[-1]["file"], stack[-1]["func"])
            edges[key] = edges.get(key, 0) + 1
        out = stdout_bytes[:item.get("out", 0)].decode("utf-8", "replace")[-8192:]
        heap = _stable_ids(stack, item.get("heap", {}))
        if language == "cpp":
            for entry in heap.values():
                entry["type"] = pretty_type(entry.get("type", ""))
        elif language == "rust":
            for entry in heap.values():
                _decorate_rust(entry)
        ret_val = item.get("ret")
        sig = item.get("signal")
        steps.append({
            "index": index, "event": item.get("event", "line"), "file": step_file, "func": item.get("func", "?"),
            "line": line, "code": text,
            "explain": explain(item.get("event"), item.get("func"), line, text, stack=stack, ret=ret_val, sig=sig, language=language),
            "stack": stack, "heap": heap, "stdout": out, "returnValue": ret_val,
            "error": sig if sig else None,
        })
    steps = _drop_cleanup_bounces(steps)
    if entry_spec is not None and data.get("ret") is not None:
        last_return = next((st for st in reversed(steps) if st["event"] == "return" and len(st["stack"]) == 1), None)
        if last_return is not None:
            last_return["returnValue"] = data["ret"]
            last_return["explain"] = f"{last_return['func']}() 실행을 마치고 {data['ret']} 반환"
    ownership = _rust_ownership(steps, lambda file, line: (
        (source_lines.get(file) or [])[line - 1] if 1 <= line <= len(source_lines.get(file) or []) else "")) if language == "rust" else []
    exit_code = data.get("exitCode", 1)
    note = data.get("note", "")
    stderr = data.get("stderr", "")
    compile_errors = _parse_compile_errors(stderr, file_path) if note == "compile" else []
    if entry_spec is not None:
        # errors in the generated harness: point at the function and name the parameter
        harness = (data.get("harness") or {}).get("lines") or {}
        for err in compile_errors:
            limit = len(source_lines.get(err["file"]) or [])
            if err["line"] > limit:
                what = harness.get(str(err["line"]))
                prefix = ("함수 호출" if what == "call" else f"매개변수 {what} 값") if what else "함수 디버깅 코드"
                err["message"] = f"{prefix}: {err['message']}"[:240]
                err["line"] = entry_spec["line"] if err["file"] == file_path else 1

    if data.get("panic"):
        stderr = (f"panic: {data['panic']}\n" + stderr).strip() if data["panic"] not in stderr else stderr
        if steps:
            steps[-1]["error"] = f"panic: {data['panic']}"
            if steps[-1]["event"] == "exception":
                steps[-1]["explain"] = f"panic! 발생 — {data['panic']}"
    elif data.get("signal"):
        sig_msg = f"치명적 시그널 감지: {data['signal']}"
        stderr = (sig_msg + ("\n" + stderr if stderr else "")).strip()
        if steps:
            steps[-1]["error"] = sig_msg
    elif data.get("exception"):
        stderr = (f"처리되지 않은 예외: {data['exception']}\n" + stderr).strip()
        if steps:
            steps[-1]["error"] = data["exception"]
    elif note == "compile" and not steps:
        first_err = compile_errors[0] if compile_errors else {"file": file_path, "line": 1, "message": stderr.splitlines()[0] if stderr else "컴파일 오류"}
        err_lines = source_lines.get(first_err["file"]) or source_lines.get(file_path, [])
        err_line = first_err["line"]
        steps.append({
            "index": 0, "event": "exception", "file": first_err["file"], "func": "compile",
            "line": err_line,
            "code": err_lines[err_line - 1] if 1 <= err_line <= len(err_lines) else "",
            "explain": f"컴파일 오류: {first_err['message']}",
            "stack": [], "heap": {}, "stdout": "", "returnValue": None,
            "error": first_err["message"],
        })
    elif steps and exit_code not in (0, None):
        steps[-1]["error"] = steps[-1].get("error") or f"종료 코드 {exit_code}"

    for idx, step in enumerate(steps):
        step["changes"] = compute_step_changes(steps[idx - 1] if idx > 0 else None, step)
        for event in step.get("ownEvents") or []:
            if len(step["changes"]) < 7:
                step["changes"].append({"kind": "own-" + event["kind"], "label": event["text"][:60]})

    outputs = []
    if entry_spec is not None:
        outputs.append({"output_type": "stream", "name": "stdout", "text": f"▶ 함수 디버깅: {_entry_label(entry_spec)}\n"})
    if data.get("stdout"):
        outputs.append({"output_type": "stream", "name": "stdout", "text": data["stdout"]})
    if stderr:
        outputs.append({"output_type": "stream", "name": "stderr", "text": stderr})
    if entry_spec is not None and data.get("ret") is not None:
        outputs.append({"output_type": "stream", "name": "stdout", "text": f"↩ 반환값: {data['ret']}\n"})
    total = len(data.get("trace", []))
    return {
        "exitCode": exit_code,
        "outputs": outputs,
        "visualization": {
            "kind": language,
            "primaryFile": file_path,
            "ok": exit_code == 0,
            "steps": steps,
            "callEdges": [
                {"fromFile": a_f, "fromFunc": a, "toFile": b_f, "toFunc": b, "count": c}
                for (a_f, a, b_f, b), c in edges.items()
            ],
            "compileErrors": compile_errors,
            **({"ownership": ownership} if ownership else {}),
            **({"entry": {"name": entry_spec["name"], "line": entry_spec["line"], "label": _entry_label(entry_spec),
                          "returnValue": data.get("ret")}} if entry_spec is not None else {}),
            "pipeline": _build_pipeline(language, note, exit_code, steps, compile_errors),
            "truncatedSteps": total >= MAX_STEPS,
            "maxSteps": MAX_STEPS,
            "totalSteps": len(steps),
            "note": note,
        },
    }


RUST_IDENT = re.compile(r"^[A-Za-z_]\w*$")
RUST_IMPL_TYPE = re.compile(r"^[A-Za-z_][\w:]*(?:<[\w\s,:<>&'\[\];()]*>)?$")
MAX_ENTRY_ARGS = 32
MAX_ARG_EXPR = 4000


def _entry_spec(entry, code):
    """Validate a function-level debugging request: which function (name, the 1-based line of its `fn`)
    and the Rust expression for each parameter (and for `self` when it is a method)."""
    if not isinstance(entry, dict):
        raise RequestError("디버깅할 함수 정보가 올바르지 않습니다.")
    name = entry.get("name")
    line = entry.get("line")
    if not isinstance(name, str) or not RUST_IDENT.match(name) or name == "main":
        raise RequestError("디버깅할 함수 이름이 올바르지 않습니다.")
    lines = code.splitlines()
    if not isinstance(line, int) or not 1 <= line <= len(lines) or not re.search(r"\bfn\s+%s\b" % re.escape(name), lines[line - 1]):
        raise RequestError(f"{name} 함수를 찾지 못했습니다. 파일을 저장한 뒤 다시 선택하세요.")
    impl_type = entry.get("implType") or None
    if impl_type is not None and (not isinstance(impl_type, str) or not RUST_IMPL_TYPE.match(impl_type)):
        raise RequestError("메서드가 속한 타입 이름이 올바르지 않습니다.")
    args = entry.get("args") or []
    if not isinstance(args, list) or len(args) > MAX_ENTRY_ARGS:
        raise RequestError(f"매개변수는 {MAX_ENTRY_ARGS}개까지 지정할 수 있습니다.")
    spec_args = []
    for item in args:
        if not (isinstance(item, (list, tuple)) and len(item) == 2 and all(isinstance(x, str) for x in item)):
            raise RequestError("매개변수 값 형식이 올바르지 않습니다.")
        pname, expr = item[0].strip() or "_", item[1].strip()
        if not expr:
            raise RequestError(f"매개변수 {pname}의 값을 입력하세요.")
        if len(expr) > MAX_ARG_EXPR or "\n" in expr:
            raise RequestError(f"매개변수 {pname}의 값은 한 줄, {MAX_ARG_EXPR}자 이하여야 합니다.")
        spec_args.append([pname[:64], expr])
    self_expr = entry.get("self")
    if self_expr is not None:
        if not isinstance(self_expr, str) or not self_expr.strip() or "\n" in self_expr or len(self_expr) > MAX_ARG_EXPR:
            raise RequestError("self 값(메서드를 호출할 객체)을 한 줄로 입력하세요.")
        self_expr = self_expr.strip()
    return {"name": name, "line": line, "implType": impl_type, "self": self_expr, "args": spec_args}


def _entry_label(spec):
    args = ", ".join(f"{n} = {e}" for n, e in spec["args"])
    callee = f"{spec['implType']}::{spec['name']}" if spec.get("implType") else spec["name"]
    receiver = f"({spec['self']})." if spec.get("self") is not None else ""
    return f"{receiver}{spec['name'] if receiver else callee}({args})"


def trace(vm_id, file_path, code, language, entry=None):
    if language not in ("cpp", "java", "rust"):
        raise RequestError("C++ · Java · Rust 파일만 단계 실행할 수 있습니다.")
    if entry is not None and language != "rust":
        raise RequestError("함수 단위 디버깅은 Rust 파일에서 사용할 수 있습니다.")
    spec = _entry_spec(entry, code) if entry is not None else None
    class_name, main_class = _java_names(code, file_path) if language == "java" else ("", "")
    project_ws = file_path.rsplit("/", 1)[0] or "/"
    cfg = {
        "language": language, "source": code, "fileName": file_path.rsplit("/", 1)[-1],
        "filePath": file_path, "projectWs": project_ws,
        "projectDir": "/workspace" + ("" if project_ws == "/" else project_ws),
        "className": class_name, "mainClass": main_class, "timeout": RUN_TIMEOUT, "maxSteps": MAX_STEPS,
        "cwd": "/workspace" + ("" if project_ws == "/" else project_ws),
        "driver": GDB_DRIVER if language in ("cpp", "rust") else "", "jdi": JDI_DEBUGGER if language == "java" else "",
        "entry": spec,
    }
    # The VM accepts at most 64 KiB of code: ship the debugger driver and sources compressed.
    script = RUNNER % {"cfg": base64.b64encode(zlib.compress(json.dumps(cfg).encode(), 9)).decode()}
    res = runtime.vm(vm_id, {"language": "python", "code": script, "stateless": True})
    if "exitCode" not in res:
        raise RequestError(f"실행 실패 ({res.get('error', 'VM 응답 오류')}).", 503)
    try:
        data = _decode_runner_output(res.get("output") or "")
    except (IndexError, ValueError, zlib.error) as error:
        raise RequestError("VM 실행 결과를 해석하지 못했습니다.", 502) from error
    result = build_result(data, code, file_path, language, entry_spec=spec)
    return result
