import { useCallback, useEffect, useMemo, useState } from 'react'
import { GitFork, Search } from 'lucide-react'
import { api } from '../api'
import type { BgpSession, DeviceRouting, RibRoute, SimStatus } from '../types'

function stateClass(s: string) {
  if (s === 'Established') return 'ok'
  if (s.startsWith('Idle')) return 'off'
  return s === 'OpenSent' ? 'error' : 'busy'
}

const DEFAULT_LOCAL_PREF = 100

/** BGP attributes that policy has changed from their defaults. */
function attributes(r: RibRoute) {
  return [
    r.local_pref !== DEFAULT_LOCAL_PREF && `local-pref ${r.local_pref}`,
    r.med !== 0 && `MED ${r.med}`,
    ...r.communities,
  ].filter(Boolean).join(' · ')
}

export function RoutingView({ status, onError }: { status: SimStatus | null; onError: (m: string) => void }) {
  const [sessions, setSessions] = useState<BgpSession[]>([])
  const [enabled, setEnabled] = useState(true)
  const [q, setQ] = useState('')
  const [device, setDevice] = useState<string>('')
  const [routing, setRouting] = useState<DeviceRouting | null>(null)
  const [vrf, setVrf] = useState('default')
  const gen = status?.generation ?? 0
  const switches = useMemo(() => (status?.devices ?? []).filter((d) => d.type === 'sonic').map((d) => d.name), [status])

  const load = useCallback(async () => {
    try {
      const r = await api.routing()
      setEnabled(r.enabled)
      setSessions(r.sessions)
      if (device) setRouting(await api.deviceRouting(device))
    } catch (e) {
      onError((e as Error).message)
    }
  }, [device, onError])

  useEffect(() => {
    void load()
    const id = setInterval(load, 4000)
    return () => clearInterval(id)
  }, [load, gen])

  useEffect(() => {
    if (!device && switches.length) setDevice(switches.find((s) => s.startsWith('leaf')) ?? switches[0])
  }, [switches, device])

  const rows = sessions.filter((s) => !q || `${s.device} ${s.neighbor} ${s.peer ?? ''} ${s.state}`.toLowerCase().includes(q.toLowerCase()))
  const up = sessions.filter((s) => s.state === 'Established').length
  const vrfs = routing ? Object.keys(routing.rib).sort((a, b) => (a === 'default' ? -1 : b === 'default' ? 1 : a.localeCompare(b))) : []
  const routes = routing?.rib[vrf] ?? []
  const filtered = routing?.filtered.filter((f) => f.vrf === vrf) ?? []
  const ecmp = routes.filter((r) => r.nexthops.length > 1).length

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Routing</h1>
          <p className="muted">The BGP and EVPN control plane computed from switch configuration. Click a session to open its device&apos;s table.</p>
        </div>
        <div className="stats">
          <div className={`stat ${up === sessions.length && sessions.length ? 'ok' : sessions.length ? 'warn' : ''}`}>
            <b>{up}/{sessions.length}</b><span>sessions established</span>
          </div>
          <div className="stat"><b>{new Set(sessions.map((s) => s.device)).size}</b><span>BGP speakers</span></div>
        </div>
      </div>

      {!enabled ? (
        <div className="card empty-card">
          <GitFork size={22} />
          <div>
            <b>No switch runs BGP.</b>
            <p className="muted">
              The fabric uses the idealised model: VNIs join without a control plane. Generate a pod with
              <i> BGP/EVPN control plane</i>, or configure <code>BGP_GLOBALS</code> / <code>BGP_NEIGHBOR</code> over RESTCONF, gNMI or the SONiC CLI.
            </p>
          </div>
        </div>
      ) : (
        <>
          <div className="card table-card">
            <div className="card-head">
              <h3>BGP sessions</h3>
              <label className="search small-search"><Search size={14} />
                <input value={q} placeholder="Filter sessions" onChange={(e) => setQ(e.target.value)} />
              </label>
            </div>
            <table className="dtable">
              <thead>
                <tr><th>Device</th><th>Neighbor</th><th>Peer</th><th>Type</th><th>AS</th><th>State</th><th>AFs</th><th>Received</th><th>Reason</th></tr>
              </thead>
              <tbody>
                {rows.map((s) => (
                  <tr key={`${s.device}-${s.vrf}-${s.neighbor}`} onClick={() => { setDevice(s.device); setVrf(s.vrf) }}>
                    <td><b>{s.device}</b>{s.vrf !== 'default' && <span className="muted small"> · {s.vrf}</span>}</td>
                    <td><code>{s.neighbor}</code>{s.unnumbered && <span className="tag-s">unnumbered</span>}</td>
                    <td>{s.peer ?? '—'}</td>
                    <td className="small">{s.type}</td>
                    <td className="small mono">{s.local_asn ?? '—'} → {s.remote_asn ?? '—'}</td>
                    <td><span className={`spill ${stateClass(s.state)}`}>{s.state}</span></td>
                    <td className="small">{s.afs.map((a) => a.replace('_unicast', '').replace('l2vpn_', '')).join(', ') || '—'}</td>
                    <td className="small mono">{Object.entries(s.received).map(([k, v]) => `${k === 'l2vpn_evpn' ? 'evpn' : 'v4'} ${v}`).join(' · ') || '—'}</td>
                    <td className="small reason">{s.reason ?? ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="card rib-card">
            <div className="card-head">
              <h3>Routing table</h3>
              <select value={device} onChange={(e) => { setDevice(e.target.value); setVrf('default') }} aria-label="Device">
                {switches.map((s) => <option key={s}>{s}</option>)}
              </select>
              <div className="seg compact" role="tablist">
                {vrfs.map((v) => <button key={v} className={v === vrf ? 'on' : ''} onClick={() => setVrf(v)}>{v}</button>)}
              </div>
              <span className="muted small">{routes.length} routes{ecmp ? ` · ${ecmp} ECMP` : ''}</span>
            </div>
            {routing && !routing.enabled ? <div className="empty">{device} does not run BGP.</div> : (
              <table className="dtable rib">
                <thead><tr><th>Prefix</th><th>Protocol</th><th>Next hops</th><th>AS path</th><th>Attributes</th></tr></thead>
                <tbody>
                  {routes.map((r) => (
                    <tr key={r.prefix}>
                      <td className="mono">{r.prefix}</td>
                      <td><span className={`proto p-${r.protocol}`}>{r.protocol}</span></td>
                      <td>
                        <div className="nh-list">
                          {r.nexthops.map((n) => <span key={n} className={`nh ${n.startsWith('VXLAN') ? 'vx' : ''}`}>{n}</span>)}
                          {r.nexthops.length > 1 && <span className="ecmp-badge">ECMP ×{r.nexthops.length}</span>}
                        </div>
                      </td>
                      <td className="mono small">{r.as_path.length ? r.as_path.join(' ') : '—'}</td>
                      <td className="mono small">{attributes(r) || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {filtered.length > 0 && (
              <div className="vteps">
                <h3>Filtered by policy</h3>
                <div className="nh-list">
                  {filtered.map((f) => (
                    <span key={`${f.afi_safi}-${f.prefix}-${f.direction}-${f.peer}`} className="nh">
                      {f.prefix ?? 'type-3'} {f.peer ? `${f.direction === 'in' ? 'from' : 'to'} ${f.peer}` : f.direction}: {f.reason}
                    </span>
                  ))}
                </div>
              </div>
            )}
            {routing && Object.keys(routing.remote_vteps).length > 0 && (
              <div className="vteps">
                <h3>EVPN remote VTEPs</h3>
                <div className="nh-list">
                  {Object.entries(routing.remote_vteps).flatMap(([vni, peers]) => peers.map((p) => (
                    <span key={`${vni}-${p.vtep}`} className="nh vx">VNI {vni} → {p.device} ({p.vtep})</span>
                  )))}
                </div>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  )
}
