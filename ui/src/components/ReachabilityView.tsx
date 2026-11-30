import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { MatrixResult, TraceResult } from '../types'

export function ReachabilityView({ generation, onError }: { generation: number; onError: (m: string) => void }) {
  const [protocol, setProtocol] = useState('icmp')
  const [port, setPort] = useState('')
  const [matrix, setMatrix] = useState<MatrixResult | null>(null)
  const [trace, setTrace] = useState<TraceResult | null>(null)
  const [src, setSrc] = useState('')
  const [dst, setDst] = useState('')
  const [loading, setLoading] = useState(false)

  const portNum = protocol === 'icmp' || !port ? undefined : Number(port)

  const refresh = useCallback(async () => {
    setLoading(true)
    try {
      setMatrix(await api.matrix(protocol, portNum))
    } catch (e) {
      onError((e as Error).message)
    } finally {
      setLoading(false)
    }
  }, [protocol, portNum, onError])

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

  const eps = matrix?.endpoints ?? []
  return (
    <div className="reach">
      <div className="reach-bar">
        <label className="field inline">
          <span className="field-label">Protocol</span>
          <select value={protocol} onChange={(e) => setProtocol(e.target.value)}>
            <option value="icmp">ICMP</option>
            <option value="tcp">TCP</option>
            <option value="udp">UDP</option>
          </select>
        </label>
        {protocol !== 'icmp' && (
          <label className="field inline">
            <span className="field-label">Port</span>
            <input type="number" value={port} placeholder="any" onChange={(e) => setPort(e.target.value)} />
          </label>
        )}
        <button className="btn primary" onClick={refresh} disabled={loading}>{loading ? 'Computing…' : 'Recompute'}</button>
        <span className="muted">
          This is computed from the running device config. Only endpoints with an IP address are shown. Click a cell to see its trace.
        </span>
      </div>

      <div className="reach-body">
        <div className="matrix-wrap">
          {eps.length === 0 ? (
            <div className="empty">
              No endpoints have an IP address yet. Configure host NICs through the agent API (<code>PUT /agent/v1/nics/eth0</code>), or run{' '}
              <code>examples/tenant_isolation.py</code>.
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
                      <span className="muted"> {a.ip}</span>
                    </th>
                    {eps.map((b) => {
                      if (a.id === b.id) return <td key={b.id} className="self" />
                      const v = matrix?.matrix[a.id]?.[b.id]
                      const sel = src === a.id && dst === b.ip.split('/')[0]
                      return (
                        <td key={b.id} className={`${v ? 'yes' : 'no'} ${sel ? 'sel' : ''}`}
                            title={`${a.id} → ${b.id}: ${v ? 'reachable' : 'blocked'}`}
                            onClick={() => runTrace(a.id, b.ip.split('/')[0])}>
                          {v ? '✓' : '✕'}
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
            <input placeholder="source (gpu01, gpu01:eth0, IP)" value={src} onChange={(e) => setSrc(e.target.value)} />
            <input placeholder="destination (device or IP)" value={dst} onChange={(e) => setDst(e.target.value)} />
            <button className="btn" onClick={() => runTrace(src, dst)} disabled={!src || !dst}>Trace</button>
          </div>
          {trace && (
            <div className={`trace ${trace.reachable ? 'ok' : 'fail'}`}>
              <div className="trace-verdict">{trace.reachable ? 'Reachable' : 'Blocked'}</div>
              {trace.reason && <div className="trace-reason">{trace.reason}</div>}
              <ol>
                {trace.forward.map((h, i) => (
                  <li key={i}><b>{h.device}</b> {h.action}</li>
                ))}
              </ol>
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
          )}
        </div>
      </div>
    </div>
  )
}
