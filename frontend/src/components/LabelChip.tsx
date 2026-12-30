import { useState } from 'react'
import { useT } from '../i18n'
import { prettyLabel, shortLabel } from '../utils/labels'
import {
  normalizeTier,
  sortLabelsByTier,
  TIER_LABEL_KEY,
  tierBadgeClass,
  tierChipClass,
  tierOfLabel,
  useDetectorLabels,
  type SeverityTier,
} from '../utils/labelMeta'

export function SeverityBadge({ severity }: { severity?: string | null }) {
  const { t } = useT()
  if (!severity) return null
  const tier = normalizeTier(severity)
  return (
    <span
      className={`text-[10px] font-medium px-1.5 py-0.5 rounded border whitespace-nowrap ${tierBadgeClass(tier)}`}
    >
      {t(TIER_LABEL_KEY[tier])}
    </span>
  )
}

interface LabelChipsProps {
  labels: string[]
  activeLabels?: readonly string[] | ReadonlySet<string>
  /** Cap chips shown initially (0 = show all). Overflow shows a tap-to-expand "+N" button. */
  maxVisible?: number
  size?: 'xs' | 'xxs'
  className?: string
}

export function LabelChips({
  labels,
  activeLabels,
  maxVisible = 0,
  size = 'xs',
  className = '',
}: LabelChipsProps) {
  const { t } = useT()
  const { severities } = useDetectorLabels()
  const [expanded, setExpanded] = useState(false)

  if (!labels.length) return null

  const sorted = sortLabelsByTier(labels, severities)
  const isActive = (label: string) => {
    if (!activeLabels) return false
    return 'has' in activeLabels ? activeLabels.has(label) : activeLabels.includes(label)
  }

  const limit = !expanded && maxVisible > 0 && sorted.length > maxVisible ? maxVisible : sorted.length
  const shown = sorted.slice(0, limit)
  const hiddenCount = sorted.length - shown.length
  const textCls = size === 'xxs' ? 'text-[11px] px-1.5 py-0.5' : 'text-xs px-1.5 py-0.5'

  return (
    <div className={`flex flex-wrap items-center gap-1 ${className}`}>
      {shown.map(label => {
        const tier: SeverityTier = tierOfLabel(label, severities)
        return (
          <span
            key={label}
            title={prettyLabel(label, t)}
            className={`${textCls} rounded border leading-tight ${tierChipClass(tier, isActive(label))}`}
          >
            {shortLabel(label, t)}
          </span>
        )
      })}
      {hiddenCount > 0 && (
        <button
          type="button"
          onClick={() => setExpanded(true)}
          className={`${textCls} rounded border border-hayaa-border text-gray-400 hover:text-gray-200 hover:border-gray-500 transition-colors leading-tight`}
        >
          +{hiddenCount}
        </button>
      )}
    </div>
  )
}
