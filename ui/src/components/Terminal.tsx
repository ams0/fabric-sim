import { useEffect, useRef, useState } from 'react'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import '@xterm/xterm/css/xterm.css'
import { ChevronDown, ChevronUp, Maximize2, Minimize2, Plus, RotateCw, SquareTerminal, X } from 'lucide-react'
import type { DeviceStatus } from '../types'
import { DeviceIcon } from './DeviceNode'

export interface TermSession {
  id: string
  device: string
  nonce: number // bump to reconnect
}

type ConnState = 'connecting' | 'open' | 'closed'

const THEME = {
  background: '#162016',
  foreground: '#E4EFE4',
  cursor: '#C9E3C9',
  cursorAccent: '#162016',
  selectionBackground: 'rgba(228, 239, 228, 0.25)',
  black: '#1e2a1e', red: '#e08a80', green: '#8fd18f', yellow: '#e2c27a',
  blue: '#8fb4d1', magenta: '#c9a3d1', cyan: '#8fd1c8', white: '#E4EFE4',
  brightBlack: '#7F7F7F', brightRed: '#f0a59b', brightGreen: '#b3e6b3', brightYellow: '#f0d79b',
  brightBlue: '#b3cfe6', brightMagenta: '#dcc0e3', brightCyan: '#b3e6df', brightWhite: '#FFFFFF',
}

function TerminalPane({ session, active, onState }: {
  session: TermSession
  active: boolean
  onState: (s: ConnState) => void
}) {
  const host = useRef<HTMLDivElement>(null)
  const termRef = useRef<Terminal | null>(null)
  const fitRef = useRef<FitAddon | null>(null)
  const onStateRef = useRef(onState)
  onStateRef.current = onState

  useEffect(() => {
    if (!host.current) return
    const term = new Terminal({
      fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
      fontSize: 13, lineHeight: 1.2, cursorBlink: true, scrollback: 5000, theme: THEME,
      allowProposedApi: false, convertEol: false,
    })
    const fit = new FitAddon()
    term.loadAddon(fit)
    term.open(host.current)
    termRef.current = term
    fitRef.current = fit
    try { fit.fit() } catch { /* not visible yet */ }

    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
    const url = `${proto}://${window.location.host}/sim/devices/${encodeURIComponent(session.device)}/terminal` +
      `?cols=${term.cols}&rows=${term.rows}`
    const ws = new WebSocket(url)
    ws.binaryType = 'arraybuffer'
    onStateRef.current('connecting')
    ws.onopen = () => onStateRef.current('open')
    ws.onmessage = (ev) => {
      if (typeof ev.data === 'string') term.write(ev.data)
      else term.write(new Uint8Array(ev.data as ArrayBuffer))
    }
    ws.onclose = () => {
      onStateRef.current('closed')
      term.write('\r\n\x1b[2m[session ended - press the reconnect button to start a new one]\x1b[0m\r\n')
    }
    const sub = term.onData((data) => {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'input', data }))
    })
    const sendSize = () => {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'resize', cols: term.cols, rows: term.rows }))
    }
    const resize = term.onResize(sendSize)
    const ro = new ResizeObserver(() => {
      if (host.current && host.current.offsetParent !== null) {
        try { fit.fit() } catch { /* ignore */ }
      }
    })
    ro.observe(host.current)
    return () => {
      ro.disconnect()
      sub.dispose()
      resize.dispose()
      ws.close()
      term.dispose()
    }
  }, [session.device, session.nonce])

  useEffect(() => {
    if (active) {
      requestAnimationFrame(() => {
        try { fitRef.current?.fit() } catch { /* ignore */ }
        termRef.current?.focus()
      })
    }
  }, [active])

  return <div className="term-host" ref={host} style={{ display: active ? 'block' : 'none' }} />
}

export function TerminalDock({ sessions, active, mode, devices, onActivate, onClose, onOpen, onReconnect, onMode }: {
  sessions: TermSession[]
  active: string | null
  mode: 'normal' | 'max' | 'min'
  devices: DeviceStatus[]
  onActivate: (id: string) => void
  onClose: (id: string) => void
  onOpen: (device: string) => void
  onReconnect: (id: string) => void
  onMode: (m: 'normal' | 'max' | 'min') => void
}) {
  const [states, setStates] = useState<Record<string, ConnState>>({})
  const [picker, setPicker] = useState(false)
  const typeOf = (n: string) => devices.find((d) => d.name === n)?.type ?? 'host'
  const reachable = devices.filter((d) => d.listening?.ssh || d.ssh_port)

  return (
    <section className={`term-dock ${mode}`} aria-label="Terminals">
      <div className="term-bar">
        <span className="term-title"><SquareTerminal size={15} /> Terminal</span>
        <div className="term-tabs" role="tablist">
          {sessions.map((s) => (
            <div key={s.id} role="tab" aria-selected={s.id === active}
                 className={`term-tab ${s.id === active ? 'on' : ''}`} onClick={() => { onActivate(s.id); if (mode === 'min') onMode('normal') }}>
              <DeviceIcon type={typeOf(s.device)} size={13} />
              <span>{s.device}</span>
              <span className={`dot ${states[s.id] === 'open' ? 'ok' : states[s.id] === 'connecting' ? 'busy' : 'off'}`} />
              <button className="tab-x" aria-label={`Close ${s.device} terminal`} onClick={(e) => { e.stopPropagation(); onClose(s.id) }}>
                <X size={12} />
              </button>
            </div>
          ))}
          <div className="term-new">
            <button className="icon-btn sm light" title="New terminal" aria-label="New terminal" onClick={() => setPicker((v) => !v)}>
              <Plus size={15} />
            </button>
            {picker && (
              <div className="term-picker" onMouseLeave={() => setPicker(false)}>
                {reachable.length === 0 && <div className="muted small">No device has an SSH port.</div>}
                {reachable.map((d) => (
                  <button key={d.name} onClick={() => { setPicker(false); onOpen(d.name) }}>
                    <DeviceIcon type={d.type} size={14} /> {d.name}
                    <span className="muted small">{d.listening?.ssh ? `:${d.listening.ssh}` : 'console'}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
        <div className="term-actions">
          {active && (
            <button className="icon-btn sm light" title="Reconnect" aria-label="Reconnect" onClick={() => onReconnect(active)}>
              <RotateCw size={14} />
            </button>
          )}
          <button className="icon-btn sm light" title={mode === 'max' ? 'Restore' : 'Maximize'} aria-label="Toggle maximize"
                  onClick={() => onMode(mode === 'max' ? 'normal' : 'max')}>
            {mode === 'max' ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
          </button>
          <button className="icon-btn sm light" title={mode === 'min' ? 'Expand' : 'Minimize'} aria-label="Toggle minimize"
                  onClick={() => onMode(mode === 'min' ? 'normal' : 'min')}>
            {mode === 'min' ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
          </button>
        </div>
      </div>
      <div className="term-body" style={{ display: mode === 'min' ? 'none' : 'block' }}>
        {sessions.map((s) => (
          <TerminalPane key={`${s.id}-${s.nonce}`} session={s} active={s.id === active && mode !== 'min'}
                        onState={(st) => setStates((m) => ({ ...m, [s.id]: st }))} />
        ))}
      </div>
    </section>
  )
}
