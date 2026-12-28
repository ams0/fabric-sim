import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { MatrixResult, TraceResult } from '../types'

const PROTOCOLS: [string, string][] = [
  ['icmp', 'ICMP'],
  ['tcp', 'TCP'],
  ['udp', 'UDP'],
  ['roce', 'RoCEv2 (UDP 4791 + lossless check)'],
  ['nvlink', 'NVLink (GPU to GPU, inside a rack)'],
]

export function ReachabilityView({ generation, onError }: { generation: number; onError: (m: string) => void }) {
  const [protocol, setProtocol] = useState('icmp')
  const [port, setPort] = useState('')
  const [matrix, setMatrix] = useState<MatrixResult | null>(null)
  const [trace, setTrace] = useState<TraceResult | null>(null)
  const [src, setSrc] = useState('')
  const [dst, setDst] = useState('')
  const [loading, setLoading] = useState(false)
  const [filter, setFilter] = useState('')

  const portNum = protocol === 'tcp' || protocol === 'udp' ? (port ? Number(port) : undefined) : undefined

  // only the newest request may show its result: a slow one can finish after the protocol changed
  const latest = useRef(0)
  const refresh = useCallback(async () => {
    const id = ++latest.current
    setLoading(true)
    try {
      const m = await api.matrix(protocol, portNum)
      if (id === latest.current) setMatrix(m)
    } catch (e) {
      if (id === latest.current) onError((e as Error).message)
    } finally {
      if (id === latest.current) setLoading(false)
    }
  }, [protocol, portNum, onError])
  useEffect(() => { setMatrix(null); setTrace(null) }, [protocol])

  useEffect(() => {
    void refresh()
  }, [refresh, generation])

  const runTrace = async (s: string, d: string) => {
    setSrc(s)
    setDst(d)
    try {
      setTrace(await api.trace(s, d, protocol, portNum))
    } catch (e) {
      onError((e as Error).message)
    }
  }

  const eps = (matrix?.endpoints ?? []).filter((e) => !filter || e.id.includes(filter))
  const isRoce = protocol === 'roce'
  const target = (e: MatrixResult['endpoints'][number]) => (protocol === 'nvlink' ? e.id : e.ip.split('/')[0])
  const ids = new Set(eps.map((e) => e.id))
  let reach = 0, blocked = 0, lossless = 0
  for (const [a, row] of Object.entries(matrix?.matrix ?? {})) {
    if (!ids.has(a)) continue
    for (const [b, v] of Object.entries(row)) {
      if (!ids.has(b)) continue
      if (v) { reach++; if (matrix?.lossless?.[a]?.[b]) lossless++ } else blocked++
    }
  }
  return (
    <div className="reach">
      <div className="page-head reach-head">
        <div>
          <h1>Reachability</h1>
          <p className="muted">Computed from the running device configuration, both directions, including firewall policy and ACLs.</p>
        </div>
        <div className="stats">
          <div className="stat"><b>{eps.length}</b><span>endpoints</span></div>
          <div className="stat ok"><b>{reach}</b><span>reachable pairs</span></div>
          <div className="stat"><b>{blocked}</b><span>blocked pairs</span></div>
          {isRoce && <div className={`stat ${lossless === reach ? 'ok' : 'warn'}`}><b>{reach ? Math.round((lossless / reach) * 100) : 0}%</b><span>lossless</span></div>}
        </div>
      </div>
      <div className="reach-bar">
        <label className="field inline">
          <span className="field-label">Protocol</span>
          <select value={protocol} onChange={(e) => setProtocol(e.target.value)} style={{ width: 'auto' }}>
            {PROTOCOLS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        {(protocol === 'tcp' || protocol === 'udp') && (
          <label className="field inline">
            <span className="field-label">Port</span>
            <input type="number" value={port} placeholder="any" onChange={(e) => setPort(e.target.value)} />
          </label>
        )}
        <label className="field inline">
          <span className="field-label">Filter</span>
          <input value={filter} placeholder="e.g. rdma0" onChange={(e) => setFilter(e.target.value)} />
        </label>
        <button className="btn primary" onClick={refresh} disabled={loading}>{loading ? 'Computing…' : 'Recompute'}</button>
        <span className="muted small">
          Click a cell to trace it.{isRoce && ' ✓ lossless end to end · ! reachable but lossy.'}
        </span>
      </div>

      <div className="reach-body">
        <div className="matrix-wrap">
          {!matrix ? <div className="empty">Computing…</div> : eps.length === 0 && protocol === 'nvlink' ? (
            <div className="empty">No GPU nodes in this topology.</div>
          ) : eps.length === 0 ? (
            <div className="empty">
              No endpoints have an IP address yet. Configure host NICs through the agent API (<code>PUT /agent/v1/nics/eth0</code>), or run{' '}
              <code>examples/tenant_isolation.py</code> on the <code>starter</code> example.
            </div>
          ) : (
            <table className="matrix">
              <thead>
                <tr>
                  <th className="corner">from ↓ to →</th>
                  {eps.map((e) => (
                    <th key={e.id} className="col"><div>{e.id}</div></th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {eps.map((a) => (
                  <tr key={a.id}>
                    <th className="rowh">
                      {a.id}
                      <span className="muted"> {a.ip || a.nvlink_domain}</span>
                    </th>
                    {eps.map((b) => {
                      if (a.id === b.id) return <td key={b.id} className="self" />
                      const v = matrix?.matrix[a.id]?.[b.id]
                      if (v === undefined) return <td key={b.id} className="self" />
                      const lossy = isRoce && v && matrix?.lossless?.[a.id]?.[b.id] === false
                      const sel = src === a.id && dst === target(b)
                      return (
                        <td key={b.id} className={`${v ? (lossy ? 'lossy' : 'yes') : 'no'} ${sel ? 'sel' : ''}`}
                            title={`${a.id} → ${b.id}: ${v ? (lossy ? 'reachable, NOT lossless' : 'reachable') : 'blocked'}`}
                            onClick={() => runTrace(a.id, target(b))}>
                          {v ? (lossy ? '!' : '✓') : '✕'}
                        </td>
                      )
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>

        <div className="trace-panel">
          <h3>Trace</h3>
          <div className="trace-form">
            <input placeholder="source (gpu01, gpu01:rdma0, IP)" value={src} onChange={(e) => setSrc(e.target.value)} />
            <input placeholder="destination (device or IP)" value={dst} onChange={(e) => setDst(e.target.value)} />
            <button className="btn" onClick={() => runTrace(src, dst)} disabled={!src || !dst}>Trace</button>
          </div>
          {trace && <TraceView trace={trace} />}
        </div>
      </div>
    </div>
  )
}

function TraceView({ trace }: { trace: TraceResult }) {
  const roce = trace.roce
  const verdict = !trace.reachable ? 'Blocked' : roce ? (roce.lossless ? (roce.ecn ? 'Lossless + ECN' : 'Lossless, no ECN') : 'Reachable, lossy') : 'Reachable'
  const ok = trace.reachable && (!roce || roce.lossless)
  const hops = (trace.path ?? []).flatMap((s) => s.hops)
  const problems = (roce?.checks ?? []).filter((c) => c.severity !== 'ok')
  return (
    <div className={`trace ${ok ? 'ok' : 'fail'}`}>
      <div className="trace-verdict">{verdict}</div>
      {trace.reason && <div className="trace-reason">{trace.reason}</div>}
      {trace.nvlink && (
        <div className="muted">
          NVLink {trace.nvlink.version}, {trace.nvlink.links_per_gpu} × {trace.nvlink.gbytes_per_s_per_link} GB/s per GPU
          {trace.nvlink.domain && ` · ${trace.nvlink.domain}, ${trace.nvlink.nodes.length} nodes`}
        </div>
      )}
      {roce && <div className="muted">DSCP {roce.dscp} → priority {roce.priority}</div>}
      <ol>
        {trace.forward.map((h, i) => (
          <li key={i}>
            <b>{h.device}</b> {h.action.replace(/ \[ECMP.*\]$/, '')}
            {h.ecmp && (
              <div className="nh-list ecmp-hop">
                {h.ecmp.map((n) => <span key={n} className={`nh ${n === h.chosen ? 'chosen' : ''}`}>{n}</span>)}
                <span className="ecmp-badge">ECMP ×{h.ecmp.length}</span>
              </div>
            )}
          </li>
        ))}
      </ol>
      {trace.nat && trace.nat.length > 0 && (
        <>
          <div className="muted">Address translation</div>
          <ul className="nat-list">
            {trace.nat.map((n, i) => (
              <li key={i}>
                <b>{n.fw}</b>{' '}
                <code>{n.orig_src} → {n.orig_dst}{n.orig_port ? `:${n.orig_port}` : ''}</code> becomes{' '}
                <code>{n.nat_src} → {n.nat_dst}{n.nat_port ? `:${n.nat_port}` : ''}</code>
              </li>
            ))}
          </ul>
        </>
      )}
      {hops.length > 0 && (
        <>
          <div className="muted">Switch path</div>
          <table className="hop-table">
            <tbody>
              {hops.map((h, i) => (
                <tr key={i}>
                  <td><b>{h.switch}</b></td>
                  <td><code>{h.in ?? '·'}</code> → <code>{h.out ?? (h.via === 'vxlan' ? 'VXLAN' : '·')}</code></td>
                  <td className="muted">{h.segment}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {roce && (
        <>
          <div className="muted">RoCE checks {problems.length ? `(${problems.length} issue${problems.length > 1 ? 's' : ''})` : '(all passed)'}</div>
          <ul className="checks">
            {(problems.length ? problems : roce.checks).map((c, i) => (
              <li key={i} className={c.severity}>
                <span className="sev">{c.severity === 'ok' ? '✓' : c.severity === 'warn' ? '!' : '✕'}</span>
                <b>{c.device}</b> <code>{c.where}</code> {c.detail}
              </li>
            ))}
          </ul>
        </>
      )}
      {trace.return.length > 0 && (
        <>
          <div className="muted">Return path</div>
          <ol>
            {trace.return.map((h, i) => (
              <li key={i}><b>{h.device}</b> {h.action}</li>
            ))}
          </ol>
        </>
      )}
    </div>
  )
}
