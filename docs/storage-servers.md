# Storage servers

A `storage_server` is a server with disks instead of GPUs. Everything else works as on a
[GPU node](gpu-nodes.md): NICs and bonds, the Redfish BMC, power control, the host agent and a Linux shell.

```yaml
- name: storage1
  type: storage_server
  port: 9209
  ssh_port: 2229
  bmc: idrac
  disks:
    - {count: 24, model: Samsung PM1743, size_tb: 15.36}
  nics:
    - {name: eth0, role: frontend, model: BlueField-3 B3220, speed_gbps: 200}
    - {name: eth1, role: frontend, model: BlueField-3 B3220, speed_gbps: 200}
  bonds:
    - {name: bond0, mode: 802.3ad, members: [eth0, eth1], address: 10.100.0.21/24, gateway: 10.100.0.1}
```

Without `nics` it has two 200G frontend NICs in an LACP bond, `bond0`; without `disks`, the 24 above. The
[default topology](examples.md#default) has one, cabled to both frontend leaves with EVPN multihoming.

## Disks

`disks` is a list of groups of equal disks, up to 128 disks in total:

| Field | Default | |
|---|---|---|
| `count` | 1 | disks in the group |
| `model` | `Samsung PM1743` | a model below, or any other name |
| `size_tb` | the model's first size | capacity in TB (10^12 bytes); required for a model not listed here |
| `type` | the model's, or `nvme` | `nvme`, `ssd` (SATA) or `hdd` (SAS) |

| Model | Type | Sizes in the UI (TB) |
|---|---|---|
| `Samsung PM1743` | NVMe | 15.36, 7.68, 3.84, 1.92 |
| `KIOXIA CM7-R` | NVMe | 15.36, 30.72, 7.68, 3.84, 1.92 |
| `Solidigm D5-P5336` | NVMe | 61.44, 122.88, 30.72, 15.36, 7.68 |
| `Samsung PM893` | SATA SSD | 7.68, 3.84, 1.92, 0.96 |
| `Seagate Exos X24` | SAS HDD | 24, 20, 16, 12 |

Where the disks show up:

- **Redfish:** `Systems/{id}/Storage` leads to one controller (`1`, or `CPU.1` on an iDRAC) and its `Drives`, with
  model, serial number, capacity, media type and protocol.
- **Agent:** `GET /agent/v1/disks`, and the number and total capacity in `GET /agent/v1/info`.
- **Shell:** `lsblk` and `nvme list`.

## Network

NICs, roles, speeds, bonds and addresses are set as on GPU nodes; see [NICs](gpu-nodes.md#nics). To put storage on a
network of its own, give the server NICs with the role `storage` or `backend` and cable them to other switches.

**In the UI,** *Add storage server* cables the two NICs to the first two frontend leaves. The inspector edits disks,
NICs, bonds and addresses. The switch ports still need their configuration: a VLAN, and for a bond over two switches
an [MCLAG](lag-mclag.md#mclag) or an [EVPN Ethernet segment](lag-mclag.md#evpn-multihoming).

## What isn't modelled

The disks are inventory. There are no volumes, RAID, disk failures or I/O, the disk with the operating system isn't
listed, and no storage service (NFS, S3, NVMe-oF) answers. To check that a client may use one, trace to its port, for
example TCP 2049 for NFS.
