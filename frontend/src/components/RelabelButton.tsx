import { useEffect, useMemo, useState } from 'react'
import { Search, Tag, X } from 'lucide-react'
import { api } from '../api/client'
import Modal from './Modal'
import { useT } from '../i18n'
import { prettyLabel, shortLabel } from '../utils/labels'
import {
  ALL_TIERS,
  loadDetectorLabels,
  tierBarBorderClass,
  tierChipClass,
  tierHeadingClass,
  tierOfLabel,
  type DetectorLabelsPayload,
  type SeverityTier,
} from '../utils/labelMeta'

interface Props {
  seg: { id: number; labels?: string; detector?: string }
  /** Called with the saved labels (and derived severity) once the server accepts them. */
  onChange: (id: number, labels: string, severity?: string) => void
}

const TIER_META: Record<SeverityTier, { nameKey: 'relabel_tier_high' | 'relabel_tier_medium' | 'relabel_tier_low' | 'relabel_tier_minimal' | 'relabel_tier_none'; noteKey: 'relabel_tier_high_note' | 'relabel_tier_medium_note' | 'relabel_tier_low_note' | 'relabel_tier_minimal_note' | 'relabel_tier_none_note' }> = {
  high: { nameKey: 'relabel_tier_high', noteKey: 'relabel_tier_high_note' },
  medium: { nameKey: 'relabel_tier_medium', noteKey: 'relabel_tier_medium_note' },
  low: { nameKey: 'relabel_tier_low', noteKey: 'relabel_tier_low_note' },
  minimal: { nameKey: 'relabel_tier_minimal', noteKey: 'relabel_tier_minimal_note' },
  none: { nameKey: 'relabel_tier_none', noteKey: 'relabel_tier_none_note' },
}

const TIER_INDEX: Record<SeverityTier, number> = { high: 0, medium: 1, low: 2, minimal: 3, none: 4 }

/** Highest active severity among the picked labels (ignoring context-only labels when scored ones exist). */
function severityTierOf(picked: string[], severities?: Record<string, string>): SeverityTier {
  const tiers = picked.map(l => tierOfLabel(l, severities))
  const scored = tiers.filter(t => t !== 'none')
  const use = scored.length > 0 ? scored : tiers
  let best: SeverityTier = 'minimal'
  let bestIdx = 99
  for (const t of use) {
    if (TIER_INDEX[t] < bestIdx) {
      bestIdx = TIER_INDEX[t]
      best = t
    }
  }
  return best
}

/**
 * Correct a segment's labels (#125). Supports both the 55-label Gen 4 vocabulary (with
 * search, pinned selected chips, and a dedicated Context-only group) and legacy NudeNet labels.
 */
export default function RelabelButton({ seg, onChange }: Props) {
  const { t } = useT()
  const [open, setOpen] = useState(false)
  const [payload, setPayload] = useState<DetectorLabelsPayload | null>(null)
  const [vocabMode, setVocabMode] = useState<'gen4' | 'legacy'>('gen4')
  const [attempt, setAttempt] = useState(0)
  const [picked, setPicked] = useState<string[]>([])
  const [query, setQuery] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    let cancelled = false
    loadDetectorLabels()
      .then(d => {
        if (cancelled) return
        setPayload(d)
        const cur = (seg.labels || '').split(',').map(l => l.trim()).filter(Boolean)
        const gen4Set = new Set(d.gen4_labels ?? [])
        const legacySet = new Set(d.legacy_labels ?? [])
        const hasGen4 = cur.some(l => gen4Set.has(l))
        const hasLegacy = cur.some(l => legacySet.has(l))
        const isGen4Seg = Boolean(seg.detector?.startsWith('gen4'))
        const useGen4 =
          Boolean(d.gen4_labels?.length) &&
          (isGen4Seg || hasGen4 || (!hasLegacy && d.scanner_engine === 'gen4'))
        setVocabMode(useGen4 ? 'gen4' : 'legacy')
        setError('')
      })
      .catch(() => { if (!cancelled) setError(t('relabel_load_error')) })
    return () => { cancelled = true }
  }, [open, attempt, t, seg.labels, seg.detector])

  const severities = payload?.severities
  const all = useMemo(() => {
    if (!payload) return []
    if (vocabMode === 'gen4' && payload.gen4_labels?.length) return payload.gen4_labels
    if (vocabMode === 'legacy' && payload.legacy_labels?.length) return payload.legacy_labels
    return payload.labels
  }, [payload, vocabMode])

  const canSwitchVocab = Boolean(payload?.gen4_labels?.length && payload?.legacy_labels?.length)

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase()
    const visible = q
      ? all.filter(l =>
          prettyLabel(l, t).toLowerCase().includes(q)
          || shortLabel(l, t).toLowerCase().includes(q)
          || l.toLowerCase().includes(q),
        )
      : all
    return ALL_TIERS
      .map(tier => ({
        tier,
        ...TIER_META[tier],
        labels: visible.filter(l => tierOfLabel(l, severities) === tier),
      }))
      .filter(g => g.labels.length > 0)
  }, [all, query, severities, t])

  const show = () => {
    setPicked((seg.labels || '').split(',').map(l => l.trim()).filter(Boolean))
    setQuery('')
    setError('')
    setOpen(true)
  }

  const toggle = (label: string) =>
    setPicked(p => (p.includes(label) ? p.filter(l => l !== label) : [...p, label]))

  const save = async () => {
    setBusy(true)
    setError('')
    try {
      const res = await api.put<{ labels: string; severity?: string }>(`/api/segments/${seg.id}/labels`, { labels: picked })
      if (res.severity) onChange(seg.id, res.labels, res.severity)
      else onChange(seg.id, res.labels)
      setOpen(false)
    } catch (err: any) {
      setError(err.message || t('relabel_save_error'))
    } finally {
      setBusy(false)
    }
  }

  const pickedTier = picked.length > 0 ? severityTierOf(picked, severities) : null

  return (
    <>
      <button
        onClick={show}
        title={t('relabel_btn_title')}
        aria-label={t('relabel_btn_aria')}
        className="p-2 rounded-lg text-gray-400 hover:text-sky-300 hover:bg-sky-400/10 transition-colors"
      >
        <Tag size={16} />
      </button>
      {open && (
        <Modal
          title={t('relabel_modal_title')}
          onClose={() => setOpen(false)}
          dismissible={!busy}
          footer={
            <div className="flex flex-wrap items-center justify-between gap-2 w-full">
              {pickedTier && all.length > 0 ? (
                <p className="text-xs text-muted me-auto">
                  {t('relabel_severity')}{' '}
                  <span className={`font-medium ${tierHeadingClass(pickedTier)}`}>
                    {t(TIER_META[pickedTier].nameKey)}
                  </span>
                </p>
              ) : <span />}
              <div className="flex items-center gap-2">
                <button onClick={() => setOpen(false)} disabled={busy} className="btn-outline">{t('common_cancel')}</button>
                <button onClick={save} disabled={busy || picked.length === 0} className="btn-primary">{t('common_save')}</button>
              </div>
            </div>
          }
        >
          <p className="text-xs text-gray-400 mb-3">
            {t('relabel_desc')}
          </p>

          {/* Search + vocabulary switch */}
          {all.length > 0 && (
            <div className="flex flex-wrap items-center gap-2 mb-3">
              {all.length > 10 && (
                <div className="relative flex-1 min-w-[180px]">
                  <Search size={14} className="absolute start-2.5 top-1/2 -translate-y-1/2 text-muted pointer-events-none" />
                  <input
                    type="search"
                    value={query}
                    onChange={e => setQuery(e.target.value)}
                    placeholder={t('relabel_search_placeholder')}
                    className="w-full ps-8 pe-3 py-1.5 bg-hayaa-dark border border-hayaa-border rounded-lg text-sm text-gray-200 placeholder-muted focus:border-hayaa-gold/50"
                  />
                </div>
              )}
              {canSwitchVocab && (
                <button
                  type="button"
                  onClick={() => setVocabMode(m => (m === 'gen4' ? 'legacy' : 'gen4'))}
                  className="text-xs text-gray-400 hover:text-gray-200 underline whitespace-nowrap"
                >
                  {vocabMode === 'gen4' ? t('relabel_show_legacy') : t('relabel_show_gen4')}
                </button>
              )}
            </div>
          )}

          {/* Pinned selected chips so mobile & desktop users see picks without scrolling */}
          {picked.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 mb-3 pb-2.5 border-b border-hayaa-border">
              <span className="text-[11px] text-muted me-1">{t('relabel_selected_count', { count: picked.length })}</span>
              {picked.map(label => {
                const tier = tierOfLabel(label, severities)
                return (
                  <button
                    key={label}
                    type="button"
                    onClick={() => toggle(label)}
                    title={prettyLabel(label, t)}
                    className={`inline-flex items-center gap-1 text-xs px-2 py-0.5 rounded-full border ${tierChipClass(tier, true)}`}
                  >
                    {shortLabel(label, t)}
                    <X size={11} />
                  </button>
                )
              })}
            </div>
          )}

          {/* Scrollable grouped checklist */}
          <div className="space-y-3 max-h-[52vh] overflow-y-auto pe-1">
            {groups.map(tier => (
              <section key={tier.nameKey} className={`border-s-2 ${tierBarBorderClass(tier.tier)} ps-3`}>
                <h3 className="text-sm mb-1.5">
                  <span className={`font-medium ${tierHeadingClass(tier.tier)}`}>{t(tier.nameKey)}</span>
                  <span className="text-xs text-muted ms-2">{t(tier.noteKey)}</span>
                </h3>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-2 sm:gap-y-1.5">
                  {tier.labels.map(label => (
                    <label key={label} className="flex items-start gap-2 text-sm text-gray-300 cursor-pointer leading-snug">
                      <input
                        type="checkbox"
                        checked={picked.includes(label)}
                        onChange={() => toggle(label)}
                        className="w-4 h-4 mt-0.5 flex-shrink-0 accent-hayaa-gold"
                      />
                      <span>{prettyLabel(label, t)}</span>
                    </label>
                  ))}
                </div>
              </section>
            ))}
            {all.length > 0 && groups.length === 0 && (
              <p className="text-xs text-muted py-4 text-center">{t('relabel_no_matches')}</p>
            )}
          </div>

          {all.length === 0 && !error && <p className="text-xs text-muted">{t('relabel_loading')}</p>}
          {error && (
            <p className="text-xs text-red-400 mt-3" role="alert">
              {error}{' '}
              {all.length === 0 && (
                <button onClick={() => { setError(''); setAttempt(n => n + 1) }} className="underline hover:text-red-300">{t('common_retry')}</button>
              )}
            </p>
          )}
        </Modal>
      )}
    </>
  )
}
