# Web UI

The UI at `http://<host>:8080/ui/` is a control panel for the simulator. Everything it does goes
through the [control API](control-api.md), so anything you do in it can be scripted.

The layout:
- **Sidebar:** the pages (Topology, Devices, Routing, Reachability, Docs), the simulator's
  connection state, the theme switcher, and the running version. Click the version for the
  [changelog](changelog.md); a `+` means the build has changes that are in no release yet.
- **Header:** the topology name, *Tour*, sync state ("In sync" or "Unapplied changes"), the
  *Keep device config* switch, *Revert* and *Apply*.

The UI has light and dark themes (Light / Dark / Auto in the sidebar). Auto follows your OS
setting, and the choice is remembered per browser.

## First visit and the tour

The first time a browser opens the UI, a welcome dialog explains what the simulator is, plays a
short example session, and shows what the loaded topology contains. **Take the tour** starts an
11-step guided tour of the Topology page: each step highlights one part of the screen (the pages,
the canvas, the toolbar, the inspector, *Apply*, then the Devices, Reachability, Routing and Docs
pages) and explains it.

- Move with *Next* and *Back* or the arrow keys; *Skip* or Esc ends the tour.
- *Tour* in the header replays it at any time.
- The welcome dialog appears once per browser (remembered in local storage under
  `fabric-sim-onboarding`). Clear that key, or use a private window, to see it again.

## Topology

The topology page is a canvas plus an inspector.

### Editing a draft

Changes you make on the canvas go into a **draft**. The running simulator only changes when you
click **Apply**; *Revert* throws the draft away.

The floating toolbar contains:

| Button | |
|---|---|
| **Generate** | build a pod: groups of GPU nodes, a backend network and a leaf/spine frontend (see [Pod generator](generator.md)) |
| **Examples** | load one of the [example topologies](examples.md), with its diagram and notes |
| switch / firewall / GPU node / storage server / host | add a device of that type; a storage server comes cabled to the first two frontend leaves |
| auto-layout, undo, redo | Ctrl+Z / Ctrl+Shift+Z work too |
| port labels | show the interface names on cables |
| import / export | load or save the topology as YAML |
| reset | return every device to its day-0 configuration from the topology (undoes API changes; the topology stays) |

- **Cables:** drag from one device's handle to another's to add a cable. It takes the next free
  interface on each side; change the ports in the cable's inspector.
- **Selecting and deleting:** click a device or cable to select it. Press `Delete` to remove it.
- **Invalid cables:** a cable that points at a missing or duplicate interface (for example after
  changing a switch SKU to one with fewer ports) is flagged, and Apply refuses until you fix or
  delete it.

### The inspector

With a device selected, the inspector has three tabs.

- **Settings:** the device's identity and hardware.
  - **All devices:** name (renaming updates its cables), API, gNMI, NETCONF and SSH ports, and
    management IP.
  - **SONiC:** role, hardware SKU (sets the port count and speed), SONiC version, ASN and
    loopback.
  - **SRX:** model (sets the interface list) and Junos version.
  - **GPU nodes:** GPU model and count, NVLink domain (GB200 and GB300), server, CPU and memory, the NICs (name, role, model,
    speed, MTU), bonds, IP addresses, OS image and BMC firmware.
  - **Storage servers:** the disks, and the same server and network settings.
  - **Connect:** a copy-ready `ssh` command for the device. It shows the simulator host, because
    the management IP is simulated and not reachable.
- **Live:** the running device.
  - **Status:** its endpoints, port states, and LAG/bond members with their LACP state.
  - **MCLAG:** domain state.
  - **Actions:** a power switch (GPU nodes and storage servers), "load RoCE QoS template" (SONiC), and the running
    configuration.
- **Cables:** the device's cables with their link state. Click one to open the cable inspector.

With a cable selected, the inspector shows both ends (change the ports there), the link state,
and an **unplug / plug** switch for failure injection.

With nothing selected, the inspector shows totals and quick-add buttons.

### Applying

**Apply** hot-swaps the running topology. Per-device listeners start and stop as needed, and
the canvas shows live state again once the topology is in sync.

The **Keep device config** switch decides what happens to configuration your software already
pushed:
- **On (default):** each device keeps its live configuration if it still exists, is the same
  type, and its day-0 config in the topology (`config_db`, `initial_config`, `roce_qos`,
  `bonds`, NIC addresses) is unchanged. A device that comes with new day-0 config, for example
  `sw1` from a different example, starts from that config.
- **Off:** every device starts from its day-0 config.

If a SKU change removes ports, configuration on those ports is dropped.

### Ports and NIC roles

- **Switch and firewall ports:** every switch shows its faceplate, two rows like the real box
  (`Ethernet0` top left, `Ethernet4` below it, the uplinks at the right end). A free port is
  hollow, a cabled port is filled. Hover a port for its name and what is at the other end; click
  it to select its cable.
- **GPU nodes:** one square per NIC, in the colour of the NIC's role, filled when cabled. Chips
  above count them per role: `FE 1/1 · BE 8/8 · ST 0/2` means one frontend NIC, eight backend
  NICs and two storage NICs, of which none is cabled (live: how many are up).
- **Cables:** coloured by what they carry, the role of the GPU NIC at one end: frontend, backend,
  storage or management. Switch, firewall and host links are *fabric*. Cables leave from the
  port they are plugged into.
- *Colour by NIC role* in the toolbar switches back to the plain state colours.
- Drag from a free port to another device to cable that exact port; the other end takes the
  next free interface (or the port you drop on).

### Live state on the canvas

- **Devices:** a green dot when running (a GPU node can be powered off), plus the number of
  ports up.
- **Cables and ports:** live state goes on top of the role colour: red when oper down (admin
  shut), dashed when unplugged. Cables of a topology that isn't applied yet are faded (*draft*).
- **LAG members:** drawn thicker when bundled, and amber when standby (for example a bond
  cabled to two switches without MCLAG).

## Devices

A searchable, filterable list of every device. For each one it shows:
- its type, model and state;
- copy-ready `ssh` commands;
- the HTTP, NETCONF and gNMI endpoints;
- the login and a link to the device's OpenAPI docs;
- a button that opens a terminal.

## Terminal

Open a shell on any switch, firewall or GPU node from the inspector's *Terminal* button, by
double-clicking a device, or from the Devices page.

- **The dock:** sessions open in a dock at the bottom with one tab per session. They keep
  running while you move between pages.
- **Dock controls:** maximize, minimize, reconnect and close; *+* opens a device picker.
- **Under the hood:** each session is a real SSH session to the device's `ssh_port` (with a pty
  and window resizing), relayed to the browser over a WebSocket on port 8080. The terminal
  therefore works even when only port 8080 is published. Devices without an SSH listener fall
  back to the same CLI running inside the simulator.

The commands each CLI understands are listed in [SSH and the CLIs](ssh-cli.md).

## Routing

The BGP and EVPN control plane computed from the switches' configuration (see
[BGP, EVPN and ECMP](routing.md)).

- **BGP sessions:** every session in the fabric, with its neighbour (interface name for
  unnumbered), peer device, eBGP or iBGP, local and remote AS, and state. A session that isn't
  Established shows the reason, for example "leaf1 has no neighbor on Ethernet248". Click a
  session to open that device's routing table.
- **Routing table:** per device and VRF: prefix, protocol (connected, static, bgp), next hops
  with ECMP badges, and AS path.
- **EVPN remote VTEPs:** per VNI, the remote VTEPs learned over EVPN.

When no switch runs BGP the page explains how to enable it.

## Reachability

An all-pairs matrix between every endpoint (GPU node NICs and bonds, hosts), computed from the
running configuration in both directions.

- **Protocol:** ICMP, TCP or UDP (with an optional port), or **RoCEv2**. In RoCE mode, ✓ means
  reachable and lossless end to end, and ! means reachable but lossy. **NVLink** shows which GPU nodes share
  an NVL72 rack.
- **Filter:** type part of an endpoint name, for example `rdma` to see only backend NICs.
- **Trace:** click a cell, or type a source and destination (device, `device:nic` or an IP), to
  see the trace:
  - the verdict and, when blocked, the reason;
  - each forward hop, with the ECMP set and the chosen next hop where there is one;
  - address translations (NAT), and the switch path with ingress and egress ports per segment;
  - for RoCE, every QoS check, with problems first;
  - the return path.

## Docs

This documentation, rendered from the `docs/` folder that ships with the simulator (and in the
container image). Links between pages stay inside the UI. The address bar keeps the page, for
example `/ui/#/docs/routing`, so you can bookmark or share it.

## Developing the UI

```bash
cd ui && npm run dev
```

Vite serves the UI on port 5173 and proxies `/sim` and `/devices` to a simulator on port 8080.
