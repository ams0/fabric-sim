import { Handle, Position, type NodeProps, type Node } from '@xyflow/react'
import { Cpu, Globe, Network, Shield } from 'lucide-react'
import type { DeviceSpec, DeviceStatus } from '../types'
import { deviceSubtitle } from '../topology'

export type DeviceNodeData = {
  spec: DeviceSpec
  status?: DeviceStatus
  dirty: boolean
  linkCount: number
}
export type DeviceNodeType = Node<DeviceNodeData, 'device'>

const ICONS = { sonic: Network, srx: Shield, gpu_node: Cpu, host: Globe } as const

export function DeviceIcon({ type, size = 20 }: { type: DeviceSpec['type']; size?: number }) {
  const Icon = ICONS[type] ?? Globe
  return <Icon size={size} strokeWidth={1.8} aria-hidden />
}

function statusOf(d: DeviceNodeData): { cls: string; label: string } {
  const s = d.status
  if (!s) return { cls: 'pending', label: 'not applied yet' }
  if (s.listen_error) return { cls: 'error', label: s.listen_error }
  if (s.type === 'gpu_node') {
    if (s.power_state !== 'On') return { cls: 'off', label: 'powered off' }
    if (s.os_state !== 'installed') return { cls: 'busy', label: `OS ${s.os_state}` }
  }
  if (s.type === 'srx' && s.uncommitted_changes) return { cls: 'busy', label: 'uncommitted candidate config' }
  return { cls: 'ok', label: 'running' }
}

const ROLE: Record<string, string> = { SpineRouter: 'spine', LeafRouter: 'leaf', BorderLeaf: 'border' }

export function DeviceNode({ data, selected }: NodeProps<DeviceNodeType>) {
  const { spec, status } = data
  const st = statusOf(data)
  const up = status ? status.interfaces.filter((i) => i.oper_up).length : 0
  const role = spec.type === 'sonic' ? (spec.backend ? 'rail' : ROLE[spec.role ?? 'LeafRouter'] ?? 'switch')
    : spec.type === 'srx' ? 'firewall' : spec.type === 'gpu_node' ? `${spec.gpus ?? 8} GPU` : 'host'
  const pct = data.linkCount ? Math.round((up / data.linkCount) * 100) : 0
  return (
    <div className={`dnode t-${spec.type} ${selected ? 'selected' : ''} s-${st.cls}`} title={`${spec.name}: ${st.label}`}>
      <Handle type="source" position={Position.Top} id="t" />
      <Handle type="source" position={Position.Bottom} id="b" />
      <Handle type="source" position={Position.Left} id="l" />
      <Handle type="source" position={Position.Right} id="r" />
      <div className="dnode-tile"><DeviceIcon type={spec.type} size={18} /></div>
      <div className="dnode-body">
        <div className="dnode-name">
          <span className="dnode-title">{spec.name}</span>
          <span className={`dot ${st.cls}`} />
        </div>
        <div className="dnode-sub">{deviceSubtitle(spec)}</div>
        <div className="dnode-chips">
          <span className="chip-s">{role}</span>
          {spec.port ? <span className="chip-s mono">:{spec.port}</span> : null}
          {data.linkCount > 0 && <span className="chip-s">{status ? `${up}/${data.linkCount}` : data.linkCount} links</span>}
        </div>
      </div>
      {status && data.linkCount > 0 && <div className="dnode-bar"><i style={{ width: `${pct}%` }} /></div>}
    </div>
  )
}
