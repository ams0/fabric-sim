# Changelog

What changed in each version, newest first. The UI shows the running version at the bottom of the sidebar, and
`fabric-sim --version` and `GET /sim/version` report it too. *Unreleased* is what `main`, the `latest` container
image and the [online demo](https://ams0.github.io/fabric-sim/demo/) have on top of the last version.

## v0.11.0 - 2026-12-28

- **Tab completion** in the SONiC, Junos and Linux CLIs, over SSH and in the web terminal: commands, options, and names
  such as ports, VLANs, bonds and zones. See [SSH and the CLIs](ssh-cli.md).
- **New default topology**: `fabric-sim serve` starts a configured pod of 8 servers with 8× B300, a lossless 800G
  backend that joins all 64 GPUs, a storage server, and a 200G frontend with EVPN multihoming. See [default](examples.md#default). The
  small unconfigured pod that was the default is now [`starter`](examples.md#starter): use `fabric-sim serve starter`
  if your scripts expect `spine1` or `fw1`. The online demo starts with the new pod too.
- **Storage servers**: a new device type, `storage_server`, with configurable disks and network. It has a BMC with the
  drives in Redfish, power control, an agent and a shell with `lsblk` and `nvme list`. By default it has two 200G
  cables to the frontend. See [Storage servers](storage-servers.md).
- **Bonds and addresses in the inspector** for GPU nodes and storage servers. Auto-layout centres dual-homed servers
  below their switches, and server rows no longer overlap.
- **Mixed GPU pods**: *Generate* now takes groups of nodes, each with its own GPU model, GPUs per node, storage
  NICs and interconnect: none, RoCE, NVLink or NVLink + RoCE. See [Pod generator](generator.md#node-groups).
- **Backend network designs**: one switch, one switch per rail, or rails with spines, addressed and configured for
  lossless RoCE from day 0. See [Backend designs](generator.md#backend-designs).
- **NVLink**: GB200 and GB300 nodes can share an NVL72 rack (`nvlink_domain`). The Reachability page has an
  NVLink view, and nodes answer `nvidia-smi nvlink -s` and `nvidia-smi topo -m`. See
  [NVLink](gpu-nodes.md#nvlink). The GPU catalog gains the L40.
- **This changelog**, and the running version, in the UI.
- **Online demo**: the simulator [in your browser](https://ams0.github.io/fabric-sim/demo/), nothing to install.
- **The Fabric Handbook**: [22 chapters](book-index.md) that explain every feature, with labs. The documentation is
  also at <https://ams0.github.io/fabric-sim/>.
- **SONiC**: [writable OpenConfig](openconfig.md) for interfaces, VRFs, BGP and ACLs;
  [routing policy](routing.md#routing-policy); [route leaking between VRFs](routing.md#route-leaking-between-vrfs);
  [EVPN multihoming](lag-mclag.md#evpn-multihoming); attached hosts; and the management interface.
- **Traces from a device name** (`gpu01` instead of `gpu01:eth0`) leave from the NIC on the destination's subnet, or
  else from a frontend NIC.
- **Fixed**: firewalls passed replies to sessions they didn't hold; a PortChannel that was shut or below
  `min_links` still forwarded; a second SRX NAT pool replaced the first, and reordered SRX policies were not
  committed.

## v0.10.0 - 2026-12-16

- **Switch ports on the canvas**: every switch shows its faceplate, two rows like the real box
  (`Ethernet0` top left, `Ethernet4` below it, uplinks at the right end); firewalls show their
  ports in one row. Free ports are hollow, cabled ports filled. Hover a port for the far end, click
  it to select its cable. Cables leave from the port they are plugged into. See
  [Web UI](ui.md#ports-and-nic-roles).
- **NIC roles at a glance**: GPU nodes show one square per NIC in its role colour (frontend,
  backend, storage, management) and per-role counts (`FE 1/1 · BE 8/8 · ST 0/2`; live, the NICs that
  are up). Cables take the colour of the GPU NIC they connect; switch, firewall and host links are
  *fabric*. Live state stays on top: red when oper down, dashed when unplugged, faded before Apply.
  *Colour by NIC role* in the toolbar switches back to state-only colours.
- Dragging from a free port cables that exact port.
- Auto-layout spaces GPU nodes by their card width, so they no longer touch.

## v0.9.0 - 2026-12-16

- **BMC type per GPU node**: `bmc: openbmc` (default for hand-added nodes, unchanged) or
  `bmc: idrac`, set in the topology or with *BMC type* in the inspector. `idrac` serves the Dell
  iDRAC9 Redfish layout (`Systems/System.Embedded.1`, `Managers/iDRAC.Embedded.1`,
  `VirtualMedia/CD`), Dell OEM data with a service tag, the factory login `root` / `calvin`, iDRAC
  firmware versions, BIOS attributes, and BIOS changes applied through iDRAC-style configuration
  jobs at the next power-on or restart. See [GPU nodes](gpu-nodes.md#redfish-bmc).
  - Both types now have a system event log (power, boot override, virtual media, logins, jobs),
    session logout and `Manager.Reset`.
- **BMC web console**: every GPU node serves one at `/` on its port and under
  `/devices/<name>/`: login, system summary and inventory, power, boot override, virtual media,
  the event log, and on iDRAC nodes the BIOS settings and job queue. It works only through the
  node's Redfish API.
- **BMC login in the UI**: the status API now reports GPU nodes' BMC credentials (they were
  missing), so the inspector, its *Live* tab and the Devices page show them, with links to the
  console. Before a topology is applied, the inspector shows the factory login of the chosen type.
- **Pod generator**: a pod-wide BMC type (`--bmc` / `bmc`, *BMC type* in the Generate dialog),
  defaulting to Dell iDRAC.

## v0.8.0 - 2026-12-14

- **First-run tour**: the first time a browser opens the UI, a welcome dialog explains the
  simulator, plays a short example session and shows what the loaded topology contains. *Take the
  tour* walks through the UI in 11 steps, each highlighting one part of the screen (pages, canvas,
  templates, adding devices, inspector, *Apply*, Devices, Reachability, Routing, Docs). Arrow keys
  move, Esc ends it, and *Tour* in the header replays it. See [Web UI](ui.md#first-visit-and-the-tour).
- **SRX logical systems and tenant systems**: `logical-systems <name>` and `tenants <name>` are
  separate firewalls inside one SRX, each with its own zones, policies, address books,
  applications, routing instances, static routes and NAT, bound to a `system security-profile`.
  - `lt-0/0/0` units paired with `peer-unit` link systems; traffic crossing them is checked by
    both systems' policies, and traces name the system (`[logical-system A] policy ...`).
  - Commit check covers each system, units claimed by two systems, `lt-0/0/0` peers,
    security-profile binding and maximums, and the tenant-system routing-instance rules.
  - Interface, zone, policy, route and NAT RPCs take `logical-system=<name|all>` or
    `tenant=<name|all>`, also over NETCONF. The Junos CLI has `show ... logical-system|tenant`
    and `set cli logical-system|tenant <name>`. See [SRX](srx.md#logical-systems-and-tenant-systems).
- **Forgejo image build**: the Forgejo Actions workflow installs a docker client when the job
  image has none, builds with host networking (BuildKit `RUN` steps could not resolve names on
  hosts with IPv6 nameservers but no IPv6), and its UI, examples and docs smoke checks now
  actually run.

## v0.7.1 - 2026-12-03

- **New look**: the UI is restyled with white surfaces and a blue accent (slate and blue in the
  dark theme), a light sidebar, and the system UI font (Inter where installed) for headings and
  text. The terminal, canvas minimap and docs follow the new palette.
- The UI no longer loads web fonts, so it renders the same with no internet access (for example
  in an air-gapped container).

## v0.7.0 - 2026-12-03

- **Documentation**: full docs under `docs/` (21 pages): getting started, Docker, the UI,
  writing topologies, the examples, the generator, every device API (SONiC, SRX, GPU nodes, CLIs),
  how the fabric engine decides, BGP/EVPN/ECMP, NAT, LAG/MCLAG, RoCE, the control API, a guide to
  building and testing a GPUaaS control plane, troubleshooting and limitations.
  - Served by the simulator (`GET /sim/docs`, `/sim/docs/{page}`) and shipped in the image.
  - A new **Docs** page in the UI with a filterable table of contents, "on this page" links,
    previous/next and in-app links between pages. Pages are bookmarkable
    (`/ui/#/docs/routing/ecmp`); the other UI pages now have addresses too, so the browser's
    back button works.
  - A test checks that every page is listed and every link and anchor resolves.
- **CLI and container**: `fabric-sim serve` defaults to the default topology; arguments that
  start with an option imply `serve` (so `docker run IMAGE --log-level info` works); `--host`
  defaults to `$FABRIC_SIM_HOST`, which the image sets to `0.0.0.0`, so
  `docker run IMAGE serve evpn-vxlan` needs no `--host`.
- **UI**: the sidebar link to the interactive API docs is now labelled "OpenAPI".
- New UI dependencies: `marked` and `DOMPurify` (loaded only on the Docs page).

## v0.6.0 - 2026-12-02

- **Example topologies**: seven ready-made designs with 2 frontend switches, 2 SRX firewalls and
  4-8 GPU nodes, configured from day 0 (tenants, gateways, firewall policy, NAT). Each file has
  a diagram, the design notes, the expected reachability and a "Try:" experiment, and a test
  checks that behaviour.
  - `vlans-l2`: L2 switches, a firewall per tenant as gateway, SNAT and a DNAT-published service.
  - `mclag-two-tier-fw`: MCLAG pair with dual-homed bonded nodes, internal plus edge firewall.
  - `evpn-vxlan`: BGP EVPN stretching tenant VLANs between two leaves over an ECMP underlay.
  - `evpn-irb-vrf`: symmetric IRB with tenant VRFs, anycast gateways and type-5 routes.
  - `l3-ecmp-firewalls`: routed access with numbered eBGP and ECMP across both firewalls.
  - `anycast-gw-acl`: anycast gateway on the switches, tenant isolation with SONiC ACLs.
  - `frontend-backend-roce`: frontend plus rail-optimised lossless RoCE backend.
- **Loading examples**: an *Examples* picker in the UI toolbar, `fabric-sim examples`,
  `fabric-sim serve <name>` (also in the container), and `GET /sim/examples[/{id}]`.
- **Topology files**: SONiC `roce_qos: [ports] | all` pre-loads the lossless RoCE template.
- **Changed**: applying a topology with "Keep device config" keeps a device's live config only
  while its day-0 config in the spec is unchanged; devices that come with new day-0 config
  (for example from another example) start from it.
- **Fix**: on BGP switches, a routed port that goes down withdraws its connected route, so
  static ECMP next hops behind it fail over.

## v0.5.1 - 2026-12-02

- **UI**: the device inspector's Settings tab now shows a copyable `ssh -p <port> <user>@<host>`
  command, and labels the management IP as simulated and not reachable. SSH ports are served on
  the host running the simulator, not on the management IPs.
- **Docs**: `docker run` examples pass the port flags inline, so they work in zsh (the macOS
  default shell), and explain where to SSH when running in a container.
- **CI**: container smoke tests publish only the ports they probe, so a busy port on the runner
  no longer fails the build.

## v0.5.0 - 2026-12-01

- **SRX NAT**: source NAT (interface, pool or off), destination NAT (pool plus port) and static
  NAT, with proxy-ARP and commit checks for missing pools/zones and mismatched prefixes.
  - Traces rewrite the packet, list each translation and reverse it on the return path.
  - `show security nat source|destination|static` and the matching NETCONF RPCs.
- **BGP/EVPN control plane** for SONiC switches configured with the BGP tables:
  - numbered, unnumbered and multihop sessions, with a reason when a session is not up;
  - AS-path loop checks, iBGP split horizon and route reflectors;
  - EVPN type-3 (a VXLAN segment spans only VTEPs that advertise it and reach each other) and
    type-5 (tenant VRF routes over an L3VNI);
  - switches without BGP config keep the previous behaviour.
  - `/sim/routing`, `/sim/devices/{name}/routing`, OpenConfig `network-instances` over
    RESTCONF and gNMI, and `show ip bgp summary`, `show ip route`,
    `show bgp l2vpn evpn summary`, `show vxlan remotevtep`.
  - `fabric-sim generate --bgp-evpn` builds an eBGP fabric with EVPN on the leaves.
- **ECMP**: per-flow hashing across equal-cost BGP and SRX static routes; traces show every
  candidate next hop and the one chosen, and traffic moves to the remaining paths on failure.
- **UI**:
  - new *Routing* page with sessions, per-VRF routing tables and ECMP badges;
  - NAT and ECMP in traces;
  - a more modern look with a light/dark/auto theme switcher.
- CI applies a BGP/EVPN pod end to end and checks that every session is Established.

## v0.4.0 - 2026-12-01

- **Web terminal**: open a shell on any switch, firewall or GPU node right in the UI, from the
  inspector's *Terminal* button, by double-clicking a node, or from the Devices page.
  - Sessions open in a dock at the bottom with tabs, connection status, reconnect,
    maximize/minimize and a device picker, and keep running while you switch pages.
  - Each session is a real SSH session to the device (pty, resize) relayed over a WebSocket
    (`/sim/devices/{name}/terminal`) and rendered with xterm.js. Devices without an SSH port
    fall back to the built-in CLI.
  - The terminal code loads only when first used.
- **Fix**: resizing an interactive SSH window no longer prints an extra prompt.
- New runtime dependency: `websockets`.
- **CI hardening**:
  - fixed a race in the terminal test that could hang the suite;
  - added per-test timeouts (`pytest-timeout`);
  - every workflow job now has a `timeout-minutes` limit.

## v0.3.0 - 2026-12-01

- **SSH into every device**: each device has an `ssh_port` on the simulator host (same IP,
  different port), serving a CLI that acts on the same state as the APIs.
  - **SONiC**: `show ...` and `config vlan/interface/vrf/portchannel ...`, validated like
    RESTCONF.
  - **Junos**: `configure [exclusive]`, `set`/`delete`, `edit`, `show | compare`,
    `commit [check]`, `rollback`, plus operational `show` commands.
  - **GPU nodes and hosts**: `nvidia-smi`/`rocm-smi`, `ip addr/route/link` (including VLANs
    and bonds), `mlnx_qos`, `ping`/`traceroute` through the fabric engine, `lldpctl`.
  - Supports interactive and one-shot sessions. Powered-off nodes refuse connections.
- **Refreshed UI**:
  - sidebar navigation and a floating canvas toolbar with tooltips
  - card-style nodes with a link-health bar
  - inspector tabs (Settings / Live / Cables)
  - a searchable Devices page with copy-ready `ssh` commands
  - reachability stats and a responsive layout
- **Faster multi-arch images**: the UI bundle is built natively on the build host instead of
  under arm64 emulation. Images remain `linux/amd64` + `linux/arm64`, so Apple Silicon Macs pull
  the native image.
- The container exposes ports 2200-2399 for the device CLIs.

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
