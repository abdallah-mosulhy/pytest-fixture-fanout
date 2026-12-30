import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fanout_report import build_report, comparison, lines, main, read
from pytest_fixture_fanout import Recorder

HERE = Path(__file__).resolve().parent


def entry(name="db", calls=1, scope="module", owner="a.py", param=None, ns=200):
    return {
        "key": [name, "conftest.py:7", scope, owner, param],
        "calls": calls,
        "setup_ns": ns,
        "failed": 0,
        "skipped": 0,
    }


class ReportTests(unittest.TestCase):
    def test_same_worker_repeat_distinct_from_fanout(self):
        r = build_report({"gw0": [entry(calls=3)], "gw1": [entry()], "gw2": []})
        row = r["groups"][0]
        self.assertEqual(
            (row["calls"], row["extra_workers"], row["local_repeats"]), (4, 1, 2)
        )
        self.assertEqual(row["setup_ns"], 400)
        self.assertIn("gw0:3 gw1:1", "\n".join(lines(r)))

    def test_identity(self):
        r = build_report(
            {
                "gw0": [entry(), entry(param=0), entry(owner="b.py")],
                "gw1": [entry(param=1), entry(scope="class", owner="a.py::C")],
            }
        )
        self.assertEqual(len(r["groups"]), 5)
        self.assertEqual(r["totals"]["extra_workers"], 0)

    def test_compare_only_common(self):
        a = build_report(
            {"gw0": [entry(), entry("old")], "gw1": [entry("old"), entry()]},
            collected=4,
        )
        b = build_report({"gw0": [entry(), entry("new")]}, collected=3)
        text = "\n".join(comparison(a, b))
        self.assertIn("1 matched groups | 1 only before | 1 only after", text)
        self.assertIn("WARNING", text)
        self.assertIn("matched groups: 1 -> 0", text)

    def test_no_common(self):
        with self.assertRaisesRegex(ValueError, "no shared"):
            list(comparison(build_report({"w": [entry()]}), build_report({"w": []})))

    def test_interrupted_node(self):
        recorder = Recorder(SimpleNamespace(getoption=lambda *a, **kw: "load"), None)
        n = SimpleNamespace(gateway=SimpleNamespace(id="gw2"))
        recorder.pytest_configure_node(n)
        recorder.pytest_testnodedown(n, "lost worker")
        recorder.pytest_sessionfinish(SimpleNamespace(testscollected=2), 0)
        self.assertEqual(recorder.report["incomplete_workers"], ["gw2"])
        self.assertIn("PARTIAL", next(lines(recorder.report)))

    def test_exclusive_clock(self):
        recorder = Recorder(SimpleNamespace(rootpath=HERE), None)
        request = SimpleNamespace(scope="session", node=SimpleNamespace(nodeid=""))

        def timer(name):
            return recorder.pytest_fixture_setup(
                SimpleNamespace(argname=name, func=entry), request
            )

        with patch(
            "pytest_fixture_fanout.perf_counter_ns", side_effect=[0, 15, 55, 95]
        ):
            outer, inner = timer("outer"), timer("inner")
            next(outer)
            next(inner)
            with self.assertRaises(StopIteration):
                next(inner)
            with self.assertRaises(StopIteration):
                next(outer)
        self.assertEqual(
            {x["key"][0]: x["setup_ns"] for x in recorder.local_rows()},
            {"inner": 40, "outer": 55},
        )

    def test_seeded_call_invariant(self):
        rng = random.Random(7493)
        for _ in range(150):
            workers = {
                f"gw{i}": [
                    entry(str(j), calls=rng.randrange(1, 7))
                    for j in range(7)
                    if rng.randrange(2)
                ]
                for i in range(rng.randrange(1, 10))
            }
            report = build_report(workers)
            totals = report["totals"]
            self.assertEqual(
                totals["calls"],
                sum(e["calls"] for rows in workers.values() for e in rows),
            )
            self.assertEqual(
                totals["calls"],
                len(report["groups"])
                + totals["extra_workers"]
                + totals["local_repeats"],
            )


class RunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "pytest.ini").write_text("[pytest]\n", encoding="utf8")

    def suite(self, source, name="test_sample.py"):
        (self.root / name).write_text("import pytest\n" + source, encoding="utf8")

    def run_pytest(self, *args, distributed=False, code=0):
        cmd = [sys.executable, "-m", "pytest", "-q", "-p", "pytest_fixture_fanout"]
        if distributed:
            cmd.extend(["-p", "xdist.plugin", "-n", "2"])
        env = {
            **os.environ,
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTHONPATH": str(HERE),
            "PYTEST_ADDOPTS": "",
        }
        result = subprocess.run(
            cmd + list(args),
            check=False,
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf8",
            errors="replace",
            timeout=40,
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def test_opt_in(self):
        self.suite("def test_a(): pass")
        self.assertNotIn("fixture fanout", self.run_pytest())
        self.assertIn("No shared fixture setups", self.run_pytest("--fixture-fanout"))
        self.assertFalse(list(self.root.glob("*.json")))

    def test_session_and_function(self):
        self.suite("""
@pytest.fixture(scope='session')
def database(): return 'result'
@pytest.fixture
def per_test(database): return database
def test_a(per_test): assert per_test=='result'
def test_b(per_test): assert per_test=='result'
""")
        self.run_pytest("--fanout-json", "out.json")
        data = read(self.root / "out.json")
        self.assertEqual(data["workers"], ["local"])
        self.assertEqual(data["collected"], 2)
        self.assertGreater(data["session_ns"], 0)
        self.assertEqual(
            [(g["name"], g["calls"]) for g in data["groups"]], [("database", 1)]
        )

    def test_params(self):
        self.suite("""
@pytest.fixture(scope='module',params=['confidentialA','confidentialB'])
def who(request): return request.param
def test_who(who): assert who
""")
        self.run_pytest("--fanout-json", "out.json")
        data = read(self.root / "out.json")
        self.assertEqual(sorted(g["param_index"] for g in data["groups"]), [0, 1])
        self.assertNotIn("confidential", json.dumps(data))

    def test_two_classes_and_shared_modules(self):
        self.suite(
            """
@pytest.fixture(scope='module')
def pool(): return 4
@pytest.fixture(scope='class')
def client(pool): return pool
""",
            "conftest.py",
        )
        for name in ("test_a.py", "test_b.py"):
            self.suite(
                """
class TestFirst:
    def test_1(self,client): assert client==4
class TestSecond:
    def test_2(self,client): assert client==4
""",
                name,
            )
        self.run_pytest("--fanout-json", "out.json")
        groups = read(self.root / "out.json")["groups"]
        self.assertEqual(len(groups), 6)
        self.assertEqual(len({r["owner"] for r in groups}), 6)

    def test_class_scope_outside_class_is_not_shared(self):
        self.suite("""
@pytest.fixture(scope="class")
def client(): return 2
def test_a(client): assert client==2
""")
        self.run_pytest("--fanout-json", "out.json")
        self.assertEqual(read(self.root / "out.json")["groups"], [])

    def test_fixture_outcomes(self):
        self.suite("""
@pytest.fixture(scope='module')
def missing(): pytest.skip('offline')
@pytest.fixture(scope='session')
def broken(): raise ValueError('not recorded')
def test_fail(broken): pass
def test_skip(missing): pass
""")
        self.run_pytest("--fanout-json", "out.json", code=1)
        data = json.loads((self.root / "out.json").read_text())
        self.assertEqual((data["totals"]["failed"], data["totals"]["skipped"]), (1, 1))
        self.assertNotIn("not recorded", json.dumps(data))
        with self.assertRaisesRegex(ValueError, "successful"):
            read(self.root / "out.json")

    def test_existing_file(self):
        path = self.root / "report.json"
        path.write_text("existing")
        self.suite("def test_no_run(): assert False")
        self.run_pytest("--fanout-json", "report.json", code=4)
        self.assertEqual(path.read_text(), "existing")

    def test_xdist_loadfile_difference(self):
        self.suite((HERE / "demo_suite.py").read_text(encoding="utf8"))
        for strategy in ["load", "loadfile"]:
            output = self.run_pytest(
                "--dist",
                strategy,
                "--fanout-json",
                strategy + ".json",
                distributed=True,
            )
            self.assertIn("16 passed", output)
        a, b = [read(self.root / name) for name in ("load.json", "loadfile.json")]
        self.assertEqual(a["workers"], ["gw0", "gw1"])
        self.assertEqual(a["incomplete_workers"], [])
        self.assertEqual(a["groups"][0]["worker_count"], 2)
        self.assertEqual(b["groups"][0]["worker_count"], 1)
        self.assertIn("matched groups: 1 -> 0", "\n".join(comparison(a, b)))

    def test_invalid_reports(self):
        path = self.root / "broken.json"
        for r in [
            [],
            {"schema": 1},
            build_report({}, incomplete=["gw1"]),
            build_report({"gw": [entry(calls=-1)]}),
        ]:
            path.write_text(json.dumps(r))
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main([str(path), str(path)]), 2)


if __name__ == "__main__":
    unittest.main()
