import { Handle, Position, type NodeProps, type Node } from '@xyflow/react'
import type { DeviceSpec, DeviceStatus } from '../types'
import { deviceSubtitle } from '../topology'

export type DeviceNodeData = {
  spec: DeviceSpec
  status?: DeviceStatus
  dirty: boolean
  linkCount: number
}
export type DeviceNodeType = Node<DeviceNodeData, 'device'>

export function DeviceIcon({ type, size = 22 }: { type: DeviceSpec['type']; size?: number }) {
  const common = { width: size, height: size, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor',
    strokeWidth: 1.6, strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const, 'aria-hidden': true }
  switch (type) {
    case 'sonic':
      return (
        <svg {...common}>
          <rect x="2.5" y="7" width="19" height="10" rx="1.5" />
          <path d="M6 12h.01M9 12h.01M12 12h.01M15 12h.01M18 12h.01" strokeWidth="2.4" />
        </svg>
      )
    case 'srx':
      return (
        <svg {...common}>
          <path d="M12 2.5 4 5.5v6c0 5 3.4 8.6 8 10 4.6-1.4 8-5 8-10v-6z" />
          <path d="M4.5 10h15M8 6v4M16 6v4M12 10v5M8 15h8" />
        </svg>
      )
    case 'gpu_node':
      return (
        <svg {...common}>
          <rect x="3" y="4" width="18" height="16" rx="1.5" />
          <rect x="7" y="8" width="10" height="8" rx="1" />
          <path d="M10 8v8M14 8v8M7 12h10" />
        </svg>
      )
    default:
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="9" />
          <path d="M3 12h18M12 3c2.5 2.6 3.8 5.6 3.8 9s-1.3 6.4-3.8 9c-2.5-2.6-3.8-5.6-3.8-9S9.5 5.6 12 3z" />
        </svg>
      )
  }
}

function statusOf(d: DeviceNodeData): { cls: string; label: string } {
  const s = d.status
  if (!s) return { cls: 'pending', label: 'not applied' }
  if (s.listen_error) return { cls: 'error', label: s.listen_error }
  if (s.type === 'gpu_node') {
    if (s.power_state !== 'On') return { cls: 'off', label: 'powered off' }
    if (s.os_state !== 'installed') return { cls: 'busy', label: `OS ${s.os_state}` }
  }
  if (s.type === 'srx' && s.uncommitted_changes) return { cls: 'busy', label: 'uncommitted candidate' }
  return { cls: 'ok', label: 'running' }
}

export function DeviceNode({ data, selected }: NodeProps<DeviceNodeType>) {
  const { spec, status } = data
  const st = statusOf(data)
  const up = status ? status.interfaces.filter((i) => i.oper_up).length : 0
  return (
    <div className={`dnode t-${spec.type} ${selected ? 'selected' : ''}`} title={st.label}>
      <Handle type="source" position={Position.Top} id="t" />
      <Handle type="source" position={Position.Bottom} id="b" />
      <Handle type="source" position={Position.Left} id="l" />
      <Handle type="source" position={Position.Right} id="r" />
      <div className="dnode-icon">
        <DeviceIcon type={spec.type} />
      </div>
      <div className="dnode-body">
        <div className="dnode-name">
          <span className={`dot ${st.cls}`} />
          {spec.name}
        </div>
        <div className="dnode-sub">{deviceSubtitle(spec)}</div>
        <div className="dnode-meta">
          {spec.port ? `:${spec.port}` : 'no API port'}
          {status ? ` · ${up}/${data.linkCount} up` : data.linkCount ? ` · ${data.linkCount} links` : ''}
        </div>
      </div>
    </div>
  )
}
