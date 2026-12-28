import { Fragment } from 'react'
import { Handle, Position, type NodeProps, type Node } from '@xyflow/react'
import { Cpu, Globe, Network, Shield, HardDrive } from 'lucide-react'
import type { DeviceSpec, DeviceStatus, NicRole } from '../types'
import { deviceSubtitle, LINK_ROLES, ROLE_SHORT, type LinkRole, diskCount, isServer } from '../topology'

/** One interface as the canvas draws it: a square on the faceplate (switch ports, firewall ports, GPU NICs). */
export type PortView = {
  name: string
  peer?: string // "device:port" at the other end of its cable
  role?: LinkRole // what the cable carries
  nicRole?: NicRole // GPU node NICs: the NIC's own role, cabled or not
  state?: 'up' | 'oper-down' | 'down' // live state, when the topology is applied
  link?: number // index of its cable in the spec
}

export type DeviceNodeData = {
  spec: DeviceSpec
  status?: DeviceStatus
  dirty: boolean
  linkCount: number
  ports: PortView[]
  showRoles: boolean
  onPort: (link: number) => void
}
export type DeviceNodeType = Node<DeviceNodeData, 'device'>

const ICONS = { sonic: Network, srx: Shield, gpu_node: Cpu, storage_server: HardDrive, host: Globe } as const

export function DeviceIcon({ type, size = 20 }: { type: DeviceSpec['type']; size?: number }) {
  const Icon = ICONS[type] ?? Globe
  return <Icon size={size} strokeWidth={1.8} aria-hidden />
}

function statusOf(d: DeviceNodeData): { cls: string; label: string } {
  const s = d.status
  if (!s) return { cls: 'pending', label: 'not applied yet' }
  if (s.listen_error) return { cls: 'error', label: s.listen_error }
  if (isServer(s.type)) {
    if (s.power_state !== 'On') return { cls: 'off', label: 'powered off' }
    if (s.os_state !== 'installed') return { cls: 'busy', label: `OS ${s.os_state}` }
  }
  if (s.type === 'srx' && s.uncommitted_changes) return { cls: 'busy', label: 'uncommitted candidate config' }
  return { cls: 'ok', label: 'running' }
}

const ROLE: Record<string, string> = { SpineRouter: 'spine', LeafRouter: 'leaf', BorderLeaf: 'border' }

// Card geometry, kept in step with .dnode in styles.css: port handles sit above/below their column.
const NODE_WIDTH: Partial<Record<DeviceSpec['type'], number>> = { gpu_node: 170, storage_server: 170 }
const CARD_W = 200
const PAD_X = 12
const GAP = 2 // .faceplate gap
const MAX_SQUARE = 14 // a few ports stay small squares instead of stretching across the card

/** Faceplate layout: switches use two rows like a real 32/64-port switch (port 1 on top, port 2 below it). */
function faceplate(type: DeviceSpec['type'], n: number): { rows: number; cols: number } {
  const rows = type === 'sonic' && n > 8 ? 2 : 1
  return { rows, cols: Math.max(1, Math.ceil(n / rows)) }
}

function portTitle(p: PortView): string {
  const parts = [p.name]
  if (p.nicRole) parts.push(p.nicRole)
  parts.push(p.peer ? `→ ${p.peer}` : 'not cabled')
  if (p.role && !p.nicRole && p.peer) parts.push(p.role)
  if (p.state) parts.push(p.state === 'up' ? 'up' : p.state === 'oper-down' ? 'oper down' : 'unplugged')
  return parts.join(' · ')
}

export function DeviceNode({ data, selected }: NodeProps<DeviceNodeType>) {
  const { spec, status, ports } = data
  const st = statusOf(data)
  const up = status ? status.interfaces.filter((i) => i.oper_up).length : 0
  const role = spec.type === 'sonic' ? (spec.backend ? (spec.role === 'SpineRouter' ? 'backend spine' : /^rail/.test(spec.name) ? 'rail' : 'backend') : ROLE[spec.role ?? 'LeafRouter'] ?? 'switch')
    : spec.type === 'srx' ? 'firewall' : spec.type === 'gpu_node' ? `${spec.gpus ?? 8} GPU` : spec.type === 'storage_server' ? `${diskCount(spec)} disks` : 'host'
  const pct = data.linkCount ? Math.round((up / data.linkCount) * 100) : 0
  const width = NODE_WIDTH[spec.type] ?? CARD_W
  const { rows, cols } = faceplate(spec.type, ports.length)
  const colW = Math.min(MAX_SQUARE, (width - 2 * PAD_X - GAP * (cols - 1)) / cols)
  // two-row faceplates: the top-row port's handles sit in the left half of the column, the bottom-row
  // port's in the right half, so the two ports of a column don't share (and fight over) one spot
  const handleLeft = (i: number) => PAD_X + (rows === 2 ? Math.floor(i / 2) : i) * (colW + GAP) + colW / 2
    + (rows === 2 ? (i % 2 ? 1 : -1) * colW / 4 : 0)
  // GPU nodes: NICs per role, how many are cabled and (live) up
  const byRole = new Map<NicRole, { n: number; cabled: number; up: number }>()
  for (const p of ports) {
    if (!p.nicRole) continue
    const r = byRole.get(p.nicRole) ?? { n: 0, cabled: 0, up: 0 }
    r.n += 1
    if (p.peer) r.cabled += 1
    if (p.state === 'up') r.up += 1
    byRole.set(p.nicRole, r)
  }
  const showPorts = ports.length > 0 && spec.type !== 'host'
  return (
    <div className={`dnode t-${spec.type} ${selected ? 'selected' : ''} s-${st.cls}`} title={`${spec.name}: ${st.label}`}>
      <Handle type="source" position={Position.Top} id="t" />
      <Handle type="source" position={Position.Bottom} id="b" />
      <Handle type="source" position={Position.Left} id="l" />
      <Handle type="source" position={Position.Right} id="r" />
      {showPorts && ports.map((p, i) => (
        <Fragment key={p.name}>
          <Handle type="source" position={Position.Top} id={`p:${p.name}:t`} className="port-handle" style={{ left: handleLeft(i) }} />
          <Handle type="source" position={Position.Bottom} id={`p:${p.name}:b`} className="port-handle" style={{ left: handleLeft(i) }} />
        </Fragment>
      ))}
      <div className="dnode-head">
        <div className="dnode-tile"><DeviceIcon type={spec.type} size={18} /></div>
        <div className="dnode-body">
          <div className="dnode-name">
            <span className="dnode-title">{spec.name}</span>
            <span className={`dot ${st.cls}`} />
          </div>
          <div className="dnode-sub">{deviceSubtitle(spec)}</div>
          <div className="dnode-chips">
            <span className="chip-s">{role}</span>
            {spec.nvlink_domain && <span className="chip-s chip-nvl" title={`NVLink domain ${spec.nvlink_domain}`}>{spec.nvlink_domain}</span>}
            {spec.port && !spec.nvlink_domain ? <span className="chip-s mono">:{spec.port}</span> : null}
            {data.linkCount > 0 && !isServer(spec.type) &&
              <span className="chip-s">{status ? `${up}/${data.linkCount}` : data.linkCount} links</span>}
          </div>
        </div>
      </div>
      {isServer(spec.type) && byRole.size > 0 && (
        <div className="dnode-roles">
          {LINK_ROLES.filter((r): r is NicRole => byRole.has(r as NicRole)).map((r) => {
            const c = byRole.get(r)!
            return (
              <span key={r} className={`role-chip ${data.showRoles ? `rc-${r}` : ''}`}
                    title={`${c.n} ${r} NIC(s), ${c.cabled} cabled${status ? `, ${c.up} up` : ''}`}>
                {ROLE_SHORT[r]} {status ? `${c.up}/${c.n}` : c.cabled === c.n ? c.n : `${c.cabled}/${c.n}`}
              </span>
            )
          })}
        </div>
      )}
      {showPorts && (
        <div className={`faceplate rows-${rows}`} style={{ gridTemplateColumns: `repeat(${cols}, ${colW}px)` }}>
          {ports.map((p) => {
            const r = p.nicRole ?? p.role
            const cls = ['port', p.peer ? 'cabled' : 'free', data.showRoles && r ? `pr-${r}` : '', p.state ? `ps-${p.state}` : '']
            return (
              <span key={p.name} className={cls.filter(Boolean).join(' ')} title={portTitle(p)}
                    onClick={(e) => { if (p.link !== undefined) { e.stopPropagation(); data.onPort(p.link) } }} />
            )
          })}
        </div>
      )}
      {status && data.linkCount > 0 && <div className="dnode-bar"><i style={{ width: `${pct}%` }} /></div>}
    </div>
  )
}
