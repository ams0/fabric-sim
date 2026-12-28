export type DeviceType = 'sonic' | 'srx' | 'gpu_node' | 'storage_server' | 'host'

export type NicRole = 'frontend' | 'backend' | 'storage' | 'management'

export interface NicSpec {
  name: string
  role?: NicRole
  model?: string | null
  speed_gbps?: number
  speed_mbps?: number
  mtu?: number
  address?: string | null
  gateway?: string | null
  vlan?: number | null
}

export interface BondSpec {
  name: string
  mode?: string
  members: string[]
  address?: string | null
  gateway?: string | null
  [k: string]: unknown
}

export type DiskType = 'nvme' | 'ssd' | 'hdd'
export interface DiskGroup { count: number; model: string; size_tb?: number; type?: DiskType }

export interface DeviceSpec {
  name: string
  type: DeviceType
  port?: number | null
  netconf_port?: number | null
  gnmi_port?: number | null
  ssh_port?: number | null
  mgmt_ip?: string
  ui?: { x: number; y: number }
  // type specific
  role?: string
  hwsku?: string
  version?: string
  asn?: number
  loopback?: string
  model?: string
  interfaces?: string[]
  gpus?: number
  gpu_model?: string
  os?: string
  power?: string
  bmc?: BmcType
  bmc_firmware?: string
  cpu_model?: string
  cpu_sockets?: number
  cpu_cores?: number
  memory_gib?: number
  nic_profile?: string
  nvlink_domain?: string
  backend?: boolean
  nics?: (string | NicSpec)[]
  bonds?: BondSpec[]
  disks?: DiskGroup[]
  auth?: { username?: string; password?: string; enabled?: boolean }
  [k: string]: unknown
}

export type BmcType = 'openbmc' | 'idrac'
export interface BmcTypeInfo { label: string; username: string; password: string; firmware: string[] }

export type LinkTuple = [string, string]
export type LinkSpec = LinkTuple | { id?: string; a: string; b: string }

export interface TopologySpec {
  name: string
  devices: DeviceSpec[]
  links: LinkSpec[]
  defaults?: Record<string, unknown>
}

export interface Catalog {
  types: {
    sonic: {
      label: string
      roles: string[]
      hwskus: Record<string, { ports: number; speed: number; platform: string }>
      versions: string[]
      defaults: Record<string, unknown>
    }
    srx: { label: string; models: Record<string, string[]>; versions: string[]; defaults: Record<string, unknown> }
    gpu_node: {
      label: string
      gpu_models: Record<string, GpuModelInfo>
      server_models: string[]
      nic_models: Record<string, number[]>
      nic_roles: NicRole[]
      nic_profiles: Record<string, { label: string; nics: NicSpec[] }>
      os_images: string[]
      bmc_firmware: string[]
      bmc_types: Record<BmcType, BmcTypeInfo>
      defaults: Record<string, unknown>
    }
    storage_server: {
      label: string
      disk_models: Record<string, { vendor: string; type: DiskType; sizes_tb: number[] }>
      server_models: string[]
      cpu_model: string
      cpu_sockets: number
      cpu_cores: number
      defaults: Record<string, unknown>
    }
    host: { label: string; defaults: Record<string, unknown> }
  }
}

export interface GpuModelInfo {
  name: string
  vendor: string
  arch: string
  memory_mib: number
  tdp_w: number
  per_node: number
  server: string
  cpu_model: string
  cpu_sockets: number
  cpu_cores: number
  nvlink: { version: number; links: number; link_gbs: number } | null
  rails: number // usual number of backend NICs
  nvl_rack?: boolean // compute tray of an NVL72 rack
}

export interface IfStatus {
  name: string
  admin_up: boolean
  oper_up: boolean
  peer: string | null
  link: string | null
  lag: { group: string; state: LagMemberState } | null
}

export type LagMemberState = 'bundled' | 'standby' | 'suspended' | 'active' | 'backup' | 'down' | 'up' | 'pending'

export interface LagGroupStatus {
  name: string
  kind: 'portchannel' | 'bond'
  lacp: boolean
  oper_up: boolean
  members: Record<string, LagMemberState>
  mclag_domain: string | null
  esi: string | null
  mode: string
}

export interface MclagStatus {
  domain: string
  state: 'up' | 'down'
  peer: string | null
  reason: string | null
}

export interface DeviceStatus {
  disks?: { name: string; model: string; type: DiskType; size_bytes: number; health: string }[]
  capacity_tb?: number
  name: string
  type: DeviceType
  port: number | null
  mgmt_ip: string | null
  serial: string
  credentials: { username: string; password: string } | null
  interfaces: IfStatus[]
  listening_port: number | null
  listening: { http?: number; netconf?: number; gnmi?: number; ssh?: number }
  ssh_port: number | null
  ssh: { username: string; password: string } | null
  listen_error: string | null
  netconf_port: number | null
  gnmi_port: number | null
  lags: LagGroupStatus[]
  mclag: MclagStatus[]
  version?: string
  hwsku?: string
  role?: string
  model?: string
  power_state?: string
  bmc?: BmcType
  bmc_label?: string
  bmc_firmware?: string
  os?: string
  os_state?: string
  gpus?: number
  gpu_model?: string
  gpu_name?: string
  gpu_memory_mib?: number
  uncommitted_changes?: boolean
  nics?: NicSpec[]
}

export interface LinkStatus {
  id: string
  a: string
  b: string
  up: boolean
}

export interface SimStatus {
  name: string
  generation: number
  devices: DeviceStatus[]
  links: LinkStatus[]
}

export interface TraceHop {
  device: string
  action: string
  ecmp?: string[]
  chosen?: string
}

export interface NatSession {
  fw: string
  orig_src: string
  orig_dst: string
  orig_port: string | null
  nat_src: string
  nat_dst: string
  nat_port: string | null
  types: string[]
}

export interface BgpSession {
  device: string
  vrf: string
  neighbor: string
  peer: string | null
  state: string
  reason: string | null
  local_asn: number | null
  remote_asn: number | null
  type: 'eBGP' | 'iBGP'
  unnumbered: boolean
  afs: string[]
  received: Record<string, number>
}

export interface RibRoute {
  prefix: string
  protocol: 'connected' | 'static' | 'attached-host' | 'bgp'
  nexthops: string[]
  as_path: number[]
  learned_from: string | null
  origin: string | null
  local_pref: number
  med: number
  communities: string[]
}

export interface FilteredRoute {
  device: string
  vrf: string
  afi_safi: string
  prefix: string | null
  direction: string
  peer: string | null
  reason: string
}

export interface DeviceRouting {
  enabled: boolean
  sessions: BgpSession[]
  rib: Record<string, RibRoute[]>
  remote_vteps: Record<string, { device: string; vtep: string }[]>
  filtered: FilteredRoute[]
}

export interface PathHop {
  switch: string
  segment: string
  in: string | null
  out: string | null
  via: string | null
}

export interface RoceCheck {
  device: string
  where: string
  check: string
  ok: boolean
  severity: 'ok' | 'warn' | 'fail'
  detail: string
}

export interface TraceResult {
  source?: string
  destination?: string
  reachable: boolean
  reason: string | null
  forward: TraceHop[]
  return: TraceHop[]
  path?: { from: string; to: string; kind: string; hops: PathHop[] }[]
  nat?: NatSession[]
  delivered?: { to: string; src: string; dst: string; port: number | null }
  nvlink?: { version: number; links_per_gpu: number; gbytes_per_s_per_link: number; domain: string | null; nodes: string[] }
  roce?: { lossless: boolean; ecn: boolean; dscp: number; priority: number; checks: RoceCheck[] }
}

export interface MatrixResult {
  endpoints: { id: string; ip: string; nvlink_domain?: string | null }[]
  matrix: Record<string, Record<string, boolean>>
  lossless?: Record<string, Record<string, boolean>>
}

export type Selection = { kind: 'device'; name: string } | { kind: 'link'; index: number } | null

export interface ExampleSummary {
  id: string
  file: string
  name: string
  title: string
  description: string
  devices: number
  links: number
  counts: { sonic: number; srx: number; gpu_node: number; storage_server: number; host: number }
}

export interface Example {
  id: string
  title: string
  description: string
  spec: TopologySpec
}

export interface DocsToc {
  available: boolean
  sections: { title: string; pages: { slug: string; title: string }[] }[]
}

export type Interconnect = 'none' | 'roce' | 'nvlink' | 'nvlink+roce'

export interface NodeGroup {
  count: number
  gpu_model: string
  gpus: number
  interconnect: Interconnect
  rails: number | null // backend NICs per node, with RoCE only
  storage_nics: number
}
