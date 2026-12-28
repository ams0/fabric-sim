import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ReactFlowProvider } from '@xyflow/react'
import { dump as yamlDump, load as yamlLoad } from 'js-yaml'
import { api } from './api'
import { IS_DEMO } from './transport'
import type { Catalog, DeviceSpec, SimStatus, Selection, TopologySpec } from './types'
import { TopologyCanvas } from './components/TopologyCanvas'
import { DeviceInspector, EmptyInspector, LinkInspector } from './components/Inspector'
import { ExamplesDialog, GeneratorDialog, Modal } from './components/Dialogs'
import { ReachabilityView } from './components/ReachabilityView'
import { DevicesView } from './components/DevicesView'
import { RoutingView } from './components/RoutingView'
import type { TermSession } from './components/Terminal'
import { markOnboardingDone, onboardingDone, Tour, TOUR_STEPS, Welcome } from './components/Tour'
import { ThemeSwitcher, useTheme } from './theme'

// xterm.js is ~300 kB: load the terminal dock only when the first terminal is opened.
const DocsView = lazy(() => import('./components/DocsView').then((m) => ({ default: m.DocsView })))
const TerminalDock = lazy(() => import('./components/Terminal').then((m) => ({ default: m.TerminalDock })))
import {
  BookOpen, Braces, CircleCheck, Compass, GitFork, CircleDot, Cpu, Download, Globe, LayoutGrid, Network, Redo2, Rocket, RotateCcw, Route, Server,
  LibraryBig, Palette, Shield, Sparkles, Tags, TriangleAlert, Undo2, Upload, HardDrive, Tag, Waypoints,
} from 'lucide-react'
import { autoLayout, cablesToFrontend, isServer, invalidLinks, linkEnds, needsLayout, newDevice, nicName, removeDevices, renameDevice, splitEnd } from './topology'

type Tab = 'design' | 'devices' | 'routing' | 'reach' | 'docs'

// URL hash <-> page, so pages (and doc sections) can be bookmarked: #/topology, #/docs/routing/ecmp
const TAB_HASH: Record<Tab, string> = { design: 'topology', devices: 'devices', routing: 'routing', reach: 'reachability', docs: 'docs' }
function parseHash(): { tab: Tab; doc: string; anchor?: string } {
  const [seg, doc, anchor] = window.location.hash.replace(/^#\/?/, '').split('/')
  const tab = (Object.keys(TAB_HASH) as Tab[]).find((t) => TAB_HASH[t] === seg) ?? 'design'
  return { tab, doc: doc || 'index', anchor: anchor || undefined }
}
type Toast = { id: number; kind: 'ok' | 'error'; msg: string }

/** Structural form of a spec (ignores canvas positions) used for dirty checks. */
function structural(s: TopologySpec | null): string {
  if (!s) return ''
  return JSON.stringify({
    name: s.name,
    devices: s.devices.map(({ ui: _ui, ...rest }) => rest),
    links: s.links.map(linkEnds),
    defaults: s.defaults ?? null,
  })
}

export default function App() {
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [applied, setApplied] = useState<TopologySpec | null>(null)
  const [draft, setDraftRaw] = useState<TopologySpec | null>(null)
  const [past, setPast] = useState<TopologySpec[]>([])
  const [future, setFuture] = useState<TopologySpec[]>([])
  const [status, setStatus] = useState<SimStatus | null>(null)
  const [selection, setSelection] = useState<Selection>(null)
  const [route, setRoute] = useState(parseHash)
  const tab = route.tab
  const setTab = useCallback((t: Tab) => {
    const h = `#/${TAB_HASH[t]}`
    if (window.location.hash !== h) window.location.hash = h
    else setRoute(parseHash())
  }, [])
  useEffect(() => {
    const onHash = () => setRoute(parseHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  const [showGen, setShowGen] = useState(false)
  const [showPortLabels, setShowPortLabels] = useState(false)
  const [showRoles, setShowRoles] = useState(true) // colour cables and ports by NIC role
  const [preserve, setPreserve] = useState(true)
  const [showExamples, setShowExamples] = useState(false)
  const [busy, setBusy] = useState(false)
  const [configView, setConfigView] = useState<{ name: string; data: Record<string, unknown> } | null>(null)
  const [toasts, setToasts] = useState<Toast[]>([])
  const [showWelcome, setShowWelcome] = useState(() => !onboardingDone())
  const [tourOpen, setTourOpen] = useState(false)
  useEffect(() => { if (tab !== 'design') setTourOpen(false) }, [tab]) // back button / links end the tour
  const [connected, setConnected] = useState(true)
  const theme = useTheme()
  const [fitKey, setFitKey] = useState(0)
  const [terms, setTerms] = useState<TermSession[]>([])
  const [termActive, setTermActive] = useState<string | null>(null)
  const [termMode, setTermMode] = useState<'normal' | 'max' | 'min'>('normal')
  const openTerminal = useCallback((device: string) => {
    setTerms((ts) => {
      const existing = ts.find((t) => t.device === device)
      if (existing) {
        setTermActive(existing.id)
        return ts
      }
      const id = `${device}-${Date.now()}`
      setTermActive(id)
      return [...ts, { id, device, nonce: 0 }]
    })
    setTermMode((m) => (m === 'min' ? 'normal' : m))
  }, [])
  const closeTerminal = useCallback((id: string) => {
    setTerms((ts) => {
      const rest = ts.filter((t) => t.id !== id)
      setTermActive((a) => (a === id ? rest[rest.length - 1]?.id ?? null : a))
      return rest
    })
  }, [])
  const refit = () => setFitKey((k) => k + 1)
  const fileRef = useRef<HTMLInputElement>(null)

  const toast = useCallback((msg: string, kind: Toast['kind'] = 'ok') => {
    const id = Date.now() + Math.random()
    setToasts((t) => [...t, { id, kind, msg }])
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), kind === 'error' ? 7000 : 3500)
  }, [])
  const onError = useCallback((m: string) => toast(m, 'error'), [toast])

  const draftRef = useRef<TopologySpec | null>(null)
  draftRef.current = draft
  const setDraft = useCallback((next: TopologySpec) => {
    const prev = draftRef.current
    if (prev && prev !== next) {
      setPast((p) => [...p.slice(-49), prev])
      setFuture([])
    }
    draftRef.current = next
    setDraftRaw(next)
  }, [])

  const undo = useCallback(() => {
    if (!past.length || !draft) return
    setFuture((f) => [draft, ...f])
    setDraftRaw(past[past.length - 1])
    setPast((p) => p.slice(0, -1))
  }, [past, draft])
  const redo = useCallback(() => {
    if (!future.length || !draft) return
    setPast((p) => [...p, draft])
    setDraftRaw(future[0])
    setFuture((f) => f.slice(1))
  }, [future, draft])

  // initial load
  useEffect(() => {
    ;(async () => {
      try {
        const [cat, spec] = await Promise.all([api.catalog(), api.spec()])
        setCatalog(cat)
        const laid = needsLayout(spec) ? autoLayout(spec) : spec
        setApplied(laid)
        setDraftRaw(laid)
      } catch (e) {
        onError(`Cannot reach simulator: ${(e as Error).message}`)
        setConnected(false)
      }
    })()
  }, [onError])

  const [version, setVersion] = useState<{ version: string; unreleased: boolean } | null>(null)
  useEffect(() => { api.version().then(setVersion).catch(() => { /* the connection card reports it */ }) }, [])

  // live status polling
  useEffect(() => {
    let alive = true
    const tick = async () => {
      try {
        const s = await api.status()
        if (alive) {
          setStatus(s)
          setConnected(true)
        }
      } catch {
        if (alive) setConnected(false)
      }
    }
    void tick()
    const id = setInterval(tick, 2000)
    return () => {
      alive = false
      clearInterval(id)
    }
  }, [])

  const dirty = useMemo(() => structural(draft) !== structural(applied), [draft, applied])
  const invalid = useMemo(() => new Set(draft ? invalidLinks(draft, catalog) : []), [draft, catalog])

  useEffect(() => {
    const h = (e: BeforeUnloadEvent) => {
      if (dirty) e.preventDefault()
    }
    window.addEventListener('beforeunload', h)
    return () => window.removeEventListener('beforeunload', h)
  }, [dirty])

  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement
      if (target.closest('input, select, textarea')) return
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault()
        if (e.shiftKey) redo()
        else undo()
      }
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [undo, redo])

  const applyDraft = async () => {
    if (!draft) return
    if (invalid.size) {
      onError(`${invalid.size} cable(s) reference missing or duplicate interfaces. Fix or delete them first.`)
      return
    }
    setBusy(true)
    try {
      const res = await api.apply(draft, preserve)
      setApplied(draft)
      setStatus(await api.status())
      toast(`Applied topology (generation ${res.generation})`)
    } catch (e) {
      onError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const revert = () => {
    if (applied) {
      setDraft(applied)
      setSelection(null)
    }
  }

  const exportYaml = () => {
    if (!draft) return
    const blob = new Blob([yamlDump(draft, { noRefs: true, lineWidth: 120 })], { type: 'text/yaml' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `${draft.name || 'topology'}.yaml`
    a.click()
    URL.revokeObjectURL(a.href)
  }

  const importYaml = async (file: File) => {
    try {
      const data = yamlLoad(await file.text()) as TopologySpec
      if (!data || !Array.isArray(data.devices)) throw new Error('file has no "devices" list')
      data.links = data.links ?? []
      data.name = data.name ?? file.name.replace(/\.ya?ml$/, '')
      const v = await api.validate(data)
      if (!v.valid) toast(`Imported, but it has errors: ${v.error}`, 'error')
      else toast(`Imported ${data.devices.length} devices. Click Apply to load them into the simulator.`)
      setDraft(needsLayout(data) ? autoLayout(data) : data)
      setSelection(null)
      refit()
    } catch (e) {
      onError(`Import failed: ${(e as Error).message}`)
    }
  }

  const liveMatches = !dirty && !!status
  const liveByName = useMemo(() => new Map((status?.devices ?? []).map((d) => [d.name, d])), [status])

  if (!draft) {
    return (
      <div className="loading">
        <span className="logo-mark big" aria-hidden><Waypoints size={28} /></span>
        <h1>fabric-sim</h1>
        <p>{connected ? 'Loading topology…' : 'Cannot reach the simulator API. Is `fabric-sim serve` running?'}</p>
      </div>
    )
  }

  const selDevice = selection?.kind === 'device' ? draft.devices.find((d) => d.name === selection.name) : undefined
  const selLinkIdx = selection?.kind === 'link' && selection.index < draft.links.length ? selection.index : undefined
  const liveLink = (() => {
    if (selLinkIdx === undefined || !liveMatches) return undefined
    const [a, b] = linkEnds(draft.links[selLinkIdx])
    return status?.links.find((l) => (l.a === a && l.b === b) || (l.a === b && l.b === a))
  })()

  const updateDevice = (name: string, d: DeviceSpec) => {
    const prev = draft.devices.find((x) => x.name === name)
    let links = draft.links
    // a NIC renamed in place (same position) keeps its cable
    const before = (prev?.nics ?? []).map(nicName)
    const after = (d.nics ?? []).map(nicName)
    if (prev && before.length === after.length) {
      const renames = new Map<string, string>(before.map((b, i) => [b, after[i]] as [string, string]).filter(([b, a]) => b !== a))
      if (renames.size) {
        links = links.map((l) =>
          linkEnds(l).map((e) => {
            const [dn, p] = splitEnd(e)
            return dn === name && renames.has(p) ? `${dn}:${renames.get(p)}` : e
          }) as [string, string],
        )
      }
    }
    setDraft({ ...draft, devices: draft.devices.map((x) => (x.name === name ? d : x)), links })
  }

  const addDevice = (t: DeviceSpec['type']) => {
    const d = newDevice(draft, t, catalog)
    const xs = draft.devices.map((x) => x.ui?.x ?? 0)
    d.ui = { x: (xs.length ? Math.max(...xs) : 0) + 220, y: isServer(t) || t === 'host' ? 400 : 220 }
    const cables = t === 'storage_server' ? cablesToFrontend(draft, d, catalog) : []
    setDraft({ ...draft, devices: [...draft.devices, d], links: [...draft.links, ...cables] })
    setSelection({ kind: 'device', name: d.name })
    setTab('design')
  }

  const counts = {
    devices: draft.devices.length,
    cables: draft.links.length,
    gpus: draft.devices.filter((d) => d.type === 'gpu_node').reduce((a, d) => a + Number(d.gpus ?? 8), 0),
  }
  const startTour = () => {
    markOnboardingDone()
    setShowWelcome(false)
    setSelection(null) // the inspector step describes the empty inspector
    setTab('design')
    setTourOpen(true)
  }
  const NAV: [Tab, string, typeof Network][] = [['design', 'Topology', Network], ['devices', 'Devices', Server],
    ['routing', 'Routing', GitFork], ['reach', 'Reachability', Route], ['docs', 'Docs', BookOpen]]

  return (
    <div className="shell">
      <aside className="nav">
        <div className="nav-brand">
          <span className="logo-mark" aria-hidden><Waypoints size={20} /></span>
          <div>
            <div className="brand-name">fabric-sim</div>
            <div className="brand-sub">GPU fabric simulator</div>
          </div>
        </div>
        <nav className="nav-items" data-tour="nav">
          {NAV.map(([k, label, Icon]) => (
            <button key={k} className={`nav-item ${tab === k ? 'active' : ''}`} onClick={() => setTab(k)} data-tour={`nav-${k}`}>
              <Icon size={18} /> <span>{label}</span>
            </button>
          ))}
        </nav>
        <div className="nav-foot">
          <div className={`conn-card ${connected ? 'ok' : 'error'}`}>
            <span className="pulse" />
            <div>
              <div className="conn-title">{connected ? 'Simulator live' : 'Disconnected'}</div>
              <div className="conn-sub">{connected ? `generation ${status?.generation ?? '–'} · ${status?.devices.length ?? 0} devices` : 'is fabric-sim serve running?'}</div>
            </div>
          </div>
          <ThemeSwitcher pref={theme.pref} onChange={theme.setPref} />
          {version && (
            <a className="nav-link version-link" href="#/docs/changelog" title="See what changed in each version">
              <Tag size={15} /> v{version.version}{version.unreleased && '+'} <span>What's new</span>
            </a>
          )}
          {!IS_DEMO && <a className="nav-link" href="/docs" target="_blank" rel="noreferrer" title="Interactive OpenAPI docs of the control API"><Braces size={15} /> OpenAPI</a>}
        </div>
      </aside>

      <main className="main">
        <header className="header">
          <div className="title-block">
            <input className="topo-name" value={draft.name} aria-label="Topology name"
                   onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
            <div className="title-meta">
              <span>{counts.devices} devices</span><span>{counts.cables} cables</span><span>{counts.gpus} GPUs</span>
            </div>
          </div>
          <div className="header-actions">
            <button className="btn ghost" onClick={startTour} data-tour="tour-btn" title="Take the guided tour of the UI">
              <Compass size={15} /> Tour
            </button>
            {dirty
              ? <span className="status-pill warn"><CircleDot size={14} /> Unapplied changes</span>
              : <span className="status-pill ok"><CircleCheck size={14} /> In sync</span>}
            <div className="apply-group" data-tour="apply">
              <label className="switch" title="Keep device configuration (VLANs, firewall config, host IPs) for devices that still exist">
                <input type="checkbox" checked={preserve} onChange={(e) => setPreserve(e.target.checked)} />
                <span className="track"><span className="thumb" /></span> Keep device config
              </label>
              <button className="btn ghost" onClick={revert} disabled={!dirty}><Undo2 size={15} /> Revert</button>
              <button className="btn primary" onClick={applyDraft} disabled={busy || !dirty}>
                <Rocket size={15} /> {busy ? 'Applying…' : 'Apply'}
              </button>
            </div>
          </div>
        </header>

        <div className={`content ${terms.length && termMode === 'max' ? 'hidden' : ''}`}>
        {tab === 'design' && (
          <div className="workspace">
            <div className="canvas" data-tour="canvas">
              <ReactFlowProvider>
                <TopologyCanvas
                  draft={draft} status={status} liveMatches={liveMatches} catalog={catalog} selection={selection}
                  showPortLabels={showPortLabels} showRoles={showRoles} invalid={invalid} onSelect={setSelection} onChange={setDraft} onError={onError}
                  fitKey={fitKey} onOpenTerminal={openTerminal} dark={theme.resolved === 'dark'}
                />
              </ReactFlowProvider>
              <div className="float-toolbar" role="toolbar" aria-label="Topology tools">
                <div className="tb-group" data-tour="templates">
                  <button className="tb-btn accent" data-tip="Generate a leaf/spine pod" onClick={() => setShowGen(true)} disabled={!catalog}>
                    <Sparkles size={17} /><span>Generate</span>
                  </button>
                  <button className="tb-btn" data-tip="Example topologies" onClick={() => setShowExamples(true)}>
                    <LibraryBig size={17} /><span>Examples</span>
                  </button>
                </div>
                <div className="tb-group" data-tour="add-device">
                  <button className="tb-btn" data-tip="Add SONiC switch" onClick={() => addDevice('sonic')}><Network size={17} /></button>
                  <button className="tb-btn" data-tip="Add SRX firewall" onClick={() => addDevice('srx')}><Shield size={17} /></button>
                  <button className="tb-btn" data-tip="Add GPU node" onClick={() => addDevice('gpu_node')}><Cpu size={17} /></button>
                  <button className="tb-btn" data-tip="Add storage server" onClick={() => addDevice('storage_server')}><HardDrive size={17} /></button>
                  <button className="tb-btn" data-tip="Add host" onClick={() => addDevice('host')}><Globe size={17} /></button>
                </div>
                <div className="tb-group">
                  <button className="tb-btn" data-tip="Auto-layout" onClick={() => { setDraft(autoLayout(draft)); refit() }}><LayoutGrid size={17} /></button>
                  <button className="tb-btn" data-tip="Undo (Ctrl+Z)" onClick={undo} disabled={!past.length}><Undo2 size={17} /></button>
                  <button className="tb-btn" data-tip="Redo (Ctrl+Shift+Z)" onClick={redo} disabled={!future.length}><Redo2 size={17} /></button>
                  <button className={`tb-btn ${showPortLabels ? 'on' : ''}`} data-tip="Port labels" aria-pressed={showPortLabels}
                          onClick={() => setShowPortLabels((v) => !v)}><Tags size={17} /></button>
                  <button className={`tb-btn ${showRoles ? 'on' : ''}`} data-tip="Colour by NIC role (frontend, backend, storage)"
                          aria-pressed={showRoles} onClick={() => setShowRoles((v) => !v)}><Palette size={17} /></button>
                </div>
                <div className="tb-group">
                  <button className="tb-btn" data-tip="Import YAML" onClick={() => fileRef.current?.click()}><Upload size={17} /></button>
                  <button className="tb-btn" data-tip="Export YAML" onClick={exportYaml}><Download size={17} /></button>
                  <button className="tb-btn danger" data-tip="Factory reset all device config"
                          onClick={async () => { if (confirm('Reset all device configuration to defaults?')) { await api.reset(); toast('Device state reset') } }}>
                    <RotateCcw size={17} />
                  </button>
                </div>
                <input ref={fileRef} type="file" accept=".yaml,.yml" hidden
                       onChange={(e) => { const f = e.target.files?.[0]; if (f) void importYaml(f); e.target.value = '' }} />
              </div>
              {invalid.size > 0 && (
                <div className="float-banner">
                  <TriangleAlert size={16} />
                  {invalid.size} cable(s) point at interfaces that no longer exist.
                  <button className="btn small" onClick={() => setDraft({ ...draft, links: draft.links.filter((_, i) => !invalid.has(i)) })}>
                    Remove them
                  </button>
                </div>
              )}
              <div className="legend">
                {showRoles ? (<>
                  <span><i className="lg r-frontend" />frontend</span>
                  <span><i className="lg r-backend" />backend</span>
                  <span><i className="lg r-storage" />storage</span>
                  <span><i className="lg r-management" />mgmt</span>
                  <span><i className="lg r-fabric" />fabric</span>
                  <span className="lg-sep" />
                </>) : <span><i className="lg up" />up</span>}
                <span><i className="lg oper-down" />oper down</span>
                <span><i className="lg down" />unplugged</span>
                <span><i className="lg lag" />LAG</span>
                <span><i className="lg lag-standby" />LAG standby</span>
                <span><i className="lg draft" />draft</span>
              </div>
            </div>
            <aside className="side" data-tour="inspector">
              {selDevice ? (
                <DeviceInspector
                  device={selDevice} draft={draft} catalog={catalog}
                  live={liveMatches ? liveByName.get(selDevice.name) : undefined}
                  onChange={(d) => updateDevice(selDevice.name, d)}
                  onRename={(n) => { setDraft(renameDevice(draft, selDevice.name, n)); setSelection({ kind: 'device', name: n }) }}
                  onDelete={() => { setDraft(removeDevices(draft, new Set([selDevice.name]))); setSelection(null) }}
                  onPower={async (a) => { try { await api.power(selDevice.name, a); setStatus(await api.status()) } catch (e) { onError((e as Error).message) } }}
                  onRoceQos={async () => { try { const r = await api.roceQos(selDevice.name); toast(`RoCE QoS template applied to ${r.ports.length} ports on ${selDevice.name}`); setStatus(await api.status()) } catch (e) { onError((e as Error).message) } }}
                  onShowConfig={async () => { try { setConfigView({ name: selDevice.name, data: await api.deviceConfig(selDevice.name) }) } catch (e) { onError((e as Error).message) } }}
                  onSelectLink={(i) => setSelection({ kind: 'link', index: i })}
                  onClose={() => setSelection(null)}
                  toast={toast}
                  onTerminal={() => openTerminal(selDevice.name)}
                />
              ) : selLinkIdx !== undefined ? (
                <LinkInspector
                  index={selLinkIdx} draft={draft} catalog={catalog} live={liveLink} invalid={invalid.has(selLinkIdx)}
                  onChange={(ends) => setDraft({ ...draft, links: draft.links.map((l, i) => (i === selLinkIdx ? ends : l)) })}
                  onDelete={() => { setDraft({ ...draft, links: draft.links.filter((_, i) => i !== selLinkIdx) }); setSelection(null) }}
                  onToggle={async (up) => { if (liveLink) { await api.setLink(liveLink.id, up); setStatus(await api.status()) } }}
                  onClose={() => setSelection(null)}
                />
              ) : (
                <EmptyInspector draft={draft} onAdd={addDevice} />
              )}
            </aside>
          </div>
        )}

        {tab === 'devices' && (
          <DevicesView status={status} toast={toast} onTerminal={openTerminal}
                       onOpen={(n) => { setSelection({ kind: 'device', name: n }); setTab('design') }} />
        )}
        {tab === 'routing' && <RoutingView status={status} onError={onError} />}
        {tab === 'reach' && <ReachabilityView generation={status?.generation ?? 0} onError={onError} />}
        {tab === 'docs' && (
          <Suspense fallback={<div className="docs"><div className="muted docs-loading">Loading documentation…</div></div>}>
            <DocsView slug={route.doc} anchor={route.anchor} onError={onError} />
          </Suspense>
        )}
        </div>
        {terms.length > 0 && (
          <Suspense fallback={<div className="term-dock min"><div className="term-bar"><span className="term-title">Loading terminal…</span></div></div>}>
          <TerminalDock
            sessions={terms} active={termActive} mode={termMode} devices={status?.devices ?? []}
            onActivate={setTermActive} onClose={closeTerminal} onOpen={openTerminal} onMode={setTermMode}
            onReconnect={(id) => setTerms((ts) => ts.map((t) => (t.id === id ? { ...t, nonce: t.nonce + 1 } : t)))}
          />
          </Suspense>
        )}
      </main>

      {showGen && catalog && (
        <GeneratorDialog
          catalog={catalog}
          onClose={() => setShowGen(false)}
          onGenerate={(spec) => {
            setDraft(autoLayout(spec))
            setSelection(null)
            refit()
            setShowGen(false)
            toast(`Generated ${spec.devices.length} devices. Click Apply to load them into the simulator.`)
          }}
        />
      )}
      {showExamples && (
        <ExamplesDialog
          onClose={() => setShowExamples(false)}
          onLoad={async (id) => {
            const ex = await api.example(id)
            const spec = ex.spec
            spec.links = spec.links ?? []
            setDraft(needsLayout(spec) ? autoLayout(spec) : spec)
            setSelection(null)
            refit()
            setShowExamples(false)
            toast(`Loaded "${id}" (${spec.devices.length} devices). Click Apply to run it.`)
          }}
        />
      )}
      {configView && (
        <Modal title={`${configView.name} · running configuration`} onClose={() => setConfigView(null)} wide>
          <pre className="config">
            {configView.data.format === 'junos-set'
              ? String(configView.data.committed)
              : JSON.stringify(configView.data.config_db ?? configView.data.nics, null, 2)}
          </pre>
          {configView.data.format === 'junos-set' && configView.data.candidate !== configView.data.committed && (
            <>
              <h3>Candidate (uncommitted)</h3>
              <pre className="config">{String(configView.data.candidate)}</pre>
            </>
          )}
        </Modal>
      )}
      {showWelcome && (
        <Welcome counts={{ ...counts, name: draft.name }} onTour={startTour}
                 onExplore={() => { markOnboardingDone(); setShowWelcome(false) }} />
      )}
      {tourOpen && <Tour steps={TOUR_STEPS} onClose={() => setTourOpen(false)} />}
      <div className="toasts" role="status">
        {toasts.map((t) => (
          <div key={t.id} className={`toast ${t.kind}`}>
            {t.kind === 'ok' ? <CircleCheck size={16} /> : <TriangleAlert size={16} />}
            <span>{t.msg}</span>
          </div>
        ))}
      </div>
    </div>
  )
}
