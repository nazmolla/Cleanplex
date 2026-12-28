import { useEffect, useState } from 'react'
import { Tag } from 'lucide-react'
import { api } from '../api/client'
import Modal from './Modal'
import { useT } from '../i18n'
import { prettyLabel } from '../utils/labels'

interface Props {
  seg: { id: number; labels?: string }
  /** Called with the saved labels once the server accepted them, so the list can update in place. */
  onChange: (id: number, labels: string) => void
}

interface DetectorLabelsPayload {
  labels: string[]
  legacy_labels?: string[]
  gen4_labels?: string[]
  severities?: Record<string, string>
}

// The vocabulary and live severity buckets are fetched once per open/session and shared by cards.
let labelCache: DetectorLabelsPayload | null = null
let labelRequest: Promise<DetectorLabelsPayload> | null = null

function loadLabels(): Promise<DetectorLabelsPayload> {
  if (labelCache) return Promise.resolve(labelCache)
  if (!labelRequest) {
    labelRequest = api.get<DetectorLabelsPayload>('/api/settings/detector-labels')
      .then(d => { labelCache = d; return d })
      .finally(() => { labelRequest = null })
  }
  return labelRequest
}

// Fallback tier order matching LABEL_SEVERITY in importers/_common.py when older servers omit severities.
const TIERS = [
  { key: 'high', nameKey: 'relabel_tier_high' as const, noteKey: 'relabel_tier_high_note' as const, heading: 'text-red-300', bar: 'border-red-400/70',
    labels: ['FEMALE_GENITALIA_EXPOSED', 'MALE_GENITALIA_EXPOSED', 'FEMALE_BREAST_EXPOSED'] },
  { key: 'medium', nameKey: 'relabel_tier_medium' as const, noteKey: 'relabel_tier_medium_note' as const, heading: 'text-amber-300', bar: 'border-amber-400/70',
    labels: ['BUTTOCKS_EXPOSED', 'ANUS_EXPOSED', 'BELLY_EXPOSED'] },
  { key: 'low', nameKey: 'relabel_tier_low' as const, noteKey: 'relabel_tier_low_note' as const, heading: 'text-sky-300', bar: 'border-sky-400/70',
    labels: ['FEMALE_GENITALIA_COVERED', 'FEMALE_BREAST_COVERED'] },
  { key: 'minimal', nameKey: 'relabel_tier_minimal' as const, noteKey: 'relabel_tier_minimal_note' as const, heading: 'text-gray-300', bar: 'border-hayaa-border',
    labels: ['MALE_BREAST_EXPOSED', 'FEET_EXPOSED', 'ARMPITS_EXPOSED',
             'MALE_BREAST_COVERED', 'BUTTOCKS_COVERED', 'ANUS_COVERED', 'BELLY_COVERED',
             'FEET_COVERED', 'ARMPITS_COVERED', 'FACE_FEMALE', 'FACE_MALE'] },
]
const TIER_OF: Record<string, number> = Object.fromEntries(
  TIERS.flatMap((t, i) => t.labels.map(l => [l, i])))
const KEY_TO_IDX: Record<string, number> = { high: 0, medium: 1, low: 2, minimal: 3, none: 3 }

function tierIndexOf(label: string, severities?: Record<string, string>): number {
  const s = severities?.[label]
  if (s && s in KEY_TO_IDX) return KEY_TO_IDX[s]
  return TIER_OF[label] ?? TIERS.length - 1
}

/** Index into TIERS of the highest tier among the picked labels (the segment's severity). */
function severityTier(picked: string[], severities?: Record<string, string>) {
  const scored = picked.filter(l => severities?.[l] !== 'none')
  const use = scored.length > 0 ? scored : picked
  return Math.min(...use.map(l => tierIndexOf(l, severities)))
}

/** The labels of the vocabulary grouped by live tier from the backend (or built-in fallback). */
function grouped(all: string[], severities?: Record<string, string>) {
  return TIERS.map((t, i) => ({
    ...t,
    labels: all.filter(l => tierIndexOf(l, severities) === i),
  })).filter(t => t.labels.length > 0)
}

/**
 * Correct a segment's labels (#125). The detector sometimes names the wrong thing, and
 * a segment's severity, and so what each viewer's level skips, follows its labels. The
 * correction is stored as feedback next to the detector's original labels.
 */
export default function RelabelButton({ seg, onChange }: Props) {
  const { t } = useT()
  const [open, setOpen] = useState(false)
  const [all, setAll] = useState<string[]>([])
  const [severities, setSeverities] = useState<Record<string, string> | undefined>(undefined)
  const [attempt, setAttempt] = useState(0)
  const [picked, setPicked] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  // Runs on every open, not once at mount: a button mounted before another card filled the
  // shared cache must still pick it up, or its dialog stays empty.
  useEffect(() => {
    if (!open) return
    let cancelled = false
    loadLabels()
      .then(payload => {
        if (!cancelled) {
          const cur = (seg.labels || '').split(',').map(l => l.trim()).filter(Boolean)
          const gen4Set = new Set(payload.gen4_labels ?? [])
          const hasGen4 = cur.some(l => gen4Set.has(l))
          // Show Gen 4 vocabulary for Gen 4 segments, legacy NudeNet labels for legacy segments.
          const list = hasGen4 && payload.gen4_labels?.length
            ? payload.gen4_labels
            : (payload.legacy_labels?.length ? payload.legacy_labels : payload.labels)
          setAll(list)
          setSeverities(payload.severities)
          setError('')
        }
      })
      .catch(() => { if (!cancelled) setError(t('relabel_load_error')) })
    return () => { cancelled = true }
  }, [open, attempt, t, seg.labels])

  const show = () => {
    setPicked((seg.labels || '').split(',').map(l => l.trim()).filter(Boolean))
    setError('')
    setOpen(true)
  }

  const toggle = (label: string) =>
    setPicked(p => (p.includes(label) ? p.filter(l => l !== label) : [...p, label]))

  const save = async () => {
    setBusy(true)
    setError('')
    try {
      const res = await api.put<{ labels: string }>(`/api/segments/${seg.id}/labels`, { labels: picked })
      onChange(seg.id, res.labels)
      setOpen(false)
    } catch (err: any) {
      setError(err.message || t('relabel_save_error'))
    } finally {
      setBusy(false)
    }
  }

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
            <>
              <button onClick={() => setOpen(false)} disabled={busy} className="btn-outline">{t('common_cancel')}</button>
              <button onClick={save} disabled={busy || picked.length === 0} className="btn-primary">{t('common_save')}</button>
            </>
          }
        >
          <p className="text-xs text-gray-400 mb-4">
            {t('relabel_desc')}
          </p>
          <div className="space-y-3">
            {grouped(all, severities).map(tier => (
              <section key={tier.nameKey} className={`border-s-2 ${tier.bar} ps-3`}>
                <h3 className="text-sm mb-1.5">
                  <span className={`font-medium ${tier.heading}`}>{t(tier.nameKey)}</span>
                  <span className="text-xs text-muted ms-2">{t(tier.noteKey)}</span>
                </h3>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1.5">
                  {tier.labels.map(label => (
                    <label key={label} className="flex items-center gap-2 text-sm text-gray-300 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={picked.includes(label)}
                        onChange={() => toggle(label)}
                        className="w-4 h-4 accent-hayaa-gold"
                      />
                      {prettyLabel(label, t)}
                    </label>
                  ))}
                </div>
              </section>
            ))}
          </div>
          {picked.length > 0 && all.length > 0 && (
            <p className="text-xs text-muted mt-3">
              {t('relabel_severity')} <span className={`font-medium ${TIERS[severityTier(picked, severities)].heading}`}>{t(TIERS[severityTier(picked, severities)].nameKey)}</span>
            </p>
          )}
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
