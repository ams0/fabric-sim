# Releases

Newest first. Adding a new `## vX.Y.Z` entry at the top and merging it to `main` publishes that
release automatically (`.github/workflows/release.yml`): CI runs, the container image is pushed
as `ghcr.io/ams0/fabric-sim:X.Y.Z` and `:X.Y`, and the tag and GitHub Release are created with
the entry below as the notes. Bump `version` in `pyproject.toml` to match first.

## v0.2.0 - 2026-11-30

- **NETCONF over SSH for SRX**, compatible with Juniper PyEZ and ncclient: standard operations,
  all Junos RPCs with XML replies, `<command>`, and set/text/JSON config loads with Junos
  `replace:` semantics.
- **gNMI for SONiC**: Capabilities, Get, atomic Set and Subscribe (ONCE/POLL/STREAM with
  SAMPLE or ON_CHANGE). Covers SONiC YANG and read-only OpenConfig paths, including
  synthetic interface counters.
- **LAG / MCLAG**: PortChannels, MCLAG domains and host bonds, modelled on LACP
  (bundled/standby/suspended). Traffic only flows over bundled links. Adds the
  `openconfig-lacp` and `openconfig-mclag` views.
- **RoCE**: SONiC QoS tables (PFC, DSCP/TC/PG maps, buffers, WRED/ECN, PFC watchdog), a
  reference lossless template, and per-hop lossless/ECN checks on the physical switch path.
  Includes host NIC QoS and a lossless reachability matrix.
- The generator gains `--dual-homed` (MCLAG leaf pairs) and `--roce-qos`. The UI shows LAG and
  MCLAG state, protocol endpoints, a RoCE matrix and per-hop checks.
- The container now also exposes ports 8300-8399 (NETCONF) and 50050-50199 (gNMI).

## v0.1.0 - 2026-11-30

- API-faithful simulators for SONiC (RESTCONF), Juniper SRX (Junos REST) and GPU nodes
  (Redfish plus a host agent), with a fabric reachability engine for multi-tenancy testing.
- A React topology designer with hot apply and a pod generator.
- A GPU/NIC hardware catalog.
- CI, and a multi-arch container image on GHCR.
