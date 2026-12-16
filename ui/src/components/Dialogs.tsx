import { useEffect, useState, type ReactNode } from 'react'
import { X } from 'lucide-react'
import { api } from '../api'
import type { Catalog, ExampleSummary } from '../types'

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

export interface GenParams {
  name: string
  spines: number
  leaves: number
  gpus_per_leaf: number
  firewalls: number
  border_leaves: number
  internet: boolean
  spine_hwsku: string
  leaf_hwsku: string
  sonic_version: string
  srx_model: string
  junos_version: string
  gpu_model: string
  bmc: string
  gpus_per_node: number | null
  nic_profile: string
  backend_fabric: boolean
  rail_hwsku: string
  roce_qos: boolean
  dual_homed: boolean
  bgp_evpn: boolean
}

export function GeneratorDialog({ catalog, onClose, onGenerate }: {
  catalog: Catalog
  onClose: () => void
  onGenerate: (p: GenParams) => Promise<void>
}) {
  const [p, setP] = useState<GenParams>({
    name: 'gpu-pod', spines: 2, leaves: 4, gpus_per_leaf: 4, firewalls: 1, border_leaves: 1, internet: true,
    spine_hwsku: 'Accton-AS9726-32D', leaf_hwsku: 'Accton-AS9726-32D', sonic_version: '202405',
    srx_model: 'SRX4600', junos_version: '23.4R1.10', gpu_model: 'H100', gpus_per_node: null, bmc: 'idrac',
    nic_profile: 'frontend-only', backend_fabric: false, rail_hwsku: 'Mellanox-SN5600-O64',
    roce_qos: false, dual_homed: false, bgp_evpn: false,
  })
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const n = (k: keyof GenParams) => (e: React.ChangeEvent<HTMLInputElement>) => setP({ ...p, [k]: Number(e.target.value) })
  const s = (k: keyof GenParams) => (e: React.ChangeEvent<HTMLSelectElement | HTMLInputElement>) => setP({ ...p, [k]: e.target.value })
  const t = catalog.types
  const perNode = p.gpus_per_node ?? t.gpu_node.gpu_models[p.gpu_model]?.per_node ?? 8
  const profile = t.gpu_node.nic_profiles[p.nic_profile]?.nics ?? []
  const rails = p.backend_fabric ? profile.filter((x) => x.role === 'backend').length : 0
  const nodes = (p.dual_homed ? Math.floor(p.leaves / 2) : p.leaves) * p.gpus_per_leaf
  const railGroups = rails ? Math.ceil(nodes / (t.sonic.hwskus[p.rail_hwsku]?.ports ?? 64)) : 0
  const total = p.spines + p.leaves + p.firewalls + rails * railGroups

  const submit = async () => {
    setBusy(true)
    setErr(null)
    try {
      await onGenerate(p)
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title="Generate leaf/spine pod" onClose={onClose}>
      <p className="muted">This replaces the current draft. Nothing changes in the simulator until you click Apply.</p>
      <div className="gen-grid">
        <label className="field"><span className="field-label">Name</span><input value={p.name} onChange={s('name')} /></label>
        <label className="field"><span className="field-label">Spines</span><input type="number" min={0} value={p.spines} onChange={n('spines')} /></label>
        <label className="field"><span className="field-label">Leaves</span><input type="number" min={1} value={p.leaves} onChange={n('leaves')} /></label>
        <label className="field"><span className="field-label">GPU nodes per leaf</span><input type="number" min={0} value={p.gpus_per_leaf} onChange={n('gpus_per_leaf')} /></label>
        <label className="field"><span className="field-label">Firewalls</span><input type="number" min={0} value={p.firewalls} onChange={n('firewalls')} /></label>
        <label className="field"><span className="field-label">Border leaves</span><input type="number" min={0} value={p.border_leaves} onChange={n('border_leaves')} /></label>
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
        <label className="field"><span className="field-label">GPU model</span>
          <select value={p.gpu_model} onChange={s('gpu_model')}>{Object.keys(t.gpu_node.gpu_models).map((k) => <option key={k}>{k}</option>)}</select></label>
        <label className="field"><span className="field-label">GPUs per node</span>
          <input type="number" min={0} value={p.gpus_per_node ?? ''} placeholder={String(t.gpu_node.gpu_models[p.gpu_model]?.per_node ?? 8)}
                 onChange={(e) => setP({ ...p, gpus_per_node: e.target.value === '' ? null : Number(e.target.value) })} /></label>
        <label className="field"><span className="field-label">BMC type</span>
          <select value={p.bmc} onChange={s('bmc')}>
            {Object.entries(t.gpu_node.bmc_types).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
          </select></label>
        <label className="field span2"><span className="field-label">NIC layout per node</span>
          <select value={p.nic_profile} onChange={s('nic_profile')}>
            {Object.entries(t.gpu_node.nic_profiles).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
          </select></label>
        <label className="field check"><input type="checkbox" checked={p.backend_fabric} disabled={!profile.some((x) => x.role === 'backend')}
               onChange={(e) => setP({ ...p, backend_fabric: e.target.checked })} /> Rail-optimised backend fabric</label>
        <label className="field check"><input type="checkbox" checked={p.bgp_evpn} disabled={p.spines === 0}
               onChange={(e) => setP({ ...p, bgp_evpn: e.target.checked })} /> BGP/EVPN control plane (eBGP unnumbered + EVPN)</label>
        <label className="field check"><input type="checkbox" checked={p.dual_homed}
               onChange={(e) => setP({ ...p, dual_homed: e.target.checked })} /> Dual-homed nodes (MCLAG leaf pairs)</label>
        {p.backend_fabric && (
          <label className="field check"><input type="checkbox" checked={p.roce_qos}
                 onChange={(e) => setP({ ...p, roce_qos: e.target.checked })} /> Pre-load lossless RoCE QoS</label>
        )}
        {p.backend_fabric && (
          <label className="field"><span className="field-label">Rail switch SKU</span>
            <select value={p.rail_hwsku} onChange={s('rail_hwsku')}>{Object.keys(t.sonic.hwskus).map((k) => <option key={k}>{k}</option>)}</select></label>
        )}
        <label className="field check"><input type="checkbox" checked={p.internet} onChange={(e) => setP({ ...p, internet: e.target.checked })} /> Internet host behind each firewall</label>
      </div>
      <div className="gen-summary">
        <b>{total}</b> network devices · <b>{nodes}</b> GPU nodes · <b>{nodes * perNode}</b> GPUs ·{' '}
        <b>{p.leaves * p.spines + nodes * (p.dual_homed ? 2 : 1) + (p.dual_homed ? p.leaves : 0) + nodes * rails + p.firewalls * (p.border_leaves + (p.internet ? 1 : 0))}</b> cables
        {p.dual_homed && p.leaves % 2 === 1 && <> · <span style={{ color: 'var(--error)' }}>dual-homing needs an even number of leaves</span></>}
        {rails > 0 && <> · <b>{rails * railGroups}</b> rail switches</>}
      </div>
      {err && <div className="banner error">{err}</div>}
      <div className="btn-row end">
        <button className="btn" onClick={onClose}>Cancel</button>
        <button className="btn primary" disabled={busy} onClick={submit}>Generate draft</button>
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
