import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Search } from 'lucide-react'
import { api } from '../api/client'
import { useLiveRefresh } from '../api/events'
import { segmentOrigin } from '../utils/segmentOrigin'
import { useT } from '../i18n'
import { prettyLabel, shortLabel } from '../utils/labels'

interface Row {
  source: string
  detector: string
  label: string
  total: number
  false_positives: number
  false_positive_rate: number
  avg_score_kept: number | null
  avg_score_false: number | null
}

const pct = (v: number | null) => (v == null ? '—' : `${Math.round(v * 100)}%`)

/**
 * How often each detector and label was marked as a false positive (#101). The
 * mean scores of kept vs. marked segments show where a threshold would separate
 * them; this is the sample threshold tuning, and later retraining, is based on.
 */
export default function DetectionAccuracy() {
  const { t } = useT()
  const [rows, setRows] = useState<Row[]>([])
  const [marked, setMarked] = useState(0)
  const [loading, setLoading] = useState(true)
  const [engineFilter, setEngineFilter] = useState<'all' | 'gen4' | 'legacy'>('all')
  const [query, setQuery] = useState('')

  const ctl = useRef<AbortController | null>(null)
  const load = useCallback(() => {
    ctl.current?.abort()
    const controller = (ctl.current = new AbortController())
    api.get<{ rows: Row[]; marked: number }>('/api/analytics/detection-accuracy', { signal: controller.signal })
      .then(d => {
        setRows(d.rows)
        setMarked(d.marked)
        setLoading(false)
      })
      .catch(err => {
        if (err.name !== 'AbortError') setLoading(false)
      })
  }, [])

  useEffect(() => {
    load()
    return () => ctl.current?.abort()
  }, [load])
  // Marks and rescans both change these numbers.
  useLiveRefresh(['segments_changed'], load, { debounceMs: 2000 })

  const hasGen4 = useMemo(() => rows.some(r => (r.detector || '').startsWith('gen4')), [rows])
  const hasLegacy = useMemo(() => rows.some(r => !(r.detector || '').startsWith('gen4')), [rows])
  const filteredRows = useMemo(() => {
    const q = query.trim().toLowerCase()
    return rows.filter(r => {
      const isGen4 = (r.detector || '').startsWith('gen4')
      if (engineFilter === 'gen4' && !isGen4) return false
      if (engineFilter === 'legacy' && isGen4) return false
      if (q) {
        const hit =
          prettyLabel(r.label, t).toLowerCase().includes(q)
          || shortLabel(r.label, t).toLowerCase().includes(q)
          || r.label.toLowerCase().includes(q)
        if (!hit) return false
      }
      return true
    })
  }, [rows, engineFilter, query, t])

  if (loading) return <div className="text-muted text-sm">{t('acc_loading')}</div>
  if (rows.length === 0) return <div className="text-muted text-sm">{t('acc_empty')}</div>

  return (
    <div className="space-y-2.5">
      {marked === 0 && (
        <p className="text-xs text-muted">
          {t('acc_no_fps_hint')}
        </p>
      )}
      {(rows.length > 6 || (hasGen4 && hasLegacy)) && (
        <div className="flex flex-wrap items-center gap-2">
          {hasGen4 && hasLegacy && (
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
          <div className="relative flex-1 min-w-[160px] sm:max-w-xs">
            <Search size={13} className="absolute start-2.5 top-1/2 -translate-y-1/2 text-muted pointer-events-none" />
            <input
              type="search"
              value={query}
              onChange={e => setQuery(e.target.value)}
              placeholder={t('analytics_search_labels')}
              className="w-full ps-7 pe-2 py-1 bg-hayaa-dark border border-hayaa-border rounded-lg text-xs text-gray-200 placeholder-muted focus:border-hayaa-gold/50"
            />
          </div>
        </div>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-start text-muted border-b border-hayaa-border">
              <th className="py-1.5 pe-3 font-medium">{t('acc_col_detector')}</th>
              <th className="py-1.5 pe-3 font-medium">{t('acc_col_label')}</th>
              <th className="py-1.5 pe-3 font-medium text-end">{t('acc_col_found')}</th>
              <th className="py-1.5 pe-3 font-medium text-end">{t('acc_col_false')}</th>
              <th className="py-1.5 pe-3 font-medium text-end">{t('acc_col_false_rate')}</th>
              <th className="py-1.5 pe-3 font-medium text-end">{t('acc_col_avg_kept')}</th>
              <th className="py-1.5 font-medium text-end">{t('acc_col_avg_false')}</th>
            </tr>
          </thead>
          <tbody>
            {filteredRows.map(r => (
              <tr key={`${r.source}|${r.detector}|${r.label}`} className="border-b border-hayaa-border/50 text-gray-300">
                <td className="py-1.5 pe-3 whitespace-nowrap">{segmentOrigin(r, t)}</td>
                <td className="py-1.5 pe-3 whitespace-nowrap" title={prettyLabel(r.label, t)}>{prettyLabel(r.label, t)}</td>
                <td className="py-1.5 pe-3 text-end">{r.total}</td>
                <td className="py-1.5 pe-3 text-end">{r.false_positives}</td>
                <td className={`py-1.5 pe-3 text-end ${r.false_positive_rate >= 0.3 ? 'text-amber-300' : ''}`}>
                  {pct(r.false_positive_rate)}
                </td>
                <td className="py-1.5 pe-3 text-end">{pct(r.avg_score_kept)}</td>
                <td className="py-1.5 text-end">{pct(r.avg_score_false)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
