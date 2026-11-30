import type { NicSpec, SimStatus } from '../types'
import { DeviceIcon } from './DeviceNode'
import { TYPE_LABEL } from '../topology'

function nicLine(nics: NicSpec[]): string {
  const g = new Map<number, number>()
  for (const n of nics) {
    const sp = Math.round((n.speed_mbps ?? 0) / 1000)
    g.set(sp, (g.get(sp) ?? 0) + 1)
  }
  return [...g].map(([s, c]) => `${c}×${s}G`).join(' + ')
}

export function DevicesView({ status, onOpen }: { status: SimStatus | null; onOpen: (name: string) => void }) {
  if (!status) return <div className="empty">Loading…</div>
  const host = window.location.hostname || '127.0.0.1'
  return (
    <div className="devices-view">
      <table className="dtable">
        <thead>
          <tr>
            <th>Device</th>
            <th>Type</th>
            <th>Platform / version</th>
            <th>State</th>
            <th>Links up</th>
            <th>Endpoint</th>
            <th>Login</th>
            <th>API docs</th>
          </tr>
        </thead>
        <tbody>
          {status.devices.map((d) => {
            const cabled = d.interfaces.filter((i) => i.peer || i.link)
            const up = d.interfaces.filter((i) => i.oper_up).length
            const platform =
              d.type === 'sonic' ? `${d.hwsku} · SONiC ${d.version}`
                : d.type === 'srx' ? `${d.model} · Junos ${d.version}`
                  : d.type === 'gpu_node' ? `${d.gpus}× ${d.gpu_name ?? d.gpu_model} · ${nicLine(d.nics ?? [])} · ${d.os}`
                    : (d.nics ?? []).map((n) => n.address).filter(Boolean).join(', ')
            const state =
              d.type === 'gpu_node' ? `${d.power_state}${d.power_state === 'On' ? ` · OS ${d.os_state}` : ''}`
                : d.type === 'srx' && d.uncommitted_changes ? 'uncommitted changes' : 'running'
            return (
              <tr key={d.name} onClick={() => onOpen(d.name)}>
                <td className="dname"><span className={`insp-icon t-${d.type}`}><DeviceIcon type={d.type} size={16} /></span>{d.name}</td>
                <td>{TYPE_LABEL[d.type]}</td>
                <td>{platform}</td>
                <td>{state}</td>
                <td>{up}/{cabled.length}</td>
                <td>
                  {d.listening_port ? <code>http://{host}:{d.listening_port}</code> : <span className="muted">{d.listen_error ?? 'mounted only'}</span>}
                  {d.listening?.netconf && <div><code>netconf ssh :{d.listening.netconf}</code></div>}
                  {d.listening?.gnmi && <div><code>gnmi grpc :{d.listening.gnmi}</code></div>}
                </td>
                <td>{d.credentials ? <code>{d.credentials.username}:{d.credentials.password}</code> : <span className="muted">none</span>}</td>
                <td><a href={`/devices/${d.name}/docs`} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>docs</a></td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
