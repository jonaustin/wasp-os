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

## Detailed guides

- [Contributor workflow and style](docs/contributing.rst)
- [Installation, building and simulator use](docs/install.rst)
- [Application development and upload procedures](docs/appguide.rst)
