import { useT } from '../i18n'

export interface HayaaProgressData {
  eligible: boolean
  account_days: number
  min_days: number
  days_left: number
  titles_shared: number
  min_titles: number
  titles_left: number
}

function pct(value: number, target: number): number {
  if (target <= 0) return 100
  return Math.max(0, Math.min(100, Math.round((value / target) * 100)))
}

/**
 * Account eligibility progress after linking to Hayaa. Hidden when unavailable.
 */
export default function HayaaProgress({ progress }: { progress: HayaaProgressData | null }) {
  const { t, formatNumber } = useT()
  if (!progress) return null

  if (progress.eligible) {
    return <p className="text-sm text-green-400">{t('hayaa_progress_eligible')}</p>
  }

  const daysPct = pct(progress.account_days, progress.min_days)
  const titlesPct = pct(progress.titles_shared, progress.min_titles)

  return (
    <div className="rounded-lg border border-hayaa-border bg-hayaa-darker/60 p-3 space-y-2.5">
      <p className="text-sm text-gray-300">
        {t('hayaa_progress_waiting', {
          min_days: formatNumber(progress.min_days),
          min_titles: formatNumber(progress.min_titles),
          days_left: formatNumber(progress.days_left),
          titles_left: formatNumber(progress.titles_left),
        })}
      </p>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <div className="flex items-center justify-between text-xs text-muted">
            <span>{t('hayaa_progress_days_label')}</span>
            <span className="tabular-nums" dir="ltr">
              {formatNumber(progress.account_days)} / {formatNumber(progress.min_days)}
            </span>
          </div>
          <div
            role="progressbar"
            aria-label={t('hayaa_progress_days_label')}
            aria-valuenow={Math.min(progress.account_days, progress.min_days)}
            aria-valuemin={0}
            aria-valuemax={progress.min_days}
            className="h-1.5 bg-hayaa-border rounded-full overflow-hidden"
          >
            <div className="h-full bg-hayaa-gold rounded-full transition-all" style={{ width: `${daysPct}%` }} />
          </div>
        </div>
        <div className="space-y-1">
          <div className="flex items-center justify-between text-xs text-muted">
            <span>{t('hayaa_progress_titles_label')}</span>
            <span className="tabular-nums" dir="ltr">
              {formatNumber(progress.titles_shared)} / {formatNumber(progress.min_titles)}
            </span>
          </div>
          <div
            role="progressbar"
            aria-label={t('hayaa_progress_titles_label')}
            aria-valuenow={Math.min(progress.titles_shared, progress.min_titles)}
            aria-valuemin={0}
            aria-valuemax={progress.min_titles}
            className="h-1.5 bg-hayaa-border rounded-full overflow-hidden"
          >
            <div className="h-full bg-hayaa-gold rounded-full transition-all" style={{ width: `${titlesPct}%` }} />
          </div>
        </div>
      </div>
    </div>
  )
}
