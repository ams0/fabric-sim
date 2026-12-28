import { useState, type ReactNode } from 'react'
import { Activity, Cable, Copy, ExternalLink, SquareTerminal, Trash2, X } from 'lucide-react'
import { IS_DEMO } from '../transport'
import type { BmcType, BondSpec, Catalog, DeviceSpec, DeviceStatus, DiskGroup, LinkStatus, NicRole, NicSpec, TopologySpec } from '../types'
import { DeviceIcon } from './DeviceNode'
import {
  capacity, diskCapacityTb, diskCount, freePorts, interfacesFor, isServer, linkEnds, nicSpeedGbps, splitEnd, TYPE_LABEL, withNics,
} from '../topology'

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
  onRoceQos: () => void
  onSelectLink: (i: number) => void
  onClose: () => void
  toast: (msg: string) => void
  onTerminal: () => void
}

type InspTab = 'settings' | 'live' | 'cables'

export function CopyCmd({ cmd, toast }: { cmd: string; toast?: (m: string) => void }) {
  return (
    <div className="copy-cmd">
      <code>{cmd}</code>
      <button className="icon-btn sm" title="Copy" aria-label={`Copy ${cmd}`}
              onClick={() => { void navigator.clipboard?.writeText(cmd); toast?.('Copied to clipboard') }}>
        <Copy size={14} />
      </button>
    </div>
  )
}

export function DeviceInspector(p: DeviceProps) {
  const { device: d, draft, catalog, live, onChange } = p
  const [nameDraft, setNameDraft] = useState(d.name)
  const [nameFor, setNameFor] = useState(d.name)
  if (nameFor !== d.name) {
    setNameFor(d.name)
    setNameDraft(d.name)
  }
  const [tab, setTab] = useState<InspTab>('settings')
  const set = (patch: Partial<DeviceSpec>) => onChange({ ...d, ...patch })
  const cat = catalog?.types
  // factory BMC login of a GPU node (shown even before the topology is applied)
  const factory = isServer(d.type) ? cat?.gpu_node.bmc_types[d.bmc ?? 'openbmc'] : undefined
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
        <div className="insp-title">
          <h2>{d.name}</h2>
          <div className="muted">{TYPE_LABEL[d.type]}{live ? ' · running' : ' · draft'}</div>
        </div>
        {live && (live.listening?.ssh || live.ssh_port) && (
          <button className="btn small" title="Open a terminal on this device" onClick={p.onTerminal}>
            <SquareTerminal size={14} /> Terminal
          </button>
        )}
        <button className="icon-btn" title="Close" aria-label="Close inspector" onClick={p.onClose}><X size={16} /></button>
      </div>
      <div className="seg" role="tablist">
        {([['settings', 'Settings'], ['live', 'Live'], ['cables', `Cables · ${cabled.length}`]] as [InspTab, string][]).map(([k, l]) => (
          <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{l}</button>
        ))}
      </div>

      {tab === 'settings' && (<>
      <section>
        <h3>Identity</h3>
        <Field label="Name" hint="Renaming updates its cables">
          <input value={nameDraft} onChange={(e) => setNameDraft(e.target.value)} onBlur={commitName}
                 onKeyDown={(e) => e.key === 'Enter' && commitName()} />
        </Field>
        <div className="row2">
          <Field label="API port" hint={d.type === 'host' ? 'Optional' : d.type === 'srx' ? 'Junos REST' : d.type === 'sonic' ? 'RESTCONF' : 'Redfish + agent'}>
            <Text type="number" value={d.port} onChange={(v) => set({ port: num(v) ?? null })} placeholder="none" />
          </Field>
          {d.type === 'srx' && (
            <Field label="NETCONF port" hint="NETCONF over SSH (830 on hardware)">
              <Text type="number" value={d.netconf_port} onChange={(v) => set({ netconf_port: num(v) ?? null })} placeholder="none" />
            </Field>
          )}
          {d.type === 'sonic' && (
            <Field label="gNMI port" hint="gRPC, insecure">
              <Text type="number" value={d.gnmi_port} onChange={(v) => set({ gnmi_port: num(v) ?? null })} placeholder="none" />
            </Field>
          )}
        </div>
        <div className="row2">
          <Field label="SSH port" hint={d.type === 'sonic' ? 'SONiC CLI' : d.type === 'srx' ? 'Junos CLI' : 'Linux shell'}>
            <Text type="number" value={d.ssh_port} onChange={(v) => set({ ssh_port: num(v) ?? null })} placeholder="none" />
          </Field>
          <Field label="Mgmt IP" hint="Simulated, not reachable">
            <Text value={d.mgmt_ip} onChange={(v) => set({ mgmt_ip: v || undefined })} placeholder="192.168.0.x" />
          </Field>
        </div>
        {live?.listening?.ssh && (
          <div className="field">
            <span className="field-label">Connect</span>
            <CopyCmd cmd={`ssh -p ${live.listening.ssh} ${live.ssh?.username ?? 'admin'}@${host}`} toast={p.toast} />
            <span className="field-hint">SSH ports are served on the simulator host, not on the mgmt IP</span>
          </div>
        )}
      </section>

      {d.type === 'sonic' && cat && (
        <section>
          <h3>Switch</h3>
          <Field label="Role">
            <Select value={d.role ?? 'LeafRouter'} options={cat.sonic.roles} onChange={(v) => set({ role: v })} />
          </Field>
          <Field label="Hardware SKU"
                 hint={`${cat.sonic.hwskus[d.hwsku ?? 'Accton-AS9726-32D']?.ports ?? '?'} ports × ${(cat.sonic.hwskus[d.hwsku ?? 'Accton-AS9726-32D']?.speed ?? 0) / 1000}G`}>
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

      {d.type === 'gpu_node' && cat && (() => {
        const g = cat.gpu_node
        const info = g.gpu_models[d.gpu_model ?? 'H100']
        const bmc: BmcType = d.bmc ?? 'openbmc'
        const pickModel = (m: string) => {
          const i = g.gpu_models[m]
          // switching GPU model resets platform defaults (count, server, CPU) to the catalog values
          const server = i?.server ?? d.model
          set({ gpu_model: m, nvlink_domain: i?.nvl_rack ? d.nvlink_domain : undefined, gpus: i?.per_node ?? d.gpus,
                model: bmc === 'idrac' && !String(server ?? '').startsWith('PowerEdge') ? 'PowerEdge XE9680' : server,
                cpu_model: undefined, cpu_sockets: undefined, cpu_cores: undefined })
        }
        return (
          <section>
            <h3>GPUs</h3>
            <div className="row2">
              <Field label="GPU model">
                <select value={d.gpu_model ?? 'H100'} onChange={(e) => pickModel(e.target.value)}>
                  {Object.entries(g.gpu_models).map(([k, v]) => (
                    <option key={k} value={k}>{k} · {Math.round(v.memory_mib / 1024)} GB · {v.vendor}</option>
                  ))}
                  {d.gpu_model && !g.gpu_models[d.gpu_model] && <option value={d.gpu_model}>{d.gpu_model} (custom)</option>}
                </select>
              </Field>
              <Field label="GPUs per node">
                <Text type="number" value={d.gpus ?? info?.per_node ?? 8} onChange={(v) => set({ gpus: num(v) })} />
              </Field>
            </div>
            {info && (
              <p className="spec-line">
                {info.name} · {info.arch} · {Math.round(info.memory_mib / 1024)} GB · {info.tdp_w} W ·{' '}
                <b>{((d.gpus ?? info.per_node) * info.memory_mib / 1024 / 1024).toFixed(2)} TB</b> GPU memory per node
              </p>
            )}
            {info?.nvl_rack && (
              <Field label="NVLink domain (NVL72 rack)" hint="Nodes with the same name share a rack: up to 18 nodes. Empty: NVLink stays inside the server.">
                <Text value={d.nvlink_domain} placeholder="none" onChange={(v) => set({ nvlink_domain: v || undefined })} />
              </Field>
            )}
            {info && !info.nvl_rack && (
              <p className="spec-line">{info.nvlink
                ? `NVLink ${info.nvlink.version} between the GPUs of this server. Other servers are reached through its backend NICs.`
                : 'No NVLink. Other servers are reached through its backend NICs.'}</p>
            )}
            <ServerFields device={d} catalog={cat} models={g.server_models} dellModel="PowerEdge XE9680" memoryGib={2048}
                          defaults={{ model: info?.server ?? g.server_models[0], cpu: info?.cpu_model, sockets: info?.cpu_sockets ?? 2, cores: info?.cpu_cores ?? 56 }}
                          set={set} />
            <NetworkFields device={d} catalog={catalog!} onChange={p.onChange} />
          </section>
        )
      })()}

      {d.type === 'storage_server' && cat && (
        <section>
          <DiskEditor device={d} catalog={cat} onChange={(disks) => set({ disks })} />
          <ServerFields device={d} catalog={cat} models={cat.storage_server.server_models} dellModel="PowerEdge R760" memoryGib={512}
                        defaults={{ model: 'PowerEdge R760', cpu: cat.storage_server.cpu_model, sockets: cat.storage_server.cpu_sockets, cores: cat.storage_server.cpu_cores }}
                        set={set} />
          <NetworkFields device={d} catalog={catalog!} onChange={p.onChange} />
          <p className="field-hint">The switch ports need configuration too: a VLAN, and for a bond over two switches an
            MCLAG or an EVPN Ethernet segment.</p>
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
        <h3>{isServer(d.type) ? 'BMC login' : 'Credentials'}</h3>
        <div className="row2">
          <Field label="Username">
            <Text value={d.auth?.username} placeholder={live?.credentials?.username ?? factory?.username ?? 'default'}
                  onChange={(v) => set({ auth: { ...d.auth, username: v || undefined } })} />
          </Field>
          <Field label="Password">
            <Text value={d.auth?.password} placeholder={live?.credentials?.password ?? factory?.password ?? 'default'}
                  onChange={(v) => set({ auth: { ...d.auth, password: v || undefined } })} />
          </Field>
        </div>
        {isServer(d.type) && factory && (
          <p className="field-hint">
            {d.auth?.username || d.auth?.password ? 'Factory login' : 'Login'} for {factory.label}:{' '}
            <code>{factory.username}</code> / <code>{factory.password}</code>. Leave empty to keep it.
          </p>
        )}
      </section>

      </>)}

      {tab === 'cables' && (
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
      )}

      {tab === 'live' && !live && (
        <div className="empty-state">
          <Activity size={22} />
          <p>{draft.devices.some((x) => x.name === d.name) ? 'Apply the topology to see live state, endpoints and LAG status for this device.' : ''}</p>
        </div>
      )}
      {tab === 'live' && live && (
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
            {live.listening?.ssh && (
              <>
                <dt>SSH</dt>
                <dd><CopyCmd cmd={`ssh -p ${live.listening.ssh} ${live.ssh?.username ?? "admin"}@${host}`} toast={p.toast} /></dd>
              </>
            )}
            {live.listening?.netconf && (
              <>
                <dt>NETCONF</dt>
                <dd><code>ssh -p {live.listening.netconf} {live.credentials?.username}@{host} -s netconf</code></dd>
              </>
            )}
            {live.listening?.gnmi && (
              <>
                <dt>gNMI</dt>
                <dd><code>{host}:{live.listening.gnmi}</code> (insecure)</dd>
              </>
            )}
            {!IS_DEMO && (
              <>
                <dt>Mounted</dt>
                <dd>
                  <a href={`/devices/${d.name}/docs`} target="_blank" rel="noreferrer">/devices/{d.name}/docs</a>
                </dd>
              </>
            )}
            {live.credentials && (
              <>
                <dt>{isServer(live.type) ? 'BMC login' : 'Login'}</dt>
                <dd>
                  <code>{live.credentials.username}</code> / <code>{live.credentials.password}</code>
                  {live.bmc_label && <span className="muted"> · {live.bmc_label}</span>}
                </dd>
              </>
            )}
            {isServer(live.type) && !IS_DEMO && (
              <>
                <dt>BMC console</dt>
                <dd>
                  <a href={live.listening_port ? `http://${host}:${live.listening_port}/` : `/devices/${d.name}/`}
                     target="_blank" rel="noreferrer">
                    {live.listening_port ? `http://${host}:${live.listening_port}/` : `/devices/${d.name}/`} <ExternalLink size={12} />
                  </a>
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
            {isServer(d.type) && (
              <>
                <button className="btn small" onClick={() => p.onPower('on')}>Power on</button>
                <button className="btn small" onClick={() => p.onPower('off')}>Power off</button>
                <button className="btn small" onClick={() => p.onPower('cycle')}>Cycle</button>
              </>
            )}
            <button className="btn small" onClick={p.onShowConfig}>Show config</button>
            {d.type === 'sonic' && (
              <button className="btn small" onClick={p.onRoceQos} title="Load the reference lossless RoCE QoS template (PFC 3,4 + ECN) on all cabled ports">
                Apply RoCE QoS template
              </button>
            )}
          </div>
          {(live.lags?.length ?? 0) > 0 && (
            <>
              <h3 style={{ marginTop: 14 }}>{d.type === 'sonic' ? 'PortChannels' : 'Bonds'}</h3>
              <ul className="lag-list">
                {live.lags.map((g) => (
                  <li key={g.name}>
                    <span className={`dot ${g.oper_up ? 'ok' : 'error'}`} /> <b>{g.name}</b>{' '}
                    <span className="muted">{g.mode}{g.mclag_domain ? ` · MCLAG domain ${g.mclag_domain}` : ''}{g.esi ? ` · ESI ${g.esi}` : ''}</span>
                    <div className="members">
                      {Object.entries(g.members).map(([m, st]) => (
                        <span key={m} className={`chip ${st}`}>{m}: {st}</span>
                      ))}
                    </div>
                  </li>
                ))}
              </ul>
            </>
          )}
          {(live.mclag?.length ?? 0) > 0 && (
            <>
              <h3>MCLAG</h3>
              <ul className="lag-list">
                {live.mclag.map((m) => (
                  <li key={m.domain}>
                    <span className={`dot ${m.state === 'up' ? 'ok' : 'error'}`} /> domain <b>{m.domain}</b>{' '}
                    {m.peer ? <>peer <b>{m.peer}</b></> : null} <span className="muted">{m.reason ?? m.state}</span>
                  </li>
                ))}
              </ul>
            </>
          )}
        </section>
      )}

      <div className="insp-foot">
        <button className="btn danger ghost" onClick={p.onDelete}><Trash2 size={15} /> Delete device</button>
      </div>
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
  onClose: () => void
}

/** Chassis, CPU, OS and BMC: the same for every kind of server. */
function ServerFields({ device: d, catalog, models, dellModel, memoryGib, defaults, set }: {
  device: DeviceSpec
  catalog: Catalog['types']
  models: string[]
  dellModel: string // what an iDRAC sits in, if the server isn't a PowerEdge
  memoryGib: number
  defaults: { model: string; cpu?: string; sockets: number; cores: number }
  set: (patch: Partial<DeviceSpec>) => void
}) {
  const g = catalog.gpu_node
  const bmc: BmcType = d.bmc ?? 'openbmc'
  const bmcInfo = g.bmc_types[bmc] ?? g.bmc_types.openbmc
  const pickBmc = (b: BmcType) => {
    // firmware versions differ per BMC type
    const model = b === 'idrac' && !String(d.model ?? defaults.model).startsWith('PowerEdge') ? dellModel : d.model
    set({ bmc: b === 'openbmc' ? undefined : b, bmc_firmware: undefined, model })
  }
  return (
    <>
      <h3>Server</h3>
      <Field label="Server model">
        <Select value={String(d.model ?? defaults.model)} options={models}
                onChange={(v) => set({ model: v })} />
      </Field>
      <Field label="CPU model">
        <Text value={d.cpu_model} placeholder={defaults.cpu} onChange={(v) => set({ cpu_model: v || undefined })} />
      </Field>
      <div className="row3">
        <Field label="Sockets">
          <Text type="number" value={d.cpu_sockets} placeholder={String(defaults.sockets)} onChange={(v) => set({ cpu_sockets: num(v) })} />
        </Field>
        <Field label="Cores/socket">
          <Text type="number" value={d.cpu_cores} placeholder={String(defaults.cores)} onChange={(v) => set({ cpu_cores: num(v) })} />
        </Field>
        <Field label="RAM (GiB)">
          <Text type="number" value={d.memory_gib} placeholder={String(memoryGib)} onChange={(v) => set({ memory_gib: num(v) })} />
        </Field>
      </div>
      <div className="row2">
        <Field label="OS image">
          <Select value={d.os ?? 'ubuntu-22.04'} options={g.os_images} onChange={(v) => set({ os: v })} />
        </Field>
        <Field label="Initial power">
          <Select value={d.power ?? 'on'} options={['on', 'off']} onChange={(v) => set({ power: v })} />
        </Field>
      </div>
      <div className="row2">
        <Field label="BMC type" hint="Redfish layout, factory login and web console">
          <select value={bmc} onChange={(e) => pickBmc(e.target.value as BmcType)}>
            {Object.entries(g.bmc_types).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
          </select>
        </Field>
        <Field label="BMC firmware">
          <Select value={d.bmc_firmware ?? bmcInfo.firmware[0]} options={bmcInfo.firmware}
                  onChange={(v) => set({ bmc_firmware: v })} />
        </Field>
      </div>
    </>
  )
}

function DiskEditor({ device: d, catalog, onChange }: {
  device: DeviceSpec
  catalog: Catalog['types']
  onChange: (disks: DiskGroup[]) => void
}) {
  const models = catalog.storage_server.disk_models
  const groups = d.disks ?? (catalog.storage_server.defaults.disks as DiskGroup[])
  const upd = (i: number, patch: Partial<DiskGroup>) => onChange(groups.map((x, j) => (j === i ? { ...x, ...patch } : x)))
  const first = Object.keys(models)[0]
  return (
    <div className="nic-editor">
      <h3>Disks <span className="muted">({diskCount({ ...d, disks: groups })} · {capacity(diskCapacityTb({ ...d, disks: groups }))} raw)</span></h3>
      <div className="nic-table">
        <div className="nic-tr disk head"><span>Count</span><span>Model</span><span>TB</span><span /></div>
        {groups.map((x, i) => {
          const sizes = models[x.model]?.sizes_tb ?? []
          const size = Number(x.size_tb ?? sizes[0])
          return (
            <div key={i} className="nic-tr disk">
              <input type="number" min={0} max={128} value={x.count} aria-label="Number of disks" onChange={(e) => upd(i, { count: Number(e.target.value) })} />
              <select value={x.model} aria-label="Disk model" onChange={(e) => upd(i, { model: e.target.value, size_tb: models[e.target.value]?.sizes_tb[0], type: undefined })}>
                {Object.entries(models).map(([m, v]) => <option key={m} value={m}>{m} · {v.type === 'nvme' ? 'NVMe' : v.type.toUpperCase()}</option>)}
                {!models[x.model] && <option value={x.model}>{x.model} (custom)</option>}
              </select>
              <select value={size} aria-label="Disk size in TB" onChange={(e) => upd(i, { size_tb: Number(e.target.value) })}>
                {(sizes.includes(size) ? sizes : [size, ...sizes]).map((v) => <option key={v} value={v}>{v}</option>)}
              </select>
              <button className="icon-btn" title="Remove disks" aria-label="Remove disks" onClick={() => onChange(groups.filter((_, j) => j !== i))}>×</button>
            </div>
          )
        })}
      </div>
      <div className="btn-row">
        <button className="btn small" onClick={() => onChange([...groups, { count: 4, model: first, size_tb: models[first].sizes_tb[0] }])}>+ Disks</button>
      </div>
    </div>
  )
}

const BOND_MODES: [string, string][] = [['802.3ad', 'LACP (802.3ad)'], ['active-backup', 'Active-backup'], ['balance-xor', 'Static (balance-xor)']]

/** NICs, bonds, and the addresses of both. */
function NetworkFields({ device: d, catalog, onChange }: { device: DeviceSpec; catalog: Catalog; onChange: (d: DeviceSpec) => void }) {
  const nics: NicSpec[] = (d.nics?.length ? d.nics : interfacesFor(d, catalog)).map((n) => (typeof n === 'string' ? { name: n } : n))
  const bonds = d.bonds ?? []
  const bonded = new Set(bonds.flatMap((b) => b.members))
  const free = nics.filter((n) => !bonded.has(n.name))
  const setBonds = (next: BondSpec[]) => onChange({ ...d, bonds: next })
  const updBond = (i: number, patch: Partial<BondSpec>) => setBonds(bonds.map((b, j) => (j === i ? { ...b, ...patch } : b)))
  const updNic = (name: string, patch: Partial<NicSpec>) =>
    onChange({ ...d, nic_profile: undefined, nics: nics.map((n) => (n.name === name ? { ...n, ...patch } : n)) })
  const addBond = () => {
    let i = 0
    while (bonds.some((b) => b.name === `bond${i}`)) i++
    const members = free.filter((n) => (n.role ?? 'frontend') === (free[0].role ?? 'frontend')).slice(0, 2).map((n) => n.name)
    // the bond takes over the addresses of its NICs
    onChange({ ...d, nic_profile: undefined, nics: nics.map((n) => (members.includes(n.name) ? { ...n, address: null, gateway: null } : n)),
      bonds: [...bonds, { name: `bond${i}`, mode: '802.3ad', members }] })
  }
  const address = (name: string, x: { address?: string | null; gateway?: string | null }, upd: (patch: { address?: string | null; gateway?: string | null }) => void) => (
    <div key={name} className="nic-tr addr">
      <span className="mono">{name}</span>
      <Text value={x.address} placeholder="10.0.0.11/24" onChange={(v) => upd({ address: v || null })} />
      <Text value={x.gateway} placeholder="gateway" onChange={(v) => upd({ gateway: v || null })} />
    </div>
  )
  return (
    <>
      <NicEditor device={d} catalog={catalog} onChange={(next) => onChange(withNics(d, next, nics.map((n) => n.name)))} />
      <h3>Bonds</h3>
      {bonds.map((b, i) => (
        <div key={i} className="bond-row">
          <b className="mono">{b.name}</b>
          <select value={b.mode ?? '802.3ad'} aria-label={`Mode of ${b.name}`} onChange={(e) => updBond(i, { mode: e.target.value })}>
            {BOND_MODES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
          <button className="icon-btn" title={`Remove ${b.name}`} aria-label={`Remove ${b.name}`} onClick={() => setBonds(bonds.filter((_, j) => j !== i))}>×</button>
          <div className="bond-members">
            {nics.filter((n) => b.members.includes(n.name) || !bonded.has(n.name)).map((n) => (
              <label key={n.name}>
                <input type="checkbox" checked={b.members.includes(n.name)} disabled={b.members.length === 1 && b.members.includes(n.name)}
                       onChange={(e) => updBond(i, { members: e.target.checked ? [...b.members, n.name] : b.members.filter((m) => m !== n.name) })} /> {n.name}
              </label>
            ))}
          </div>
        </div>
      ))}
      {free.length > 1 && <div className="btn-row"><button className="btn small" onClick={addBond}>+ Bond</button></div>}
      <h3>IP addresses</h3>
      <div className="nic-table">
        {bonds.map((b, i) => address(b.name, b, (patch) => updBond(i, patch)))}
        {free.map((n) => address(n.name, n, (patch) => updNic(n.name, patch)))}
      </div>
    </>
  )
}

function NicEditor({ device: d, catalog, onChange }: {
  device: DeviceSpec
  catalog: Catalog
  onChange: (nics: NicSpec[]) => void
}) {
  const g = catalog.types.gpu_node
  const current: NicSpec[] = (d.nics?.length ? d.nics : d.nic_profile ? g.nic_profiles[d.nic_profile]?.nics ?? [] : ['eth0'])
    .map((n) => (typeof n === 'string' ? { name: n, role: 'frontend' as NicRole } : n))
  const upd = (i: number, patch: Partial<NicSpec>) => onChange(current.map((n, j) => (j === i ? { ...n, ...patch } : n)))
  const nextName = (role: NicRole) => {
    const prefix = { frontend: 'eth', backend: 'rdma', storage: 'stor', management: 'mgmt' }[role]
    const names = new Set(current.map((n) => n.name))
    let i = 0
    while (names.has(`${prefix}${i}`)) i++
    return `${prefix}${i}`
  }
  const total = current.reduce((acc, n) => acc + (nicSpeedGbps(n, catalog) ?? 0), 0)
  return (
    <div className="nic-editor">
      <div className="nic-head">
        <h3>NICs <span className="muted">({current.length} · {total >= 1000 ? `${(total / 1000).toFixed(1)} Tb/s` : `${total} Gb/s`})</span></h3>
        <select className="preset" value="" onChange={(e) => e.target.value && onChange(structuredClone(g.nic_profiles[e.target.value].nics))}>
          <option value="">Apply preset…</option>
          {Object.entries(g.nic_profiles).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
        </select>
      </div>
      <div className="nic-table">
        <div className="nic-tr head"><span>Name</span><span>Role</span><span>Model</span><span>Gb/s</span><span /></div>
        {current.map((n, i) => {
          const speeds = (n.model && g.nic_models[n.model]) || [800, 400, 200, 100, 50, 25, 10]
          const sp = nicSpeedGbps(n, catalog) ?? speeds[0]
          return (
            <div key={i} className="nic-tr">
              <input value={n.name} aria-label="NIC name" onChange={(e) => upd(i, { name: e.target.value.trim() })} />
              <select value={n.role ?? 'frontend'} aria-label="NIC role" onChange={(e) => upd(i, { role: e.target.value as NicRole })}>
                {g.nic_roles.map((r) => <option key={r}>{r}</option>)}
              </select>
              <select value={n.model ?? ''} aria-label="NIC model"
                      onChange={(e) => upd(i, { model: e.target.value || null, speed_gbps: g.nic_models[e.target.value]?.[0] ?? n.speed_gbps, speed_mbps: undefined })}>
                <option value="">generic</option>
                {Object.keys(g.nic_models).map((m) => <option key={m}>{m}</option>)}
              </select>
              <select value={sp} aria-label="NIC speed" onChange={(e) => upd(i, { speed_gbps: Number(e.target.value), speed_mbps: undefined })}>
                {(speeds.includes(sp) ? speeds : [sp, ...speeds]).map((x) => <option key={x} value={x}>{x}</option>)}
              </select>
              <button className="icon-btn" title="Remove NIC" disabled={current.length <= 1}
                      onClick={() => onChange(current.filter((_, j) => j !== i))}>×</button>
            </div>
          )
        })}
      </div>
      <div className="btn-row">
        <button className="btn small" onClick={() => onChange([...current, { name: nextName('backend'), role: 'backend', model: 'ConnectX-7', speed_gbps: 400 }])}>+ Backend NIC</button>
        <button className="btn small" onClick={() => onChange([...current, { name: nextName('frontend'), role: 'frontend', model: 'BlueField-3 B3220', speed_gbps: 200 }])}>+ Frontend</button>
        <button className="btn small" onClick={() => onChange([...current, { name: nextName('storage'), role: 'storage', model: 'BlueField-3 B3220', speed_gbps: 200 }])}>+ Storage</button>
      </div>
      <p className="field-hint">Renaming a NIC moves its cable. Removing one leaves the cable flagged as invalid.</p>
    </div>
  )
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
        <span className="insp-icon t-link"><Cable size={20} /></span>
        <div className="insp-title">
          <h2>Cable</h2>
          <div className="muted">{live ? `${live.id} · ${live.up ? 'up' : 'down'}` : 'not applied yet'}</div>
        </div>
        <button className="icon-btn" title="Close" aria-label="Close inspector" onClick={p.onClose}><X size={16} /></button>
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
      <div className="insp-foot">
        <button className="btn danger ghost" onClick={p.onDelete}><Trash2 size={15} /> Delete cable</button>
      </div>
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
          {(['sonic', 'srx', 'gpu_node', 'storage_server', 'host'] as const).map((t) => (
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
