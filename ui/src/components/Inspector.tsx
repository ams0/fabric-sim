import { useState, type ReactNode } from 'react'
import type { Catalog, DeviceSpec, DeviceStatus, LinkStatus, NicSpec, TopologySpec } from '../types'
import { DeviceIcon } from './DeviceNode'
import { freePorts, interfacesFor, linkEnds, nicName, splitEnd, TYPE_LABEL } from '../topology'

function Field({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  )
}

function Select({ value, options, onChange }: { value: string; options: string[]; onChange: (v: string) => void }) {
  const opts = options.includes(value) || !value ? options : [value, ...options]
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)}>
      {opts.map((o) => (
        <option key={o} value={o}>
          {o}
        </option>
      ))}
    </select>
  )
}

function Text({ value, onChange, placeholder, type = 'text' }: {
  value: string | number | undefined | null
  onChange: (v: string) => void
  placeholder?: string
  type?: string
}) {
  return <input type={type} value={value ?? ''} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} />
}

const num = (v: string) => (v === '' ? undefined : Number(v))

interface DeviceProps {
  device: DeviceSpec
  draft: TopologySpec
  catalog: Catalog | null
  live?: DeviceStatus
  onChange: (d: DeviceSpec) => void
  onRename: (name: string) => void
  onDelete: () => void
  onPower: (action: 'on' | 'off' | 'cycle') => void
  onShowConfig: () => void
  onSelectLink: (i: number) => void
}

export function DeviceInspector(p: DeviceProps) {
  const { device: d, draft, catalog, live, onChange } = p
  const [nameDraft, setNameDraft] = useState(d.name)
  const [nameFor, setNameFor] = useState(d.name)
  if (nameFor !== d.name) {
    setNameFor(d.name)
    setNameDraft(d.name)
  }
  const set = (patch: Partial<DeviceSpec>) => onChange({ ...d, ...patch })
  const cat = catalog?.types
  const commitName = () => {
    const n = nameDraft.trim()
    if (n && n !== d.name && /^[A-Za-z0-9_.-]+$/.test(n) && !draft.devices.some((x) => x.name === n)) p.onRename(n)
    else setNameDraft(d.name)
  }

  const cabled = draft.links
    .map((l, i) => ({ ends: linkEnds(l), i }))
    .flatMap(({ ends, i }) => {
      const out: { port: string; peer: string; i: number }[] = []
      const [a, b] = ends
      if (splitEnd(a)[0] === d.name) out.push({ port: splitEnd(a)[1], peer: b, i })
      if (splitEnd(b)[0] === d.name) out.push({ port: splitEnd(b)[1], peer: a, i })
      return out
    })
  const ifaces = interfacesFor(d, catalog)
  const operOf = (port: string) => live?.interfaces.find((x) => x.name === port)?.oper_up
  const host = window.location.hostname || '127.0.0.1'

  return (
    <div className="inspector">
      <div className="insp-head">
        <span className={`insp-icon t-${d.type}`}>
          <DeviceIcon type={d.type} size={20} />
        </span>
        <div>
          <h2>{d.name}</h2>
          <div className="muted">{TYPE_LABEL[d.type]}</div>
        </div>
      </div>

      <section>
        <h3>Identity</h3>
        <Field label="Name" hint="Renaming updates its cables">
          <input value={nameDraft} onChange={(e) => setNameDraft(e.target.value)} onBlur={commitName}
                 onKeyDown={(e) => e.key === 'Enter' && commitName()} />
        </Field>
        <div className="row2">
          <Field label="API port" hint={d.type === 'host' ? 'Optional' : 'Own HTTP listener'}>
            <Text type="number" value={d.port} onChange={(v) => set({ port: num(v) ?? null })} placeholder="none" />
          </Field>
          <Field label="Mgmt IP">
            <Text value={d.mgmt_ip} onChange={(v) => set({ mgmt_ip: v || undefined })} placeholder="192.168.0.x" />
          </Field>
        </div>
      </section>

      {d.type === 'sonic' && cat && (
        <section>
          <h3>Switch</h3>
          <Field label="Role">
            <Select value={d.role ?? 'LeafRouter'} options={cat.sonic.roles} onChange={(v) => set({ role: v })} />
          </Field>
          <Field label="Hardware SKU"
                 hint={`${cat.sonic.hwskus[d.hwsku ?? '']?.ports ?? '?'} ports × ${(cat.sonic.hwskus[d.hwsku ?? '']?.speed ?? 0) / 1000}G`}>
            <Select value={d.hwsku ?? 'Accton-AS9726-32D'} options={Object.keys(cat.sonic.hwskus)}
                    onChange={(v) => set({ hwsku: v })} />
          </Field>
          <Field label="SONiC version">
            <Select value={d.version ?? '202405'} options={cat.sonic.versions} onChange={(v) => set({ version: v })} />
          </Field>
          <div className="row2">
            <Field label="BGP ASN">
              <Text type="number" value={d.asn} onChange={(v) => set({ asn: num(v) })} />
            </Field>
            <Field label="Loopback / VTEP">
              <Text value={d.loopback} onChange={(v) => set({ loopback: v || undefined })} placeholder="10.0.0.x/32" />
            </Field>
          </div>
        </section>
      )}

      {d.type === 'srx' && cat && (
        <section>
          <h3>Firewall</h3>
          <Field label="Model" hint="Changing model resets the interface list">
            <Select value={d.model ?? 'SRX4600'} options={Object.keys(cat.srx.models)}
                    onChange={(v) => set({ model: v, interfaces: [...cat.srx.models[v]] })} />
          </Field>
          <Field label="Junos version">
            <Select value={d.version ?? '23.4R1.10'} options={cat.srx.versions} onChange={(v) => set({ version: v })} />
          </Field>
        </section>
      )}

      {d.type === 'gpu_node' && cat && (
        <section>
          <h3>GPU server</h3>
          <div className="row2">
            <Field label="GPU model">
              <Select value={d.gpu_model ?? 'H100'} options={cat.gpu_node.gpu_models} onChange={(v) => set({ gpu_model: v })} />
            </Field>
            <Field label="GPUs">
              <Text type="number" value={d.gpus ?? 8} onChange={(v) => set({ gpus: num(v) })} />
            </Field>
          </div>
          <Field label="Server model">
            <Select value={String(d.model ?? cat.gpu_node.server_models[0])} options={cat.gpu_node.server_models}
                    onChange={(v) => set({ model: v })} />
          </Field>
          <div className="row2">
            <Field label="OS image">
              <Select value={d.os ?? 'ubuntu-22.04'} options={cat.gpu_node.os_images} onChange={(v) => set({ os: v })} />
            </Field>
            <Field label="BMC firmware">
              <Select value={d.bmc_firmware ?? '1.02.10'} options={cat.gpu_node.bmc_firmware}
                      onChange={(v) => set({ bmc_firmware: v })} />
            </Field>
          </div>
          <Field label="Initial power">
            <Select value={d.power ?? 'on'} options={['on', 'off']} onChange={(v) => set({ power: v })} />
          </Field>
          <Field label="NICs" hint="Comma separated, e.g. eth0, ens1f0np0">
            <Text value={(d.nics ?? ['eth0']).map(nicName).join(', ')}
                  onChange={(v) => set({ nics: v.split(',').map((s) => s.trim()).filter(Boolean) })} />
          </Field>
        </section>
      )}

      {d.type === 'host' && (
        <section>
          <h3>Interfaces</h3>
          {(d.nics ?? []).map((n, i) => {
            const nic: NicSpec = typeof n === 'string' ? { name: n } : n
            const upd = (patch: Partial<NicSpec>) =>
              set({ nics: (d.nics ?? []).map((x, j) => (j === i ? { ...nic, ...patch } : x)) })
            return (
              <div key={i} className="nic-row">
                <Text value={nic.name} onChange={(v) => upd({ name: v })} placeholder="eth0" />
                <Text value={nic.address} onChange={(v) => upd({ address: v || null })} placeholder="203.0.113.10/24" />
                <Text value={nic.gateway} onChange={(v) => upd({ gateway: v || null })} placeholder="gateway" />
                <button className="icon-btn" title="Remove NIC"
                        onClick={() => set({ nics: (d.nics ?? []).filter((_, j) => j !== i) })}>×</button>
              </div>
            )
          })}
          <button className="btn small" onClick={() => set({ nics: [...(d.nics ?? []), { name: `eth${(d.nics ?? []).length}` }] })}>
            Add NIC
          </button>
        </section>
      )}

      <section>
        <h3>Credentials</h3>
        <div className="row2">
          <Field label="Username">
            <Text value={d.auth?.username} placeholder={live?.credentials?.username ?? 'default'}
                  onChange={(v) => set({ auth: { ...d.auth, username: v || undefined } })} />
          </Field>
          <Field label="Password">
            <Text value={d.auth?.password} placeholder={live?.credentials?.password ?? 'default'}
                  onChange={(v) => set({ auth: { ...d.auth, password: v || undefined } })} />
          </Field>
        </div>
      </section>

      <section>
        <h3>
          Cables <span className="muted">({cabled.length} of {ifaces.length} interfaces)</span>
        </h3>
        {cabled.length === 0 && <p className="muted">Drag from this device's handle to another device to add a cable.</p>}
        <ul className="port-list">
          {cabled.map((c) => (
            <li key={`${c.i}-${c.port}`} onClick={() => p.onSelectLink(c.i)}>
              <span className={`dot ${operOf(c.port) === undefined ? 'pending' : operOf(c.port) ? 'ok' : 'error'}`} />
              <code>{c.port}</code>
              <span className="arrow">→</span>
              <code>{c.peer}</code>
            </li>
          ))}
        </ul>
      </section>

      {live && (
        <section className="live">
          <h3>Running device</h3>
          <dl>
            <dt>Own endpoint</dt>
            <dd>
              {live.listening_port ? (
                <code>http://{host}:{live.listening_port}</code>
              ) : (
                <span className="muted">{live.listen_error ?? 'none'}</span>
              )}
            </dd>
            <dt>Mounted</dt>
            <dd>
              <a href={`/devices/${d.name}/docs`} target="_blank" rel="noreferrer">/devices/{d.name}/docs</a>
            </dd>
            {live.credentials && (
              <>
                <dt>Login</dt>
                <dd>
                  <code>{live.credentials.username}</code> / <code>{live.credentials.password}</code>
                </dd>
              </>
            )}
            {live.power_state && (
              <>
                <dt>Power / OS</dt>
                <dd>{live.power_state} · {live.os} ({live.os_state})</dd>
              </>
            )}
          </dl>
          <div className="btn-row">
            {d.type === 'gpu_node' && (
              <>
                <button className="btn small" onClick={() => p.onPower('on')}>Power on</button>
                <button className="btn small" onClick={() => p.onPower('off')}>Power off</button>
                <button className="btn small" onClick={() => p.onPower('cycle')}>Cycle</button>
              </>
            )}
            <button className="btn small" onClick={p.onShowConfig}>Show config</button>
          </div>
        </section>
      )}

      <section>
        <button className="btn danger" onClick={p.onDelete}>Delete device</button>
      </section>
    </div>
  )
}

interface LinkProps {
  index: number
  draft: TopologySpec
  catalog: Catalog | null
  live?: LinkStatus
  invalid: boolean
  onChange: (ends: [string, string]) => void
  onDelete: () => void
  onToggle: (up: boolean) => void
}

export function LinkInspector(p: LinkProps) {
  const { index, draft, catalog, live } = p
  const ends = linkEnds(draft.links[index])
  const parts = ends.map(splitEnd)
  const devices = parts.map(([dn]) => draft.devices.find((x) => x.name === dn))

  const portOptions = (side: 0 | 1) => {
    const d = devices[side]
    if (!d) return [parts[side][1]]
    return [parts[side][1], ...freePorts(draft, d, catalog, index).filter((x) => x !== parts[side][1])]
  }
  const setPort = (side: 0 | 1, port: string) => {
    const next = [...ends] as [string, string]
    next[side] = `${parts[side][0]}:${port}`
    p.onChange(next)
  }

  return (
    <div className="inspector">
      <div className="insp-head">
        <span className="insp-icon t-link">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden>
            <path d="M9 15 15 9M7.5 11.5 5 14a3.5 3.5 0 0 0 5 5l2.5-2.5M16.5 12.5 19 10a3.5 3.5 0 0 0-5-5l-2.5 2.5" />
          </svg>
        </span>
        <div>
          <h2>Cable</h2>
          <div className="muted">{live ? `${live.id} · ${live.up ? 'up' : 'down'}` : 'not applied yet'}</div>
        </div>
      </div>
      {p.invalid && <div className="banner error">This cable references a missing or duplicate interface.</div>}
      {[0, 1].map((side) => (
        <section key={side}>
          <h3>End {side === 0 ? 'A' : 'B'}: {parts[side][0]}</h3>
          <Field label="Interface">
            <Select value={parts[side][1]} options={portOptions(side as 0 | 1)} onChange={(v) => setPort(side as 0 | 1, v)} />
          </Field>
        </section>
      ))}
      {live && (
        <section>
          <h3>Failure injection</h3>
          <button className="btn" onClick={() => p.onToggle(!live.up)}>{live.up ? 'Unplug cable (link down)' : 'Plug back in (link up)'}</button>
        </section>
      )}
      <section>
        <button className="btn danger" onClick={p.onDelete}>Delete cable</button>
      </section>
    </div>
  )
}

export function EmptyInspector({ draft, onAdd }: { draft: TopologySpec; onAdd: (t: DeviceSpec['type']) => void }) {
  const count = (t: string) => draft.devices.filter((d) => d.type === t).length
  return (
    <div className="inspector">
      <h2>{draft.name}</h2>
      <div className="stat-grid">
        <div><b>{count('sonic')}</b><span>switches</span></div>
        <div><b>{count('srx')}</b><span>firewalls</span></div>
        <div><b>{count('gpu_node')}</b><span>GPU nodes</span></div>
        <div><b>{draft.links.length}</b><span>cables</span></div>
      </div>
      <section>
        <h3>Add device</h3>
        <div className="palette">
          {(['sonic', 'srx', 'gpu_node', 'host'] as const).map((t) => (
            <button key={t} className={`pal t-${t}`} onClick={() => onAdd(t)}>
              <DeviceIcon type={t} />
              {TYPE_LABEL[t]}
            </button>
          ))}
        </div>
      </section>
      <section className="help">
        <h3>How to edit</h3>
        <ul>
          <li>Drag between two devices' handles to add a cable. It takes the next free interface on each side.</li>
          <li>Click a device or cable to edit it. Press <kbd>Delete</kbd> to remove it.</li>
          <li>Changes stay in a draft until you <b>Apply</b>. Device configuration is kept for devices that still exist.</li>
        </ul>
      </section>
    </div>
  )
}
