"""Opt-in pytest and xdist hooks. Only aggregate setup measurements leave workers."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from time import perf_counter_ns

import pytest

from fanout_report import build_report, lines

KEY = "fixture_fanout_v1"


def pytest_addoption(parser):
    group = parser.getgroup("fixture fanout")
    group.addoption(
        "--fixture-fanout",
        action="store_true",
        help="report shared fixture setup work by worker",
    )
    group.addoption(
        "--fanout-json",
        metavar="FILE",
        help="create a new fixture fanout JSON report (also enables summary)",
    )


def pytest_configure(config):
    path = config.getoption("fanout_json")
    if not (path or config.getoption("fixture_fanout")):
        return
    if path and not hasattr(config, "workerinput"):
        target = Path(path)
        if target.exists() or not target.parent.is_dir():
            raise pytest.UsageError(
                "--fanout-json requires a new file in an existing directory"
            )
    config.pluginmanager.register(Recorder(config, path), KEY)


def definition(function, root):
    try:
        f = inspect.unwrap(function)
        obj = f.__code__
        path = Path(obj.co_filename).resolve()
        loc = (
            path.relative_to(root).as_posix()
            if path.is_relative_to(root)
            else f.__module__
        )
        return f"{loc}:{obj.co_firstlineno}"
    except (OSError, AttributeError, ValueError, RuntimeError, TypeError):
        return getattr(function, "__module__", None) or "<unknown>"


def identity(fixturedef, request, root):
    scope = request.scope
    if scope == "function" or (scope == "class" and request.cls is None):
        return None
    owner = request.node.nodeid.partition("[")[0] or "<session>"
    param = request.param_index if hasattr(request, "param") else None
    return (fixturedef.argname, definition(fixturedef.func, root), scope, owner, param)


class Recorder:
    def __init__(self, config, path):
        self.config = config
        self.path = path
        self.entries = {}
        self.active = []
        self.workers = {}
        self.incomplete = set()
        self.expected = set()
        self.report = None
        self.write_error = None
        self.started_ns = None

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionstart(self, session):
        self.started_ns = perf_counter_ns()

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_fixture_setup(self, fixturedef, request):
        key = identity(fixturedef, request, self.config.rootpath)
        if key is None:
            return (yield)
        stats = self.entries.setdefault(
            key, {"calls": 0, "setup_ns": 0, "failed": 0, "skipped": 0}
        )
        stats["calls"] += 1
        # Dynamic getfixturevalue() calls can nest hooks. Charge inner setup once.
        self.active.append(0)
        start = perf_counter_ns()
        try:
            return (yield)
        except (pytest.skip.Exception, pytest.xfail.Exception):
            stats["skipped"] += 1
            raise
        except BaseException:
            stats["failed"] += 1
            raise
        finally:
            elapsed = perf_counter_ns() - start
            nested = self.active.pop()
            stats["setup_ns"] += max(0, elapsed - nested)
            if self.active:
                self.active[-1] += elapsed

    def local_rows(self):
        return [{"key": list(key), **stats} for key, stats in self.entries.items()]

    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node):
        self.expected.add(node.gateway.id)

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node, error):
        worker = node.gateway.id
        rows = (getattr(node, "workeroutput", None) or {}).get(KEY)
        if error or rows is None:
            self.incomplete.add(worker)
        if rows is not None:
            self.workers[worker] = rows

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session, exitstatus):
        if hasattr(self.config, "workeroutput"):
            self.config.workeroutput[KEY] = self.local_rows()
            return
        if not (self.expected or self.workers or self.incomplete):
            self.workers["local"] = self.local_rows()
        self.incomplete.update(self.expected - self.workers.keys())
        self.report = build_report(
            self.workers,
            incomplete=self.incomplete,
            distribution=self.config.getoption("dist", default="no") or "no",
            exitstatus=int(exitstatus),
            collected=session.testscollected,
            session_ns=perf_counter_ns() - self.started_ns
            if self.started_ns is not None
            else None,
        )
        if self.path:
            try:
                with Path(self.path).open("x", encoding="utf-8", newline="\n") as fh:
                    json.dump(self.report, fh, indent=2)
                    fh.write("\n")
            except OSError as exc:
                self.write_error = str(exc)
                if not exitstatus:
                    session.exitstatus = pytest.ExitCode.USAGE_ERROR

    def pytest_terminal_summary(self, terminalreporter):
        if self.report is not None:
            terminalreporter.write_sep("=", "fixture fanout")
            for line in lines(self.report):
                terminalreporter.write_line(line)
            if self.write_error:
                terminalreporter.write_line(
                    "Could not write report: " + ascii(self.write_error), red=True
                )
