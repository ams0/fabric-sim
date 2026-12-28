import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Activity, ArrowLeft, ArrowRight, Compass, Network, Power, ShieldCheck, TerminalSquare, Waypoints, X } from 'lucide-react'

/** First-run onboarding: a welcome dialog, then a spotlight tour over elements marked data-tour="...". */

const KEY = 'fabric-sim-onboarding'

export function onboardingDone(): boolean {
  try {
    return localStorage.getItem(KEY) === 'done'
  } catch {
    return true // storage unavailable (private window, blocked): don't nag on every load
  }
}

export function markOnboardingDone(): void {
  try {
    localStorage.setItem(KEY, 'done')
  } catch { /* ignore */ }
}

export interface TourStep {
  target: string // data-tour value; a missing target shows the step centred
  title: string
  body: string
}

export const TOUR_STEPS: TourStep[] = [
  { target: 'nav', title: 'Pages',
    body: 'Topology, Devices, Routing, Reachability and Docs. Every page has its own address, so you can bookmark it or share a link.' },
  { target: 'canvas', title: 'Topology canvas',
    body: 'Every switch, firewall, GPU node and host, with its cables. Drag devices around, drag from one device to another to cable them, and click one to inspect it. Cable colours show live link state.' },
  { target: 'templates', title: 'Start from a template',
    body: 'Generate builds a leaf/spine GPU pod to your spec. Examples loads ready-made fabrics: EVPN-VXLAN, MCLAG, RoCE backends, firewalls with NAT and more.' },
  { target: 'add-device', title: 'Add devices',
    body: 'Add a SONiC switch, an SRX firewall, a GPU node or a host. Each one gets its real management API, an SSH CLI and a place in the fabric.' },
  { target: 'inspector', title: 'Inspector',
    body: 'Settings and live state of the selected device or cable: ports, APIs and credentials, power, and a terminal. With nothing selected, it lists what the topology contains.' },
  { target: 'apply', title: 'Draft, then Apply',
    body: 'Edits stay a draft until you apply them. "Keep device config" carries VLANs, firewall config and host IPs over to the new topology.' },
  { target: 'nav-devices', title: 'Devices and their APIs',
    body: 'Every device with its endpoints (RESTCONF, gNMI, Junos REST, NETCONF, Redfish), credentials and copy-paste SSH commands. Point your control plane here.' },
  { target: 'nav-reach', title: 'Reachability',
    body: 'A matrix of who can reach whom, and hop-by-hop traces through switches and firewalls that say exactly why a packet was dropped.' },
  { target: 'nav-routing', title: 'Routing',
    body: 'BGP sessions, routing tables per VRF, EVPN routes and ECMP, as each switch sees them.' },
  { target: 'nav-docs', title: 'Documentation',
    body: 'Guides for every device API, how the fabric engine decides, NAT, RoCE and building a GPU-as-a-Service control plane on top.' },
  { target: 'tour-btn', title: "That's the tour",
    body: 'Replay it any time from here. Have fun breaking things: unplug a cable, power off a node or delete a firewall policy, then trace what changed.' },
]

const PAD = 6 // spotlight padding around the target
const GAP = 14 // space between target and popover

type Rect = { top: number; left: number; width: number; height: number }

function targetRect(target: string): Rect | null {
  const el = document.querySelector<HTMLElement>(`[data-tour="${target}"]`)
  if (!el) return null
  const r = el.getBoundingClientRect()
  if (r.width === 0 && r.height === 0) return null // hidden (e.g. collapsed on a narrow screen)
  return { top: r.top - PAD, left: r.left - PAD, width: r.width + 2 * PAD, height: r.height + 2 * PAD }
}

/** Popover position: beside the target where it fits (right, left, below, above), clamped to the viewport. */
function place(rect: Rect | null, pop: { width: number; height: number }): { top: number; left: number } {
  const vw = window.innerWidth
  const vh = window.innerHeight
  const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(v, hi))
  if (!rect) return { top: (vh - pop.height) / 2, left: (vw - pop.width) / 2 }
  const midY = clamp(rect.top + rect.height / 2 - pop.height / 2, 12, vh - pop.height - 12)
  const midX = clamp(rect.left + rect.width / 2 - pop.width / 2, 12, vw - pop.width - 12)
  if (rect.left + rect.width + GAP + pop.width <= vw - 12) return { top: midY, left: rect.left + rect.width + GAP }
  if (rect.left - GAP - pop.width >= 12) return { top: midY, left: rect.left - GAP - pop.width }
  if (rect.top + rect.height + GAP + pop.height <= vh - 12) return { top: rect.top + rect.height + GAP, left: midX }
  if (rect.top - GAP - pop.height >= 12) return { top: rect.top - GAP - pop.height, left: midX }
  // target fills the screen (the canvas on a small window): overlay its lower part
  return { top: clamp(rect.top + rect.height - pop.height - 24, 12, vh - pop.height - 12), left: midX }
}

export function Tour({ steps, onClose }: { steps: TourStep[]; onClose: () => void }) {
  const [i, setI] = useState(0)
  const [rect, setRect] = useState<Rect | null>(null)
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null)
  const popRef = useRef<HTMLDivElement>(null)
  const nextRef = useRef<HTMLButtonElement>(null)
  const step = steps[i]
  const last = i === steps.length - 1

  const measure = useCallback(() => {
    const r = targetRect(step.target)
    setRect(r)
    const pop = popRef.current
    if (pop) setPos(place(r, { width: pop.offsetWidth, height: pop.offsetHeight }))
  }, [step.target])

  useLayoutEffect(() => {
    document.querySelector(`[data-tour="${step.target}"]`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    measure()
    nextRef.current?.focus()
  }, [measure, step.target])

  useEffect(() => {
    // layout can shift under the tour (terminal dock, inspector content, window resize)
    window.addEventListener('resize', measure)
    const id = setInterval(measure, 400)
    return () => {
      window.removeEventListener('resize', measure)
      clearInterval(id)
    }
  }, [measure])

  const go = useCallback((n: number) => {
    if (n >= steps.length) onClose()
    else setI(Math.max(0, n))
  }, [steps.length, onClose])

  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
      else if (e.key === 'ArrowRight') go(i + 1)
      else if (e.key === 'ArrowLeft') go(i - 1)
      else return
      e.preventDefault()
      e.stopPropagation()
    }
    window.addEventListener('keydown', h, true)
    return () => window.removeEventListener('keydown', h, true)
  }, [i, go, onClose])

  return (
    <div className="tour" role="presentation">
      <div className="tour-block" onMouseDown={(e) => e.preventDefault()} />
      {rect
        ? <div className="tour-spot" style={{ top: rect.top, left: rect.left, width: rect.width, height: rect.height }} />
        : <div className="tour-dim" />}
      <div ref={popRef} className="tour-pop" role="dialog" aria-modal="true" aria-labelledby="tour-title" aria-describedby="tour-body"
           style={pos ? { top: pos.top, left: pos.left } : { visibility: 'hidden' }}>
        <div className="tour-step">Step {i + 1} of {steps.length}</div>
        <h3 id="tour-title">{step.title}</h3>
        <p id="tour-body">{step.body}</p>
        <div className="tour-foot">
          <div className="tour-dots" aria-hidden>
            {steps.map((s, n) => <i key={s.target} className={n === i ? 'on' : n < i ? 'done' : ''} />)}
          </div>
          {!last && <button className="btn ghost small" onClick={onClose}>Skip</button>}
          {i > 0 && <button className="btn small" onClick={() => go(i - 1)} aria-label="Back"><ArrowLeft size={14} /></button>}
          <button ref={nextRef} className="btn primary small" onClick={() => go(i + 1)}>
            {last ? 'Finish' : <>Next <ArrowRight size={14} /></>}
          </button>
        </div>
      </div>
    </div>
  )
}

// ---- welcome dialog ---------------------------------------------------------------

type Line = { kind: 'cmd' | 'out' | 'ok'; text: string }

// A real session against the starter topology (output as the simulator prints it).
const DEMO: Line[] = [
  { kind: 'cmd', text: 'fabric-sim serve starter &' },
  { kind: 'cmd', text: 'python examples/tenant_isolation.py' },
  { kind: 'out', text: 'gpu01 -> gpu02: fw1: no policy matched tenant-a -> tenant-b (default deny)' },
  { kind: 'cmd', text: "ssh -p 2210 root@localhost 'show security zones | match zone'" },
  { kind: 'out', text: 'Security zone: untrust' },
  { kind: 'out', text: 'Security zone: tenant-a' },
  { kind: 'out', text: 'Security zone: tenant-b' },
  { kind: 'cmd', text: 'curl -s --json \'{"source":"gpu01","destination":"internet"}\' localhost:8080/sim/reachability | jq .reachable' },
  { kind: 'ok', text: 'true' },
  { kind: 'cmd', text: 'curl -s -u root:0penBmc localhost:9201/redfish/v1/Systems/1 | jq .PowerState' },
  { kind: 'ok', text: '"On"' },
]

function useTypedDemo(lines: Line[]): { shown: Line[]; typing: string } {
  const reduced = typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  const [n, setN] = useState(reduced ? lines.length : 0) // finished lines
  const [chars, setChars] = useState(0) // typed characters of the current command
  useEffect(() => {
    if (reduced) return
    const cur = lines[n]
    let t: ReturnType<typeof setTimeout>
    if (!cur) t = setTimeout(() => { setN(0); setChars(0) }, 4000) // pause, then loop
    else if (cur.kind === 'cmd' && chars < cur.text.length) t = setTimeout(() => setChars((c) => c + 1), 28)
    else t = setTimeout(() => { setN((x) => x + 1); setChars(0) }, cur.kind === 'cmd' ? 380 : 650)
    return () => clearTimeout(t)
  }, [n, chars, lines, reduced])
  const cur = lines[n]
  return { shown: lines.slice(0, n), typing: cur && cur.kind === 'cmd' ? cur.text.slice(0, chars) : '' }
}

export function Welcome({ counts, onTour, onExplore }: {
  counts: { devices: number; cables: number; gpus: number; name: string }
  onTour: () => void
  onExplore: () => void
}) {
  const { shown, typing } = useTypedDemo(DEMO)
  const tourRef = useRef<HTMLButtonElement>(null)
  const termRef = useRef<HTMLDivElement>(null)
  useEffect(() => tourRef.current?.focus(), [])
  useEffect(() => {
    const el = termRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [shown.length, typing])
  useEffect(() => {
    const h = (e: KeyboardEvent) => { if (e.key === 'Escape') onExplore() }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [onExplore])

  const FEATURES: [typeof Network, string][] = [[Network, 'Real vendor APIs'], [TerminalSquare, 'SSH CLIs'],
    [Activity, 'Packet traces'], [ShieldCheck, 'Tenant isolation'], [Power, 'Fault injection']]
  return (
    <div className="modal-backdrop">
      <div className="modal welcome" role="dialog" aria-modal="true" aria-labelledby="welcome-title">
        <div className="welcome-head">
          <span className="logo-mark big" aria-hidden><Waypoints size={28} /></span>
          <h1 id="welcome-title">Welcome to fabric-sim</h1>
          <p>SONiC switches, SRX firewalls and GPU nodes with their real management APIs. Build a fabric here,
            then develop and test your GPU-as-a-Service control plane against it.</p>
        </div>
        <div className="welcome-term" aria-label="Example session" ref={termRef}>
          <div className="welcome-term-bar"><i /><i /><i /><span>Terminal</span></div>
          <div className="welcome-term-body">
            {shown.map((l, n) => (
              <div key={n} className={`wl ${l.kind}`}>{l.kind === 'cmd' && <b>$ </b>}{l.text}</div>
            ))}
            {(typing || shown.length < DEMO.length) && <div className="wl cmd"><b>$ </b>{typing}<span className="caret" /></div>}
          </div>
        </div>
        <div className="welcome-stats">
          <span><b>{counts.devices}</b> devices</span>
          <span><b>{counts.cables}</b> cables</span>
          <span><b>{counts.gpus}</b> GPUs</span>
          <span className="muted">loaded: {counts.name}</span>
        </div>
        <div className="welcome-chips">
          {FEATURES.map(([Icon, label]) => <span key={label} className="welcome-chip"><Icon size={14} /> {label}</span>)}
        </div>
        <div className="welcome-actions">
          <button className="btn ghost" onClick={onExplore}><X size={15} /> Explore on my own</button>
          <button ref={tourRef} className="btn primary" onClick={onTour}><Compass size={15} /> Take the tour</button>
        </div>
      </div>
    </div>
  )
}
