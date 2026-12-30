import { useEffect, useState, useCallback, useRef, useMemo } from 'react'
import { parseDbTimestamp } from '../utils/dbTime'
import { useSearchParams } from 'react-router-dom'
import { api } from '../api/client'
import { useLiveRefresh } from '../api/events'
import SegmentOriginBadge from '../components/SegmentOriginBadge'
import FalsePositiveButton, { FalsePositiveTag } from '../components/FalsePositiveButton'
import RelabelButton from '../components/RelabelButton'
import { LabelChips, SeverityBadge } from '../components/LabelChip'
import LabelTreeFilter from '../components/LabelTreeFilter'
import ThumbnailTime from '../components/ThumbnailTime'
import SkipAnalytics from '../components/SkipAnalytics'
import DetectionAccuracy from '../components/DetectionAccuracy'
import { X, AlertTriangle, Trash2, Play, SkipForward, ChevronLeft, ChevronRight, LayoutGrid, List, Search } from 'lucide-react'
import HoverPreview from '../components/HoverPreview'
import SegmentPlayer from '../components/SegmentPlayer'
import Modal from '../components/Modal'
import { toast } from '../components/Toast'
import CollapsibleSection from '../components/CollapsibleSection'
import SegmentCard from '../components/browse/SegmentCard'
import type { Segment as CardSegment } from '../components/browse/model'
import { useT, type TranslationKey } from '../i18n'
import { prettyLabel, shortLabel } from '../utils/labels'
import {
  ALL_TIERS,
  isGen4Label,
  TIER_LABEL_KEY,
  tierChipClass,
  tierFillClass,
  tierOfLabel,
  useDetectorLabels,
  type SeverityTier,
} from '../utils/labelMeta'
import { buildLabelTree, summarizeSelectedLabels, type ResolvedTreeNode } from '../utils/labelTree'

interface LabelCount {
  label: string
  count: number
}

interface RatingCount {
  content_rating: string
  count: number
}

interface Segment {
  id: number
  plex_guid: string
  title: string
  start_ms: number
  end_ms: number
  confidence: number
  labels: string
  severity?: string
  has_thumbnail: boolean
  thumbnail_url: string
  /** Film time the thumbnail frame was taken at; null for segments scanned before it was recorded. */
  thumbnail_ms?: number | null
  /** Short silent loop played on hover; empty until rendered (#114). */
  hover_url?: string
  poster_url: string
  content_rating: string
  media_type: string
  rating_key: string
  source?: string
  detector?: string
  false_positive?: boolean
  /** Inactive because the verifier rejected it (not a mark by you); restore it if it was real. */
  auto_rejected?: boolean
  /** When it was marked (UTC, SQLite format); False positives tab only. */
  marked_at?: string | null
}

const PAGE_SIZE = 50

// Tabs, selected by ?tab= so each one can be linked like a sub-page (#117).
const TABS = [
  { id: 'detections', labelKey: 'analytics_tab_detections' },
  { id: 'skips', labelKey: 'analytics_tab_skips' },
  { id: 'accuracy', labelKey: 'analytics_tab_accuracy' },
  { id: 'false-positives', labelKey: 'analytics_tab_fps' },
] as const
type TabId = typeof TABS[number]['id']

function formatMarkedAt(v: string, formatDate: (d: Date) => string): string {
  const d = parseDbTimestamp(v)
  return isNaN(d.getTime()) ? v : formatDate(d)
}

function msToTimecode(ms: number): string {
  const s = Math.floor(ms / 1000)
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = s % 60
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`
}

// Pure-CSS horizontal bar chart (stacks label+count over full-width bar on narrow mobile screens)
function BarChart({
  data,
  maxVal,
  selectedBar,
  onBarClick,
  colorClass = 'bg-hayaa-gold',
}: {
  data: { key: string; count: number; label?: string; tooltip?: string; barClass?: string }[]
  maxVal: number
  selectedBar?: string | null
  onBarClick?: (key: string) => void
  colorClass?: string
}) {
  const { t } = useT()
  if (!data.length) return <p className="text-muted text-sm">{t('analytics_no_data')}</p>

  return (
    <div className="space-y-1.5">
      {data.map(({ key, count, label, tooltip, barClass }) => {
        const pct = maxVal > 0 ? (count / maxVal) * 100 : 0
        const isSelected = selectedBar === key
        const displayLabel = label ?? shortLabel(key, t)
        const Row = onBarClick ? 'button' : 'div'
        return (
          <Row
            key={key}
            {...(onBarClick ? {
              type: 'button' as const,
              'aria-pressed': isSelected,
              'aria-label': t('analytics_bar_aria', { label: displayLabel, count }),
              onClick: () => onBarClick(key),
            } : {})}
            className={`w-full text-start flex flex-col sm:flex-row sm:items-center gap-1 sm:gap-3 rounded-lg px-2.5 sm:px-3 py-1.5 transition-colors ${
              onBarClick ? 'hover:bg-white/5' : ''
            } ${isSelected ? 'bg-hayaa-gold/10 ring-1 ring-hayaa-gold/30' : ''}`}
          >
            <div className="flex items-center justify-between gap-2 sm:w-52 sm:flex-shrink-0">
              <span className="text-xs text-gray-200 sm:text-gray-300 truncate" title={tooltip ?? label ?? key}>
                {displayLabel}
              </span>
              <span className="sm:hidden text-xs text-gray-400 tabular-nums flex-shrink-0">{count}</span>
            </div>
            <div className="w-full sm:flex-1 h-2 sm:h-2.5 bg-hayaa-border rounded-full overflow-hidden">
              <div
                className={`h-full ${barClass ?? colorClass} rounded-full transition-all duration-300`}
                style={{ width: `${pct}%` }}
              />
            </div>
            <div className="hidden sm:block w-12 text-end text-xs text-gray-400 flex-shrink-0 tabular-nums">{count}</div>
          </Row>
        )
      })}
    </div>
  )
}

// Expandable hierarchical horizontal bar chart for Analytics (top groups -> sub-groups -> individual labels)
function TreeBarChart({
  roots,
  countMap,
  selectedSet,
  drillLabel,
  severities,
  onToggleGroup,
  onLeafClick,
}: {
  roots: ResolvedTreeNode[]
  countMap: Record<string, number>
  selectedSet: ReadonlySet<string>
  drillLabel: string | null
  severities?: Record<string, string>
  onToggleGroup: (labels: string[]) => void
  onLeafClick: (label: string) => void
}) {
  const { t } = useT()
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set())
  if (!roots.length) return <p className="text-muted text-sm">{t('analytics_no_data')}</p>

  const sumOf = (labels: readonly string[]) => labels.reduce((acc, l) => acc + (countMap[l] ?? 0), 0)
  const rootMax = Math.max(1, ...roots.map(r => sumOf(r.allLabels)))

  const toggleOpen = (id: string) => {
    setExpanded(prev => {
      const next = new Set(prev)
      next.has(id) ? next.delete(id) : next.add(id)
      return next
    })
  }

  const renderBranch = (node: ResolvedTreeNode, depth: number, siblingMax: number) => {
    const total = sumOf(node.allLabels)
    const pct = siblingMax > 0 ? (total / siblingMax) * 100 : 0
    const isOpen = expanded.has(node.id)
    const allSel = node.allLabels.length > 0 && node.allLabels.every(l => selectedSet.has(l))
    const someSel = !allSel && node.allLabels.some(l => selectedSet.has(l))
    const name = t(node.nameKey)
    const childMax = Math.max(
      1,
      ...node.children.map(c => sumOf(c.allLabels)),
      ...node.directLabels.map(l => countMap[l] ?? 0),
    )

    return (
      <div key={node.id} className={depth === 0 ? 'rounded-lg border border-hayaa-border/60 bg-hayaa-dark/30 overflow-hidden' : ''}>
        <div
          className={`flex items-center gap-1 px-2 py-1.5 transition-colors ${
            depth === 1 ? 'ps-6' : ''
          } ${allSel ? 'bg-hayaa-gold/10 ring-1 ring-inset ring-hayaa-gold/30' : someSel ? 'bg-hayaa-gold/5' : 'hover:bg-white/5'}`}
        >
          <button
            type="button"
            onClick={() => toggleOpen(node.id)}
            aria-expanded={isOpen}
            aria-label={isOpen ? t('tree_collapse_aria', { name }) : t('tree_expand_aria', { name })}
            className="p-1 text-gray-400 hover:text-gray-200 rounded flex-shrink-0"
          >
            <ChevronRight size={14} className={`transition-transform ${isOpen ? 'rotate-90' : 'rtl:-scale-x-100'}`} />
          </button>
          <button
            type="button"
            onClick={() => onToggleGroup(node.allLabels)}
            aria-pressed={allSel}
            className="flex-1 min-w-0 text-start flex flex-col sm:flex-row sm:items-center gap-1 sm:gap-3 pe-1"
          >
            <div className="flex items-center justify-between gap-2 sm:w-48 sm:flex-shrink-0">
              <span className={`text-xs truncate ${depth === 0 ? 'font-semibold text-gray-100' : 'font-medium text-gray-200'}`}>
                {name}
              </span>
              <span className="sm:hidden text-xs text-gray-400 tabular-nums flex-shrink-0">{total}</span>
            </div>
            <div className="w-full sm:flex-1 h-2 sm:h-2.5 bg-hayaa-border rounded-full overflow-hidden">
              <div
                className={`h-full rounded-full transition-all duration-300 ${depth === 0 ? 'bg-hayaa-gold' : 'bg-hayaa-gold/75'}`}
                style={{ width: `${pct}%` }}
              />
            </div>
            <div className="hidden sm:block w-12 text-end text-xs text-gray-400 flex-shrink-0 tabular-nums">{total}</div>
          </button>
        </div>

        {isOpen && (
          <div className={`space-y-1 pb-1.5 ${depth === 0 ? 'border-t border-hayaa-border/50 pt-1' : 'pt-0.5'}`}>
            {[...node.children]
              .sort((a, b) => sumOf(b.allLabels) - sumOf(a.allLabels))
              .map(child => renderBranch(child, depth + 1, childMax))}
            {[...node.directLabels]
              .sort((a, b) => (countMap[b] ?? 0) - (countMap[a] ?? 0))
              .map(lbl => {
                const c = countMap[lbl] ?? 0
                const lpct = childMax > 0 ? (c / childMax) * 100 : 0
                const isSel = selectedSet.has(lbl) || drillLabel === lbl
                const tier = tierOfLabel(lbl, severities)
                const disp = shortLabel(lbl, t)
                return (
                  <button
                    key={lbl}
                    type="button"
                    onClick={() => onLeafClick(lbl)}
                    aria-pressed={isSel}
                    aria-label={t('analytics_bar_aria', { label: disp, count: c })}
                    className={`w-full text-start flex flex-col sm:flex-row sm:items-center gap-1 sm:gap-3 pe-3 py-1 rounded transition-colors ${
                      depth === 0 ? 'ps-8' : 'ps-11'
                    } ${isSel ? 'bg-hayaa-gold/10' : 'hover:bg-white/5'}`}
                  >
                    <div className="flex items-center justify-between gap-2 sm:w-44 sm:flex-shrink-0">
                      <span className="text-xs text-gray-300 truncate" title={prettyLabel(lbl, t)}>{disp}</span>
                      <span className="sm:hidden text-xs text-gray-400 tabular-nums flex-shrink-0">{c}</span>
                    </div>
                    <div className="w-full sm:flex-1 h-2 bg-hayaa-border rounded-full overflow-hidden">
                      <div
                        className={`h-full ${tierFillClass(tier)} rounded-full transition-all duration-300`}
                        style={{ width: `${lpct}%` }}
                      />
                    </div>
                    <div className="hidden sm:block w-12 text-end text-xs text-gray-400 flex-shrink-0 tabular-nums">{c}</div>
                  </button>
                )
              })}
          </div>
        )}
      </div>
    )
  }

  const orderedRoots = [...roots].sort((a, b) => sumOf(b.allLabels) - sumOf(a.allLabels))
  return <div className="space-y-1.5">{orderedRoots.map(r => renderBranch(r, 0, rootMax))}</div>
}

type SortKey = 'score' | 'added' | 'marked'
interface SortSpec { sort: SortKey; order: 'asc' | 'desc' }

const SORT_LABELS: Record<SortKey, TranslationKey> = {
  score: 'analytics_sort_score',
  added: 'analytics_sort_added',
  marked: 'analytics_sort_marked',
}

// Sort picker for a segment list: the key, plus a button flipping ascending/descending.
type Layout = 'list' | 'gallery'

/** List or gallery (large frames, #208) for the segment lists; the choice is remembered per browser. */
function LayoutToggle({ value, onChange }: { value: Layout; onChange: (next: Layout) => void }) {
  const { t } = useT()
  const btn = (id: Layout, label: string, Icon: typeof List) => (
    <button
      type="button"
      onClick={() => onChange(id)}
      aria-pressed={value === id}
      title={label}
      aria-label={label}
      className={`p-1.5 rounded-md transition-colors ${value === id ? 'bg-hayaa-gold text-black' : 'text-gray-400 hover:text-gray-100'}`}
    >
      <Icon size={14} />
    </button>
  )
  return (
    <div className="flex p-0.5 gap-0.5 rounded-lg bg-black/25 border border-hayaa-border">
      {btn('list', t('analytics_layout_list'), List)}
      {btn('gallery', t('analytics_layout_gallery'), LayoutGrid)}
    </div>
  )
}

function SortControl({ value, options, onChange }: {
  value: SortSpec
  options: SortKey[]
  onChange: (next: SortSpec) => void
}) {
  const { t } = useT()
  return (
    <div className="flex items-center gap-1.5 text-xs text-gray-400">
      <label htmlFor="segment-sort" className="sr-only">{t('analytics_sort_by')}</label>
      <select
        id="segment-sort"
        value={value.sort}
        onChange={e => onChange({ ...value, sort: e.target.value as SortKey })}
        className="bg-hayaa-card border border-hayaa-border rounded px-2 py-1 text-gray-200"
      >
        {options.map(k => <option key={k} value={k}>{t(SORT_LABELS[k])}</option>)}
      </select>
      <button
        type="button"
        onClick={() => onChange({ ...value, order: value.order === 'desc' ? 'asc' : 'desc' })}
        aria-label={value.order === 'desc' ? t('analytics_sort_desc') : t('analytics_sort_asc')}
        title={value.order === 'desc' ? t('analytics_sort_desc_title') : t('analytics_sort_asc_title')}
        className="px-2 py-1 rounded border border-hayaa-border text-gray-200 hover:bg-hayaa-card"
      >
        {value.order === 'desc' ? '↓' : '↑'}
      </button>
    </div>
  )
}

function Pager({ page, totalPages, onPage, compact = false }: {
  page: number
  totalPages: number
  onPage: (p: number) => void
  compact?: boolean
}) {
  const { t } = useT()
  if (totalPages <= 1) return null
  const btn = compact
    ? 'p-1 rounded hover:bg-white/5 disabled:opacity-40'
    : 'flex items-center gap-1 px-3 py-1.5 bg-hayaa-card border border-hayaa-border rounded-lg hover:text-white hover:border-gray-500 disabled:opacity-40 transition-colors'
  return (
    <div className={`flex items-center text-xs text-gray-400 ${compact ? "gap-2" : "gap-3 justify-center mt-4"}`}>
      <button onClick={() => onPage(Math.max(0, page - 1))} disabled={page === 0} className={btn} aria-label={t('analytics_prev_aria')}>
        <ChevronLeft size={compact ? 14 : 13} className="rtl:-scale-x-100" />{!compact && <> {t('analytics_prev')}</>}
      </button>
      <span>{page + 1} / {totalPages}</span>
      <button onClick={() => onPage(Math.min(totalPages - 1, page + 1))} disabled={page >= totalPages - 1} className={btn} aria-label={t('analytics_next_aria')}>
        {!compact && <>{t('analytics_next')} </>}<ChevronRight size={compact ? 14 : 13} className="rtl:-scale-x-100" />
      </button>
    </div>
  )
}

export default function Analytics() {
  const { t, formatDate } = useT()
  const { severities: liveSeverities, gen4Set } = useDetectorLabels()
  const [params, setParams] = useSearchParams()
  const tab: TabId = TABS.some(t => t.id === params.get('tab')) ? (params.get('tab') as TabId) : 'detections'
  const selectTab = (id: TabId) => setParams(id === 'detections' ? {} : { tab: id }, { replace: true })

  const [labelCounts, setLabelCounts] = useState<LabelCount[]>([])
  const [loadingLabels, setLoadingLabels] = useState(true)
  const [tierFilter, setTierFilter] = useState<'all' | SeverityTier>('all')
  const [engineFilter, setEngineFilter] = useState<'all' | 'gen4' | 'legacy'>('all')
  const [labelSearch, setLabelSearch] = useState('')
  const [showAllBars, setShowAllBars] = useState(false)
  const [chartView, setChartView] = useState<'auto' | 'tree' | 'flat'>('auto')

  // Drill-down: rating breakdown for a selected label
  const [drillLabel, setDrillLabel] = useState<string | null>(null)
  const [ratingCounts, setRatingCounts] = useState<RatingCount[]>([])
  const [loadingRatings, setLoadingRatings] = useState(false)

  // Multi-select filter
  const [selectedLabels, setSelectedLabels] = useState<string[]>([])

  // Segment list
  const [segments, setSegments] = useState<Segment[]>([])
  const [totalSegments, setTotalSegments] = useState(0)
  const [loadingSegments, setLoadingSegments] = useState(false)
  const [page, setPage] = useState(0)
  const [segSort, setSegSort] = useState<SortSpec>({ sort: 'score', order: 'desc' })

  // Per-segment state
  const [deletingSegs, setDeletingSegs] = useState<Record<number, boolean>>({})
  const [jumpingSegs, setJumpingSegs] = useState<Record<number, boolean>>({})
  const [previewSeg, setPreviewSeg] = useState<Segment | null>(null)
  const [layout, setLayoutState] = useState<Layout>(() => {
    // Storage can be unavailable (#117); the list is the default then.
    try { return localStorage.getItem('analytics.segmentLayout') === 'gallery' ? 'gallery' : 'list' } catch { return 'list' }
  })
  const setLayout = (next: Layout) => {
    setLayoutState(next)
    try { localStorage.setItem('analytics.segmentLayout', next) } catch { /* not remembered */ }
  }

  const loadLabels = useCallback(() => {
    api.get<{ labels: LabelCount[] }>('/api/analytics/labels')
      .then(d => setLabelCounts(d.labels))
      .finally(() => setLoadingLabels(false))
  }, [])

  // Load label counts on mount
  useEffect(() => { loadLabels() }, [loadLabels])

  // Load drill-down when a bar is clicked
  useEffect(() => {
    if (!drillLabel) { setRatingCounts([]); return }
    setLoadingRatings(true)
    api.get<{ ratings: RatingCount[] }>(`/api/analytics/labels/${encodeURIComponent(drillLabel)}/ratings`)
      .then(d => setRatingCounts(d.ratings))
      .finally(() => setLoadingRatings(false))
  }, [drillLabel])

  // `silent` is for live refetches (#116): the current list stays on screen and is
  // swapped when the data arrives, instead of blanking to "Loading…" (which reads
  // as a page reload, e.g. two seconds after marking a false positive).
  const segmentsCtl = useRef<AbortController | null>(null)
  const fetchSegments = useCallback(async (labels: string[], p: number, spec: SortSpec, silent = false) => {
    segmentsCtl.current?.abort()
    if (!labels.length) { setSegments([]); setTotalSegments(0); return }
    const controller = (segmentsCtl.current = new AbortController())
    if (!silent) setLoadingSegments(true)
    try {
      const d = await api.get<{ segments: Segment[]; total: number }>(
        `/api/analytics/segments?labels=${encodeURIComponent(labels.join(','))}&limit=${PAGE_SIZE}&offset=${p * PAGE_SIZE}&sort=${spec.sort}&order=${spec.order}`,
        { signal: controller.signal },
      )
      setSegments(d.segments)
      setTotalSegments(d.total)
    } catch (err: any) {
      if (err?.name !== 'AbortError') console.warn('Could not load segments:', err?.message)
    } finally {
      if (segmentsCtl.current === controller) setLoadingSegments(false)
    }
  }, [])

  // False positives tab (#117): every marked segment, newest mark first.
  const [fpSegments, setFpSegments] = useState<Segment[]>([])
  const [fpTotal, setFpTotal] = useState(0)
  // Marked by you, or rejected by the verifier (#165); counts are per kind whatever is shown.
  const [fpKind, setFpKind] = useState<'all' | 'marked' | 'verifier'>('all')
  const [fpCounts, setFpCounts] = useState({ marked: 0, verifier: 0 })
  const [fpPage, setFpPage] = useState(0)
  const [fpSort, setFpSort] = useState<SortSpec>({ sort: 'marked', order: 'desc' })
  const [loadingFp, setLoadingFp] = useState(false)
  const fpCtl = useRef<AbortController | null>(null)
  const fetchFalsePositives = useCallback(async (p: number, spec: SortSpec, silent = false, kind = 'all') => {
    fpCtl.current?.abort()
    const controller = (fpCtl.current = new AbortController())
    if (!silent) setLoadingFp(true)
    try {
      const d = await api.get<{ segments: Segment[]; total: number; counts?: { marked: number; verifier: number } }>(
        `/api/analytics/false-positives?limit=${PAGE_SIZE}&offset=${p * PAGE_SIZE}&sort=${spec.sort}&order=${spec.order}&kind=${kind}`,
        { signal: controller.signal },
      )
      setFpSegments(d.segments)
      setFpTotal(d.total)
      if (d.counts) setFpCounts(d.counts)
    } catch (err: any) {
      if (err?.name !== 'AbortError') console.warn('Could not load false positives:', err?.message)
    } finally {
      if (fpCtl.current === controller) setLoadingFp(false)
    }
  }, [])
  // Loads when the tab opens and on page or sort changes; nothing is fetched for other tabs.
  useEffect(() => {
    if (tab === 'false-positives') fetchFalsePositives(fpPage, fpSort, false, fpKind)
  }, [tab, fpPage, fpSort, fpKind, fetchFalsePositives])
  useEffect(() => () => { segmentsCtl.current?.abort(); fpCtl.current?.abort() }, [])

  // Single effect handles both label changes (reset to page 0) and page navigation.
  // A ref tracks the previous labels so we can distinguish the two cases and avoid
  // the race condition that occurs when two separate effects both depend on selectedLabels:
  // the page effect would fire with the stale page number while the labels effect resets
  // to 0, producing two concurrent fetches whose results arrive in arbitrary order.
  const prevLabelsRef = useRef<string>('')
  useEffect(() => {
    const labelsKey = selectedLabels.join(',')
    if (labelsKey !== prevLabelsRef.current) {
      // Labels changed — always go back to page 0.
      prevLabelsRef.current = labelsKey
      setPage(0)
      fetchSegments(selectedLabels, 0, segSort)
    } else {
      // Only the page or sort changed — fetch the requested page.
      fetchSegments(selectedLabels, page, segSort)
    }
  }, [page, selectedLabels, segSort, fetchSegments])

  // Live (#89): scans, imports and deletes change label counts and the segment
  // list. Debounced generously: a scan writes segments in bursts.
  const liveView = useRef({ selectedLabels, page, tab, fpPage, segSort, fpSort, fpKind })
  liveView.current = { selectedLabels, page, tab, fpPage, segSort, fpSort, fpKind }
  useLiveRefresh(['segments_changed'], () => {
    const v = liveView.current
    loadLabels()
    fetchSegments(v.selectedLabels, v.page, v.segSort, true)
    if (v.tab === 'false-positives') fetchFalsePositives(v.fpPage, v.fpSort, true, v.fpKind)
  }, { debounceMs: 2000 })

  const toggleLabel = (label: string) => {
    setSelectedLabels(prev =>
      prev.includes(label) ? prev.filter(l => l !== label) : [...prev, label]
    )
  }

  const handleBarClick = (key: string) => {
    setDrillLabel(prev => (prev === key ? null : key))
    // Also toggle in filter
    toggleLabel(key)
  }

  // This list shows active detections only, so a marked segment leaves it, as on
  // delete; the mark can be undone from Browse or the False positives tab.
  // Swap in the corrected labels without a refetch; the live refresh that follows
  // drops the row if it no longer matches the selected labels.
  const relabelInPlace = (id: number, labels: string, severity?: string) => {
    const apply = (list: Segment[]) => list.map(s => (s.id === id ? { ...s, labels, ...(severity ? { severity } : {}) } : s))
    setSegments(apply)
    setFpSegments(apply)
  }

  const dropFromList = (seg: Segment) => {
    setSegments(prev => prev.filter(s => s.id !== seg.id))
    setTotalSegments(t => Math.max(0, t - 1))
    setLabelCounts(prev => {
      const tokens = (seg.labels || '').split(',').map(l => l.trim()).filter(Boolean)
      return prev.map(lc =>
        tokens.includes(lc.label) ? { ...lc, count: Math.max(0, lc.count - 1) } : lc
      ).filter(lc => lc.count > 0)
    })
  }

  // Undo on the False positives tab: the segment is active again, so it leaves this list.
  const dropFromFalsePositives = (seg: Segment) => {
    setFpSegments(prev => prev.filter(s => s.id !== seg.id))
    setFpTotal(t => Math.max(0, t - 1))
  }

  const deleteSeg = async (seg: Segment) => {
    setDeletingSegs(d => ({ ...d, [seg.id]: true }))
    try {
      await api.delete(`/api/segments/${seg.id}`)
      if (seg.false_positive) dropFromFalsePositives(seg)
      else dropFromList(seg)
    } finally {
      setDeletingSegs(d => ({ ...d, [seg.id]: false }))
    }
  }

  const jumpSeg = async (seg: Segment) => {
    setJumpingSegs(j => ({ ...j, [seg.id]: true }))
    try {
      const d = await api.post<{ ok: boolean; client: string; user: string; seek_to_ms: number }>(
        `/api/segments/${seg.id}/jump`
      )
      if (d.ok) {
        toast.success(t('analytics_jump_success', { time: msToTimecode(d.seek_to_ms), client: d.client, user: d.user }))
      }
    } catch (err: any) {
      toast.error(err?.message || t('analytics_jump_error'))
    } finally {
      setJumpingSegs(j => ({ ...j, [seg.id]: false }))
    }
  }

  const onCardChange = (seg: Segment, next: CardSegment) => {
    if ((next.labels ?? '') !== (seg.labels ?? '') || (next.severity && next.severity !== seg.severity)) {
      relabelInPlace(seg.id, next.labels ?? '', next.severity)
    }
    if (!!next.false_positive !== !!seg.false_positive) {
      // Marking drops it from the detections list; undoing drops it from the false-positives list.
      if (seg.false_positive) dropFromFalsePositives(seg)
      else dropFromList(seg)
    }
  }
  const onCardDeleted = (seg: Segment) => {
    if (seg.false_positive) dropFromFalsePositives(seg)
    else dropFromList(seg)
  }
  const renderGallery = (list: Segment[]) => (
    <div className="grid gap-3 grid-cols-[repeat(auto-fill,minmax(300px,1fr))]">
      {list.map(seg => (
        <SegmentCard
          key={seg.id}
          seg={{ ...seg, created_at: '' } as CardSegment}
          caption={
            <span title={seg.title}>
              {seg.title}
              {seg.marked_at && <span className="ms-2 text-xs text-amber-300/80">{t('analytics_marked_at', { date: formatMarkedAt(seg.marked_at, formatDate) })}</span>}
            </span>
          }
          onPreview={() => setPreviewSeg(seg)}
          onChange={next => onCardChange(seg, next)}
          onDeleted={() => onCardDeleted(seg)}
        />
      ))}
    </div>
  )

  const renderRow = (seg: Segment) => (
                <div
                  key={seg.id}
                  className="bg-hayaa-card border border-hayaa-border rounded-xl overflow-hidden flex flex-col sm:flex-row"
                >
                  {/* Poster + thumbnail side-by-side on mobile */}
                  <div className="flex sm:flex-col">
                    {/* Poster */}
                    {seg.poster_url ? (
                      <img
                        src={seg.poster_url}
                        alt=""
                        loading="lazy"
                        className="w-12 sm:w-20 object-cover bg-hayaa-border flex-shrink-0"
                        style={{ minHeight: '48px' }}
                        onError={e => { (e.target as HTMLImageElement).style.display = 'none' }}
                      />
                    ) : (
                      <div className="w-12 sm:w-20 bg-hayaa-border/50 flex-shrink-0" />
                    )}
                  </div>
                  {/* Thumbnail */}
                  <HoverPreview src={seg.hover_url} className="w-full sm:w-36 flex-shrink-0 bg-black">
                    {seg.has_thumbnail ? (
                      <img
                        src={seg.thumbnail_url}
                        alt={t('analytics_flagged_frame')}
                        loading="lazy"
                        className="w-full object-cover"
                        style={{ height: '100px' }}
                      />
                    ) : (
                      <div className="w-full flex items-center justify-center text-muted" style={{ height: '100px' }}>
                        <AlertTriangle size={18} />
                      </div>
                    )}
                    <div className="absolute bottom-0.5 start-0.5 bg-black/70 text-[10px] text-gray-300 px-1 py-0.5 rounded">
                      {Math.round(seg.confidence * 100)}%
                    </div>
                    <ThumbnailTime ms={seg.thumbnail_ms} />
                  </HoverPreview>

                  {/* Info + actions */}
                  <div className="flex-1 p-3 flex flex-col justify-between min-w-0">
                    <div>
                      <p className="text-sm text-gray-100 truncate font-medium" title={seg.title}>
                        {seg.title}
                      </p>
                      <div className="flex flex-wrap items-center gap-2 mt-1">
                        <span className="font-mono text-xs text-hayaa-gold" dir="ltr">
                          {msToTimecode(seg.start_ms)} → {msToTimecode(seg.end_ms)}
                        </span>
                        <span className="text-xs text-muted">
                          ({t('common_seconds_short', { count: Math.round((seg.end_ms - seg.start_ms) / 1000) })})
                        </span>
                        <SeverityBadge severity={seg.severity} />
                        {seg.false_positive && <FalsePositiveTag autoRejected={seg.auto_rejected} />}
                        {seg.content_rating && (
                          <span className="text-xs text-gray-400 bg-white/5 px-1.5 py-0.5 rounded">
                            {seg.content_rating}
                          </span>
                        )}
                        <SegmentOriginBadge seg={seg} />
                        {seg.marked_at && (
                          <span className="text-xs text-amber-300/80">{t('analytics_marked_at', { date: formatMarkedAt(seg.marked_at, formatDate) })}</span>
                        )}
                      </div>
                      {/* Label chips */}
                      {seg.labels && (
                        <LabelChips
                          labels={seg.labels.split(',').map(l => l.trim()).filter(Boolean)}
                          activeLabels={selectedLabels}
                          maxVisible={6}
                          size="xxs"
                          className="mt-1.5"
                        />
                      )}
                    </div>
                    <div className="flex items-center gap-1 mt-2">
                      <button
                        onClick={() => setPreviewSeg(seg)}
                        title={t('analytics_preview_seg')}
                        className="p-1.5 text-gray-400 hover:text-green-400 hover:bg-green-400/10 rounded transition-colors"
                      >
                        <Play size={14} />
                      </button>
                      <button
                        onClick={() => jumpSeg(seg)}
                        disabled={jumpingSegs[seg.id]}
                        title={t('analytics_jump_seg')}
                        className="p-1.5 text-gray-400 hover:text-hayaa-gold hover:bg-hayaa-gold/10 rounded transition-colors disabled:opacity-40"
                      >
                        <SkipForward size={14} />
                      </button>
                      <RelabelButton seg={seg} onChange={relabelInPlace} />
                      <FalsePositiveButton
                        seg={seg}
                        onChange={(_, fp) => { if (seg.false_positive ? !fp : fp) (seg.false_positive ? dropFromFalsePositives : dropFromList)(seg) }}
                      />
                      <button
                        onClick={() => deleteSeg(seg)}
                        disabled={deletingSegs[seg.id]}
                        title={t('analytics_delete_seg')}
                        className="p-1.5 text-gray-400 hover:text-red-400 hover:bg-red-400/10 rounded transition-colors disabled:opacity-40"
                      >
                        <Trash2 size={14} />
                      </button>
                    </div>
                  </div>
                </div>
  )

  const hasGen4Labels = useMemo(() => labelCounts.some(lc => isGen4Label(lc.label, gen4Set)), [labelCounts, gen4Set])
  const hasLegacyLabels = useMemo(() => labelCounts.some(lc => !isGen4Label(lc.label, gen4Set)), [labelCounts, gen4Set])
  const filteredLabelCounts = useMemo(() => {
    const q = labelSearch.trim().toLowerCase()
    return labelCounts.filter(lc => {
      const gen4 = isGen4Label(lc.label, gen4Set)
      if (engineFilter === 'gen4' && !gen4) return false
      if (engineFilter === 'legacy' && gen4) return false
      if (tierFilter !== 'all' && tierOfLabel(lc.label, liveSeverities) !== tierFilter) return false
      if (q) {
        const matches =
          shortLabel(lc.label, t).toLowerCase().includes(q)
          || prettyLabel(lc.label, t).toLowerCase().includes(q)
          || lc.label.toLowerCase().includes(q)
        if (!matches) return false
      }
      return true
    })
  }, [labelCounts, gen4Set, engineFilter, tierFilter, liveSeverities, labelSearch, t])

  const BAR_LIMIT = 15
  const visibleBars = showAllBars ? filteredLabelCounts : filteredLabelCounts.slice(0, BAR_LIMIT)
  const maxLabelCount = filteredLabelCounts[0]?.count ?? 0
  const maxRatingCount = ratingCounts[0]?.count ?? 0
  const totalPages = Math.ceil(totalSegments / PAGE_SIZE)

  const countMap = useMemo(
    () => Object.fromEntries(filteredLabelCounts.map(lc => [lc.label, lc.count])),
    [filteredLabelCounts],
  )
  const filteredLabelsOnly = useMemo(() => filteredLabelCounts.map(lc => lc.label), [filteredLabelCounts])
  const chartTreeRoots = useMemo(
    () => buildLabelTree(filteredLabelsOnly, liveSeverities),
    [filteredLabelsOnly, liveSeverities],
  )
  const selectedSet = useMemo(() => new Set(selectedLabels), [selectedLabels])
  const summaryChips = useMemo(
    () => summarizeSelectedLabels(selectedSet, labelCounts.map(lc => lc.label), t, liveSeverities),
    [selectedSet, labelCounts, t, liveSeverities],
  )
  const useTreeChart = chartView === 'tree' || (chartView === 'auto' && labelCounts.length > 6 && !labelSearch.trim())

  const toggleGroupLabels = (labels: string[]) => {
    const allOn = labels.length > 0 && labels.every(l => selectedSet.has(l))
    setSelectedLabels(prev => {
      const next = new Set(prev)
      if (allOn) {
        for (const l of labels) next.delete(l)
      } else {
        for (const l of labels) next.add(l)
      }
      return Array.from(next)
    })
  }

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-bold text-gray-100">{t('analytics_title')}</h1>

      {/* Tabs (#117) */}
      <div role="tablist" aria-label={t('analytics_tabs_aria')} className="flex gap-1 border-b border-hayaa-border overflow-x-auto">
        {TABS.map(tabItem => (
          <button
            key={tabItem.id}
            role="tab"
            aria-selected={tab === tabItem.id}
            onClick={() => selectTab(tabItem.id)}
            className={`px-4 py-2 text-sm whitespace-nowrap border-b-2 -mb-px transition-colors ${
              tab === tabItem.id
                ? 'border-hayaa-gold text-hayaa-gold font-medium'
                : 'border-transparent text-gray-400 hover:text-gray-200'
            }`}
          >
            {t(tabItem.labelKey)}
          </button>
        ))}
      </div>

      {tab === 'detections' && (
        <>
          <CollapsibleSection id="analytics.labels" title={t('analytics_sec_labels')} hint={t('analytics_sec_labels_hint')}>
            {loadingLabels ? (
              <p className="text-muted text-sm">{t('common_loading')}</p>
            ) : (
              <div className="space-y-3">
                {labelCounts.length > 6 && (
                  <div className="flex flex-wrap items-center gap-2">
                    <div className="flex flex-wrap items-center gap-1">
                      <button
                        type="button"
                        onClick={() => setTierFilter('all')}
                        aria-pressed={tierFilter === 'all'}
                        className={`text-xs px-2.5 py-1 rounded-full border transition-colors ${tierFilter === 'all' ? 'bg-hayaa-gold/25 border-hayaa-gold/60 text-hayaa-gold font-medium' : 'border-hayaa-border text-gray-400 hover:text-gray-200'}`}
                      >
                        {t('filter_tier_all')}
                      </button>
                      {ALL_TIERS.map(tier => (
                        <button
                          key={tier}
                          type="button"
                          onClick={() => setTierFilter(cur => (cur === tier ? 'all' : tier))}
                          aria-pressed={tierFilter === tier}
                          className={`text-xs px-2.5 py-1 rounded-full border transition-colors ${tierChipClass(tier, tierFilter === tier)}`}
                        >
                          {t(TIER_LABEL_KEY[tier])}
                        </button>
                      ))}
                    </div>
                    {hasGen4Labels && hasLegacyLabels && (
                      <div className="flex p-0.5 gap-0.5 rounded-lg bg-black/25 border border-hayaa-border">
                        {(['all', 'gen4', 'legacy'] as const).map(eng => (
                          <button
                            key={eng}
                            type="button"
                            onClick={() => setEngineFilter(eng)}
                            aria-pressed={engineFilter === eng}
                            className={`px-2 py-0.5 text-xs rounded-md transition-colors ${engineFilter === eng ? 'bg-hayaa-gold text-black font-semibold' : 'text-gray-400 hover:text-gray-100'}`}
                          >
                            {t(eng === 'all' ? 'analytics_engine_all' : eng === 'gen4' ? 'analytics_engine_gen4' : 'analytics_engine_legacy')}
                          </button>
                        ))}
                      </div>
                    )}
                    <div className="flex p-0.5 gap-0.5 rounded-lg bg-black/25 border border-hayaa-border">
                      {(['tree', 'flat'] as const).map(mode => (
                        <button
                          key={mode}
                          type="button"
                          onClick={() => setChartView(mode)}
                          aria-pressed={useTreeChart ? mode === 'tree' : mode === 'flat'}
                          className={`px-2 py-0.5 text-xs rounded-md transition-colors ${(useTreeChart ? mode === 'tree' : mode === 'flat') ? 'bg-hayaa-gold text-black font-semibold' : 'text-gray-400 hover:text-gray-100'}`}
                        >
                          {t(mode === 'tree' ? 'analytics_view_tree' : 'analytics_view_flat')}
                        </button>
                      ))}
                    </div>
                    <div className="relative flex-1 min-w-[160px] sm:max-w-xs sm:ms-auto">
                      <Search size={13} className="absolute start-2.5 top-1/2 -translate-y-1/2 text-muted pointer-events-none" />
                      <input
                        type="search"
                        value={labelSearch}
                        onChange={e => setLabelSearch(e.target.value)}
                        placeholder={t('analytics_search_labels')}
                        className="w-full ps-7 pe-2 py-1 bg-hayaa-dark border border-hayaa-border rounded-lg text-xs text-gray-200 placeholder-muted focus:border-hayaa-gold/50"
                      />
                    </div>
                  </div>
                )}
                {useTreeChart ? (
                  <TreeBarChart
                    roots={chartTreeRoots}
                    countMap={countMap}
                    selectedSet={selectedSet}
                    drillLabel={drillLabel}
                    severities={liveSeverities}
                    onToggleGroup={toggleGroupLabels}
                    onLeafClick={handleBarClick}
                  />
                ) : (
                  <>
                    <BarChart
                      data={visibleBars.map(lc => {
                        const tier = tierOfLabel(lc.label, liveSeverities)
                        return {
                          key: lc.label,
                          count: lc.count,
                          tooltip: prettyLabel(lc.label, t),
                          barClass: tierFillClass(tier),
                        }
                      })}
                      maxVal={maxLabelCount}
                      selectedBar={drillLabel}
                      onBarClick={handleBarClick}
                    />
                    {filteredLabelCounts.length > BAR_LIMIT && (
                      <button
                        type="button"
                        onClick={() => setShowAllBars(v => !v)}
                        className="btn-outline text-xs"
                      >
                        {showAllBars
                          ? t('analytics_show_top_labels', { count: BAR_LIMIT })
                          : t('analytics_show_all_labels', { count: filteredLabelCounts.length })}
                      </button>
                    )}
                  </>
                )}
              </div>
            )}
          </CollapsibleSection>

          {/* ── Drill-down: segments per rating for selected label ────────────── */}
          {drillLabel && (
            <section className="bg-hayaa-card border border-hayaa-gold/30 rounded-xl p-4">
              <div className="flex items-center justify-between mb-4">
                <h2 className="text-sm font-semibold text-gray-300">
                  <span className="text-hayaa-gold">{shortLabel(drillLabel, t)}</span>
                  <span className="text-muted font-normal ms-2">{t('analytics_by_rating')}</span>
                </h2>
                <button
                  onClick={() => setDrillLabel(null)}
                  aria-label={t('common_close')}
                  className="p-1 text-gray-400 hover:text-gray-300 rounded transition-colors"
                >
                  <X size={14} />
                </button>
              </div>
              {loadingRatings ? (
                <p className="text-muted text-sm">{t('common_loading')}</p>
              ) : (
                <BarChart
                  data={ratingCounts.map(rc => ({ key: rc.content_rating, count: rc.count, label: rc.content_rating || t('analytics_unrated') }))}
                  maxVal={maxRatingCount}
                  colorClass="bg-blue-500"
                />
              )}
            </section>
          )}


          <CollapsibleSection id="analytics.filter" title={t('analytics_sec_filter')}>
            {summaryChips.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 mb-3">
                {summaryChips.map(chip => (
                  <span
                    key={chip.key}
                    className="inline-flex items-center gap-1 text-xs ps-2.5 pe-1.5 py-0.5 rounded-full bg-hayaa-gold/15 text-hayaa-gold border border-hayaa-gold/40"
                  >
                    {chip.text}
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedLabels(prev => prev.filter(l => !chip.labels.includes(l)))
                      }}
                      aria-label={t('filter_remove_aria', { text: chip.text })}
                      className="p-0.5 rounded-full hover:bg-hayaa-gold/20"
                    >
                      <X size={11} />
                    </button>
                  </span>
                ))}
                <button
                  type="button"
                  onClick={() => setSelectedLabels([])}
                  className="text-xs text-gray-400 hover:text-gray-200 px-1"
                >
                  {t('common_clear_all')}
                </button>
              </div>
            )}
            <LabelTreeFilter
              availableLabels={filteredLabelsOnly}
              selected={selectedSet}
              onChange={next => setSelectedLabels(Array.from(next))}
              counts={countMap}
              maxHeightClass="max-h-80"
            />
          </CollapsibleSection>

          {/* ── Segment list for selected labels ─────────────────────────────── */}
          {selectedLabels.length > 0 && (
            <section>
              <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
                <h2 className="text-sm font-semibold text-gray-400 uppercase tracking-wide">
                  {t('analytics_segments_heading')}
                  {!loadingSegments && (
                    <span className="ms-2 text-muted normal-case font-normal">
                      {t('analytics_total_count', { count: totalSegments })}
                    </span>
                  )}
                </h2>
                <div className="flex flex-wrap items-center gap-2">
                  <LayoutToggle value={layout} onChange={setLayout} />
                  <SortControl value={segSort} options={['score', 'added']} onChange={next => { setSegSort(next); setPage(0) }} />
                  <Pager page={page} totalPages={totalPages} onPage={setPage} compact />
                </div>
              </div>

              {loadingSegments ? (
                <p className="text-muted text-sm">{t('common_loading')}</p>
              ) : segments.length === 0 ? (
                <p className="text-muted text-sm">{t('analytics_no_segs_for_labels')}</p>
              ) : (
                layout === 'gallery' ? renderGallery(segments) : (
                  <div className="space-y-2">
                    {segments.map(seg => renderRow(seg))}
                  </div>
                )
              )}

              <Pager page={page} totalPages={totalPages} onPage={setPage} />
            </section>
          )}

        </>
      )}

      {tab === 'skips' && <SkipAnalytics />}

      {tab === 'accuracy' && (
        <CollapsibleSection id="analytics.accuracy" title={t('analytics_sec_accuracy')} hint={t('analytics_sec_accuracy_hint')}>
          <DetectionAccuracy />
        </CollapsibleSection>
      )}

      {tab === 'false-positives' && (
          <section>
            <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
              <p className="text-xs text-muted min-w-0 flex-1 basis-64">
                {t('analytics_fp_desc')}
                {!loadingFp && <span className="ms-2 text-muted">{t('analytics_total_count', { count: fpTotal })}</span>}
              </p>
              <div className="flex items-center gap-3 shrink-0">
                <select
                  value={fpKind}
                  onChange={e => { setFpKind(e.target.value as typeof fpKind); setFpPage(0) }}
                  aria-label={t('analytics_fp_show_aria')}
                  className="bg-hayaa-card border border-hayaa-border rounded-lg px-2 py-1.5 text-xs text-gray-300"
                >
                  <option value="all">{t('analytics_fp_all', { count: fpCounts.marked + fpCounts.verifier })}</option>
                  <option value="marked">{t('analytics_fp_marked', { count: fpCounts.marked })}</option>
                  <option value="verifier">{t('analytics_fp_verifier', { count: fpCounts.verifier })}</option>
                </select>
                <LayoutToggle value={layout} onChange={setLayout} />
                <SortControl value={fpSort} options={['marked', 'score', 'added']} onChange={next => { setFpSort(next); setFpPage(0) }} />
                <Pager page={fpPage} totalPages={Math.ceil(fpTotal / PAGE_SIZE)} onPage={setFpPage} compact />
              </div>
            </div>
            {loadingFp ? (
              <p className="text-muted text-sm">{t('common_loading')}</p>
            ) : fpSegments.length === 0 ? (
              <p className="text-muted text-sm">{t('analytics_fp_empty')}</p>
            ) : (
              layout === 'gallery' ? renderGallery(fpSegments) : (
                <div className="space-y-2">
                  {fpSegments.map(seg => renderRow(seg))}
                </div>
              )
            )}
            <Pager page={fpPage} totalPages={Math.ceil(fpTotal / PAGE_SIZE)} onPage={setFpPage} />
          </section>
      )}

      {/* ── Segment preview modal ─────────────────────────────────────────── */}
      {previewSeg && (
        <Modal
          title={previewSeg.title}
          subtitle={
            <div className="flex flex-wrap items-center gap-1.5 mt-0.5">
              <span dir="ltr">{msToTimecode(previewSeg.start_ms)} → {msToTimecode(previewSeg.end_ms)}</span>
              <SeverityBadge severity={previewSeg.severity} />
              <LabelChips labels={(previewSeg.labels || '').split(',').map(l => l.trim()).filter(Boolean)} size="xxs" />
            </div>
          }
          size="xl"
          onClose={() => setPreviewSeg(null)}
        >
          <SegmentPlayer segmentId={previewSeg.id} className="max-h-[70vh]" />
        </Modal>
      )}
    </div>
  )
}
