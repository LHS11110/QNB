"""Live resource metrics and specs of the workspace VM.

One cheap stateless probe (≈40 ms, runs beside user programs) reads raw kernel counters:
/proc/stat (CPU jiffies), /proc/meminfo, statvfs("/") and /proc/diskstats (storage), and
/proc/net/dev (network bytes). The browser polls about once a second and turns consecutive
samples into rates; /proc/uptime is the VM-side clock for the interval. Specs combine the
runtime manager's resource template (vCPU, memory) and disk size with what the guest sees
(CPU model, cores, threads)."""

import json
import threading
import time

from . import runtime
from .runtime import RequestError

PROBE = r'''
import json, os
def ints(text):
    return [int(x) for x in text.split()]
out = {}
with open("/proc/uptime") as fp:
    out["uptime"] = float(fp.read().split()[0])
with open("/proc/stat") as fp:
    cpu = ints(fp.readline().split(None, 1)[1])
out["cpu"] = {"total": sum(cpu[:8]), "idle": cpu[3] + (cpu[4] if len(cpu) > 4 else 0)}
mem = {}
with open("/proc/meminfo") as fp:
    for line in fp:
        key, _, rest = line.partition(":")
        if key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
            mem[key] = int(rest.split()[0]) * 1024
out["mem"] = {"total": mem.get("MemTotal", 0), "available": mem.get("MemAvailable", 0)}
st = os.statvfs("/")
out["disk"] = {"total": st.f_blocks * st.f_frsize, "free": st.f_bavail * st.f_frsize, "read": 0, "written": 0}
try:
    disks = {d for d in os.listdir("/sys/block") if not d.startswith(("loop", "ram", "zram", "dm-", "sr"))}
    with open("/proc/diskstats") as fp:
        for line in fp:
            f = line.split()
            if len(f) > 9 and f[2] in disks:  # whole disks only, partitions would double count
                out["disk"]["read"] += int(f[5]) * 512
                out["disk"]["written"] += int(f[9]) * 512
except OSError:
    pass
rx = tx = 0
with open("/proc/net/dev") as fp:
    for line in fp.readlines()[2:]:
        name, _, data = line.partition(":")
        if name.strip() == "lo":
            continue
        f = ints(data)
        rx += f[0]; tx += f[8]
out["net"] = {"rx": rx, "tx": tx}
model, cores, sockets = "", None, set()
with open("/proc/cpuinfo") as fp:
    for line in fp:
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key == "model name" and not model:
            model = value
        elif key == "cpu cores" and cores is None:
            cores = int(value)
        elif key == "physical id":
            sockets.add(value)
threads = os.cpu_count() or 1
out["cpuinfo"] = {"model": model, "threads": threads, "cores": cores * max(1, len(sockets)) if cores else threads}
print(json.dumps(out))
'''

MIN_INTERVAL = 0.6  # several tabs of one workspace share one probe per interval
SPEC_TTL = 60
_lock = threading.Lock()
_samples = {}  # vm_id -> (monotonic time, sample)
_specs = {}  # vm_id -> (monotonic time, spec)


def _probe(vm_id):
    result = runtime.vm(vm_id, {"language": "python", "code": PROBE, "stateless": True})
    if result.get("exitCode") != 0:
        raise RequestError("VM 리소스 지표를 읽지 못했습니다.", 503)
    try:
        return json.loads((result.get("output") or "").strip().splitlines()[-1])
    except (IndexError, ValueError) as error:
        raise RequestError("VM 리소스 지표 응답을 해석하지 못했습니다.", 502) from error


def human_bytes(value, unit=1024):
    for suffix in ("B", "KB", "MB", "GB", "TB"):
        if value < unit or suffix == "TB":
            return f"{value:.0f}{suffix}" if suffix == "B" or value >= 100 else f"{value:.1f}".rstrip("0").rstrip(".") + suffix
        value /= unit
    return f"{value}B"


def build_spec(settings, cpuinfo, disk_total):
    template_key = settings.get("resourceTemplate")
    template = (settings.get("resourceTemplates") or {}).get(template_key) or {}
    memory_mib = template.get("memoryMiB")
    vcpus = template.get("vcpus") or cpuinfo.get("threads")
    threads = cpuinfo.get("threads") or vcpus
    cores = cpuinfo.get("cores") or threads
    disk_gib = settings.get("diskGiB")
    memory = (f"{memory_mib / 1024:g}GB" if memory_mib and memory_mib % 1024 == 0 else f"{memory_mib}MB") if memory_mib else None
    parts = [
        f"메모리 {memory}" if memory else None,
        f"{cores} 코어 {threads} 스레드",
        f"{disk_gib}GB 스토리지" if disk_gib else f"{human_bytes(disk_total)} 스토리지",
    ]
    return {
        "summary": ", ".join(p for p in parts if p),
        "template": template_key, "templateLabel": template.get("label"),
        "memoryMiB": memory_mib, "vcpus": vcpus, "cores": cores, "threads": threads,
        "cpuModel": cpuinfo.get("model") or "", "diskGiB": disk_gib, "pids": template.get("pids"),
    }


def metrics(vm_id, want_spec=False):
    now = time.monotonic()
    with _lock:
        cached = _samples.get(vm_id)
    if cached and now - cached[0] < MIN_INTERVAL:
        sample = cached[1]
    else:
        sample = _probe(vm_id)
        with _lock:
            _samples[vm_id] = (time.monotonic(), sample)
    body = {"sample": {k: sample[k] for k in ("uptime", "cpu", "mem", "disk", "net")}}
    if want_spec:
        with _lock:
            spec = _specs.get(vm_id)
        if not spec or now - spec[0] > SPEC_TTL:
            settings = runtime.vm(vm_id, {"action": "settings_get"})
            spec = (now, build_spec(settings, sample.get("cpuinfo") or {}, sample["disk"]["total"]))
            with _lock:
                _specs[vm_id] = spec
        body["spec"] = spec[1]
    return body
