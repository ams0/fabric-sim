# LAG, MCLAG and EVPN multihoming

fabric-sim models what LACP would negotiate (`fabricsim/lag.py`), from configuration and cabling,
for SONiC PortChannels and host bonds. It also models SONiC MCLAG, so a server can be dual-homed
to a pair of switches with one LACP bond.

## Member states

Every member of a PortChannel or bond gets a state:

| State | Meaning | Carries traffic |
|---|---|---|
| `bundled` | LACP partner found and agreed: collecting and distributing | yes |
| `standby` | LACP picked a different partner system than the active one, for example a bond cabled to two switches **without** MCLAG | no |
| `suspended` | LACP is configured but the far end doesn't run LACP | no |
| `active` / `backup` | members of an `active-backup` bond | active only |
| `down` | link or admin down | no |

A PortChannel is oper up when at least `min_links` members carry traffic and it isn't
shut down. Below that, no member forwards. Static (non-LACP)
PortChannels and `balance-xor` bonds forward on every member that is up.

States appear in the UI (thick cables for bundled members, amber for standby, a member table in
the Live tab), in `show interfaces portchannel`, in `openconfig-lacp`, in
`/proc/net/bonding/bond0` on the host, and in `GET /agent/v1/bonds/<name>`.

## PortChannels on SONiC

```yaml
PORTCHANNEL:
  PortChannel1: {admin_status: up, min_links: "1", mtu: "9100"}
PORTCHANNEL_MEMBER:
  "PortChannel1|Ethernet0": {}
VLAN_MEMBER:
  "Vlan100|PortChannel1": {tagging_mode: untagged}     # VLANs go on the PortChannel, not the member
```

Validation rejects a member port that also has its own VLAN membership, is a routed interface,
or already belongs to another PortChannel. A
PortChannel can be routed (`PORTCHANNEL_INTERFACE`) and can carry ACLs.

## Bonds on hosts

```bash
# agent API
curl -X PUT http://127.0.0.1:9201/agent/v1/bonds/bond0 -H 'content-type: application/json' \
     -d '{"mode": "802.3ad", "members": ["eth0", "eth1"], "address": "10.100.0.11/24", "gateway": "10.100.0.1"}'
```

```
# shell
ip link add bond0 type bond mode 802.3ad
ip link set eth0 master bond0
ip link set eth1 master bond0
ip addr add 10.100.0.11/24 dev bond0
cat /proc/net/bonding/bond0
```

Or at boot, in the topology: `bonds: [{name: bond0, mode: 802.3ad, members: [eth0, eth1], ...}]`.

## MCLAG

Two switches form an MCLAG domain when:
- both have an `MCLAG_DOMAIN` entry with the same domain ID;
- their `source_ip` and `peer_ip` are mirrored;
- the `peer_link` (usually a PortChannel between them) is up.

PortChannels with the **same name** listed in `MCLAG_INTERFACE` on both peers then present a
**single LACP system**, so a host bond cabled to both switches bundles both links.

```yaml
# on sw1 (sw2 mirrors the IPs)
PORTCHANNEL:
  PortChannel99: {admin_status: up, min_links: "1"}     # peer link
  PortChannel1:  {admin_status: up, min_links: "1"}     # towards gpu01's bond
PORTCHANNEL_MEMBER:
  "PortChannel99|Ethernet124": {}
  "PortChannel99|Ethernet116": {}
  "PortChannel1|Ethernet0": {}
MCLAG_DOMAIN:
  "1": {source_ip: 10.254.0.1, peer_ip: 10.254.0.2, peer_link: PortChannel99}
MCLAG_INTERFACE:
  "1|PortChannel1": {if_type: PortChannel}
VLAN_MEMBER:
  "Vlan100|PortChannel1":  {tagging_mode: untagged}
  "Vlan100|PortChannel99": {tagging_mode: tagged}       # carry the VLAN over the peer link too
```

- **Domain state:** shown by `show mclag brief`, `openconfig-mclag`, and the UI's Live tab. The
  state is `up`, or `down` with a reason (no peer config, IPs not mirrored, peer link down).
- **Failure:** if one leg of a dual-homed bond fails, traffic continues over the other switch.
  Single-homed devices (a firewall on one switch) reach the other side over the peer link, so
  allow the VLANs on it.

The generator's `--dual-homed` option and the
[`mclag-two-tier-fw`](examples.md#mclag-two-tier-fw) example pre-load all of this.

## EVPN multihoming

EVPN multihoming (ESI-LAG) dual-homes a bond without a peer link. Give the PortChannel on each switch the
same Ethernet segment and the same `system_mac`, and they present a single LACP system:

```yaml
# the same on every switch the bond is cabled to
PORTCHANNEL:
  PortChannel1: {admin_status: up, system_mac: "f2:00:00:00:00:01"}
PORTCHANNEL_MEMBER:
  "PortChannel1|Ethernet0": {}
EVPN_ETHERNET_SEGMENT:
  PortChannel1: {ifname: PortChannel1, esi: "00f20000f20000000001", esi_type: TYPE_0_OPERATOR_CONFIGURED}
```

- **ESI:** 10 bytes of hex. Types 1 (`TYPE_1_LACP_BASED`) and 3 (`TYPE_3_MAC_BASED`) can use `esi: AUTO`,
  derived from `system_mac` and the PortChannel number, so the numbers must match too.
- **Mismatch:** a different ESI or `system_mac` makes a different LACP system, and that link goes `standby`.
- **Forwarding:** a switch reaches the host over its own link to it. If that link fails, it needs another
  way there: a stretched VLAN, or the other leaf's [host route](routing.md#attached-hosts).
- **Exclusive:** a PortChannel is either in an Ethernet segment or an MCLAG interface.

The UI's Live tab shows the ESI. What is simplified is listed in [Limitations](limitations.md#control-plane).

## Without MCLAG or multihoming

If a bond is cabled to two switches that are neither an MCLAG pair nor on one Ethernet segment, each switch is a different
LACP system. LACP then bundles only the links to one of them, and the others go `standby`. This
is the classic misconfiguration, and the UI shows it as an amber cable.
