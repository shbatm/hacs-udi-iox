# CLAUDE.md

## Overview

`hacs-udi-iox` is a Home Assistant HACS custom component for Universal Devices **eisy** controllers on **IoX 6.0+**. It registers the HA domain `udi_iox` and is built on [`pyisyox`](https://github.com/shbatm/pyisyox) 6.x (pinned exactly in `manifest.json` and `requirements.txt`). Minimum HA version is in `hacs.json`.

Polisy is end-of-life: auto-discovery for it is removed; the README's "Legacy Hardware Scope" section documents the manual-config path that still works.

### Relationship to the other ISY integrations

| Integration | Library | Hardware | Domain | State |
|---|---|---|---|---|
| core `isy994` (in `../home-assistant-core`) | `pyisy` 3.x | ISY-994 | `isy994` | maintained upstream |
| `hacs-isy994` (sibling repo) | old `pyisyox` 1.0.0b0 | ISY-994 / IoX | `isy994` | **archived** |
| `hacs-udi-iox` (this repo) | `pyisyox` 6.x | eisy, IoX 6+ | `udi_iox` | active |

- `udi_iox` coexists with core `isy994` (distinct domains, distinct libraries).
- It does **not** coexist with `hacs-isy994`: both want a different `pyisyox` in HA's shared environment, and whichever loads last wins. The README tells users to remove `hacs-isy994` first; keep that warning accurate if install docs change.

## Status

Feature-complete for IoX 6+ and released on a CalVer scheme (`manifest.json` `version`, e.g. `2026.11.1`). Quality scale: bronze. Highlights:

- Portal (JWT) login only — the LocalAuth flow was dropped, and UDI is retiring local `/rest` login, so don't reintroduce it.
- Classifier-driven entity wiring via `pyisyox.classify()` / `aux_controls`.
- SSDP (gated to IoX 6+) and DHCP discovery.
- Programs / network resources / variables as typed wrappers; services; Repair-card lifecycle UX; WS-health surface.

Issues: <https://github.com/shbatm/hacs-udi-iox/issues>.

## Development

The devcontainer installs HA and test fixtures, bind-mounts `../pyisyox` to `/workspaces/pyisyox` and installs it editable (pyisyox changes are live), and creates `.homeassistant/` with `custom_components/udi_iox` symlinked in.

```bash
# inside the container (or from the host: docker exec <container> /opt/venv/bin/<tool>)
source /opt/venv/bin/activate
pytest tests/
hass -c /workspaces/hacs-udi-iox/.homeassistant
```

### Tests

- Tests use `pytest_homeassistant` and drive a **real** `pyisyox.Controller` built from `pyisyox.testing` factories (`make_controller`, `make_load_result`, `make_node_record`, `fire_event`, …) backed by the bundled anonymized eisy6 profile. Don't add hand-rolled fakes for pyisyox types — add a factory to `pyisyox.testing` instead.
- Every entity platform has syrupy snapshot coverage under `tests/snapshots/`; regenerate with `pytest --snapshot-update` when an intentional entity change lands, and review the diff.

### Linting

```bash
pre-commit run --all-files
ruff check custom_components/udi_iox --fix
ruff format custom_components/udi_iox
```

ruff (line 88, target py312), codespell, yamllint, prettier, mypy, pylint. mypy/pylint hooks go through `script/run-in-env.sh`, which uses `./.venv` if present, else `/opt/venv` — a fresh git worktree outside the container needs a `.venv`.

A pre-commit hook (`scripts/check_strings_sync.py`) fails if `strings.json` and `translations/en.json` disagree on keys — edit both together.

## Working with pyisyox 6.x

The full public API is re-exported from the package root — see `pyisyox/__init__.py` (`__all__`) in `../pyisyox` rather than a copy here. Things worth knowing:

- Some imports used here come from submodules, not the root: `pyisyox.constants` (`CMD_*`, `PROP_*`, `TAG_ENABLED`, `Protocol`, `EventStreamStatus`, `COMMAND_FRIENDLY_NAME`), `pyisyox.schema.editor` (`Editor`, `EditorRange`), `pyisyox.schema.nodedef` (`NodeDef`, `Command`), `pyisyox.runtime.events` (`ProgramRunState`), `pyisyox.helpers.session` (`build_sslcontext`, `TLSVersionError`).
- The pre-v6 API is gone: `ISY`, `Connection`, `ISYConnectionInfo`, `NodeBase`, `EntityStatus`, `NodeChangedEvent`, and modules like `pyisyox.connection`, `pyisyox.programs`, `pyisyox.variables`, `pyisyox.nodes`. If old `isy994` code references them, translate to `Controller` / runtime wrappers rather than shimming.
- Where logic belongs: pyisyox owns **capability** (anything derivable from one nodedef + editors); this integration owns **policy** (entity naming, HA device grouping/sub-node folding, `EntityCategory`, climate min-gap, retry/debounce, auth/offline UX). See pyisyox's `CLAUDE.md` for the full rule.

## Workflow

- PRs target `main` and are merged with merge commits; releases are `chore: <version>` PRs bumping `manifest.json`.
- Don't backport this repo's patterns into `../home-assistant-core`'s `isy994` or `../PyISY` without a deliberate port — core depends on PyISY 3.x's stable API.
