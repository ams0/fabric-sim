# Development

## Layout

| Path | |
|---|---|
| `fabricsim/simulator.py` | loads a topology: devices and links |
| `fabricsim/devices/` | `sonic.py` (CONFIG_DB, RESTCONF, CVL), `openconfig/` (writable OpenConfig, see below), `srx.py` + `junos_config.py` (config tree, RPCs, commit check), `gpu.py` (servers with Redfish and agent, GPU nodes, hosts), `storage.py` (storage servers) |
| `fabricsim/fabric.py` | the fabric engine: L2 domains, L3 interfaces, routing, ACLs, firewall, NAT, traces |
| `fabricsim/routing.py` | BGP / EVPN control plane |
| `fabricsim/policy.py` | route maps: validation and evaluation |
| `fabricsim/lag.py` | LACP / MCLAG model |
| `fabricsim/qos.py` | RoCE lossless checks and the QoS template |
| `fabricsim/nvlink.py` | NVLink domains: validation, traces and the matrix |
| `fabricsim/netconf.py`, `gnmi_server.py`, `ssh_server.py`, `shells.py`, `terminal.py` | protocol servers and CLIs |
| `fabricsim/runtime.py` | hot topology replacement and per-device listeners |
| `fabricsim/app.py` | the control API (`/sim`) and UI hosting |
| `fabricsim/browser.py` | runs the control API without a server, for the online demo |
| `fabricsim/generator.py`, `backend.py`, `catalog.py`, `examples.py` | pod generator and its backend designs, hardware catalog, example topologies |
| `ui/` | React + TypeScript + Vite UI |
| `topologies/` | example topologies |
| `docs/` | this documentation (`toc.yaml` orders it) |
| `examples/` | scripts that act as a GPUaaS control plane |
| `tests/` | pytest suite |

### Adding an OpenConfig node

`fabricsim/devices/openconfig/schema.py` is a small engine; `interfaces.py`, `network_instances.py`,
`acl.py` and `routing_policy.py` are trees of `Box` (container), `Lst` (list) and `Leaf`. A leaf says how
to get, set and clear its CONFIG_DB field, and that one definition serves reads, updates, replaces and
deletes in RESTCONF and gNMI. Containers are written in the order they are declared. Add a node only if
the engine honours it, or list it under
[Stored but without effect](openconfig.md#stored-but-without-effect).

## Setup

```bash
pip install -e '.[dev]'
(cd ui && npm ci && npm run build)
pytest                       # ~100 tests, about 15 seconds
```

The suite includes NETCONF tests with real Juniper PyEZ and ncclient clients, gNMI tests with
pygnmi, SSH and web-terminal tests, and one test per example topology.

UI development: run `cd ui && npm run dev` (Vite on port 5173, proxying `/sim` and `/devices`
to a simulator on 8080), and `npm run typecheck`.

## Docs

The pages under `docs/` are plain Markdown. They are served by `GET /sim/docs[/{slug}]` and
rendered in the UI. To add a page, create `docs/<slug>.md` starting with a `# Title` and add
the slug to `docs/toc.yaml`. Link to other pages with relative links (`[NAT](nat.md#proxy-arp)`);
the UI turns them into in-app navigation.

The same pages are published at <https://ams0.github.io/fabric-sim/> by `.github/workflows/pages.yml` when
`main` changes. To see that site locally, run `(cd ui && npm run docs-site)` and open `site/index.html`.

## Online demo

The same workflow publishes <https://ams0.github.io/fabric-sim/demo/> from `main`. GitHub Pages only serves files,
so the page runs the simulator itself: `ui/src/demo/worker.ts` loads Python in a web worker
([Pyodide](https://pyodide.org), from cdn.jsdelivr.net), unpacks `fabricsim/`, `docs/` and `topologies/`, and
calls the control API through `fabricsim/browser.py`. The UI is the normal one; `ui/src/transport.ts` decides
whether it talks to the network or to the worker.

- To try it locally, run `(cd ui && npm run demo)`, then `python -m http.server -d site` and open
  <http://127.0.0.1:8000/demo/>. It does not work from a `file://` URL.
- The control API must import without `uvicorn`, `asyncssh`, `grpcio` and `protobuf`, which are not loaded in the
  browser: import those where a listener starts. `tests/test_browser.py` checks this.
- A new Python dependency of the control API must be in Pyodide, and added to `loadPackage` in `worker.ts`.

## Handbook labs

The [handbook](book-index.md) chapters are `docs/book-*.md`. `tests/test_handbook.py` runs their labs: every
`bash` and `console` block after a `fabric-sim serve ...` line. It compares the result with the output on the
page. After a change that alters an output, run `python tests/test_handbook.py --update [book-nat ...]`, read the
diff, and check that the text around it is still true. Snippets that must not run use `sh`, `yaml` or no language.

## CI

`.github/workflows/ci.yml` runs on every push and pull request:
- pytest on Python 3.11, 3.12 and 3.13;
- the UI typecheck and build;
- an end-to-end job that starts the simulator, onboards tenants through the vendor APIs and
  asserts isolation. It then checks each device's own port, NETCONF and gNMI, hot-applies a
  generated 32-node BGP/EVPN pod with RoCE rails, and asserts backend isolation, lossless paths
  and that every BGP session is Established.

`.github/workflows/docker.yml` builds the multi-arch image, smoke-tests the container (health
check, UI, examples, Redfish, the tenant example inside the container, NETCONF/gNMI/SSH ports), and
pushes to GHCR from the default branch and release tags.

## Releasing

Releases are driven by `docs/changelog.md`:
1. Rename its `## Unreleased` section, where changes collect, to `## vX.Y.Z - date`, and bump the version in `pyproject.toml`,
   `fabricsim/__init__.py` and `ui/package.json`.
2. Merge to `main`.

`.github/workflows/release.yml` then:
- checks the entry (version format, matching `pyproject.toml`, tag not taken);
- runs the full CI suite on that commit;
- builds and smoke-tests the image, and pushes `ghcr.io/ams0/fabric-sim:X.Y.Z` and `:X.Y`;
- creates the `vX.Y.Z` tag and the GitHub Release with the entry as notes.

Pre-release versions (`v1.0.0-rc.1`) are published as pre-releases. The workflow can also be
started by hand from Actions → Release → Run workflow.

## Forgejo

`.forgejo/workflows/docker.yml` builds the image on a Forgejo instance and pushes it to that
instance's container registry as `<forgejo-host>/<owner>/<repo>`: `latest` and `sha-<short>`
from `main`, `X.Y.Z` and `X.Y` from `vX.Y.Z` tags. Other branches build and smoke-test only.
Forgejo uses this folder and ignores `.github/workflows`; GitHub does the opposite.

It needs a runner labelled `docker` (or the label in the `RUNNER_LABEL` repository variable)
with access to a Docker daemon. If the automatic job token may not push packages on your
instance, add the repository secrets `REGISTRY_USERNAME` and `REGISTRY_TOKEN` (a token with
package write permission). Set the `IMAGE_PLATFORMS` variable, for example
`linux/amd64,linux/arm64`, for a multi-arch build; that needs buildx with QEMU on the runner.

## Dependencies

Dependabot proposes updates. New dependency versions are only taken once they have been
published for at least two weeks.
