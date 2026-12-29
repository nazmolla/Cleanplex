import { useEffect, useMemo, useState } from 'react'
import { ArrowUp, ChevronUp } from 'lucide-react'
import { api } from '../../api/client'
import Modal from '../Modal'
import SegmentPlayer from '../SegmentPlayer'
import { LabelChips, SeverityBadge } from '../LabelChip'
import SegmentRow from './SegmentRow'
import { MediaVersion, Segment, Title, msToTimecode, segmentLabels, versionLabel } from './model'
import { useT } from '../../i18n'
import { ACTIVE_TIERS, TIER_LABEL_KEY, tierChipClass } from '../../utils/labelMeta'

interface Props {
  title: Title
  /** Display name shown in the sticky collapse bar when scrolled deep into a title's segments. */
  titleLabel?: string
  /** A segment changed or was deleted: the title's counts in Browse are out of date. */
  onChanged: (t: Title) => void
  onCollapse?: () => void
  onScrollToTop?: () => void
  selectedVersionId?: number
  onSelectVersion?: (versionId: number) => void
  onScanVersion?: (t: Title, versionId: number, now: boolean) => void
  onDeleteVersionSegments?: (t: Title, versionId: number) => void
}

/**
 * A title's segments shown inline under its Browse row when the row is expanded (#209).
 * When a title has multiple versions (#233), lists each version and scopes segments & actions
 * to the selected version.
 */
export default function TitleSegments({
  title, titleLabel, onChanged, onCollapse, onScrollToTop,
  selectedVersionId, onSelectVersion, onScanVersion, onDeleteVersionSegments,
}: Props) {
  const { t } = useT()
  const [segs, setSegs] = useState<Segment[] | null>(null)
  const [failed, setFailed] = useState(false)
  const [previewSeg, setPreviewSeg] = useState<Segment | null>(null)
  const [tierFilter, setTierFilter] = useState<string>('all')
  const versions = title.versions ?? []
  const multi = versions.length > 1
  const [localVersionId, setLocalVersionId] = useState<number>(() => versions[0]?.id ?? 0)
  const activeVersionId = multi ? (selectedVersionId || localVersionId || versions[0]?.id || 0) : 0
  const selectedVer: MediaVersion | undefined = multi ? (versions.find(v => v.id === activeVersionId) ?? versions[0]) : undefined
  const dupRes = multi && new Set(versions.map(v => v.resolution || '')).size < versions.length

  const pickVersion = (vid: number) => {
    setLocalVersionId(vid)
    onSelectVersion?.(vid)
  }

  const versionCountKey = versions.map(v => `${v.id}:${v.segment_count}:${v.false_positive_count ?? 0}`).join(',')
  const countKey = `${title.segment_count}:${title.false_positive_count ?? 0}:${versionCountKey}`

  // Reload when the counts move; a reply for an older key is dropped so it cannot overwrite a newer one.
  useEffect(() => {
    let cancelled = false
    setFailed(false)
    api.post<{ segments: Segment[] }>('/api/titles/segments/batch', { guids: [title.plex_guid] })
      .then(d => { if (!cancelled) setSegs(d.segments) })
      .catch(() => { if (!cancelled) setFailed(true) })
    return () => { cancelled = true }
  }, [title.plex_guid, countKey])

  const patch = (seg: Segment) => { setSegs(prev => prev?.map(x => (x.id === seg.id ? seg : x)) ?? null); onChanged(title) }
  const drop = (seg: Segment) => { setSegs(prev => prev?.filter(x => x.id !== seg.id) ?? null); onChanged(title) }

  const visibleSegs = segs && multi && activeVersionId
    ? segs.filter(s => !s.version_id || s.version_id === activeVersionId)
    : segs

  const tierCounts = useMemo(() => {
    const counts: Record<string, number> = { high: 0, medium: 0, low: 0, minimal: 0 }
    for (const s of visibleSegs ?? []) {
      const k = (s.severity || 'high').toLowerCase()
      if (k in counts) counts[k]++
    }
    return counts
  }, [visibleSegs])
  const distinctTiers = ACTIVE_TIERS.filter(k => tierCounts[k] > 0).length
  const shownSegs = visibleSegs && tierFilter !== 'all'
    ? visibleSegs.filter(s => (s.severity || 'high').toLowerCase() === tierFilter)
    : visibleSegs

  const displayName = titleLabel || title.title
  const showStickyBar = Boolean(visibleSegs && visibleSegs.length > 0 && (onCollapse || distinctTiers > 1))

  return (
    <div className="border-b border-hayaa-border bg-black/20">
      {showStickyBar && (
        <div className="sticky top-0 z-20 px-2.5 sm:px-3 sm:ps-10 py-2 bg-hayaa-dark/95 backdrop-blur-sm border-b border-hayaa-border space-y-1.5">
          {onCollapse && visibleSegs && (
            <div className="flex items-center gap-2 min-w-0">
              <button
                type="button"
                onClick={onCollapse}
                title={t('title_segs_collapse_title', { name: displayName })}
                className="flex items-center gap-1.5 min-w-0 flex-1 text-start group"
              >
                <ChevronUp size={15} className="text-hayaa-gold flex-shrink-0" aria-hidden="true" />
                <span className="text-xs sm:text-sm font-medium text-gray-100 truncate group-hover:text-hayaa-gold transition-colors">
                  {displayName}
                </span>
                <span className="text-[11px] text-muted tabular-nums flex-shrink-0">
                  {tierFilter === 'all' ? visibleSegs.length : `${shownSegs?.length ?? 0}/${visibleSegs.length}`}
                </span>
              </button>
              <div className="flex items-center gap-1.5 flex-shrink-0">
                {onScrollToTop && (
                  <button
                    type="button"
                    onClick={onScrollToTop}
                    aria-label={t('title_segs_back_to_top_aria', { name: displayName })}
                    title={t('title_segs_back_to_top_aria', { name: displayName })}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-hayaa-border text-xs text-gray-300 hover:text-white hover:bg-white/5 transition-colors"
                  >
                    <ArrowUp size={13} aria-hidden="true" />
                    <span className="hidden sm:inline">{t('title_segs_back_to_top')}</span>
                  </button>
                )}
                <button
                  type="button"
                  onClick={onCollapse}
                  aria-label={t('title_segs_collapse_title', { name: displayName })}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-hayaa-gold/40 bg-hayaa-gold/10 text-xs font-medium text-hayaa-gold hover:bg-hayaa-gold/20 transition-colors"
                >
                  <ChevronUp size={13} aria-hidden="true" />
                  <span>{t('title_segs_collapse')}</span>
                </button>
              </div>
            </div>
          )}
          {visibleSegs && distinctTiers > 1 && (
            <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5">
              <button
                type="button"
                onClick={() => setTierFilter('all')}
                aria-pressed={tierFilter === 'all'}
                className={`flex-shrink-0 text-xs px-2.5 py-0.5 rounded-full border transition-colors ${tierFilter === 'all' ? 'bg-hayaa-gold/25 border-hayaa-gold/60 text-hayaa-gold font-medium' : 'border-hayaa-border text-gray-400 hover:text-gray-200'}`}
              >
                {t('filter_tier_all')} <span className="tabular-nums opacity-80">{visibleSegs.length}</span>
              </button>
              {ACTIVE_TIERS.filter(k => tierCounts[k] > 0).map(tier => (
                <button
                  key={tier}
                  type="button"
                  onClick={() => setTierFilter(cur => (cur === tier ? 'all' : tier))}
                  aria-pressed={tierFilter === tier}
                  className={`flex-shrink-0 text-xs px-2.5 py-0.5 rounded-full border transition-colors ${tierChipClass(tier, tierFilter === tier)}`}
                >
                  {t(TIER_LABEL_KEY[tier])} <span className="tabular-nums opacity-80">{tierCounts[tier]}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      )}
      <div className="px-2 sm:px-3 py-3 sm:ps-10 space-y-2">
        {multi && selectedVer && (
          <div className="flex flex-wrap items-center gap-2 pb-1">
            <div className="flex flex-wrap items-center gap-1.5" role="tablist" aria-label={t('versions_tablist_aria')}>
              {versions.map(v => {
                const active = v.id === selectedVer.id
                return (
                  <button
                    key={v.id}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    onClick={() => pickVersion(v.id)}
                    title={v.file_path}
                    className={`px-2.5 py-1 rounded text-xs flex items-center gap-1.5 border ${
                      active
                        ? 'bg-hayaa-gold/15 border-hayaa-gold text-hayaa-gold'
                        : 'border-hayaa-border text-gray-300 hover:text-white'
                    }`}
                  >
                    <span className="font-medium">{versionLabel(v, dupRes, t)}</span>
                    <span className="text-[11px] text-muted">{v.status}</span>
                    <span className="text-[11px] tabular-nums text-muted">({v.segment_count})</span>
                  </button>
                )
              })}
            </div>
            <div className="ms-auto flex items-center gap-1.5">
              {onScanVersion && (
                <button
                  type="button"
                  onClick={() => onScanVersion(title, selectedVer.id, true)}
                  className="btn-outline text-xs py-1 px-2"
                >
                  {t('versions_scan')}
                </button>
              )}
              {onDeleteVersionSegments && (selectedVer.segment_count > 0 || (selectedVer.false_positive_count ?? 0) > 0) && (
                <button
                  type="button"
                  onClick={() => onDeleteVersionSegments(title, selectedVer.id)}
                  className="btn-danger text-xs py-1 px-2"
                >
                  {t('versions_delete_segments')}
                </button>
              )}
            </div>
          </div>
        )}
        {failed && <p className="text-sm text-red-400">{t('title_segs_load_error')}</p>}
        {!failed && segs === null && <p className="text-xs text-muted" role="status">{t('segs_loading')}</p>}
        {visibleSegs?.length === 0 && <p className="text-xs text-muted">{multi ? t('versions_segs_empty') : t('title_segs_empty')}</p>}
        {shownSegs?.map(seg => (
          <SegmentRow key={seg.id} seg={seg} onPreview={setPreviewSeg} onChange={patch} onDeleted={drop} />
        ))}
        {onCollapse && shownSegs && shownSegs.length >= 6 && (
          <div className="pt-2 flex items-center justify-end gap-2 border-t border-hayaa-border/50">
            {onScrollToTop && (
              <button
                type="button"
                onClick={onScrollToTop}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md border border-hayaa-border text-xs text-gray-300 hover:text-white hover:bg-white/5 transition-colors"
              >
                <ArrowUp size={13} aria-hidden="true" />
                <span>{t('title_segs_back_to_top')}</span>
              </button>
            )}
            <button
              type="button"
              onClick={onCollapse}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-md border border-hayaa-gold/40 bg-hayaa-gold/10 text-xs font-medium text-hayaa-gold hover:bg-hayaa-gold/20 transition-colors"
            >
              <ChevronUp size={13} aria-hidden="true" />
              <span>{t('title_segs_collapse_title', { name: displayName })}</span>
            </button>
          </div>
        )}
      </div>
      {previewSeg && (
        <Modal
          title={t('segs_preview_title')}
          subtitle={
            <div className="flex flex-wrap items-center gap-1.5 mt-0.5">
              <span dir="ltr">{msToTimecode(previewSeg.start_ms)} → {msToTimecode(previewSeg.end_ms)}</span>
              <SeverityBadge severity={previewSeg.severity} />
              <LabelChips labels={segmentLabels(previewSeg)} size="xxs" />
            </div>
          }
          size="xl"
          onClose={() => setPreviewSeg(null)}
        >
          <SegmentPlayer segmentId={previewSeg.id} autoPlay className="max-h-[70vh]" />
        </Modal>
      )}
    </div>
  )
}
