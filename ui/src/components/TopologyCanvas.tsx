import { useCallback, useEffect, useMemo } from 'react'
import {
  ConnectionMode,
  Controls,
  MiniMap,
  ReactFlow,
  useNodesState,
  useReactFlow,
  type Connection,
  type Edge,
  type EdgeChange,
  type NodeChange,
} from '@xyflow/react'
import { DeviceNode, type DeviceNodeType } from './DeviceNode'
import type { Catalog, Selection, SimStatus, TopologySpec } from '../types'
import { linkEnds, pickPort, removeDevices, splitEnd } from '../topology'

const nodeTypes = { device: DeviceNode }

interface Props {
  draft: TopologySpec
  status: SimStatus | null
  liveMatches: boolean
  catalog: Catalog | null
  selection: Selection
  showPortLabels: boolean
  invalid: Set<number>
  onSelect: (s: Selection) => void
  onChange: (spec: TopologySpec) => void
  onError: (msg: string) => void
  fitKey: number
  onOpenTerminal: (device: string) => void
  dark: boolean
}

const pairKey = (a: string, b: string) => [a, b].sort().join('|')

export function TopologyCanvas(p: Props) {
  const { draft, status, liveMatches, catalog, selection, showPortLabels, invalid, onSelect, onChange, onError } = p
  const [nodes, setNodes, onNodesChangeBase] = useNodesState<DeviceNodeType>([])
  const { fitView } = useReactFlow()
  useEffect(() => {
    if (p.fitKey === 0) return
    const t = setTimeout(() => fitView({ padding: 0.12, duration: 300 }), 60)
    return () => clearTimeout(t)
  }, [p.fitKey, fitView])

  const statusByName = useMemo(() => new Map((status?.devices ?? []).map((d) => [d.name, d])), [status])
  const linkState = useMemo(() => {
    const m = new Map<string, { up: boolean; id: string }>()
    for (const l of status?.links ?? []) m.set(pairKey(l.a, l.b), { up: l.up, id: l.id })
    return m
  }, [status])

  const linkCount = useMemo(() => {
    const c = new Map<string, number>()
    for (const l of draft.links) for (const e of linkEnds(l)) c.set(splitEnd(e)[0], (c.get(splitEnd(e)[0]) ?? 0) + 1)
    return c
  }, [draft.links])

  // Sync spec -> react-flow nodes, keeping measured sizes.
  useEffect(() => {
    setNodes((prev) => {
      const prevById = new Map(prev.map((n) => [n.id, n]))
      return draft.devices.map((d) => {
        const old = prevById.get(d.name)
        return {
          ...(old ?? {}),
          id: d.name,
          type: 'device' as const,
          position: old?.dragging ? old.position : d.ui ?? { x: 0, y: 0 },
          selected: selection?.kind === 'device' && selection.name === d.name,
          data: {
            spec: d,
            status: liveMatches ? statusByName.get(d.name) : undefined,
            dirty: !liveMatches,
            linkCount: linkCount.get(d.name) ?? 0,
          },
        }
      })
    })
  }, [draft.devices, selection, statusByName, liveMatches, linkCount, setNodes])

  const posOf = useMemo(() => new Map(draft.devices.map((d) => [d.name, d.ui ?? { x: 0, y: 0 }])), [draft.devices])

  const edges: Edge[] = useMemo(
    () =>
      draft.links.map((l, i) => {
        const [a, b] = linkEnds(l)
        const [da, pa] = splitEnd(a)
        const [db, pb] = splitEnd(b)
        const pA = posOf.get(da) ?? { x: 0, y: 0 }
        const pB = posOf.get(db) ?? { x: 0, y: 0 }
        const sameTier = Math.abs(pA.y - pB.y) < 80
        const aAbove = pA.y <= pB.y
        const aLeft = pA.x <= pB.x
        const [sh, th] = sameTier ? (aLeft ? ['r', 'l'] : ['l', 'r']) : aAbove ? ['b', 't'] : ['t', 'b']
        const live = liveMatches ? linkState.get(pairKey(a, b)) : undefined
        const sa = live && statusByName.get(da)?.interfaces.find((x) => x.name === pa)
        const sb = live && statusByName.get(db)?.interfaces.find((x) => x.name === pb)
        const lagSt = (sa && sa.lag?.state) || (sb && sb.lag?.state)
        const lagOther = sa && sb && sa.lag && sb.lag ? [sa.lag.state, sb.lag.state] : [lagSt]
        let cls = 'cable'
        if (invalid.has(i)) cls += ' invalid'
        else if (live && !live.up) cls += ' down'
        else if (sa && !sa.oper_up) cls += ' oper-down'
        else if (lagOther.includes('suspended')) cls += ' oper-down'
        else if (lagOther.some((x) => x === 'standby' || x === 'backup')) cls += ' up lag-standby'
        else if (lagSt === 'bundled' || lagSt === 'active') cls += ' up lag'
        else if (live) cls += ' up'
        const selected = selection?.kind === 'link' && selection.index === i
        return {
          id: `l${i}`,
          source: da,
          target: db,
          sourceHandle: sh,
          targetHandle: th,
          className: cls,
          selected,
          label: showPortLabels || selected
            ? `${pa} ↔ ${pb}${lagSt ? ` · ${[sa && sa.lag?.group, sb && sb.lag?.group].filter(Boolean).join('/')} ${lagSt}` : ''}`
            : undefined,
          labelBgPadding: [4, 2] as [number, number],
          labelBgBorderRadius: 3,
          data: { index: i },
        }
      }),
    [draft.links, posOf, liveMatches, linkState, statusByName, invalid, selection, showPortLabels],
  )

  const onNodesChange = useCallback(
    (changes: NodeChange<DeviceNodeType>[]) => {
      onNodesChangeBase(changes.filter((c) => c.type !== 'remove'))
      const removed = new Set(changes.filter((c) => c.type === 'remove').map((c) => (c as { id: string }).id))
      const moved = changes.filter((c) => c.type === 'position' && c.dragging === false && c.position)
      if (removed.size || moved.length) {
        let next = draft
        if (moved.length) {
          const pos = new Map(moved.map((c) => [(c as { id: string }).id, (c as { position: { x: number; y: number } }).position]))
          next = { ...next, devices: next.devices.map((d) => (pos.has(d.name) ? { ...d, ui: pos.get(d.name)! } : d)) }
        }
        if (removed.size) {
          next = removeDevices(next, removed)
          onSelect(null)
        }
        onChange(next)
      }
    },
    [draft, onChange, onNodesChangeBase, onSelect],
  )

  const onEdgesChange = useCallback(
    (changes: EdgeChange[]) => {
      const removed = new Set(
        changes.filter((c) => c.type === 'remove').map((c) => Number((c as { id: string }).id.slice(1))),
      )
      if (removed.size) {
        onChange({ ...draft, links: draft.links.filter((_, i) => !removed.has(i)) })
        onSelect(null)
      }
    },
    [draft, onChange, onSelect],
  )

  const onConnect = useCallback(
    (c: Connection) => {
      if (!c.source || !c.target || c.source === c.target) return
      const a = draft.devices.find((d) => d.name === c.source)
      const b = draft.devices.find((d) => d.name === c.target)
      if (!a || !b) return
      const pa = pickPort(draft, a, b, catalog)
      const pb = pickPort(draft, b, a, catalog)
      if (!pa || !pb) {
        onError(`No free interface on ${!pa ? a.name : b.name}`)
        return
      }
      const links = [...draft.links, [`${a.name}:${pa}`, `${b.name}:${pb}`] as [string, string]]
      onChange({ ...draft, links })
      onSelect({ kind: 'link', index: links.length - 1 })
    },
    [draft, catalog, onChange, onSelect, onError],
  )

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      onNodesChange={onNodesChange}
      onEdgesChange={onEdgesChange}
      onConnect={onConnect}
      connectionMode={ConnectionMode.Loose}
      onNodeClick={(_, n) => onSelect({ kind: 'device', name: n.id })}
      onNodeDoubleClick={(_, n) => p.onOpenTerminal(n.id)}
      zoomOnDoubleClick={false}
      onEdgeClick={(_, e) => onSelect({ kind: 'link', index: (e.data as { index: number }).index })}
      onPaneClick={() => onSelect(null)}
      deleteKeyCode={['Delete', 'Backspace']}
      fitView
      minZoom={0.1}
      proOptions={{ hideAttribution: true }}
      colorMode={p.dark ? 'dark' : 'light'}
    >
      <MiniMap pannable zoomable
               nodeColor={() => (p.dark ? '#4A824A' : '#2B4E2B')}
               maskColor={p.dark ? 'rgba(0, 0, 0, 0.5)' : 'rgba(243, 243, 243, 0.65)'} />
      <Controls showInteractive={false} />
    </ReactFlow>
  )
}
