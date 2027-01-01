# Pytest Fixture Fanout · pytest-xdist fixture setup diagnostics

**Which shared fixtures did pytest set up on more than one worker?** See the worker IDs, setup counts and setup time for each scope. Compare two xdist schedulers on the same suite before changing your CI configuration.

[**Try the browser example ↗**](https://abdallah-mosulhy.github.io/kitfold-html/examples.html#pytest-fixture-fanout) · [Downloads](https://github.com/abdallah-mosulhy/pytest-fixture-fanout/releases/latest) · No sign-in

[العربية](README_AR.md) · [Download the wheel and demo](https://github.com/abdallah-mosulhy/pytest-fixture-fanout/releases/latest) · [How grouping works](#how-grouping-works)

[![Session fixture → Compare gw0 and gw1 → Two setups](walkthrough.gif)](https://abdallah-mosulhy.github.io/kitfold-html/examples.html#pytest-fixture-fanout)

```text
                 --dist=load                  --dist=loadfile
                 ───────────                  ───────────────
worker gw0       catalog → 8 tests            catalog → 16 tests
worker gw1       catalog → 8 tests            idle
fixture setups   2                            1
```

This example illustrates one possible split. Running a module fixture once per worker can be expensive, even though every test passes. Keeping the module together can also leave workers idle. Look at **both** setup work and session time.

## Try it in a clean virtual environment

Use Python 3.10+, pytest 8.2–9.x and pytest-xdist 3.6–3.x for parallel runs. The plugin can also report a serial run without xdist.

```sh
git clone https://github.com/abdallah-mosulhy/pytest-fixture-fanout.git
cd pytest-fixture-fanout
python -m pip install ".[xdist]"
python -m pytest -q -n 2 --dist=load --fanout-json load.json demo_suite.py
python -m pytest -q -n 2 --dist=loadfile --fanout-json grouped.json demo_suite.py
fixture-fanout load.json grouped.json
```

The example uses one file with 16 tests and a module fixture that waits 50 ms. Here is a measured run on Python 3.13, pytest 9.2.0 and xdist 3.9.0.

```text
load (2 workers) -> loadfile (2 workers)
1 matched groups | 0 only before | 0 only after
Session elapsed (ms): 441.2 -> 446.2
  workers   calls       setup ms (sum)   fixture @ scope owner (definition)
  2->1      2->1        101.0->50.4      catalog @ demo_suite.py (demo_suite.py:8)
Extra worker starts across matched groups: 1 -> 0
```

Grouping cut the setup work roughly in half in this run. Elapsed time was slightly higher. The two setup calls could run in parallel, and starting workers also took time. Repeat on representative tests before deciding.

## Use in your own project

Install the [release wheel](https://github.com/abdallah-mosulhy/pytest-fixture-fanout/releases/latest) in your test environment. Install xdist separately if you use parallel workers.

```sh
python -m pip install ./pytest_fixture_fanout-1.0.0-py3-none-any.whl
python -m pytest -n 4 --fixture-fanout
```

| Command or option | Result |
| --- | --- |
| `--fixture-fanout` | Print up to ten groups, prioritizing fixtures started by multiple workers, then summed setup time. |
| `--fanout-json FILE` | Also save all groups, including per-worker timings in nanoseconds. Choose a new file in an existing directory. |
| `fixture-fanout A.json B.json` | Compare matching groups from two successful runs, report unmatched counts and warn on a different number of collected tests. |

The installed plugin registers options through pytest's entry points. Recording is off until you use one of the two pytest options. The comparison command only reads JSON. It never starts a test suite. It returns 2 for an unreadable, failed or incomplete run, or when no groups match. A comparison does not enforce a performance threshold.

## How grouping works

A group combines fixture name, definition location, effective scope, scope owner and parameter index. A module-scoped `db` in `conftest.py` used by two different test files gets two groups. A single file spread across three workers can produce three starts of the same group.

- **Extra worker starts** counts distinct reporting workers after the first for each group. One group on three workers contributes two. This measures distribution. It does not establish that two setups could safely be removed.
- **Same-worker repeats** counts additional calls within each worker and group. Dependency parameters and resource lifetimes can legitimately trigger more setup calls.
- **Shared setup work** sums elapsed time in shared fixture setup hooks across workers. Nested shared fixture setup is subtracted from the enclosing hook to avoid double counting. Setup can include other hook overhead and waiting. Failed and skipped attempts are recorded. Teardown and test bodies are excluded.
- **Session elapsed** measures the controller's session-start to session-finish interval. It includes collection and scheduling. It excludes command startup and final report printing.

The report covers session, package, module and class fixtures. It omits function scope and class scope used without a test class. Worker payloads contain aggregate numbers and identifiers. Reports include source paths, owner IDs and fixture names. They omit fixture values, parameter values, exception messages and test output. Review project identifiers before sharing.

## Interpreting a result

If a module or class dominates, try the same selection and worker count with [loadfile or loadscope](https://pytest-xdist.readthedocs.io/en/stable/distribution.html). Session fixtures may still start on every worker, as explained in the [xdist fixture guide](https://pytest-xdist.readthedocs.io/en/stable/how-to.html#making-session-scoped-fixtures-execute-only-once). The plugin never changes scheduling or shares fixture objects between processes.

Keep the source revision and selection fixed. Moving a definition to another line changes its identity. Parameter **indices** distinguish common parameterized fixtures but two different indirect values can use the same index. A changing dependency can also replace a fixture within the same scope. Treat those groups as leads for review. Interrupted workers are marked in the report.

## Development

Run `python -m unittest` after installing the xdist extra. Tests include real subprocess runs with two workers, a deterministic nested timer test and 150 seeded aggregation checks.

[MIT license](LICENSE)

## Related tools

- [Shard Replay](https://github.com/abdallah-mosulhy/shard-replay) — Compare parallel test schedules on saved Playwright runs.
- [Actions Gap Map](https://github.com/abdallah-mosulhy/actions-gap-map) — See where time goes between GitHub Actions jobs.
