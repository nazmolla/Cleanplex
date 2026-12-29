import { useMemo, useState } from 'react'
import { Check, ChevronRight, Minus, Search, X } from 'lucide-react'
import { useT } from '../i18n'
import { prettyLabel, shortLabel } from '../utils/labels'
import { tierChipClass, tierOfLabel, useDetectorLabels } from '../utils/labelMeta'
import { buildLabelTree, type ResolvedTreeNode } from '../utils/labelTree'

interface Props {
  /** Available label codes in the current scope. */
  availableLabels: readonly string[]
  /** Currently selected label codes. */
  selected: ReadonlySet<string>
  /** Replace the full selected label set. */
  onChange: (next: Set<string>) => void
  /** Optional per-label segment counts (displayed on leaves and rolled up on parents). */
  counts?: Readonly<Record<string, number>>
  /** Show search box when there are many labels (defaults to true). */
  searchable?: boolean
  /** Max height of the scrollable tree body (Tailwind class). */
  maxHeightClass?: string
}

function nodeMatches(
  node: ResolvedTreeNode,
  q: string,
  t: ReturnType<typeof useT>['t'],
): boolean {
  if (!q) return true
  if (t(node.nameKey).toLowerCase().includes(q)) return true
  if (node.directLabels.some(l =>
    shortLabel(l, t).toLowerCase().includes(q)
    || prettyLabel(l, t).toLowerCase().includes(q)
    || l.toLowerCase().includes(q),
  )) return true
  return node.children.some(c => nodeMatches(c, q, t))
}

function filterTreeByQuery(
  nodes: ResolvedTreeNode[],
  q: string,
  t: ReturnType<typeof useT>['t'],
): ResolvedTreeNode[] {
  if (!q) return nodes
  const out: ResolvedTreeNode[] = []
  for (const n of nodes) {
    if (t(n.nameKey).toLowerCase().includes(q)) {
      out.push(n)
      continue
    }
    const matchingChildren = filterTreeByQuery(n.children, q, t)
    const matchingDirect = n.directLabels.filter(l =>
      shortLabel(l, t).toLowerCase().includes(q)
      || prettyLabel(l, t).toLowerCase().includes(q)
      || l.toLowerCase().includes(q),
    )
    const allLabels = [...matchingDirect, ...matchingChildren.flatMap(c => c.allLabels)]
    if (allLabels.length > 0) {
      out.push({ ...n, directLabels: matchingDirect, children: matchingChildren, allLabels })
    }
  }
  return out
}

function TriBox({ state }: { state: 'all' | 'some' | 'none' }) {
  return (
    <span
      aria-hidden="true"
      className={`w-4 h-4 rounded flex items-center justify-center flex-shrink-0 border transition-colors ${
        state === 'none'
          ? 'border-gray-500 bg-transparent'
          : 'border-hayaa-gold bg-hayaa-gold text-black'
      }`}
    >
      {state === 'all' && <Check size={11} strokeWidth={3} />}
      {state === 'some' && <Minus size={11} strokeWidth={3} />}
    </span>
  )
}

/**
 * Collapsible 3-level label filter tree for Browse and Analytics.
 * Starts collapsed to the 4 top-level groups when > 6 labels are present so desktop and mobile
 * stay clean; auto-expands tiny scopes (<= 6 labels) and active search matches.
 */
export default function LabelTreeFilter({
  availableLabels,
  selected,
  onChange,
  counts,
  searchable = true,
  maxHeightClass = 'max-h-72',
}: Props) {
  const { t } = useT()
  const { severities } = useDetectorLabels()
  const [query, setQuery] = useState('')
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set())

  const roots = useMemo(
    () => buildLabelTree(availableLabels, severities),
    [availableLabels, severities],
  )
  const q = query.trim().toLowerCase()
  const visibleRoots = useMemo(() => filterTreeByQuery(roots, q, t), [roots, q, t])
  const autoExpandAll = Boolean(q) || availableLabels.length <= 6

  const toggleExpand = (id: string) => {
    setExpanded(prev => {
      const next = new Set(prev)
      next.has(id) ? next.delete(id) : next.add(id)
      return next
    })
  }

  const toggleNodeLabels = (labels: readonly string[]) => {
    const allOn = labels.length > 0 && labels.every(l => selected.has(l))
    const next = new Set(selected)
    if (allOn) {
      for (const l of labels) next.delete(l)
    } else {
      for (const l of labels) next.add(l)
    }
    onChange(next)
  }

  const toggleLeaf = (label: string) => {
    const next = new Set(selected)
    next.has(label) ? next.delete(label) : next.add(label)
    onChange(next)
  }

  const countOf = (labels: readonly string[]): number | null => {
    if (!counts) return null
    let sum = 0
    for (const l of labels) sum += counts[l] ?? 0
    return sum
  }

  const renderNode = (node: ResolvedTreeNode, depth: number) => {
    const pickedCount = node.allLabels.filter(l => selected.has(l)).length
    const state: 'all' | 'some' | 'none' =
      pickedCount === 0 ? 'none' : pickedCount === node.allLabels.length ? 'all' : 'some'
    const isOpen = autoExpandAll || expanded.has(node.id)
    const totalCount = countOf(node.allLabels)
    const labelText = t(node.nameKey)

    return (
      <div key={node.id} className={depth === 0 ? 'border border-hayaa-border/70 rounded-lg bg-hayaa-dark/40 overflow-hidden' : ''}>
        <div
          className={`flex items-center gap-1.5 px-2 py-1.5 min-h-[34px] ${
            depth === 0 ? 'hover:bg-white/[0.04]' : 'ps-5 hover:bg-white/[0.03]'
          }`}
        >
          <button
            type="button"
            onClick={() => toggleExpand(node.id)}
            aria-expanded={isOpen}
            aria-label={isOpen ? t('tree_collapse_aria', { name: labelText }) : t('tree_expand_aria', { name: labelText })}
            className="p-0.5 text-gray-400 hover:text-gray-200 rounded flex-shrink-0"
          >
            <ChevronRight size={14} className={`transition-transform ${isOpen ? 'rotate-90' : 'rtl:-scale-x-100'}`} />
          </button>
          <button
            type="button"
            onClick={() => toggleNodeLabels(node.allLabels)}
            aria-pressed={state === 'all'}
            className="flex items-center gap-2 flex-1 min-w-0 text-start"
          >
            <TriBox state={state} />
            <span className={`text-xs truncate ${depth === 0 ? 'font-medium text-gray-200' : 'text-gray-300'}`}>
              {labelText}
            </span>
            {pickedCount > 0 && (
              <span className="text-[10px] px-1.5 py-0.2 rounded-full bg-hayaa-gold/20 text-hayaa-gold tabular-nums flex-shrink-0">
                {pickedCount}/{node.allLabels.length}
              </span>
            )}
            <span className="ms-auto text-[11px] text-muted tabular-nums flex-shrink-0">
              {totalCount !== null ? totalCount : node.allLabels.length}
            </span>
          </button>
        </div>

        {isOpen && (
          <div className={depth === 0 ? 'border-t border-hayaa-border/50 pb-1.5' : 'pb-1'}>
            {node.children.map(child => renderNode(child, depth + 1))}
            {node.directLabels.length > 0 && (
              <div className={`flex flex-wrap gap-1.5 pt-1.5 ${depth === 0 ? 'px-2.5' : 'ps-9 pe-2.5'}`}>
                {node.directLabels.map(label => {
                  const on = selected.has(label)
                  const tier = tierOfLabel(label, severities)
                  const c = counts ? counts[label] : undefined
                  return (
                    <button
                      key={label}
                      type="button"
                      onClick={() => toggleLeaf(label)}
                      aria-pressed={on}
                      title={prettyLabel(label, t)}
                      className={`inline-flex items-center gap-1.5 text-xs px-2.5 py-1 rounded-full border transition-colors ${tierChipClass(tier, on)}`}
                    >
                      <span>{shortLabel(label, t)}</span>
                      {c !== undefined && (
                        <span className={`tabular-nums ${on ? 'text-hayaa-gold/80' : 'opacity-70'}`}>{c}</span>
                      )}
                      {on && <X size={11} />}
                    </button>
                  )
                })}
              </div>
            )}
          </div>
        )}
      </div>
    )
  }

  if (availableLabels.length === 0) return null

  return (
    <div className="space-y-2">
      {searchable && availableLabels.length > 8 && (
        <div className="relative w-full sm:max-w-xs">
          <Search size={13} className="absolute start-2.5 top-1/2 -translate-y-1/2 text-muted pointer-events-none" />
          <input
            type="search"
            value={query}
            onChange={e => setQuery(e.target.value)}
            placeholder={t('filter_labels_search')}
            className="w-full ps-7 pe-2 py-1 bg-hayaa-dark border border-hayaa-border rounded-lg text-xs text-gray-200 placeholder-muted focus:border-hayaa-gold/50"
          />
        </div>
      )}
      <div className={`space-y-1.5 ${maxHeightClass} overflow-y-auto pe-1`}>
        {visibleRoots.map(root => renderNode(root, 0))}
        {visibleRoots.length === 0 && (
          <p className="text-xs text-muted py-2">{t('relabel_no_matches')}</p>
        )}
      </div>
    </div>
  )
}
