import { useEffect, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { Users, X } from 'lucide-react'
import { api } from '../api/client'
import { useT } from '../i18n'
import HayaaOverlap, { type OverlapResult } from './HayaaOverlap'

export const HAYAA_BANNER_KEY = 'cleanplex.hayaaBanner.dismissed'
export const HAYAA_BANNER_MILESTONE_KEY = 'cleanplex.hayaaBanner.milestoneDismissed'
export const HAYAA_BANNER_MILESTONE_SCANS = 10

type BannerMode = 'initial' | 'milestone' | null

interface BannerStatus {
  linked: boolean
  scanned_titles?: number
  overlap?: OverlapResult | null
}

function isDismissed(key: string): boolean {
  try { return localStorage.getItem(key) === '1' } catch { return false }
}

/**
 * Invitation to Hayaa for unlinked instances. Shown once initially, and once more after the
 * instance reaches 10 completed scans (each with its own localStorage dismissal key).
 * Never shown when linked or on the Settings page, where the full panel lives.
 */
export default function HayaaBanner() {
  const { t } = useT()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const [mode, setMode] = useState<BannerMode>(null)
  const [scanned, setScanned] = useState(0)
  const [overlap, setOverlap] = useState<OverlapResult | null>(null)

  useEffect(() => {
    const firstDone = isDismissed(HAYAA_BANNER_KEY)
    const milestoneDone = isDismissed(HAYAA_BANNER_MILESTONE_KEY)
    if (firstDone && milestoneDone) return
    const ctl = new AbortController()
    api.get<BannerStatus>('/api/hayaa/status', { signal: ctl.signal })
      .then(s => {
        if (s.linked) {
          setMode(null)
          return
        }
        const count = s.scanned_titles ?? 0
        setScanned(count)
        setOverlap(s.overlap ?? null)
        if (count >= HAYAA_BANNER_MILESTONE_SCANS && !milestoneDone) {
          setMode('milestone')
        } else if (!firstDone) {
          setMode('initial')
        } else {
          setMode(null)
        }
      })
      .catch(() => {})
    return () => ctl.abort()
  }, [])

  if (!mode || pathname === '/settings') return null

  const hide = () => {
    try {
      localStorage.setItem(HAYAA_BANNER_KEY, '1')
      if (mode === 'milestone') localStorage.setItem(HAYAA_BANNER_MILESTONE_KEY, '1')
    } catch { /* private mode */ }
    setMode(null)
  }

  const title = mode === 'milestone'
    ? t('hayaa_banner_milestone_title', { titles: t('unit_title', { count: scanned }) })
    : t('hayaa_banner_title')

  return (
    <div role="region" aria-label={title}
      className="mb-4 flex items-start gap-3 rounded-xl border border-hayaa-gold/40 bg-hayaa-gold/10 p-4">
      <Users size={20} className="mt-0.5 flex-shrink-0 text-hayaa-gold" />
      <div className="min-w-0 flex-1">
        <p className="font-semibold text-gray-100">{title}</p>
        <p className="mt-1 text-sm text-gray-300">{t('hayaa_banner_body')}</p>
        <div className="mt-3 flex flex-wrap gap-2">
          <button type="button" onClick={() => navigate('/settings?section=hayaa')}
            className="rounded-lg bg-hayaa-gold px-3 py-1.5 text-sm font-medium text-black hover:bg-hayaa-gold/90">
            {t('hayaa_banner_on')}
          </button>
          <button type="button" onClick={hide}
            className="rounded-lg px-3 py-1.5 text-sm font-medium text-gray-300 hover:bg-white/5">
            {t('hayaa_banner_later')}
          </button>
        </div>
        <div className="mt-3">
          <HayaaOverlap initial={overlap} />
        </div>
      </div>
      <button type="button" onClick={hide} aria-label={t('hayaa_banner_later')}
        className="rounded p-1 text-gray-400 hover:bg-white/5 hover:text-gray-100">
        <X size={16} />
      </button>
    </div>
  )
}
