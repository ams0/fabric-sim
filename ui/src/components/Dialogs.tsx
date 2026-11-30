import { useState, type ReactNode } from 'react'
import type { Catalog } from '../types'

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  return (
    <div className="modal-backdrop" onMouseDown={onClose}>
      <div className={`modal ${wide ? 'wide' : ''}`} onMouseDown={(e) => e.stopPropagation()} role="dialog" aria-label={title}>
        <div className="modal-head">
          <h2>{title}</h2>
          <button className="icon-btn" onClick={onClose} aria-label="Close">×</button>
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
  gpus_per_node: number
}

export function GeneratorDialog({ catalog, onClose, onGenerate }: {
  catalog: Catalog
  onClose: () => void
  onGenerate: (p: GenParams) => Promise<void>
}) {
  const [p, setP] = useState<GenParams>({
    name: 'gpu-pod', spines: 2, leaves: 4, gpus_per_leaf: 4, firewalls: 1, border_leaves: 1, internet: true,
    spine_hwsku: 'Accton-AS9726-32D', leaf_hwsku: 'Accton-AS9726-32D', sonic_version: '202405',
    srx_model: 'SRX4600', junos_version: '23.4R1.10', gpu_model: 'H100', gpus_per_node: 8,
  })
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const n = (k: keyof GenParams) => (e: React.ChangeEvent<HTMLInputElement>) => setP({ ...p, [k]: Number(e.target.value) })
  const s = (k: keyof GenParams) => (e: React.ChangeEvent<HTMLSelectElement | HTMLInputElement>) => setP({ ...p, [k]: e.target.value })
  const t = catalog.types
  const total = p.spines + p.leaves + p.firewalls
  const nodes = p.leaves * p.gpus_per_leaf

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
          <select value={p.gpu_model} onChange={s('gpu_model')}>{t.gpu_node.gpu_models.map((k) => <option key={k}>{k}</option>)}</select></label>
        <label className="field"><span className="field-label">GPUs per node</span><input type="number" min={0} value={p.gpus_per_node} onChange={n('gpus_per_node')} /></label>
        <label className="field check"><input type="checkbox" checked={p.internet} onChange={(e) => setP({ ...p, internet: e.target.checked })} /> Internet host behind each firewall</label>
      </div>
      <div className="gen-summary">
        <b>{total}</b> network devices · <b>{nodes}</b> GPU nodes · <b>{nodes * p.gpus_per_node}</b> GPUs ·{' '}
        <b>{p.leaves * p.spines + nodes + p.firewalls * (p.border_leaves + (p.internet ? 1 : 0))}</b> cables
      </div>
      {err && <div className="banner error">{err}</div>}
      <div className="btn-row end">
        <button className="btn" onClick={onClose}>Cancel</button>
        <button className="btn primary" disabled={busy} onClick={submit}>Generate draft</button>
      </div>
    </Modal>
  )
}
