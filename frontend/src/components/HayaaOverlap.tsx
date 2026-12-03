import { useEffect, useState } from 'react'
import { Loader2 } from 'lucide-react'
import { api } from '../api/client'
import { useT } from '../i18n'

export interface OverlapResult {
  checked: number
  known: number
  checked_at: number | null
}

/**
 * On-demand overlap check before sign-in: sends only stored content keys when the user clicks,
 * never automatically or on a timer.
 */
export default function HayaaOverlap({ initial = null }: { initial?: OverlapResult | null }) {
  const { t, formatDate, formatNumber } = useT()
  const [result, setResult] = useState<OverlapResult | null>(initial)
  const [checkedManually, setCheckedManually] = useState(false)
  const [empty, setEmpty] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!checkedManually) setResult(initial)
  }, [initial, checkedManually])

  const check = async () => {
    setBusy(true)
    setError('')
    setEmpty(false)
    setCheckedManually(true)
    try {
      const r = await api.post<OverlapResult>('/api/hayaa/overlap')
      if (r.checked === 0) {
        setResult(null)
        setEmpty(true)
      } else {
        setResult(r)
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : ''
      setError(msg.startsWith('429') ? t('hayaa_overlap_rate_limit') : t('hayaa_overlap_error'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-1.5">
      <button type="button" className="btn-outline" onClick={check} disabled={busy}>
        {busy && <Loader2 size={14} className="animate-spin" aria-hidden="true" />}
        {busy ? t('hayaa_overlap_checking') : t('hayaa_overlap_btn')}
      </button>
      <p className="text-xs text-muted">{t('hayaa_overlap_privacy')}</p>
      {result && result.checked > 0 && (
        <p className="text-sm text-gray-200" role="status">
          {t('hayaa_overlap_result', {
            known: formatNumber(result.known),
            checked: formatNumber(result.checked),
          })}
          {result.checked_at ? (
            <span className="ms-2 text-xs text-muted">
              {t('hayaa_overlap_checked_on', { date: formatDate(result.checked_at * 1000) })}
            </span>
          ) : null}
        </p>
      )}
      {empty && (
        <p className="text-sm text-gray-300" role="status">{t('hayaa_overlap_no_keys')}</p>
      )}
      {error && (
        <p className="text-xs text-red-400" role="alert">{error}</p>
      )}
    </div>
  )
}
