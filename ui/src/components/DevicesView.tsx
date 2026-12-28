import { useMemo, useState } from 'react'
import { ExternalLink, Search, SquareTerminal } from 'lucide-react'
import { IS_DEMO } from '../transport'
import type { DeviceType, NicSpec, SimStatus } from '../types'
import { DeviceIcon } from './DeviceNode'
import { CopyCmd } from './Inspector'
import { TYPE_LABEL, capacity, isServer } from '../topology'

function nicLine(nics: NicSpec[]): string {
  const g = new Map<number, number>()
  for (const n of nics) {
    const sp = Math.round((n.speed_mbps ?? 0) / 1000)
    g.set(sp, (g.get(sp) ?? 0) + 1)
  }
  return [...g].map(([s, c]) => `${c}×${s}G`).join(' + ')
}

const TYPES: DeviceType[] = ['sonic', 'srx', 'gpu_node', 'storage_server', 'host']

export function DevicesView({ status, onOpen, toast, onTerminal }: {
  status: SimStatus | null
  onOpen: (name: string) => void
  toast: (m: string) => void
  onTerminal: (name: string) => void
}) {
  const [q, setQ] = useState('')
  const [types, setTypes] = useState<Set<DeviceType>>(new Set(TYPES))
  const host = window.location.hostname || '127.0.0.1'
  const rows = useMemo(() => (status?.devices ?? []).filter((d) => types.has(d.type) &&
    (!q || `${d.name} ${d.hwsku ?? ''} ${d.model ?? ''} ${d.gpu_model ?? ''}`.toLowerCase().includes(q.toLowerCase()))),
  [status, q, types])
  if (!status) return <div className="page"><div className="empty">Loading…</div></div>
  const count = (t: DeviceType) => status.devices.filter((d) => d.type === t).length

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Devices</h1>
          <p className="muted">Every simulated device{IS_DEMO ? '' : ' and how to reach it. Endpoints are on this host'}; click a row to open it on the canvas.</p>
        </div>
        <div className="page-tools">
          <label className="search">
            <Search size={15} />
            <input value={q} placeholder="Search devices" onChange={(e) => setQ(e.target.value)} />
          </label>
        </div>
      </div>
      <div className="filter-chips">
        {TYPES.map((t) => (
          <button key={t} className={`fchip ${types.has(t) ? 'on' : ''}`}
                  onClick={() => setTypes((s) => { const n = new Set(s); if (n.has(t)) n.delete(t); else n.add(t); return n })}>
            <DeviceIcon type={t} size={14} /> {TYPE_LABEL[t]} <span className="count">{count(t)}</span>
          </button>
        ))}
      </div>
      <div className="card table-card">
        <table className="dtable">
          <thead>
            <tr>
              <th>Device</th>
              <th>Platform</th>
              <th>State</th>
              <th>Links</th>
              <th>SSH</th>
              <th>APIs</th>
              <th>Login</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((d) => {
              const cabled = d.interfaces.filter((i) => i.peer || i.link)
              const up = d.interfaces.filter((i) => i.oper_up).length
              const platform =
                d.type === 'sonic' ? `${d.hwsku} · SONiC ${d.version}`
                  : d.type === 'srx' ? `${d.model} · Junos ${d.version}`
                    : d.type === 'gpu_node' ? `${d.gpus}× ${d.gpu_name ?? d.gpu_model} · ${nicLine(d.nics ?? [])} · ${d.bmc_label ?? 'BMC'}`
                      : d.type === 'storage_server' ? `${d.disks?.length ?? 0} disks, ${capacity(d.capacity_tb ?? 0)} · ${nicLine(d.nics ?? [])} · ${d.bmc_label ?? 'BMC'}`
                      : (d.nics ?? []).map((n) => n.address).filter(Boolean).join(', ')
              const [stCls, stLabel] =
                isServer(d.type)
                  ? d.power_state !== 'On' ? ['off', 'Powered off'] : d.os_state !== 'installed' ? ['busy', `OS ${d.os_state}`] : ['ok', d.os ?? 'Running']
                  : d.type === 'srx' && d.uncommitted_changes ? ['busy', 'Uncommitted'] : d.listen_error ? ['error', 'Port error'] : ['ok', 'Running']
              return (
                <tr key={d.name} onClick={() => onOpen(d.name)}>
                  <td>
                    <div className="dname">
                      <span className={`insp-icon sm t-${d.type}`}><DeviceIcon type={d.type} size={15} /></span>
                      <div><b>{d.name}</b><div className="muted small">{TYPE_LABEL[d.type]}</div></div>
                    </div>
                  </td>
                  <td className="small">{platform}</td>
                  <td><span className={`spill ${stCls}`}>{stLabel}</span></td>
                  <td className="small">{cabled.length ? `${up}/${cabled.length} up` : '—'}</td>
                  <td onClick={(e) => e.stopPropagation()}>
                    {d.listening?.ssh || d.ssh_port ? (
                      <div className="ssh-cell">
                        {d.listening?.ssh && <CopyCmd cmd={`ssh -p ${d.listening.ssh} ${d.ssh?.username ?? 'admin'}@${host}`} toast={toast} />}
                        <button className="icon-btn sm" title={`Open terminal on ${d.name}`} aria-label={`Open terminal on ${d.name}`}
                                onClick={() => onTerminal(d.name)}><SquareTerminal size={15} /></button>
                      </div>
                    ) : <span className="muted small">—</span>}
                  </td>
                  <td className="small" onClick={(e) => e.stopPropagation()}>
                    <div className="apis">
                    {d.listening_port && <span className="api"><span className="tag">HTTP</span><code>:{d.listening_port}</code></span>}
                    {d.listening?.netconf && <span className="api"><span className="tag">NETCONF</span><code>:{d.listening.netconf}</code></span>}
                    {d.listening?.gnmi && <span className="api"><span className="tag">gNMI</span><code>:{d.listening.gnmi}</code></span>}
                    {isServer(d.type) && !IS_DEMO && (
                      <a href={d.listening_port ? `http://${host}:${d.listening_port}/` : `/devices/${d.name}/`} target="_blank"
                         rel="noreferrer" className="api-docs" title={`${d.bmc_label ?? 'BMC'} web console`}>BMC console <ExternalLink size={12} /></a>
                    )}
                    {IS_DEMO ? <span className="muted">—</span> : <a href={`/devices/${d.name}/docs`} target="_blank" rel="noreferrer" className="api-docs">docs <ExternalLink size={12} /></a>}
                    </div>
                  </td>
                  <td className="small">
                    {d.credentials ? <>{isServer(d.type) && <span className="muted">BMC </span>}<code>{d.credentials.username}:{d.credentials.password}</code></>
                      : <span className="muted">—</span>}
                    {d.ssh && d.credentials && d.ssh.username !== d.credentials.username &&
                      <div className="muted">ssh <code>{d.ssh.username}:{d.ssh.password}</code></div>}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
        {rows.length === 0 && <div className="empty">No devices match.</div>}
      </div>
    </div>
  )
}
