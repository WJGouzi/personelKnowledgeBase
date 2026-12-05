<script setup lang="ts">
import { computed, nextTick, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { ArrowLeft, ArrowRight, Crosshair, Maximize2, Minus, PanelRight, Pause, Play, Plus, RotateCcw, X } from 'lucide-vue-next'
import type { EdgeData, Graph, GraphOptions, IElementEvent, NodeData } from '@antv/g6'
import type { ForceGraph3DInstance, NodeObject } from '3d-force-graph'
import type { BufferGeometry, Line, LineBasicMaterial } from 'three'
import type { KnowledgeGraph } from './types'

type Node = KnowledgeGraph['nodes'][number]
type Edge = KnowledgeGraph['edges'][number]
type GraphNode = Node & NodeObject & { degree: number }
type GraphEdge = Edge & { id: string; bend: number }
type SpatialLink = GraphEdge & { source: string | GraphNode; target: string | GraphNode }
type Inspection = { type: 'node' | 'edge'; id: string }
type ElementState = 'selected' | 'related' | 'inactive' | ''

const props = defineProps<{
  nodes: KnowledgeGraph['nodes']
  edges: KnowledgeGraph['edges']
  theme: 'light' | 'dark'
  loading?: boolean
}>()
const emit = defineEmits<{
  open: [id: string, kind: string]
  evidence: [sourceId: string, versionId: string, chunkId: string]
}>()

const kinds: Record<string, { title: string; light: string; dark: string }> = {
  source: { title: '原始资料', light: '#906438', dark: '#d5a36e' },
  section: { title: '章节知识', light: '#5375a1', dark: '#88a9ce' },
  wiki: { title: 'Wiki 主题', light: '#7957a8', dark: '#b59bdf' },
}
const palette = computed(() => props.theme === 'dark'
  ? { line: '#9a9aa7', text: '#d4d4df', accent: '#c4a8ff' }
  : { line: '#707080', text: '#484853', accent: '#7151a7' })
const nodeColor = (node?: Node) => (node && kinds[node.kind]?.[props.theme]) || palette.value.line
const confirmed = (edge: Edge) => ['contains', 'supports', 'wiki_link', 'duplicate'].includes(edge.kind)
  || (edge.kind === 'section_candidate' && edge.review_status === 'accepted')
const directed = (edge: Edge) => ['contains', 'supports', 'wiki_link', 'contributes', 'section_candidate'].includes(edge.kind)

const container2d = ref<HTMLDivElement | null>(null)
const container3d = ref<HTMLDivElement | null>(null)
const panel = ref<HTMLElement | null>(null)
const panelToggle = ref<HTMLButtonElement | null>(null)
const detailList = ref<HTMLElement | null>(null)
const mode = ref<'2d' | '3d'>('2d')
const available3d = ref(true)
const autoRotate = ref(false)
const reducedMotion = ref(false)
const rendererError = ref('')
const showCandidates = ref(true)
const drawer = ref(false)
const panelTab = ref<'nodes' | 'edges'>('edges')
const inspection = ref<Inspection | null>(null)
const history = ref<Inspection[]>([])
const hover = ref<Inspection | null>(null)
const localRoot = ref('')
const limit = ref(50)

const nodeMap = computed(() => new Map(props.nodes.map(node => [node.id, node])))
const scopedEdges = computed(() => {
  const groups = new Map<string, GraphEdge[]>()
  for (const edge of props.edges) {
    if (edge.from === edge.to || !nodeMap.value.has(edge.from) || !nodeMap.value.has(edge.to)) continue
    if (!showCandidates.value && !confirmed(edge)) continue
    const pair = JSON.stringify([edge.from, edge.to].sort())
    const group = groups.get(pair) || []
    group.push({ ...edge, id: JSON.stringify([edge.from, edge.to, edge.kind, edge.review_id || '']), bend: 0 })
    groups.set(pair, group)
  }
  return [...groups.values()].flatMap(group => group.map((edge, index) => ({
    ...edge,
    bend: (index - (group.length - 1) / 2) * (edge.from < edge.to ? 1 : -1),
  })))
})
const edgeMap = computed(() => new Map(scopedEdges.value.map(edge => [edge.id, edge])))
const adjacency = computed(() => {
  const lists = new Map<string, GraphEdge[]>()
  for (const edge of scopedEdges.value) {
    for (const id of [edge.from, edge.to]) {
      const own = lists.get(id)
      if (own) own.push(edge)
      else lists.set(id, [edge])
    }
  }
  return lists
})
const adjacentEdges = (id: string) => adjacency.value.get(id) || []
const neighborhood = (id: string) => new Set([id, ...adjacentEdges(id).map(edge => edge.from === id ? edge.to : edge.from)])
const visibleNodes = computed(() => {
  if (!localRoot.value) return props.nodes
  const ids = neighborhood(localRoot.value)
  return props.nodes.filter(node => ids.has(node.id))
})
const visibleEdges = computed(() => {
  if (!localRoot.value) return scopedEdges.value
  const ids = neighborhood(localRoot.value)
  return scopedEdges.value.filter(edge => ids.has(edge.from) && ids.has(edge.to))
})
const renderNodes = computed<GraphNode[]>(() => visibleNodes.value.map(node => ({
  ...node, degree: new Set(adjacentEdges(node.id).map(edge => edge.from === node.id ? edge.to : edge.from)).size,
})))
const signature = computed(() => JSON.stringify([
  renderNodes.value.map(node => [node.id, node.kind, node.title, node.degree]),
  visibleEdges.value.map(edge => [edge.id, edge.bend, confirmed(edge)]),
]))
const selectedNode = computed(() => inspection.value?.type === 'node' ? nodeMap.value.get(inspection.value.id) : undefined)
const selectedEdge = computed(() => inspection.value?.type === 'edge' ? edgeMap.value.get(inspection.value.id) : undefined)
const detailEdges = computed(() => {
  if (selectedEdge.value) return [selectedEdge.value]
  if (!selectedNode.value) return visibleEdges.value
  return [...adjacentEdges(selectedNode.value.id)].sort((a, b) =>
    Number(confirmed(b)) - Number(confirmed(a)) || (b.score ?? 0) - (a.score ?? 0))
})
const highlight = computed(() => hover.value || inspection.value)
const highlightedEdges = computed(() => {
  const active = highlight.value
  return new Set(active?.type === 'node' ? adjacentEdges(active.id).map(edge => edge.id) : active ? [active.id] : [])
})
const highlightedNodes = computed(() => {
  const active = highlight.value
  if (!active) return new Set<string>()
  if (active.type === 'node') return neighborhood(active.id)
  const edge = edgeMap.value.get(active.id)
  return new Set(edge ? [edge.from, edge.to] : [])
})
const hoverText = computed(() => hover.value?.type === 'node' ? nodeMap.value.get(hover.value.id)?.title
  : hover.value && edgeMap.value.get(hover.value.id)?.title)
const stateOfNode = (id: string): ElementState => !highlight.value ? ''
  : highlight.value.type === 'node' && highlight.value.id === id ? 'selected'
    : highlightedNodes.value.has(id) ? 'related' : 'inactive'
const stateOfEdge = (id: string): ElementState => !highlight.value ? ''
  : highlightedEdges.value.has(id) ? 'related' : 'inactive'

let graph2d: Graph | undefined
let graph3d: ForceGraph3DInstance<GraphNode, SpatialLink> | undefined
let three: typeof import('three')
let drawn2d = ''
let drawn3d = ''
let drawing = false
let disposed = false
let active = true
let resizeObserver: ResizeObserver | undefined
let motionQuery: MediaQueryList | undefined
let fitTimer: ReturnType<typeof setTimeout> | undefined
let scheduledNodeClick: { id: string; timer: ReturnType<typeof setTimeout> } | undefined
let pendingFocus = ''
const states2d = new Map<string, ElementState>()
const lines3d = new Map<string, Line<BufferGeometry, LineBasicMaterial>>()
const nodeDiameter = (node: GraphNode) => 9 + Math.min(13, Math.sqrt(node.degree) * 1.7)
const animation = (duration: number) => reducedMotion.value ? false : { duration }
const duration = (ms: number) => reducedMotion.value ? 0 : ms

function canInspect(item: Inspection) {
  return item.type === 'node' ? nodeMap.value.has(item.id) : edgeMap.value.has(item.id)
}

function cancelNodeClick() {
  if (scheduledNodeClick) clearTimeout(scheduledNodeClick.timer)
  scheduledNodeClick = undefined
}

function canvasNodeClick(id: string) {
  const secondClick = scheduledNodeClick?.id === id
  cancelNodeClick()
  const item: Inspection = { type: 'node', id }
  if (secondClick) {
    inspect(item)
    openNode(id)
    return
  }
  if (window.matchMedia('(pointer: coarse)').matches) return inspect(item)
  const wasOpen = drawer.value
  if (wasOpen) inspect(item)
  // Opening the panel resizes the canvas. Wait for a second click before moving the node.
  scheduledNodeClick = { id, timer: setTimeout(() => {
    scheduledNodeClick = undefined
    if (!wasOpen) inspect(item)
  }, 280) }
}

function inspect(item: Inspection, center = false) {
  if (!canInspect(item)) return
  cancelNodeClick()
  const previous = inspection.value
  if (previous && (previous.id !== item.id || previous.type !== item.type)) history.value.push(previous)
  inspection.value = item
  drawer.value = true
  hover.value = null
  limit.value = 50
  if (localRoot.value && item.type === 'node') localRoot.value = item.id
  if (center && item.type === 'node') requestFocus(item.id)
  void nextTick(() => {
    detailList.value?.scrollTo(0, 0)
    if (window.matchMedia('(max-width: 760px)').matches) panel.value?.scrollIntoView({ block: 'nearest' })
    if (center) panel.value?.querySelector<HTMLElement>('h3')?.focus({ preventScroll: true })
  })
}

function back() {
  history.value = history.value.filter(canInspect)
  const previous = history.value.pop()
  if (!previous) return showOverview()
  inspection.value = null
  inspect(previous, true)
}

function clearInspection() {
  cancelNodeClick()
  inspection.value = null
  history.value = []
  hover.value = null
  localRoot.value = ''
  pendingFocus = ''
  limit.value = 50
}

function showOverview() {
  clearInspection()
  drawer.value = true
  detailList.value?.scrollTo(0, 0)
}

function closeDrawer(restoreFocus = false) {
  const wasOpen = drawer.value
  drawer.value = false
  clearInspection()
  if (wasOpen && restoreFocus) panelToggle.value?.focus()
}

function openNode(id: string) {
  const node = nodeMap.value.get(id)
  if (node) emit('open', node.id, node.kind)
}

function openEvidence(edge: Edge) {
  const chunk = edge.target_chunk_ids?.[0]
  if (edge.source_version_id && chunk) emit('evidence', edge.to, edge.source_version_id, chunk)
}

function localView() {
  localRoot.value = localRoot.value ? '' : selectedNode.value?.id || ''
  hover.value = null
}

function nodeStyle(): GraphOptions['node'] {
  return {
    type: 'circle',
    style: {
      size: node => nodeDiameter(node.data as GraphNode),
      fill: node => nodeColor(node.data as GraphNode),
      cursor: 'pointer',
      increasedLineWidthForHitTesting: 7,
      label: node => visibleNodes.value.length <= 24 || (node.data?.kind === 'source' && Number(node.data.degree) >= 4),
      labelText: node => String(node.data?.title || ''),
      labelPlacement: 'bottom',
      labelFill: palette.value.text,
      labelFontSize: 12,
      labelOffsetY: 4,
      labelWordWrap: true,
      labelMaxWidth: 130,
      labelMaxLines: 1,
      labelTextOverflow: 'ellipsis',
    },
    state: {
      selected: { stroke: palette.value.accent, lineWidth: 2, label: true, labelFill: palette.value.accent, labelFontWeight: 600 },
      related: { opacity: 1 },
      inactive: { opacity: 0.16, label: false },
    },
  }
}

function edgeStyle(): GraphOptions['edge'] {
  return {
    type: edge => edge.data?.bend ? 'quadratic' : 'line',
    style: {
      curveOffset: (edge: EdgeData) => Number(edge.data?.bend || 0) * 24,
      stroke: palette.value.line,
      strokeOpacity: edge => confirmed(edge.data as GraphEdge) ? 0.43 : 0.32,
      lineWidth: 1,
      lineDash: edge => confirmed(edge.data as GraphEdge) ? [] : [3, 4],
      endArrow: edge => directed(edge.data as GraphEdge),
      endArrowSize: 4,
      increasedLineWidthForHitTesting: 6,
      cursor: 'pointer',
    },
    state: {
      related: { stroke: palette.value.accent, strokeOpacity: 0.92, lineWidth: 1.6 },
      inactive: { strokeOpacity: 0.065 },
    },
  }
}

async function init2d() {
  const { Graph: G6Graph } = await import('@antv/g6')
  if (disposed || !active || !container2d.value || mode.value !== '2d') return
  if (!graph2d) {
    graph2d = new G6Graph({
      container: container2d.value,
      padding: [56, 46, 56, 46],
      zoomRange: [0.10, 4],
      animation: false,
      node: nodeStyle(),
      edge: edgeStyle(),
      layout: {
        type: 'd3-force', iterations: 240, animate: false, linkDistance: 66,
        nodeStrength: -80, distanceMax: 230,
        x: { strength: 0.035 }, y: { strength: 0.035 },
        preventOverlap: true, nodeSize: 20,
      },
      behaviors: [
        'drag-canvas', { type: 'zoom-canvas', sensitivity: 1.1 }, 'drag-element',
        {
          type: 'auto-adapt-label', padding: 5,
          sortNode: (a: NodeData, b: NodeData) => {
            const selected = highlight.value?.type === 'node' ? highlight.value.id : ''
            if (a.id === selected) return -1
            if (b.id === selected) return 1
            return Math.sign(Number(b.data?.degree || 0) - Number(a.data?.degree || 0))
          },
        },
      ],
    })
    graph2d.on('node:click', (event: IElementEvent) => canvasNodeClick(event.target.id))
    graph2d.on('edge:click', (event: IElementEvent) => inspect({ type: 'edge', id: event.target.id }))
    graph2d.on('canvas:click', clearInspection)
    graph2d.on('node:pointerenter', (event: IElementEvent) => { hover.value = { type: 'node', id: event.target.id } })
    graph2d.on('edge:pointerenter', (event: IElementEvent) => { hover.value = { type: 'edge', id: event.target.id } })
    graph2d.on('node:pointerleave', () => { if (hover.value?.type === 'node') hover.value = null })
    graph2d.on('edge:pointerleave', () => { if (hover.value?.type === 'edge') hover.value = null })
    graph2d.on('node:dragstart', () => { hover.value = null })
  }
  resize()
  await draw2d()
}

async function draw2d() {
  const graph = graph2d
  if (!graph || drawing || mode.value !== '2d' || disposed || !active) return
  drawing = true
  try {
    while (!disposed && active && mode.value === '2d') {
      const key = signature.value
      if (drawn2d !== key) {
        graph.setData({
          nodes: renderNodes.value.map(node => ({ id: node.id, data: { ...node } })),
          edges: visibleEdges.value.map(edge => ({ id: edge.id, source: edge.from, target: edge.to, data: { ...edge } })),
        })
        await graph.render()
        drawn2d = key
        states2d.clear()
        if (disposed || !active || mode.value !== '2d') break
        if (renderNodes.value.length) await fit2d(false)
        continue
      }

      const changed: Record<string, string[]> = {}
      for (const item of [...renderNodes.value, ...visibleEdges.value]) {
        const state = 'from' in item ? stateOfEdge(item.id) : stateOfNode(item.id)
        if ((states2d.get(item.id) || '') === state) continue
        changed[item.id] = state ? [state] : []
        states2d.set(item.id, state)
      }
      if (!Object.keys(changed).length) break
      await graph.setElementState(changed, false)
    }
  } finally {
    drawing = false
    if (disposed) graph.destroy()
    else if (mode.value === '2d') {
      resize()
      centerPending()
    }
  }
}

async function fit2d(animate: boolean) {
  const graph = graph2d
  if (!graph || !renderNodes.value.length) return
  const timing = animate ? animation(240) : false
  if (renderNodes.value.length === 1) {
    const { id } = renderNodes.value[0]
    await graph.zoomTo(1.2, false)
    if (!disposed && graph.hasNode(id)) await graph.focusElement(id, timing)
    return
  }
  await graph.fitView({}, timing)
  if (!disposed && graph.getZoom() > 1.35) await graph.zoomTo(1.35, timing)
}

function init3dLine(edge: SpatialLink) {
  const geometry = new three.BufferGeometry()
  geometry.setAttribute('position', new three.BufferAttribute(new Float32Array((edge.bend ? 13 : 2) * 3), 3))
  const options = { color: palette.value.line, transparent: true, depthWrite: false }
  const material = confirmed(edge) ? new three.LineBasicMaterial(options)
    : new three.LineDashedMaterial({ ...options, dashSize: 3, gapSize: 4 })
  const line = new three.Line(geometry, material)
  lines3d.set(edge.id, line)
  style3dLine(edge.id, line)
  return line
}

function style3dLine(id: string, line: Line<BufferGeometry, LineBasicMaterial>) {
  const state = stateOfEdge(id)
  line.material.color.set(state === 'related' ? palette.value.accent : palette.value.line)
  line.material.opacity = state === 'related' ? 0.95 : state === 'inactive' ? 0.09 : 0.53
}

async function init3d() {
  if (!graph3d) {
    const [graphModule, threeModule] = await Promise.all([import('3d-force-graph'), import('three')])
    if (disposed || !active || !container3d.value || mode.value !== '3d') return
    three = threeModule
    graph3d = new graphModule.default(container3d.value, { controlType: 'orbit', rendererConfig: { alpha: true } }) as unknown as ForceGraph3DInstance<GraphNode, SpatialLink>
    graph3d.backgroundColor('rgba(0,0,0,0)')
      .showNavInfo(false)
      .nodeVal(node => 1 + Math.min(3, Math.sqrt(node.degree) / 3))
      .nodeRelSize(4)
      .nodeResolution(10)
      .nodeLabel(() => '')
      .linkLabel(() => '')
      .linkHoverPrecision(1.6)
      .linkThreeObject(init3dLine)
      .linkPositionUpdate((object, { start, end }, edge) => {
        const line = object as Line<BufferGeometry, LineBasicMaterial>
        const points = line.geometry.getAttribute('position')
        const dx = (end.x || 0) - (start.x || 0)
        const dy = (end.y || 0) - (start.y || 0)
        const length = Math.hypot(dx, dy) || 1
        for (let index = 0; index < points.count; index++) {
          const t = index / (points.count - 1)
          const offset = 4 * t * (1 - t) * edge.bend * 14
          points.setXYZ(index,
            (start.x || 0) + dx * t - dy / length * offset,
            (start.y || 0) + dy * t + dx / length * offset,
            (start.z || 0) * (1 - t) + (end.z || 0) * t,
          )
        }
        points.needsUpdate = true
        line.geometry.computeBoundingSphere()
        if (!confirmed(edge)) line.computeLineDistances()
        return true
      })
      .onNodeHover(node => { if (node || hover.value?.type === 'node') hover.value = node ? { type: 'node', id: node.id } : null })
      .onLinkHover(edge => { if (edge || hover.value?.type === 'edge') hover.value = edge ? { type: 'edge', id: edge.id } : null })
      .onNodeClick(node => canvasNodeClick(node.id))
      .onLinkClick(edge => inspect({ type: 'edge', id: edge.id }))
      .onBackgroundClick(clearInspection)
      .showPointerCursor(item => Boolean(item))
      .warmupTicks(65)
      .cooldownTicks(100)
    graph3d.cameraPosition({ z: 240 })
    Object.assign(graph3d.controls(), { enableDamping: true, dampingFactor: 0.08, autoRotateSpeed: 0.6 })
  }
  resize()
  update3d()
}

function update3d() {
  if (!graph3d || mode.value !== '3d' || !active) return
  if (signature.value !== drawn3d) {
    lines3d.clear()
    graph3d.graphData({
      nodes: renderNodes.value.map(node => ({ ...node })),
      links: visibleEdges.value.map(edge => ({ ...edge, source: edge.from, target: edge.to })),
    })
    drawn3d = signature.value
    if (fitTimer) clearTimeout(fitTimer)
    fitTimer = setTimeout(() => {
      if (mode.value !== '3d' || !active) return
      if (pendingFocus) centerPending()
      else fit()
    }, 250)
  }
  graph3d.nodeColor(node => stateOfNode(node.id) === 'selected' ? palette.value.accent
    : stateOfNode(node.id) === 'inactive' ? (props.theme === 'dark' ? '#51515c' : '#c8c8d0') : nodeColor(node))
  for (const [id, line] of lines3d) style3dLine(id, line)
}

function resize() {
  const canvas = mode.value === '2d' ? container2d.value : container3d.value
  if (!canvas?.clientWidth || !canvas.clientHeight) return
  const { clientWidth: width, clientHeight: height } = canvas
  if (mode.value === '2d' && graph2d && !drawing) {
    const [previousWidth, previousHeight] = graph2d.getSize()
    if (previousWidth !== width || previousHeight !== height) graph2d.resize(width, height)
  }
  else if (mode.value === '3d' && graph3d) graph3d.width(width).height(height)
}

async function useMode(next: '2d' | '3d') {
  if ((next === '2d' ? graph2d : graph3d) && next === mode.value) return
  mode.value = next
  hover.value = null
  rendererError.value = ''
  if (next === '2d') {
    autoRotate.value = false
    graph3d?.pauseAnimation()
  }
  await nextTick()
  try {
    if (next === '3d') {
      await init3d()
      if (mode.value === '3d') graph3d?.resumeAnimation()
    } else {
      await init2d()
    }
  } catch (error) {
    console.warn('知识关系图加载失败', error)
    if (next === '3d') {
      available3d.value = false
      graph3d?._destructor()
      graph3d = undefined
      await useMode('2d')
    } else rendererError.value = '画布加载失败，可在关系明细中浏览节点。'
  }
}

function fit() {
  if (!renderNodes.value.length) return
  if (mode.value === '3d') graph3d?.zoomToFit(duration(280), 52)
  else if (!drawing) void fit2d(true)
}

function resetView() {
  autoRotate.value = false
  if (mode.value === '3d') graph3d?.cameraPosition({ x: 0, y: 0, z: 240 }, { x: 0, y: 0, z: 0 }, duration(260))
  else fit()
}

function zoom(factor: number) {
  if (mode.value === '2d') {
    if (!drawing) void graph2d?.zoomBy(factor, animation(160))
  } else if (graph3d) {
    const position = graph3d.cameraPosition()
    const { target } = graph3d.controls() as { target: { x: number; y: number; z: number } }
    graph3d.cameraPosition({
      x: target.x + (position.x - target.x) / factor,
      y: target.y + (position.y - target.y) / factor,
      z: target.z + (position.z - target.z) / factor,
    }, target, duration(160))
  }
}

function requestFocus(id: string) {
  pendingFocus = id
  void nextTick(centerPending)
}

function centerPending() {
  if (!pendingFocus) return
  if (mode.value === '2d' && graph2d && !drawing && drawn2d === signature.value) {
    if (graph2d.hasNode(pendingFocus)) void graph2d.focusElement(pendingFocus, animation(200))
  } else if (mode.value === '3d' && graph3d && drawn3d === signature.value) {
    const id = pendingFocus
    const node = graph3d.graphData().nodes.find(item => item.id === id)
    if (node?.x === undefined) return
    graph3d.zoomToFit(duration(220), 120, candidate => candidate.id === id)
  } else return
  pendingFocus = ''
}

function syncMotion() { reducedMotion.value = Boolean(motionQuery?.matches) }

function redraw2d() {
  void draw2d().catch(error => {
    console.warn('二维知识关系图更新失败', error)
    rendererError.value = '画布更新失败，可在关系明细中浏览节点。'
  })
}

watch([nodeMap, edgeMap], () => {
  if (inspection.value && !canInspect(inspection.value)) inspection.value = null
  if (hover.value && !canInspect(hover.value)) hover.value = null
  if (localRoot.value && !nodeMap.value.has(localRoot.value)) localRoot.value = ''
})
watch([signature, highlight], () => { redraw2d(); update3d() })
watch(palette, () => {
  if (graph2d) {
    graph2d.setNode(nodeStyle()!)
    graph2d.setEdge(edgeStyle()!)
    drawn2d = ''
    redraw2d()
  }
  update3d()
})
watch(autoRotate, enabled => {
  if (graph3d) Object.assign(graph3d.controls(), { autoRotate: enabled })
})

onMounted(() => {
  motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)')
  syncMotion()
  motionQuery.addEventListener('change', syncMotion)
  available3d.value = typeof WebGL2RenderingContext !== 'undefined'
  resizeObserver = new ResizeObserver(resize)
  if (container2d.value) resizeObserver.observe(container2d.value)
  if (container3d.value) resizeObserver.observe(container3d.value)
  void useMode('2d')
})
onActivated(() => {
  active = true
  resize()
  if (mode.value === '3d') graph3d?.resumeAnimation()
  if (mode.value === '2d' ? !graph2d : !graph3d) void useMode(mode.value)
  redraw2d()
  update3d()
})
onDeactivated(() => {
  active = false
  cancelNodeClick()
  hover.value = null
  graph3d?.pauseAnimation()
})
onUnmounted(() => {
  disposed = true
  cancelNodeClick()
  motionQuery?.removeEventListener('change', syncMotion)
  resizeObserver?.disconnect()
  if (fitTimer) clearTimeout(fitTimer)
  if (!drawing) graph2d?.destroy()
  graph3d?._destructor()
  lines3d.clear()
})
</script>

<template>
  <section class="network-workspace" aria-label="知识网络探索" @keydown.esc.stop="closeDrawer(true)">
    <header class="network-header">
      <span role="status">{{ visibleNodes.length }} 个节点 · {{ visibleEdges.length }} 条关系</span>
      <div class="network-actions">
        <button type="button" class="network-button" :aria-pressed="showCandidates" @click="showCandidates = !showCandidates">
          候选与比较
        </button>
        <div class="mode-switch" role="group" aria-label="显示模式切换">
          <button type="button" :aria-pressed="mode === '2d'" @click="useMode('2d')">2D</button>
          <button type="button" :aria-pressed="mode === '3d'" :disabled="!available3d" @click="useMode('3d')">3D</button>
        </div>
        <button v-if="mode === '3d'" type="button" class="network-button" :aria-pressed="autoRotate" @click="autoRotate = !autoRotate">
          <Pause v-if="autoRotate" :size="14" /><Play v-else :size="14" />
          {{ autoRotate ? '暂停旋转' : '自动旋转' }}
        </button>
        <button ref="panelToggle" type="button" class="network-button" :aria-expanded="drawer" aria-controls="network-drawer"
          @click="drawer ? closeDrawer() : showOverview()">
          <PanelRight :size="15" />关系明细
        </button>
      </div>
    </header>

    <div class="network-stage" :class="{ 'has-panel': drawer }">
      <div class="network-viewport" @pointerleave="hover = null">
        <div v-show="mode === '2d'" ref="container2d" class="network-canvas canvas-2d" tabindex="0" aria-label="二维知识关系图" />
        <div v-show="mode === '3d'" ref="container3d" class="network-canvas canvas-3d" tabindex="0" aria-label="三维知识关系图" />

        <div class="network-legend" aria-label="节点类型">
          <span v-for="(kind, id) in kinds" :key="id"><i :style="{ background: kind[theme] }" />{{ kind.title }}</span>
        </div>
        <div class="network-tools" role="group" aria-label="画布工具">
          <button type="button" aria-label="放大" title="放大" @click="zoom(1.2)"><Plus :size="16" /></button>
          <button type="button" aria-label="缩小" title="缩小" @click="zoom(1 / 1.2)"><Minus :size="16" /></button>
          <button type="button" aria-label="适应视图" title="适应视图" @click="fit"><Maximize2 :size="15" /></button>
          <button type="button" aria-label="重置视角" title="重置视角" @click="resetView"><RotateCcw :size="15" /></button>
          <button type="button" aria-label="聚焦选中节点" title="聚焦选中节点" :disabled="!selectedNode"
            @click="selectedNode && requestFocus(selectedNode.id)"><Crosshair :size="16" /></button>
        </div>
        <button v-if="localRoot" type="button" class="network-button local-reset" @click="localRoot = ''">
          <ArrowLeft :size="14" />返回全图
        </button>

        <div v-if="loading || rendererError || !visibleNodes.length" class="network-empty" role="status">
          <p v-if="loading">正在加载知识关系…</p>
          <p v-else-if="rendererError">{{ rendererError }}</p>
          <template v-else>
            <h4>暂无匹配的知识节点</h4>
            <p>调整分类、关联资料或搜索条件。</p>
          </template>
        </div>
        <output v-if="hoverText" class="network-hover">{{ hoverText }}</output>
      </div>

      <aside v-if="drawer" id="network-drawer" ref="panel" class="network-drawer" aria-label="关系明细抽屉">
        <header class="drawer-header">
          <div class="drawer-navigation">
            <button v-if="inspection" type="button" class="icon-tool" :aria-label="history.length ? '返回上一个节点或关系' : '返回关系总览'"
              :title="history.length ? '返回上一个节点或关系' : '返回关系总览'" @click="back"><ArrowLeft :size="16" /></button>
            <h3 tabindex="-1">{{ selectedNode?.title || (selectedEdge ? '关系详情' : '关系明细') }}</h3>
          </div>
          <button type="button" class="icon-tool" aria-label="收起关系明细" title="收起关系明细" @click="closeDrawer(true)"><X :size="17" /></button>
        </header>

        <div v-if="selectedNode" class="drawer-selection">
          <p><i class="node-dot" :style="{ background: nodeColor(selectedNode) }" />{{ kinds[selectedNode.kind]?.title }}
            <span v-if="selectedNode.category_name"> · {{ selectedNode.category_name }}</span>
            <span> · {{ detailEdges.length }} 条关系</span></p>
          <div class="drawer-actions">
            <button type="button" class="network-button primary" @click="openNode(selectedNode.id)">查看内容 <ArrowRight :size="13" /></button>
            <button type="button" class="network-button" :aria-pressed="Boolean(localRoot)" @click="localView">
              {{ localRoot ? '显示全图' : '仅看邻居' }}
            </button>
          </div>
        </div>
        <div v-else-if="!selectedEdge" class="drawer-tabs" role="group" aria-label="明细视图">
          <button type="button" :aria-pressed="panelTab === 'edges'" @click="panelTab = 'edges'; limit = 50">关系</button>
          <button type="button" :aria-pressed="panelTab === 'nodes'" @click="panelTab = 'nodes'; limit = 50">节点</button>
        </div>

        <div ref="detailList" class="drawer-list">
          <template v-if="!inspection && panelTab === 'nodes'">
            <button v-for="node in visibleNodes.slice(0, limit)" :key="node.id" type="button" class="node-row"
              @click="inspect({ type: 'node', id: node.id }, true)">
              <i class="node-dot" :style="{ background: nodeColor(node) }" /><span>{{ node.title }}</span>
            </button>
            <p v-if="!visibleNodes.length" class="drawer-message">当前范围没有节点。</p>
          </template>
          <template v-else>
            <article v-for="edge in detailEdges.slice(0, limit)" :key="edge.id" class="drawer-relation">
              <span v-if="selectedEdge" class="relation-label"><i :class="{ dashed: !confirmed(edge) }" />{{ edge.title }}</span>
              <button v-else type="button" class="relation-label relation-button" @click="inspect({ type: 'edge', id: edge.id })">
                <i :class="{ dashed: !confirmed(edge) }" />{{ edge.title }}
              </button>
              <div class="relation-endpoints">
                <button type="button" :disabled="selectedNode?.id === edge.from" @click="inspect({ type: 'node', id: edge.from }, true)">
                  <i class="node-dot" :style="{ background: nodeColor(nodeMap.get(edge.from)) }" />{{ nodeMap.get(edge.from)?.title }}
                </button>
                <ArrowRight v-if="directed(edge)" :size="14" aria-label="指向" /><Minus v-else :size="14" aria-label="关联" />
                <button type="button" :disabled="selectedNode?.id === edge.to" @click="inspect({ type: 'node', id: edge.to }, true)">
                  <i class="node-dot" :style="{ background: nodeColor(nodeMap.get(edge.to)) }" />{{ nodeMap.get(edge.to)?.title }}
                </button>
              </div>
              <template v-if="selectedEdge">
                <p v-if="edge.score !== undefined">候选相似度 {{ edge.score.toFixed(2) }}</p>
                <p v-if="edge.decision">审核意见 · {{ edge.decision }}</p>
                <button v-if="edge.target_chunk_ids?.length && edge.source_version_id" type="button" class="network-button"
                  @click="openEvidence(edge)">查看目标原文 <ArrowRight :size="13" /></button>
              </template>
            </article>
            <p v-if="!detailEdges.length" class="drawer-message">当前范围没有记录的关系。</p>
          </template>
          <button v-if="(!inspection && panelTab === 'nodes' ? visibleNodes.length : detailEdges.length) > limit"
            class="network-button more-button" type="button" @click="limit += 50">显示更多</button>
        </div>
      </aside>
    </div>

    <footer class="network-footer">
      <span><i />原文、明确链接或已确认关系</span>
      <span><i class="dashed" />自动归类、候选或比较记录</span>
      <span class="interaction-hint">双击节点查看内容</span>
    </footer>
  </section>
</template>

<style scoped>
.network-workspace {
  background: var(--workspace-surface);
  color: var(--workspace-ink);
  border: 1px solid var(--workspace-line);
  border-radius: 8px;
  min-width: 0;
  overflow: hidden;
}
.network-header, .network-actions, .mode-switch, .network-legend, .network-footer {
  display: flex;
  align-items: center;
}
.network-header {
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding: 9px 12px;
  border-bottom: 1px solid var(--workspace-line);
  color: var(--workspace-muted);
  font-size: 12px;
}
.network-actions { flex-wrap: wrap; gap: 6px; }
.mode-switch {
  padding: 2px;
  gap: 2px;
  border: 1px solid var(--workspace-line);
  border-radius: 6px;
}
.network-button, .mode-switch button, .network-tools button, .icon-tool, .drawer-tabs button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 30px;
  padding: 4px 8px;
  border: 1px solid transparent;
  border-radius: 5px;
  background: transparent;
  color: var(--workspace-muted);
  font: inherit;
  font-size: 12px;
  white-space: nowrap;
}
.mode-switch button { min-height: 24px; min-width: 33px; padding: 2px 6px; }
.network-button:hover:not(:disabled), .mode-switch button:hover:not(:disabled),
.network-tools button:hover:not(:disabled), .icon-tool:hover, .drawer-tabs button:hover {
  background: var(--workspace-hover);
  color: var(--workspace-ink);
}
.network-button[aria-pressed="true"], .network-button[aria-expanded="true"],
.mode-switch button[aria-pressed="true"], .drawer-tabs button[aria-pressed="true"],
.network-button.primary {
  background: var(--workspace-accent-soft);
  color: var(--workspace-accent);
}
.network-button:disabled, .mode-switch button:disabled, .network-tools button:disabled { opacity: 0.38; }
.network-stage { display: grid; grid-template-columns: minmax(0, 1fr); }
.network-stage.has-panel { grid-template-columns: minmax(0, 1fr) minmax(250px, 30%); }
.network-viewport {
  position: relative;
  min-width: 0;
  min-height: 445px;
  height: clamp(445px, 64vh, 780px);
  overflow: hidden;
  background: var(--workspace-bg);
}
.network-canvas { position: absolute; inset: 0; cursor: grab; }
.network-canvas:active { cursor: grabbing; }
.network-legend, .network-tools, .local-reset, .network-hover { position: absolute; z-index: 1; }
.network-legend {
  top: 13px;
  left: 14px;
  right: 58px;
  gap: 5px 14px;
  flex-wrap: wrap;
  color: var(--workspace-muted);
  font-size: 11px;
  pointer-events: none;
}
.network-legend span, .network-footer span, .relation-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.node-dot, .network-legend i { width: 7px; height: 7px; flex: 0 0 7px; border-radius: 50%; }
.network-tools {
  top: 10px;
  right: 10px;
  display: grid;
  gap: 1px;
  padding: 2px;
  border: 1px solid var(--workspace-line);
  border-radius: 7px;
  background: var(--workspace-surface);
}
.network-tools button, .icon-tool { width: 31px; padding: 0; }
.local-reset {
  left: 10px;
  bottom: 10px;
  border-color: var(--workspace-line);
  background: var(--workspace-surface);
}
.network-hover {
  bottom: 10px;
  right: 10px;
  max-width: min(65%, 330px);
  padding: 6px 9px;
  overflow: hidden;
  background: var(--workspace-surface);
  border: 1px solid var(--workspace-line);
  border-radius: 5px;
  color: var(--workspace-ink);
  font-size: 12px;
  white-space: nowrap;
  text-overflow: ellipsis;
  pointer-events: none;
}
.network-empty {
  position: absolute;
  inset: 0;
  display: grid;
  align-content: center;
  justify-items: center;
  text-align: center;
  pointer-events: none;
  background: var(--workspace-bg);
  color: var(--workspace-muted);
  padding: 40px 24px;
  font-size: 13px;
}
.network-empty h4 { margin: 0 0 7px; color: var(--workspace-ink); font-size: 14px; }
.network-empty p, .drawer-selection p { margin: 0; }
.network-drawer {
  display: flex;
  min-width: 0;
  min-height: 0;
  max-height: clamp(445px, 64vh, 780px);
  flex-direction: column;
  border-left: 1px solid var(--workspace-line);
}
.drawer-header, .drawer-navigation, .drawer-selection p, .drawer-actions, .drawer-tabs {
  display: flex;
  align-items: center;
  gap: 6px;
}
.drawer-header { flex: none; justify-content: space-between; padding: 8px 10px; border-bottom: 1px solid var(--workspace-line); }
.drawer-navigation { min-width: 0; }
.drawer-header h3 { margin: 0; font-size: 14px; overflow-wrap: anywhere; }
.drawer-header h3:focus { outline: none; }
.icon-tool { flex: 0 0 31px; }
.drawer-selection { padding: 12px 12px 10px; border-bottom: 1px solid var(--workspace-line); }
.drawer-selection p, .drawer-message { color: var(--workspace-muted); font-size: 12px; }
.drawer-selection p { flex-wrap: wrap; }
.drawer-actions { margin-top: 10px; flex-wrap: wrap; }
.drawer-tabs { padding: 7px 11px; border-bottom: 1px solid var(--workspace-line); }
.drawer-list { overflow: auto; overscroll-behavior: contain; padding: 0 12px 8px; }
.drawer-message { padding: 0 2px; }
.drawer-relation { padding: 9px 0; border-bottom: 1px solid var(--workspace-line); min-width: 0; }
.drawer-relation p { margin: 8px 0; font-size: 12px; overflow-wrap: anywhere; }
.relation-label { color: var(--workspace-muted); font-size: 11px; text-align: left; overflow-wrap: anywhere; }
.relation-button { border: 0; padding: 3px 0; background: transparent; }
.relation-button:hover { color: var(--workspace-accent); text-decoration: underline; }
.relation-endpoints { display: grid; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr); align-items: center; gap: 3px; margin-top: 4px; color: var(--workspace-muted); }
.relation-endpoints button, .node-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px;
  min-width: 0;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--workspace-ink);
  text-align: left;
  overflow-wrap: anywhere;
  font-size: 12px;
}
.relation-endpoints button:disabled { color: var(--workspace-muted); cursor: default; opacity: 1; }
.relation-endpoints button:hover:not(:disabled), .node-row:hover { background: var(--workspace-hover); color: var(--workspace-accent); }
.node-row { width: 100%; padding: 8px 4px; }
.more-button { margin-top: 7px; }
.network-footer {
  flex-direction: row;
  flex-wrap: wrap;
  gap: 5px 16px;
  min-height: 32px;
  padding: 5px 12px;
  margin: 0;
  border-top: 1px solid var(--workspace-line);
  color: var(--workspace-muted);
  font-size: 11px;
}
.relation-label i, .network-footer i { display: inline-block; width: 15px; flex: 0 0 15px; border-top: 1px solid currentColor; }
i.dashed { border-top-style: dashed; }
.interaction-hint { margin-left: auto; }
@media (pointer: coarse) { .interaction-hint { display: none; } }
@media (max-width: 1050px) {
  .network-stage.has-panel { grid-template-columns: minmax(0, 1fr) minmax(225px, 34%); }
}
@media (max-width: 760px) {
  .network-stage.has-panel { grid-template-columns: minmax(0, 1fr); }
  .network-viewport { min-height: 350px; height: 52vh; }
  .network-drawer { max-height: min(430px, 65vh); border-left: 0; border-top: 1px solid var(--workspace-line); }
}
</style>
