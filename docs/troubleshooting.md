# Troubleshooting

## Connecting

**`ssh -p 2202 192.168.0.11` times out.** The management IP in the topology is simulated: it
appears in the device's own data (LLDP, `show` output) but no real interface has it. Device ports
are on the machine running fabric-sim: `ssh -p 2202 admin@localhost`. The inspector's Settings tab
shows the exact command.

**SSH or a device port works locally but not from another machine.** By default fabric-sim
listens on `127.0.0.1`. Start it with `--host 0.0.0.0` (the container image already does).

**`docker run ... $PORTS` fails with `invalid IP address`.** zsh doesn't split variables into
words. Write the `-p` flags inline, or use `${=PORTS}`.

**`docker run IMAGE --host 0.0.0.0` says `invalid choice`.** Releases before 0.6.1 need the full
command (`IMAGE serve default --host 0.0.0.0`). From 0.6.1 a leading option implies `serve`, and
the image listens on `0.0.0.0` by default.

**The startup listing shows `! ...` next to a device.** Its port could not be opened, usually
because another process (or another fabric-sim) holds it. The device stays reachable under `http://<host>:8080/devices/<name>/`; free the
port or change it in the topology.

**The container takes long to start on a Mac.** Docker Desktop is slow with many published ports.
Publish only the ports your topology uses (see [Running in Docker](docker.md#ports)), or just
8080, which is enough for the UI, the web terminal and every device API under `/devices/<name>`.

## Configuration

**My configuration disappeared after Apply.** With *Keep device config* on, a device keeps its
live configuration only if its day-0 config in the topology is unchanged. Loading an example, or
editing a device's `config_db` / `initial_config`, restarts that device from the topology. Turning
*Keep device config* off restarts every device.

**A RESTCONF write returns 400.** The body's `error-message` names the table, key and problem,
for example `VLAN_MEMBER Vlan300|Ethernet999: interface Ethernet999 does not exist`. Writes are
validated against the whole configuration, as SONiC's CVL does.

**An SRX commit fails.** The error lists every problem commit check found. A common one: a zone
or NAT rule referencing an interface unit that isn't configured.

**PyEZ `get_config()` fails.** Junos XML configuration isn't supported. Use
`dev.rpc.get_config(options={"format": "set"})` or `"text"`.

## Reachability

Start with the trace's `reason` (click the cell in the UI).

| Reason | Usually |
|---|---|
| `not reachable at L2 (ARP failed)` | the VLAN is missing on a port or trunk, a cable is unplugged, the VNI isn't stretched (EVPN), the gateway is in another subnet, or the destination is powered off |
| `NATs X ... but has no proxy-arp entry` | add `set security nat proxy-arp interface <unit> address X/32` |
| `no route to X in VRF Y` | missing static/BGP route, or the destination subnet isn't advertised (redistribute connected). If a route map removed it, the reason ends with `was filtered on <switch>` |
| `no policy matched A -> B (default deny)` | add a security policy, or this is the isolation you wanted |
| `ACL T\|R DROP` | a switch ACL; remember ACLs are stateless and replies are checked too |
| `return path failed: ...` | the reply can't come back: missing return route on a firewall, ECMP across stateful firewalls without SNAT, or an ACL on the reply direction |
| `is not in a security zone` | an SRX unit without a zone drops everything |
| `X is a host, not a router` | a node's gateway points at another host |

`GET /sim/l3-interfaces` lists every computed L3 interface with its L2 domain. Two interfaces that
should talk must be in the same domain and subnet.

**RoCE shows `!` (reachable but lossy).** Click the cell: failed checks are listed first, for
example `no dscp_to_tc_map`, `PFC not enabled on TC 3`, `NIC trusts pcp`. The frontend network is
expected to be lossy for RoCE; filter with `rdma` to see the backend.

## BGP

The Routing page shows a reason for every session that isn't Established.

| Reason | Fix |
|---|---|
| `X has no neighbor on EthernetN` | the peer has no `BGP_NEIGHBOR` on its side of the link |
| `EthernetN is not a routed interface` | add `INTERFACE\|EthernetN` (no address needed for unnumbered) |
| `EthernetN has no link to a switch` | the cable is unplugged, or the port is down |
| `remote-as mismatch` | fix `asn`, or use `external` / `internal` |
| `is not directly connected (set ebgp_multihop)` | a numbered eBGP neighbour on a loopback |
| `no route to X (or back)` | an iBGP or multihop neighbour address isn't routed both ways |

A VNI not stretching usually means:
- `l2vpn_evpn` isn't activated on the sessions;
- `advertise-all-vni` is missing;
- the loopbacks aren't redistributed, so the VTEPs can't reach each other;
- the VLAN isn't mapped on both sides.

`show vxlan remotevtep` on the switch shows what EVPN learned.

## LAG

**A bond member is `standby`.** The bond is cabled to two switches that aren't an MCLAG pair, so
LACP picked one. Configure MCLAG (mirrored `MCLAG_DOMAIN`, PortChannels with the same name in
`MCLAG_INTERFACE`), or cable both members to one switch.

**A member is `suspended`.** The far end doesn't run LACP: the switch port isn't in a
PortChannel, or the host isn't an 802.3ad bond.

## Still stuck?

The UI's Live tab shows each device's running configuration. Compare it with what you expected,
or export the topology and state (`GET /sim/state`) and open an issue with them attached.
