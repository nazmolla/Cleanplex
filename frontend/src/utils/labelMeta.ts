import { useEffect, useState } from 'react'
import { api } from '../api/client'
import type { TranslationKey } from '../i18n'

export type SeverityTier = 'high' | 'medium' | 'low' | 'minimal' | 'none'
export type ActiveSeverity = 'high' | 'medium' | 'low' | 'minimal'

export const ACTIVE_TIERS: readonly ActiveSeverity[] = ['high', 'medium', 'low', 'minimal'] as const
export const ALL_TIERS: readonly SeverityTier[] = ['high', 'medium', 'low', 'minimal', 'none'] as const

export const TIER_RANK: Record<SeverityTier, number> = {
  high: 4,
  medium: 3,
  low: 2,
  minimal: 1,
  none: 0,
}

export const TIER_LABEL_KEY: Record<SeverityTier, TranslationKey> = {
  high: 'settings_bucket_high',
  medium: 'settings_bucket_medium',
  low: 'settings_bucket_low',
  minimal: 'settings_bucket_minimal',
  none: 'settings_bucket_none',
}

export const GEN4_CONTEXT_SET: ReadonlySet<string> = new Set([
  'WOMAN_ON_TOP',
  'MAN_ON_TOP',
  'FROM_BEHIND',
  'STANDING_OR_SIDE',
  'MAN_AND_WOMAN',
  'WOMEN_ONLY',
  'MEN_ONLY',
  'THREE_OR_MORE',
])

// Built-in defaults matching cleanplex/importers/_common.py so colors & sorting work
// immediately before /api/settings/detector-labels resolves (and in isolated unit tests).
export const DEFAULT_LABEL_SEVERITY: Record<string, SeverityTier> = {
  // Legacy NudeNet
  FEMALE_GENITALIA_EXPOSED: 'high',
  MALE_GENITALIA_EXPOSED: 'high',
  FEMALE_BREAST_EXPOSED: 'high',
  BUTTOCKS_EXPOSED: 'medium',
  ANUS_EXPOSED: 'medium',
  BELLY_EXPOSED: 'medium',
  FEMALE_GENITALIA_COVERED: 'low',
  FEMALE_BREAST_COVERED: 'low',
  MALE_BREAST_EXPOSED: 'minimal',
  FEET_EXPOSED: 'minimal',
  ARMPITS_EXPOSED: 'minimal',
  MALE_BREAST_COVERED: 'minimal',
  BUTTOCKS_COVERED: 'minimal',
  ANUS_COVERED: 'minimal',
  BELLY_COVERED: 'minimal',
  FEET_COVERED: 'minimal',
  ARMPITS_COVERED: 'minimal',
  FACE_FEMALE: 'minimal',
  FACE_MALE: 'minimal',
  // Public Gen 4 Modesty buckets (14)
  EXPLICIT_SEXUAL_CONTENT: 'high',
  EXPOSED_GENITALIA: 'high',
  EXPOSED_FEMALE_BREASTS: 'high',
  IMPLIED_SEXUAL_ACTIVITY: 'medium',
  HIDDEN_NUDITY_OR_UNDRESSING: 'medium',
  BARE_BUTTOCKS: 'low',
  LINGERIE_OR_UNDERWEAR: 'low',
  SWIMWEAR: 'low',
  REVEALING_CLEAVAGE: 'low',
  ROMANTIC_KISSING: 'low',
  SUGGESTIVE_TOUCHING: 'low',
  BARE_MALE_CHEST: 'minimal',
  MENS_UNDERWEAR: 'minimal',
  BARE_LEGS_OR_FEET: 'minimal',
  // Gen 4 — High
  FEMALE_BREASTS_BARE: 'high',
  FEMALE_NIPPLE_SHOWING: 'high',
  PUSSY_VISIBLE: 'high',
  PENIS_VISIBLE: 'high',
  PENIS_IN_PUSSY_VISIBLE: 'high',
  PENIS_IN_ANUS_VISIBLE: 'high',
  BLOWJOB: 'high',
  HAND_ON_PENIS: 'high',
  LICKING_PUSSY: 'high',
  FINGERING_PUSSY: 'high',
  FINGERING_ANUS: 'high',
  LICKING_ANUS: 'high',
  WOMAN_MASTURBATING: 'high',
  MAN_MASTURBATING: 'high',
  SEX_TOY_IN_USE: 'high',
  SEX_NAKED_GENITALS_HIDDEN: 'high',
  SUCKING_OR_LICKING_BREASTS: 'high',
  HAND_ON_BARE_BREAST: 'high',
  // Gen 4 — Medium
  ANUS_VISIBLE: 'medium',
  PUBIC_HAIR_ONLY: 'medium',
  WOMAN_NAKED_PARTS_HIDDEN: 'medium',
  MAN_NAKED_PARTS_HIDDEN: 'medium',
  SEX_WITH_CLOTHES_ON: 'medium',
  SEX_UNDER_COVERS: 'medium',
  GRINDING_WITH_CLOTHES_ON: 'medium',
  RUBBING_PUSSY_OVER_CLOTHES: 'medium',
  IN_BED_TOGETHER_NAKED: 'medium',
  STRIPTEASE_OR_LAP_DANCE: 'medium',
  UNDRESSING_SOMEONE_ELSE: 'medium',
  WOMAN_UNDRESSING: 'medium',
  MAN_UNDRESSING: 'medium',
  HAND_ON_BARE_BUTTOCKS: 'medium',
  // Gen 4 — Low
  BUTTOCKS_BARE: 'low',
  BRA: 'low',
  LINGERIE: 'low',
  PANTIES_OR_THONG: 'low',
  BIKINI_OR_SWIMSUIT: 'low',
  DEEP_CLEAVAGE: 'low',
  KISSING_ON_MOUTH: 'low',
  KISSING_NECK_OR_BODY: 'low',
  HAND_ON_BREAST_OVER_CLOTHES: 'low',
  HAND_ON_BUTTOCKS_OVER_CLOTHES: 'low',
  KISSING_OR_LICKING_MAN_CHEST: 'low',
  // Gen 4 — Minimal
  MALE_CHEST_BARE: 'minimal',
  UNDERWEAR_MAN: 'minimal',
  WOMAN_BARE_LEGS: 'minimal',
  WOMAN_BARE_FEET: 'minimal',
  // Gen 4 — Context only
  WOMAN_ON_TOP: 'none',
  MAN_ON_TOP: 'none',
  FROM_BEHIND: 'none',
  STANDING_OR_SIDE: 'none',
  MAN_AND_WOMAN: 'none',
  WOMEN_ONLY: 'none',
  MEN_ONLY: 'none',
  THREE_OR_MORE: 'none',
}

export const MODESTY_LABEL_SET: ReadonlySet<string> = new Set([
  'EXPLICIT_SEXUAL_CONTENT',
  'EXPOSED_GENITALIA',
  'EXPOSED_FEMALE_BREASTS',
  'IMPLIED_SEXUAL_ACTIVITY',
  'HIDDEN_NUDITY_OR_UNDRESSING',
  'BARE_BUTTOCKS',
  'LINGERIE_OR_UNDERWEAR',
  'SWIMWEAR',
  'REVEALING_CLEAVAGE',
  'ROMANTIC_KISSING',
  'SUGGESTIVE_TOUCHING',
  'BARE_MALE_CHEST',
  'MENS_UNDERWEAR',
  'BARE_LEGS_OR_FEET',
])

export const GEN4_LABEL_SET: ReadonlySet<string> = new Set(
  Object.keys(DEFAULT_LABEL_SEVERITY).filter(
    k =>
      !MODESTY_LABEL_SET.has(k)
      && !k.endsWith('_EXPOSED')
      && !k.endsWith('_COVERED')
      && k !== 'FACE_FEMALE'
      && k !== 'FACE_MALE',
  ),
)

export interface DetectorLabelsPayload {
  labels: string[]
  legacy_labels?: string[]
  modesty_labels?: string[]
  gen4_labels?: string[]
  gen4_fine_labels?: string[]
  gen4_model_flavor?: string
  context_labels?: string[]
  scanner_engine?: string
  severities?: Record<string, string>
  default_severities?: Record<string, string>
}

let cache: DetectorLabelsPayload | null = null
let inflight: Promise<DetectorLabelsPayload> | null = null
const listeners = new Set<() => void>()

export function invalidateDetectorLabelsCache(): void {
  cache = null
  listeners.forEach(fn => fn())
}

export function loadDetectorLabels(): Promise<DetectorLabelsPayload> {
  if (cache) return Promise.resolve(cache)
  if (!inflight) {
    inflight = api
      .get<DetectorLabelsPayload>('/api/settings/detector-labels')
      .then(d => {
        cache = d
        return d
      })
      .finally(() => {
        inflight = null
      })
  }
  return inflight
}

export function useDetectorLabels(): {
  data: DetectorLabelsPayload | null
  severities: Record<string, string> | undefined
  engine: string
  gen4Set: ReadonlySet<string>
  legacySet: ReadonlySet<string>
} {
  const [data, setData] = useState<DetectorLabelsPayload | null>(cache)
  const [tick, setTick] = useState(0)

  useEffect(() => {
    const bump = () => setTick(n => n + 1)
    listeners.add(bump)
    return () => { listeners.delete(bump) }
  }, [])

  useEffect(() => {
    let cancelled = false
    loadDetectorLabels()
      .then(d => { if (!cancelled) setData(d) })
      .catch(() => {})
    return () => { cancelled = true }
  }, [tick])

  const gen4Set = data?.gen4_labels?.length ? new Set(data.gen4_labels) : GEN4_LABEL_SET
  const legacySet = data?.legacy_labels?.length
    ? new Set(data.legacy_labels)
    : new Set(Object.keys(DEFAULT_LABEL_SEVERITY).filter(k => !GEN4_LABEL_SET.has(k)))

  return {
    data,
    severities: data?.severities,
    engine: data?.scanner_engine || 'legacy',
    gen4Set,
    legacySet,
  }
}

export function normalizeTier(raw?: string | null): SeverityTier {
  const t = (raw || '').toLowerCase()
  if (t === 'high' || t === 'medium' || t === 'low' || t === 'minimal' || t === 'none') return t
  return 'minimal'
}

export function tierOfLabel(label: string, severities?: Record<string, string>): SeverityTier {
  const live = severities?.[label]
  if (live) return normalizeTier(live)
  return DEFAULT_LABEL_SEVERITY[label] ?? 'minimal'
}

export function isGen4Label(label: string, gen4Set: ReadonlySet<string> = GEN4_LABEL_SET): boolean {
  return gen4Set.has(label)
}

export function sortLabelsByTier(labels: string[], severities?: Record<string, string>): string[] {
  return [...labels].sort((a, b) => {
    const diff = TIER_RANK[tierOfLabel(b, severities)] - TIER_RANK[tierOfLabel(a, severities)]
    return diff !== 0 ? diff : a.localeCompare(b)
  })
}

export function tierChipClass(tier: SeverityTier, active = false): string {
  if (active) {
    return 'bg-hayaa-gold/25 border-hayaa-gold/60 text-hayaa-gold font-medium'
  }
  switch (tier) {
    case 'high':
      return 'bg-red-500/15 border-red-500/35 text-red-300'
    case 'medium':
      return 'bg-amber-500/15 border-amber-500/35 text-amber-300'
    case 'low':
      return 'bg-sky-500/15 border-sky-500/35 text-sky-300'
    case 'minimal':
      return 'bg-white/5 border-hayaa-border text-gray-300'
    case 'none':
      return 'bg-transparent border-hayaa-border/70 text-gray-400'
  }
}

export function tierBadgeClass(tier: SeverityTier): string {
  switch (tier) {
    case 'high':
      return 'bg-red-500/20 text-red-300 border-red-500/40'
    case 'medium':
      return 'bg-amber-500/20 text-amber-300 border-amber-500/40'
    case 'low':
      return 'bg-sky-500/20 text-sky-300 border-sky-500/40'
    case 'minimal':
      return 'bg-gray-500/20 text-gray-300 border-gray-500/30'
    case 'none':
      return 'bg-white/5 text-gray-400 border-hayaa-border'
  }
}

export function tierHeadingClass(tier: SeverityTier): string {
  switch (tier) {
    case 'high': return 'text-red-300'
    case 'medium': return 'text-amber-300'
    case 'low': return 'text-sky-300'
    case 'minimal': return 'text-gray-300'
    case 'none': return 'text-gray-400'
  }
}

export function tierBarBorderClass(tier: SeverityTier): string {
  switch (tier) {
    case 'high': return 'border-red-400/70'
    case 'medium': return 'border-amber-400/70'
    case 'low': return 'border-sky-400/70'
    case 'minimal': return 'border-gray-500/60'
    case 'none': return 'border-hayaa-border'
  }
}

export function tierFillClass(tier: SeverityTier): string {
  switch (tier) {
    case 'high': return 'bg-red-400'
    case 'medium': return 'bg-amber-400'
    case 'low': return 'bg-sky-400'
    case 'minimal': return 'bg-gray-400'
    case 'none': return 'bg-gray-500'
  }
}
