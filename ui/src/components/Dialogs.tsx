import { useEffect, useState, type ReactNode } from 'react'
import { Plus, X } from 'lucide-react'
import { api } from '../api'
import type { Catalog, ExampleSummary, GpuModelInfo, Interconnect, NodeGroup, TopologySpec } from '../types'

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  return (
    <div className="modal-backdrop" onMouseDown={onClose}>
      <div className={`modal ${wide ? 'wide' : ''}`} onMouseDown={(e) => e.stopPropagation()} role="dialog" aria-label={title}>
        <div className="modal-head">
          <h2>{title}</h2>
          <button className="icon-btn" onClick={onClose} aria-label="Close"><X size={18} /></button>
        </div>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  )
}

type GenOptions = {
  name: string
  spines: number
  leaves: number
  firewalls: number
  border_leaves: number
  internet: boolean
  spine_hwsku: string
  leaf_hwsku: string
  sonic_version: string
  srx_model: string
  junos_version: string
  bmc: string
  dual_homed: boolean
  bgp_evpn: boolean
  backend: string
  backend_spines: number
  rail_hwsku: string
}

const BACKENDS: [string, string, string][] = [
  ['single', 'One switch', 'Every backend NIC on one switch, which routes between the rails'],
  ['rails', 'One switch per rail', 'NIC 1 of every node on switch 1, and so on; rails stay separate'],
  ['rails-spines', 'Rails and spines', 'Rail switches joined by spines: every GPU reaches every GPU, for any pod size'],
]
const INTERCONNECTS: [Interconnect, string][] = [
  ['none', 'None'],
  ['roce', 'RoCE'],
  ['nvlink', 'NVLink (NVL72)'],
  ['nvlink+roce', 'NVLink + RoCE'],
]
const usesRoce = (g: NodeGroup) => g.interconnect.includes('roce')

function groupFor(model: string, info: GpuModelInfo, count: number): NodeGroup {
  // the usual setup of this model: NVL72 racks joined by RoCE, HGX servers on RoCE, inference cards standalone
  return { count, gpu_model: model, gpus: info.per_node, rails: null, storage_nics: 0,
    interconnect: info.nvl_rack ? 'nvlink+roce' : info.nvlink || info.vendor === 'AMD' ? 'roce' : 'none' }
}

export function GeneratorDialog({ catalog, onClose, onGenerate }: {
  catalog: Catalog
  onClose: () => void
  onGenerate: (spec: TopologySpec) => void
}) {
  const t = catalog.types
  const models = t.gpu_node.gpu_models
  const [groups, setGroups] = useState<NodeGroup[]>(() => [groupFor('B300', models.B300, 4)])
  const [p, setP] = useState<GenOptions>({
    name: 'gpu-pod', spines: 2, leaves: 2, firewalls: 1, border_leaves: 1, internet: true,
    spine_hwsku: 'Accton-AS9726-32D', leaf_hwsku: 'Accton-AS9726-32D', sonic_version: '202405',
    srx_model: 'SRX4600', junos_version: '23.4R1.10', bmc: 'idrac', dual_homed: false, bgp_evpn: false,
    backend: 'rails', backend_spines: 2, rail_hwsku: 'Mellanox-SN5600-O64',
  })
  const [spec, setSpec] = useState<TopologySpec | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const roce = groups.some((g) => g.count > 0 && usesRoce(g))

  // the simulator builds the pod while you edit: the summary and the errors are the real ones
  useEffect(() => {
    let stale = false
    setSpec(null)
    const id = setTimeout(() => {
      api.generate({ ...p, backend: roce ? p.backend : 'none',
        node_groups: groups.map((g) => ({ ...g, rails: usesRoce(g) ? g.rails : null })) })
        .then((s) => { if (!stale) { setSpec(s); setErr(null) } })
        .catch((e) => { if (!stale) setErr((e as Error).message) })
    }, 200)
    return () => { stale = true; clearTimeout(id) }
  }, [p, groups, roce])

  const n = (k: keyof GenOptions) => (e: React.ChangeEvent<HTMLInputElement>) => setP({ ...p, [k]: Number(e.target.value) })
  const s = (k: keyof GenOptions) => (e: React.ChangeEvent<HTMLSelectElement | HTMLInputElement>) => setP({ ...p, [k]: e.target.value })
  const change = (i: number, patch: Partial<NodeGroup>) => setGroups(groups.map((g, j) => (j === i ? { ...g, ...patch } : g)))
  const devices = spec?.devices ?? []
  const nodes = devices.filter((d) => d.type === 'gpu_node')
  const racks = new Set(nodes.map((d) => d.nvlink_domain).filter(Boolean)).size

  return (
    <Modal title="Generate a GPU pod" onClose={onClose} wide>
      <p className="muted">This replaces the current draft. Nothing changes in the simulator until you click Apply.</p>
      <h3 className="gen-h">GPU nodes</h3>
      <div className="gen-groups-wrap">
        <table className="gen-groups">
          <thead><tr><th>Nodes</th><th>GPU model</th><th>GPUs per node</th><th>Between nodes</th><th>Rails</th><th>Storage NICs</th><th /></tr></thead>
          <tbody>
            {groups.map((g, i) => {
              const info = models[g.gpu_model]
              const label = (x: string) => `${x}, node group ${i + 1}`
              return (
                <tr key={i}>
                  <td><input type="number" min={0} aria-label={label('Nodes')} value={g.count} onChange={(e) => change(i, { count: Number(e.target.value) })} /></td>
                  <td><select aria-label={label('GPU model')} value={g.gpu_model}
                              onChange={(e) => change(i, groupFor(e.target.value, models[e.target.value], g.count))}>
                    {Object.keys(models).map((k) => <option key={k}>{k}</option>)}</select></td>
                  <td><input type="number" min={0} aria-label={label('GPUs per node')} value={g.gpus} onChange={(e) => change(i, { gpus: Number(e.target.value) })} /></td>
                  <td><select aria-label={label('Between nodes')} value={g.interconnect}
                              onChange={(e) => change(i, { interconnect: e.target.value as Interconnect })}>
                    {INTERCONNECTS.filter(([k]) => info.nvl_rack || !k.includes('nvlink')).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></td>
                  <td><input type="number" min={1} aria-label={label('Rails')} disabled={!usesRoce(g)} placeholder={usesRoce(g) ? String(info.rails) : '–'}
                             value={usesRoce(g) ? g.rails ?? '' : ''} title="Backend NICs per node"
                             onChange={(e) => change(i, { rails: e.target.value === '' ? null : Number(e.target.value) })} /></td>
                  <td><input type="number" min={0} aria-label={label('Storage NICs')} value={g.storage_nics} onChange={(e) => change(i, { storage_nics: Number(e.target.value) })} /></td>
                  <td><button className="icon-btn" aria-label={`Remove node group ${i + 1}`} disabled={groups.length === 1}
                              onClick={() => setGroups(groups.filter((_, j) => j !== i))}><X size={16} /></button></td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      <button className="btn small" onClick={() => setGroups([...groups, groupFor('L40', models.L40, 2)])}><Plus size={14} /> Add node group</button>

      <h3 className="gen-h">Backend network</h3>
      {!roce ? <p className="muted">None: no node group uses RoCE.</p> : (
        <div className="gen-grid">
          <label className="field"><span className="field-label">Design</span>
            <select value={p.backend} onChange={s('backend')}>{BACKENDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
            <span className="field-hint">{BACKENDS.find(([k]) => k === p.backend)?.[2]}</span></label>
          <label className="field"><span className="field-label">Switch SKU</span>
            <select value={p.rail_hwsku} onChange={s('rail_hwsku')}>{Object.keys(t.sonic.hwskus).map((k) => <option key={k}>{k}</option>)}</select></label>
          {p.backend === 'rails-spines' && (
            <label className="field"><span className="field-label">Backend spines</span>
              <input type="number" min={1} value={p.backend_spines} onChange={n('backend_spines')} /></label>
          )}
        </div>
      )}

      <h3 className="gen-h">Frontend network</h3>
      <div className="gen-grid">
        <label className="field"><span className="field-label">Name</span><input value={p.name} onChange={s('name')} /></label>
        <label className="field"><span className="field-label">Spines</span><input type="number" min={0} value={p.spines} onChange={n('spines')} /></label>
        <label className="field"><span className="field-label">Leaves</span><input type="number" min={1} value={p.leaves} onChange={n('leaves')} /></label>
        <label className="field"><span className="field-label">Firewalls</span><input type="number" min={0} value={p.firewalls} onChange={n('firewalls')} /></label>
        <label className="field"><span className="field-label">Border leaves</span><input type="number" min={0} value={p.border_leaves} onChange={n('border_leaves')} /></label>
        <label className="field"><span className="field-label">BMC type</span>
          <select value={p.bmc} onChange={s('bmc')}>
            {Object.entries(t.gpu_node.bmc_types).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
          </select></label>
        <label className="field"><span className="field-label">Spine SKU</span>
          <select value={p.spine_hwsku} onChange={s('spine_hwsku')}>{Object.keys(t.sonic.hwskus).map((k) => <option key={k}>{k}</option>)}</select></label>
        <label className="field"><span className="field-label">Leaf SKU</span>
          <select value={p.leaf_hwsku} onChange={s('leaf_hwsku')}>{Object.keys(t.sonic.hwskus).map((k) => <option key={k}>{k}</option>)}</select></label>
        <label className="field"><span className="field-label">SONiC version</span>
          <select value={p.sonic_version} onChange={s('sonic_version')}>{t.sonic.versions.map((k) => <option key={k}>{k}</option>)}</select></label>
        <label className="field"><span className="field-label">SRX model</span>
          <select value={p.srx_model} onChange={s('srx_model')}>{Object.keys(t.srx.models).map((k) => <option key={k}>{k}</option>)}</select></label>
        <label className="field"><span className="field-label">Junos version</span>
          <select value={p.junos_version} onChange={s('junos_version')}>{t.srx.versions.map((k) => <option key={k}>{k}</option>)}</select></label>
        <span />
        <label className="field check"><input type="checkbox" checked={p.bgp_evpn} disabled={p.spines === 0}
               onChange={(e) => setP({ ...p, bgp_evpn: e.target.checked })} /> BGP/EVPN control plane (eBGP unnumbered + EVPN)</label>
        <label className="field check"><input type="checkbox" checked={p.dual_homed}
               onChange={(e) => setP({ ...p, dual_homed: e.target.checked })} /> Dual-homed nodes (MCLAG leaf pairs)</label>
        <label className="field check"><input type="checkbox" checked={p.internet} onChange={(e) => setP({ ...p, internet: e.target.checked })} /> Internet host behind each firewall</label>
      </div>
      <div className="gen-foot">
      {err ? <div className="banner error" role="alert">{err}</div> : (
        <div className="gen-summary" role="status">
          {!spec ? 'Building…' : <>
            <b>{nodes.length}</b> GPU nodes · <b>{nodes.reduce((a, d) => a + Number(d.gpus ?? 0), 0)}</b> GPUs
            {racks > 0 && <> · <b>{racks}</b> NVL72 {racks === 1 ? 'rack' : 'racks'}</>}
            {' '}· <b>{devices.filter((d) => d.type === 'sonic' && !d.backend).length}</b> frontend and{' '}
            <b>{devices.filter((d) => d.backend).length}</b> backend switches · <b>{spec.links.length}</b> cables
          </>}
        </div>
      )}
      <div className="btn-row end">
        <button className="btn" onClick={onClose}>Cancel</button>
        <button className="btn primary" disabled={!spec || !!err} onClick={() => spec && onGenerate(spec)}>Generate draft</button>
      </div>
      </div>
    </Modal>
  )
}

export function ExamplesDialog({ onClose, onLoad }: { onClose: () => void; onLoad: (id: string) => Promise<void> }) {
  const [list, setList] = useState<ExampleSummary[] | null>(null)
  const [sel, setSel] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    api.examples().then((l) => { setList(l); setSel(l[0]?.id ?? null) }).catch((e) => setErr((e as Error).message))
  }, [])
  const cur = list?.find((e) => e.id === sel)
  const load = async () => {
    if (!cur) return
    setBusy(true)
    setErr(null)
    try {
      await onLoad(cur.id)
    } catch (e) {
      setErr((e as Error).message)
      setBusy(false)
    }
  }
  return (
    <Modal title="Example topologies" onClose={onClose} wide>
      <p className="muted">Ready-made designs with their day-0 configuration. Loading one replaces the current draft; click Apply to run it.</p>
      {err && <div className="banner error">{err}</div>}
      {!list && !err && <div className="muted">Loading…</div>}
      {list && list.length === 0 && <div className="empty">No example topologies found on the server.</div>}
      {list && list.length > 0 && (
        <div className="examples">
          <ul className="example-list" role="listbox" aria-label="Examples">
            {list.map((e) => (
              <li key={e.id}>
                <button className={`example-item ${e.id === sel ? 'sel' : ''}`} role="option" aria-selected={e.id === sel}
                        onClick={() => setSel(e.id)} onDoubleClick={() => { setSel(e.id); void onLoad(e.id) }}>
                  <span className="example-id">{e.id}</span>
                  <span className="example-title">{e.title}</span>
                  <span className="example-counts">
                    <span>{plural(e.counts.sonic, 'switch', 'switches')}</span><span>{plural(e.counts.srx, 'firewall')}</span><span>{plural(e.counts.gpu_node, 'GPU node')}</span>
                    {e.counts.storage_server > 0 && <span>{plural(e.counts.storage_server, 'storage server')}</span>}
                  </span>
                </button>
              </li>
            ))}
          </ul>
          {cur && (
            <div className="example-preview">
              <h3>{cur.title}</h3>
              <pre className="config example-desc">{cur.description}</pre>
              <div className="btn-row end">
                <span className="muted small">{cur.file} · {cur.devices} devices · {cur.links} cables</span>
                <button className="btn" onClick={onClose}>Cancel</button>
                <button className="btn primary" disabled={busy} onClick={load}>Load into draft</button>
              </div>
            </div>
          )}
        </div>
      )}
    </Modal>
  )
}

function plural(n: number, one: string, many = `${one}s`) {
  return `${n} ${n === 1 ? one : many}`
}
