# CLAUDE.md

Guidance for agents working on fabric-sim. This file is mirrored to GitHub: keep internal
hostnames, credentials and customer details out of it, and out of everything else in the repo.

## What this is

A simulator of SONiC switches, Juniper SRX firewalls and GPU nodes that exposes each device's real
management API (RESTCONF, gNMI, Junos REST, NETCONF, Redfish, SSH CLIs). The **fabric engine**
computes reachability from the resulting device configuration, so a GPU-as-a-Service control plane
can be tested without hardware. No packets are forwarded.

Python 3.11+ (FastAPI, asyncssh, grpcio) in `fabricsim/`, React + TypeScript + Vite in `ui/`.
Module map: `docs/development.md`. Known gaps, many deliberate: `docs/limitations.md`.

## Commands

```bash
python3.12 -m venv .venv && . .venv/bin/activate   # CI covers 3.11, 3.12 and 3.13
pip install -e '.[dev]'
pytest                                  # whole suite, ~15 s
pytest tests/test_nat.py                # a subset
(cd ui && npm ci && npm run build)      # typecheck + build into fabricsim/ui_dist (gitignored)
(cd ui && npm run dev)                  # Vite on :5173, proxies to a simulator on :8080
fabric-sim serve evpn-vxlan             # example name or YAML path; UI at :8080/ui/
python examples/tenant_isolation.py     # end-to-end check against a running `starter` topology
```

There is no linter or formatter, and no UI test suite: check UI changes with `npm run build` and in
a browser, in both light and dark themes.

## How it fits together

- `Simulator` (`simulator.py`) builds devices and links from a topology dict. `Runtime`
  (`runtime.py`) owns the live simulator and the per-device listeners.
- **Applying a topology replaces the `Simulator` and every device object.** Long-lived code
  (servers, sessions, routes) must look devices up through `runtime.sim` each time, never hold on
  to a `Device`.
- **Device configuration is the only source of truth.** SONiC state is `config_db`
  (`{TABLE: {"key|parts": {field: value}}}`); SRX is a candidate and a committed config tree, as
  nested dicts of `set` tokens (`junos_config.py`). `Fabric.model()` builds a fresh `FabricModel`
  per query, and LAG and BGP/EVPN state are computed too. Don't cache or store derived state.
- **One state, many front ends.** RESTCONF, gNMI, NETCONF, SSH shells, the BMC console and the UI
  all act on the same device state. Put behaviour in the device class or engine, not in one protocol.
- **Writes are atomic.** SONiC: copy `config_db`, change the copy, call `commit()`, which validates
  the whole. SRX: `commit_check()` runs before commit. Never mutate live config past validation.
- MACs, serials and UUIDs are derived from names (`common.py`). Keep output deterministic.
- `/sim/...` is the simulator's control API. Simulator-only helpers never go under vendor paths,
  except the existing `/_sim/` prefix on devices.

## Making changes

- **Stay faithful to the vendor.** Paths, payloads, error bodies and CLI output should match the real
  device. Check vendor docs rather than inventing a shape; real clients (PyEZ, ncclient, pygnmi)
  are used in the tests.
- **Every "no" needs a reason.** Traces explain each decision, and tests assert on the text of
  `reason`. Treat those strings as an interface.
- **New device state:** cover `reset()`, `export_state()` and `import_state()`. If it is a new day-0
  field in the topology spec, add it to `DAY0_KEYS` in `runtime.py`, or re-applying a topology will
  keep stale state.
- **New SRX feature:** consider logical systems and tenant systems as well as the root system.
- **API shape changes:** update `ui/src/types.ts` and `ui/src/api.ts`.
- **UI colours** are CSS variables at the top of `ui/src/styles.css`, defined for both themes. The UI
  must work offline: no CDN assets or web fonts.
- **Example topologies:** the header comment is the title and description shown in the UI.
  `tests/test_topologies.py` expects every example except `default` and `starter` to have 2 SRX, 2 frontend
  switches and 4-8 GPU nodes. Add a test of its reachability.
- **Docs ship with the change.** Update the matching `docs/` page, plus `docs/limitations.md` if a gap
  opens or closes and `README.md` if it covers the feature. New pages go in `docs/toc.yaml`.
  `tests/test_docs.py` checks the TOC, links and heading anchors. The handbook (`docs/book-*.md`) has labs
  that `tests/test_handbook.py` runs; if an output changes, use its `--update`, then recheck the prose. Pushing
  `docs/` to `main` on GitHub also publishes https://ams0.github.io/fabric-sim/.
- **Online demo** (`/demo/` on that site): the simulator runs in the browser through `fabricsim/browser.py`, so
  the control API must import without `uvicorn`, `asyncssh`, `grpcio` or `protobuf`. See `docs/development.md`.
- **Changelog:** add what users will notice under `## Unreleased` in `docs/changelog.md`; the UI shows it. That
  heading never triggers a release.
- **gNMI schema:** `gnmi/gnmi.desc` is generated from `gnmi/proto/`; the command is in
  `fabricsim/gnmi/__init__.py`.
- **Dependencies:** only take versions published at least two weeks ago. UI versions are pinned exactly.

## Pushing: two remotes

Every push goes to both remotes, with the same commits:

| Remote | Where | CI |
|---|---|---|
| `origin` | internal Forgejo (primary) | `.forgejo/workflows/`: image to the Forgejo registry |
| `github` | https://github.com/ams0/fabric-sim (public version) | `.github/workflows/`: tests, image to GHCR, releases |

```bash
git remote add github https://github.com/ams0/fabric-sim.git   # once per clone
git push origin <branch> && git push github <branch>
```

- Treat anything pushed to `github` as public. Check the diff and commit messages for secrets and
  internal names first.
- If one push fails, say so; don't leave the remotes out of step silently. Never force-push `main`.
- The pytest suite runs only on GitHub. Forgejo just builds and smoke-tests the image, so a green
  Forgejo run does not mean the tests pass.

## Releasing

Only release when asked: **pushing a new top entry in `docs/changelog.md` to `main` on GitHub publishes it.**

1. In one `Release vX.Y.Z` commit, turn `## Unreleased` at the top of `docs/changelog.md` into
   `## vX.Y.Z - YYYY-MM-DD`, and set the version in `pyproject.toml`, `fabricsim/__init__.py`,
   `ui/package.json` and `ui/package-lock.json` (two places).
2. Push `main` to both remotes. GitHub runs CI, pushes the image, then creates the tag and release.
   Don't create the tag yourself: the workflow skips the release if it already exists.
3. Once the release is out, copy the tag to Forgejo, which builds its versioned image from it:
   `git fetch github tag vX.Y.Z && git push origin vX.Y.Z`
