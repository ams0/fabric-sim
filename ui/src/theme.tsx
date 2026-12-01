import { useEffect, useState } from 'react'
import { Monitor, Moon, Sun } from 'lucide-react'

export type ThemePref = 'light' | 'dark' | 'system'
const KEY = 'fabric-sim-theme'
const QUERY = '(prefers-color-scheme: dark)'

function readPref(): ThemePref {
  try {
    const v = localStorage.getItem(KEY)
    if (v === 'light' || v === 'dark' || v === 'system') return v
  } catch { /* storage unavailable: fall back to the OS setting */ }
  return 'system'
}

/** Theme preference (persisted per browser) and the resolved light/dark value. */
export function useTheme() {
  const [pref, setPref] = useState<ThemePref>(readPref)
  const [systemDark, setSystemDark] = useState(() => window.matchMedia?.(QUERY).matches ?? false)

  useEffect(() => {
    const mq = window.matchMedia?.(QUERY)
    if (!mq) return
    const on = (e: MediaQueryListEvent) => setSystemDark(e.matches)
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [])

  useEffect(() => {
    const el = document.documentElement
    if (pref === 'system') el.removeAttribute('data-theme')
    else el.setAttribute('data-theme', pref)
    try { localStorage.setItem(KEY, pref) } catch { /* ignore */ }
  }, [pref])

  const resolved: 'light' | 'dark' = pref === 'system' ? (systemDark ? 'dark' : 'light') : pref
  return { pref, setPref, resolved }
}

const OPTIONS: [ThemePref, string, typeof Sun][] = [['light', 'Light', Sun], ['dark', 'Dark', Moon], ['system', 'Auto', Monitor]]

export function ThemeSwitcher({ pref, onChange }: { pref: ThemePref; onChange: (p: ThemePref) => void }) {
  const idx = OPTIONS.findIndex(([k]) => k === pref)
  const [, , CurIcon] = OPTIONS[idx]
  const next = OPTIONS[(idx + 1) % OPTIONS.length]
  return (
    <>
      <div className="theme-switch" role="radiogroup" aria-label="Theme">
        {OPTIONS.map(([k, label, Icon]) => (
          <button key={k} role="radio" aria-checked={pref === k} className={pref === k ? 'on' : ''} onClick={() => onChange(k)}
                  title={k === 'system' ? 'Follow the OS setting' : `${label} theme`}>
            <Icon size={13} /> {label}
          </button>
        ))}
      </div>
      <button className="icon-btn theme-cycle" aria-label={`Theme: ${pref}. Switch to ${next[1]}`} title={`Theme: ${pref}`}
              onClick={() => onChange(next[0])}>
        <CurIcon size={17} />
      </button>
    </>
  )
}
