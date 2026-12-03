import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from qnb import runtime, vmmetrics

SETTINGS = {
    "resourceTemplate": "small", "diskGiB": 20,
    "resourceTemplates": {"small": {"label": "소형", "vcpus": 1, "memoryMiB": 1024, "pids": 192},
                          "medium": {"label": "표준", "vcpus": 2, "memoryMiB": 2048, "pids": 128}},
}


class VmMetricsTests(unittest.TestCase):
    def setUp(self):
        vmmetrics._samples.clear()
        vmmetrics._specs.clear()

    def test_probe_reads_linux_counters(self):
        done = subprocess.run([sys.executable, "-c", vmmetrics.PROBE], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        sample = json.loads(done.stdout)
        self.assertGreater(sample["cpu"]["total"], sample["cpu"]["idle"] - 1)
        self.assertGreater(sample["mem"]["total"], sample["mem"]["available"])
        self.assertGreater(sample["disk"]["total"], 0)
        self.assertGreaterEqual(sample["net"]["rx"], 0)
        self.assertGreaterEqual(sample["cpuinfo"]["threads"], 1)

    def test_spec_summary_format(self):
        spec = vmmetrics.build_spec(SETTINGS, {"model": "Xeon", "cores": 1, "threads": 1}, 20 * 2**30)
        self.assertEqual(spec["summary"], "메모리 1GB, 1 코어 1 스레드, 20GB 스토리지")
        medium = dict(SETTINGS, resourceTemplate="medium", diskGiB=12)
        self.assertEqual(vmmetrics.build_spec(medium, {"cores": 2, "threads": 2}, 0)["summary"],
                         "메모리 2GB, 2 코어 2 스레드, 12GB 스토리지")
        odd = dict(SETTINGS, resourceTemplates={"small": {"memoryMiB": 768}})
        self.assertTrue(vmmetrics.build_spec(odd, {"threads": 1}, 0)["summary"].startswith("메모리 768MB"))

    def test_samples_are_shared_within_the_interval_and_spec_cached(self):
        probe = {"uptime": 10.0, "cpu": {"total": 100, "idle": 90}, "mem": {"total": 4, "available": 3},
                 "disk": {"total": 8, "free": 4, "read": 0, "written": 0}, "net": {"rx": 1, "tx": 2},
                 "cpuinfo": {"model": "Xeon", "cores": 1, "threads": 1}}
        calls = []

        def fake_vm(vm_id, payload):
            calls.append(payload.get("action") or "probe")
            if payload.get("action") == "settings_get":
                return SETTINGS
            return {"exitCode": 0, "output": json.dumps(probe) + "\n"}

        with patch.object(runtime, "vm", fake_vm):
            first = vmmetrics.metrics(7, want_spec=True)
            second = vmmetrics.metrics(7, want_spec=True)
        self.assertEqual(calls, ["probe", "settings_get"])  # second request reused both
        self.assertEqual(first, second)
        self.assertNotIn("cpuinfo", first["sample"])
        self.assertEqual(first["spec"]["summary"], "메모리 1GB, 1 코어 1 스레드, 20GB 스토리지")

    def test_failed_probe_is_reported(self):
        with patch.object(runtime, "vm", lambda vm_id, payload: {"exitCode": 1, "output": ""}):
            with self.assertRaises(runtime.RequestError):
                vmmetrics.metrics(8)


if __name__ == "__main__":
    unittest.main()
