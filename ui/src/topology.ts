// Pure helpers for editing a topology spec.
import type { BondSpec, Catalog, DeviceSpec, DeviceType, LinkSpec, LinkTuple, NicRole, NicSpec, TopologySpec } from './types'

export const TYPE_LABEL: Record<DeviceType, string> = {
  sonic: 'SONiC switch',
  srx: 'SRX firewall',
  gpu_node: 'GPU node',
  storage_server: 'Storage server',
  host: 'Host',
}

/** Servers have a BMC, power control, an operating system and NICs with roles. */
export const isServer = (t: DeviceType) => t === 'gpu_node' || t === 'storage_server'

export function linkEnds(l: LinkSpec): LinkTuple {
  return Array.isArray(l) ? [l[0], l[1]] : [l.a, l.b]
}

export function splitEnd(end: string): [string, string] {
  const i = end.indexOf(':')
  return [end.slice(0, i), end.slice(i + 1)]
}

export function nicName(n: string | { name: string }): string {
  return typeof n === 'string' ? n : n.name
}

/** What a cable carries: the role of the GPU node NIC at one end, or "fabric" (switch, firewall, host links). */
export type LinkRole = NicRole | 'fabric'
export const LINK_ROLES: LinkRole[] = ['frontend', 'backend', 'storage', 'management', 'fabric']
export const ROLE_SHORT: Record<LinkRole, string> = { frontend: 'FE', backend: 'BE', storage: 'ST', management: 'MG', fabric: 'fabric' }

/** NIC name -> role for a GPU node (NICs without a role are frontend, as in the simulator). */
export function nicRoles(d: DeviceSpec, cat: Catalog | null): Map<string, NicRole> {
  if (!isServer(d.type)) return new Map()
  const nics = d.nics?.length ? d.nics : d.nic_profile ? cat?.types.gpu_node.nic_profiles[d.nic_profile]?.nics ?? [] : ['eth0']
  return new Map(nics.map((n) => (typeof n === 'string' ? [n, 'frontend'] : [n.name, n.role ?? 'frontend'])))
}

export function interfacesFor(d: DeviceSpec, cat: Catalog | null): string[] {
  if (d.type === 'sonic') {
    const n = Number(d.ports ?? cat?.types.sonic.hwskus[d.hwsku ?? '']?.ports ?? 32)
    return Array.from({ length: n }, (_, i) => `Ethernet${i * 4}`)
  }
  if (d.type === 'srx') {
    return d.interfaces ?? cat?.types.srx.models[d.model ?? 'SRX4600'] ?? []
  }
  if (!d.nics?.length && d.nic_profile) {
    return (cat?.types.gpu_node.nic_profiles[d.nic_profile]?.nics ?? []).map(nicName)
  }
  return (d.nics ?? ['eth0']).map(nicName)
}

export function nicSpeedGbps(n: string | NicSpec, cat: Catalog | null): number | undefined {
  if (typeof n === 'string') return undefined
  if (n.speed_gbps) return n.speed_gbps
  if (n.speed_mbps) return n.speed_mbps / 1000
  return n.model ? cat?.types.gpu_node.nic_models[n.model]?.[0] : undefined
}

/** e.g. "1×200G + 8×800G" */
export function nicSummary(d: DeviceSpec, cat: Catalog | null): string {
  const nics = d.nics?.length ? d.nics : d.nic_profile ? cat?.types.gpu_node.nic_profiles[d.nic_profile]?.nics ?? [] : []
  const groups = new Map<string, number>()
  for (const n of nics) {
    const sp = nicSpeedGbps(n, cat)
    const k = sp ? `${sp}G` : 'NIC'
    groups.set(k, (groups.get(k) ?? 0) + 1)
  }
  return [...groups].map(([k, c]) => `${c}×${k}`).join(' + ')
}

export function usedPorts(spec: TopologySpec, device: string, exceptLink?: number): Set<string> {
  const used = new Set<string>()
  spec.links.forEach((l, i) => {
    if (i === exceptLink) return
    for (const end of linkEnds(l)) {
      const [d, p] = splitEnd(end)
      if (d === device) used.add(p)
    }
  })
  return used
}

export function freePorts(spec: TopologySpec, d: DeviceSpec, cat: Catalog | null, exceptLink?: number): string[] {
  const used = usedPorts(spec, d.name, exceptLink)
  return interfacesFor(d, cat).filter((p) => !used.has(p))
}

/** Prefer high-numbered ports for switch<->switch/firewall uplinks, low ones for servers. */
export function pickPort(spec: TopologySpec, d: DeviceSpec, peer: DeviceSpec, cat: Catalog | null): string | null {
  const free = freePorts(spec, d, cat)
  if (!free.length) return null
  const uplink = d.type === 'sonic' && (peer.type === 'sonic' || peer.type === 'srx')
  return uplink ? free[free.length - 1] : free[0]
}

export function uniqueName(spec: TopologySpec, prefix: string): string {
  const names = new Set(spec.devices.map((d) => d.name))
  for (let i = 1; ; i++) {
    const n = prefix === 'gpu' ? `${prefix}${String(i).padStart(2, '0')}` : `${prefix}${i}`
    if (!names.has(n)) return n
  }
}

export function nextApiPort(spec: TopologySpec): number {
  const ports = spec.devices.map((d) => Number(d.port ?? 0)).filter(Boolean)
  return ports.length ? Math.max(...ports) + 1 : 9001
}

export function newDevice(spec: TopologySpec, type: DeviceType, cat: Catalog | null): DeviceSpec {
  const prefix = { sonic: 'leaf', srx: 'fw', gpu_node: 'gpu', storage_server: 'storage', host: 'host' }[type]
  const defaults = (cat?.types[type].defaults ?? {}) as Partial<DeviceSpec>
  const d: DeviceSpec = { name: uniqueName(spec, prefix), type, ...structuredClone(defaults) }
  if (type !== 'host') d.port = nextApiPort(spec)
  if (type === 'srx') d.interfaces = [...(cat?.types.srx.models[d.model ?? 'SRX4600'] ?? [])]
  return d
}

/** Cables for a new server: its NICs in turn to the first two frontend leaves. */
export function cablesToFrontend(spec: TopologySpec, d: DeviceSpec, cat: Catalog | null): LinkTuple[] {
  const leaves = spec.devices.filter((x) => x.type === 'sonic' && !x.backend && x.role !== 'SpineRouter' && !/^rail/i.test(x.name)).slice(0, 2)
  return interfacesFor(d, cat).reduce<LinkTuple[]>((cables, nic, i) => {
    const leaf = leaves[i % leaves.length]
    const port = leaf && pickPort({ ...spec, links: [...spec.links, ...cables] }, leaf, d, cat)
    return port ? [...cables, [`${d.name}:${nic}`, `${leaf.name}:${port}`]] : cables
  }, [])
}

/** The device with other NICs: bonds follow renamed NICs and lose removed ones. */
export function withNics(d: DeviceSpec, nics: NicSpec[], before: string[]): DeviceSpec {
  const after = nics.map((n) => n.name)
  const renamed = new Map(before.length === after.length ? before.map((n, i) => [n, after[i]]) : [])
  const bonds = d.bonds
    ?.map((b): BondSpec => ({ ...b, members: b.members.map((m) => renamed.get(m) ?? m).filter((m) => after.includes(m)) }))
    .filter((b) => b.members.length > 0)
  return { ...d, nics, nic_profile: undefined, ...(bonds && { bonds }) }
}

export const diskCount = (d: DeviceSpec) => (d.disks ?? []).reduce((a, g) => a + Number(g.count || 0), 0)
export const diskCapacityTb = (d: DeviceSpec) => (d.disks ?? []).reduce((a, g) => a + Number(g.count || 0) * Number(g.size_tb || 0), 0)
export const capacity = (tb: number) => (tb >= 1000 ? `${(tb / 1000).toFixed(2)} PB` : `${Number(tb.toFixed(1))} TB`)

export function renameDevice(spec: TopologySpec, oldName: string, newName: string): TopologySpec {
  return {
    ...spec,
    devices: spec.devices.map((d) => (d.name === oldName ? { ...d, name: newName } : d)),
    links: spec.links.map((l) =>
      linkEnds(l).map((e) => {
        const [d, p] = splitEnd(e)
        return d === oldName ? `${newName}:${p}` : e
      }) as LinkTuple,
    ),
  }
}

export function removeDevices(spec: TopologySpec, names: Set<string>): TopologySpec {
  return {
    ...spec,
    devices: spec.devices.filter((d) => !names.has(d.name)),
    links: spec.links.filter((l) => !linkEnds(l).some((e) => names.has(splitEnd(e)[0]))),
  }
}

export function invalidLinks(spec: TopologySpec, cat: Catalog | null): number[] {
  const byName = new Map(spec.devices.map((d) => [d.name, d]))
  const bad: number[] = []
  const seen = new Set<string>()
  spec.links.forEach((l, i) => {
    for (const e of linkEnds(l)) {
      const [dn, p] = splitEnd(e)
      const d = byName.get(dn)
      if (!d || !interfacesFor(d, cat).includes(p) || seen.has(e)) {
        bad.push(i)
        break
      }
      seen.add(e)
    }
  })
  return bad
}

export function deviceSubtitle(d: DeviceSpec): string {
  switch (d.type) {
    case 'sonic':
      return `${d.hwsku ?? 'Accton-AS9726-32D'} · ${d.version ?? '202405'}`
    case 'srx':
      return `${d.model ?? 'SRX4600'} · ${d.version ?? '23.4R1.10'}`
    case 'gpu_node': {
      const n = d.nics?.length ?? 0
      return `${d.gpus ?? 8}× ${d.gpu_model ?? 'H100'}${n > 1 ? ` · ${n} NICs` : ''}`
    }
    case 'storage_server':
      return `${capacity(diskCapacityTb(d))} · ${d.nics?.length ?? 2} NICs`
    default: {
      const n = (d.nics ?? [])[0]
      return typeof n === 'object' && n?.address ? n.address : 'endpoint'
    }
  }
}

const NODE_W = 190
const GPU_W = 172
const HOST_W = 200
const SERVER_ROW = 145 // a server card with its faceplate, plus a gap

/** Tiered leaf/spine layout: spines on top, leaves, servers below their leaf, firewalls/hosts to the right. */
export function autoLayout(spec: TopologySpec): TopologySpec {
  const peers = new Map<string, string[]>()
  for (const l of spec.links) {
    const [a, b] = linkEnds(l).map((e) => splitEnd(e)[0])
    peers.set(a, [...(peers.get(a) ?? []), b])
    peers.set(b, [...(peers.get(b) ?? []), a])
  }
  const byName = new Map(spec.devices.map((d) => [d.name, d]))
  const isBackendSpine = (d: DeviceSpec) => d.type === 'sonic' && d.backend === true && d.role === 'SpineRouter'
  const isSpine = (d: DeviceSpec) => d.type === 'sonic' && !d.backend && (d.role === 'SpineRouter' || /spine/i.test(d.name))
  const isRail = (d: DeviceSpec) => d.type === 'sonic' && !isBackendSpine(d) && (d.backend === true || /^rail/i.test(d.name))
  const spines = spec.devices.filter(isSpine)
  const leaves = spec.devices.filter((d) => d.type === 'sonic' && !isSpine(d) && !isRail(d))
  const rails = spec.devices.filter(isRail)
  const fws = spec.devices.filter((d) => d.type === 'srx')
  const pos = new Map<string, { x: number; y: number }>()
  const placed = new Set<string>()

  const serversOf = (leaf: DeviceSpec) => [...new Set(peers.get(leaf.name) ?? [])]
    .map((n) => byName.get(n))
    .filter((d): d is DeviceSpec => !!d && (isServer(d.type) || d.type === 'host') && !placed.has(d.name))

  let x = 0
  const leavesDone = new Set<string>()
  for (const leaf of leaves) {
    if (leavesDone.has(leaf.name)) continue
    // leaves that share dual-homed servers form one block, with the servers centred below them
    const own = new Set(serversOf(leaf))
    const block = leaves.filter((l) => !leavesDone.has(l.name) && (l === leaf || serversOf(l).some((d) => own.has(d))))
    const servers = [...new Set(block.flatMap(serversOf))]
    const rows = Math.max(1, Math.ceil(servers.length / (4 * block.length)))
    const cols = Math.max(1, Math.ceil(servers.length / rows))
    const pitch = (servers.some((d) => d.type === 'host') ? HOST_W : GPU_W) + 16
    const width = Math.max(block.length * (NODE_W + 40), cols * pitch)
    block.forEach((l, i) => {
      pos.set(l.name, { x: x + ((i + 0.5) * width) / block.length - NODE_W / 2, y: 220 })
      leavesDone.add(l.name)
    })
    const left = x + (width - cols * pitch) / 2
    servers.forEach((d, i) => {
      pos.set(d.name, { x: left + (i % cols) * pitch, y: 400 + Math.floor(i / cols) * SERVER_ROW })
      placed.add(d.name)
    })
    x += width + 40
  }
  const totalW = Math.max(x - 40, NODE_W)
  const spineGap = spines.length > 1 ? Math.min(320, totalW / spines.length) : 0
  const spineStart = totalW / 2 - ((spines.length - 1) * spineGap) / 2 - NODE_W / 2
  spines.forEach((s, i) => pos.set(s.name, { x: spineStart + i * spineGap, y: 20 }))
  let fx = x + 40
  fws.forEach((f) => {
    pos.set(f.name, { x: fx, y: 110 })
    const ext = (peers.get(f.name) ?? []).map((n) => byName.get(n)).filter((d) => d && d.type === 'host' && !placed.has(d.name))
    ext.forEach((h, i) => {
      if (!h) return
      pos.set(h.name, { x: fx + i * (GPU_W + 16), y: 300 })
      placed.add(h.name)
    })
    fx += NODE_W + 80
  })
  // backend rail switches below the servers
  const maxServerY = Math.max(400, ...[...pos.values()].map((p) => p.y))
  const railGap = rails.length > 1 ? Math.max(NODE_W + 20, totalW / rails.length) : 0
  const railStart = (totalW - rails.length * railGap) / 2 + (railGap - NODE_W) / 2
  rails.forEach((r, i) => pos.set(r.name, { x: rails.length > 1 ? railStart + i * railGap : (totalW - NODE_W) / 2, y: maxServerY + 200 }))
  // and their spines below them, centred
  const backendSpines = spec.devices.filter(isBackendSpine)
  backendSpines.forEach((s, i) => pos.set(s.name, {
    x: (totalW - NODE_W) / 2 + (i - (backendSpines.length - 1) / 2) * 320, y: maxServerY + 400,
  }))
  let ox = 0
  const restY = maxServerY + (backendSpines.length ? 580 : rails.length ? 380 : 220)
  for (const d of spec.devices) {
    if (!pos.has(d.name)) {
      pos.set(d.name, { x: ox, y: restY })
      ox += GPU_W + 30
    }
  }
  return { ...spec, devices: spec.devices.map((d) => ({ ...d, ui: pos.get(d.name)! })) }
}

export function needsLayout(spec: TopologySpec): boolean {
  return spec.devices.some((d) => !d.ui)
}
