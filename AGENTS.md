# Agent guidelines

## Ownership

| Document | Audience | Owns |
| --- | --- | --- |
| `README.rst` | People using the project | What it is, quick start, requirements, configuration and what a run does |
| `docs/ARCHITECTURE.md` | Developers and agents | Structure, run flow, design decisions and `## Invariants` |
| `docs/ON-DEMAND-APPS.md` | The owner, developers and agents | Why applications load on demand, what it improves, its costs and what was ruled out |
| `docs/ROADMAP.md` | The owner and agents planning work | Goals, Next, Candidates, Ruled out, Open questions and Decisions |
| `docs/install.rst` | Users and developers | Installation, building, simulator use and troubleshooting |
| `docs/appguide.rst` | Application developers | Application lifecycle, API, naming, submission and upload procedures |
| `docs/wasp.rst` | Developers and agents | API and bootloader protocol reference |
| `docs/apps.rst` | Application developers | Application and watch-face reference index |
| `docs/contributing.rst` | Contributors | Contribution workflow, style, licensing and conduct |
| `docs/index.rst` | Documentation readers | Sphinx contents and navigation |
| `tools/wasptool/README.md` | wasptool users | wasptool installation and commands |
| `tools/site/news/wasp-os-0.5.md` | Watch users | 0.5 release notes and known limits |
| `AGENTS.md` | Agents and contributors | Rules and process: checks, workflow, ownership table and same-PR rule |
| Other retained documents | Their existing audiences | Their existing subject matter; link rather than copy |

## Same-PR rule

The owning document changes in the same issue and PR as the behaviour it describes. The plan names affected documents; implementation updates the owner in the same issue and PR; handoff names updated documents or says why none changed.

## Tests: related locally, full suite on GitHub

While working, run only the tests related to the change. Do not run the full suite, the docs build or a firmware build on the Mac as a routine check before a pull request: GitHub runs them, and nothing merges until its checks pass. Run more locally only to investigate a failure, when the change is to that build itself, when a figure such as free flash is needed, or to make a package for the watch.

One simulator test file, or one test within it:

```
uv run make check PYTEST_RESTRICT=wasp/boards/simulator/test_unit.py
uv run make check PYTEST_RESTRICT='wasp/boards/simulator/test_unit.py::test_lighten'
```

By kind of change:

| Change | Command |
| --- | --- |
| Simulator, OS, apps, watch faces | `uv run make check PYTEST_RESTRICT=wasp/boards/simulator/test_<area>.py`, or one test: `PYTEST_RESTRICT='wasp/boards/simulator/test_unit.py::test_lighten'` |
| NOR-flash / flash-driver paths | `uv run make check PYTEST_RESTRICT=wasp/boards/simulator/test_nor_flash.py` (needs the unix-port build, docs/install.rst) |
| `tools/` scripts | `uv run pytest tools/test_<name>.py` |
| heapbench | `uv run pytest tools/test_heapbench.py` (host-side; CI builds the 32-bit target and runs the 9 integration cases) |
| wasptool | `(cd tools/wasptool && uv run --locked pytest)` |
| site | `node --test tools/site/tests/*.test.mjs` |
| browser simulator | `node --test wasp/boards/browser/tests/*.test.mjs` |
| docs, or anything the manual imports (`wasp/icons.py` — keep `wasp/boards/sphinx/icons.py` in step) | `uv run --group docs make docs` |

The commands that run everything locally (`uv run make check`, `uv run --group docs make docs`, a firmware build) stay documented in docs/install.rst for the exception cases above.

## Detailed guides

- [Contributor workflow and style](docs/contributing.rst)
- [Installation, building and simulator use](docs/install.rst)
- [Application development and upload procedures](docs/appguide.rst)
