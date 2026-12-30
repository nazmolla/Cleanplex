import type { TranslateFn, TranslationKey } from '../i18n'
import { shortLabel } from './labels'
import { sortLabelsByTier } from './labelMeta'

export interface LabelTreeNode {
  id: string
  nameKey: TranslationKey
  /** Nested sub-groups (e.g. Breasts, Genitals, Oral Sex). */
  children?: LabelTreeNode[]
  /** Leaf detector label codes directly under this node. */
  labels?: string[]
}

/**
 * 3-level filter hierarchy covering all 55 Gen 4 labels.
 * Purely for Browse & Analytics filtering — never changes stored labels, detection, or severity buckets.
 */
export const GEN4_LABEL_TREE: readonly LabelTreeNode[] = [
  {
    id: 'body',
    nameKey: 'tree_body',
    children: [
      {
        id: 'body_breasts',
        nameKey: 'tree_body_breasts',
        labels: ['FEMALE_BREASTS_BARE', 'FEMALE_NIPPLE_SHOWING'],
      },
      {
        id: 'body_genitals',
        nameKey: 'tree_body_genitals',
        labels: ['PUSSY_VISIBLE', 'PENIS_VISIBLE', 'ANUS_VISIBLE', 'PUBIC_HAIR_ONLY'],
      },
      {
        id: 'body_full_buttocks',
        nameKey: 'tree_body_full_buttocks',
        labels: ['WOMAN_NAKED_PARTS_HIDDEN', 'MAN_NAKED_PARTS_HIDDEN', 'BUTTOCKS_BARE'],
      },
      {
        id: 'body_other',
        nameKey: 'tree_body_other',
        labels: ['MALE_CHEST_BARE', 'WOMAN_BARE_LEGS', 'WOMAN_BARE_FEET'],
      },
    ],
  },
  {
    id: 'clothing',
    nameKey: 'tree_clothing',
    labels: [
      'DEEP_CLEAVAGE',
      'BRA',
      'LINGERIE',
      'PANTIES_OR_THONG',
      'BIKINI_OR_SWIMSUIT',
      'UNDERWEAR_MAN',
    ],
  },
  {
    id: 'actions',
    nameKey: 'tree_actions',
    children: [
      {
        id: 'act_penetration',
        nameKey: 'tree_act_penetration',
        labels: [
          'PENIS_IN_PUSSY_VISIBLE',
          'PENIS_IN_ANUS_VISIBLE',
          'SEX_NAKED_GENITALS_HIDDEN',
          'SEX_TOY_IN_USE',
        ],
      },
      {
        id: 'act_oral',
        nameKey: 'tree_act_oral',
        labels: ['BLOWJOB', 'LICKING_PUSSY', 'LICKING_ANUS'],
      },
      {
        id: 'act_manual_solo',
        nameKey: 'tree_act_manual_solo',
        labels: [
          'HAND_ON_PENIS',
          'FINGERING_PUSSY',
          'FINGERING_ANUS',
          'WOMAN_MASTURBATING',
          'MAN_MASTURBATING',
        ],
      },
      {
        id: 'act_clothed_implied',
        nameKey: 'tree_act_clothed_implied',
        labels: [
          'SEX_WITH_CLOTHES_ON',
          'SEX_UNDER_COVERS',
          'GRINDING_WITH_CLOTHES_ON',
          'RUBBING_PUSSY_OVER_CLOTHES',
          'IN_BED_TOGETHER_NAKED',
        ],
      },
      {
        id: 'act_undressing',
        nameKey: 'tree_act_undressing',
        labels: [
          'STRIPTEASE_OR_LAP_DANCE',
          'UNDRESSING_SOMEONE_ELSE',
          'WOMAN_UNDRESSING',
          'MAN_UNDRESSING',
        ],
      },
      {
        id: 'act_kissing',
        nameKey: 'tree_act_kissing',
        labels: [
          'KISSING_ON_MOUTH',
          'KISSING_NECK_OR_BODY',
          'SUCKING_OR_LICKING_BREASTS',
          'KISSING_OR_LICKING_MAN_CHEST',
        ],
      },
      {
        id: 'act_touching',
        nameKey: 'tree_act_touching',
        labels: [
          'HAND_ON_BARE_BREAST',
          'HAND_ON_BARE_BUTTOCKS',
          'HAND_ON_BREAST_OVER_CLOTHES',
          'HAND_ON_BUTTOCKS_OVER_CLOTHES',
        ],
      },
    ],
  },
  {
    id: 'context',
    nameKey: 'tree_context',
    children: [
      {
        id: 'ctx_positions',
        nameKey: 'tree_ctx_positions',
        labels: ['WOMAN_ON_TOP', 'MAN_ON_TOP', 'FROM_BEHIND', 'STANDING_OR_SIDE'],
      },
      {
        id: 'ctx_people',
        nameKey: 'tree_ctx_people',
        labels: ['MAN_AND_WOMAN', 'WOMEN_ONLY', 'MEN_ONLY', 'THREE_OR_MORE'],
      },
    ],
  },
] as const

export interface ResolvedTreeNode {
  id: string
  nameKey: TranslationKey
  /** All available leaf labels anywhere under this node. */
  allLabels: string[]
  /** Direct leaf labels on this node (when it has no sub-groups). */
  directLabels: string[]
  /** Non-empty child sub-groups. */
  children: ResolvedTreeNode[]
}

const MODESTY_LABEL_LIST: readonly string[] = [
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
] as const

const MODESTY_LABEL_SET: ReadonlySet<string> = new Set(MODESTY_LABEL_LIST)

const KNOWN_GEN4_SET: ReadonlySet<string> = new Set([
  ...GEN4_LABEL_TREE.flatMap(n => [
    ...(n.labels ?? []),
    ...(n.children ?? []).flatMap(c => c.labels ?? []),
  ]),
  ...MODESTY_LABEL_LIST,
])

function resolveNode(
  node: LabelTreeNode,
  available: ReadonlySet<string>,
  severities?: Record<string, string>,
): ResolvedTreeNode | null {
  const children = (node.children ?? [])
    .map(c => resolveNode(c, available, severities))
    .filter((c): c is ResolvedTreeNode => c !== null)
  const directLabels = sortLabelsByTier(
    (node.labels ?? []).filter(l => available.has(l)),
    severities,
  )
  const allLabels = [
    ...directLabels,
    ...children.flatMap(c => c.allLabels),
  ]
  if (allLabels.length === 0) return null
  return {
    id: node.id,
    nameKey: node.nameKey,
    allLabels,
    directLabels,
    children,
  }
}

/**
 * Filter GEN4_LABEL_TREE down to only labels present in *availableLabels*,
 * appending a collapsed "Legacy" group at the bottom if any non-Gen-4 labels exist.
 */
export function buildLabelTree(
  availableLabels: readonly string[],
  severities?: Record<string, string>,
): ResolvedTreeNode[] {
  const availSet = new Set(availableLabels)
  const roots = GEN4_LABEL_TREE
    .map(n => resolveNode(n, availSet, severities))
    .filter((n): n is ResolvedTreeNode => n !== null)

  const modesty = sortLabelsByTier(
    availableLabels.filter(l => MODESTY_LABEL_SET.has(l)),
    severities,
  )
  if (modesty.length > 0) {
    roots.push({
      id: 'modesty',
      nameKey: 'tree_modesty',
      allLabels: modesty,
      directLabels: modesty,
      children: [],
    })
  }

  const legacy = sortLabelsByTier(
    availableLabels.filter(l => !KNOWN_GEN4_SET.has(l)),
    severities,
  )
  if (legacy.length > 0) {
    roots.push({
      id: 'legacy',
      nameKey: 'tree_legacy',
      allLabels: legacy,
      directLabels: legacy,
      children: [],
    })
  }
  return roots
}

export interface SelectionSummaryChip {
  key: string
  text: string
  labels: string[]
}

/**
 * Collapse fully-selected tree branches into compact chips (e.g. "Oral Sex (3)")
 * while showing remaining individual picks by their readable short names.
 */
export function summarizeSelectedLabels(
  selected: ReadonlySet<string>,
  availableLabels: readonly string[],
  t: TranslateFn,
  severities?: Record<string, string>,
): SelectionSummaryChip[] {
  if (selected.size === 0) return []
  const pool = availableLabels.length > 0
    ? Array.from(new Set([...availableLabels, ...selected]))
    : Array.from(selected)
  const tree = buildLabelTree(pool, severities)
  const covered = new Set<string>()
  const chips: SelectionSummaryChip[] = []

  const walk = (node: ResolvedTreeNode) => {
    if (node.children.length === 1 && node.directLabels.length === 0) {
      walk(node.children[0])
      return
    }
    if (node.allLabels.length >= 2 && node.allLabels.every(l => selected.has(l))) {
      chips.push({
        key: `tree:${node.id}`,
        text: `${t(node.nameKey)} (${node.allLabels.length})`,
        labels: node.allLabels,
      })
      for (const l of node.allLabels) covered.add(l)
      return
    }
    for (const child of node.children) walk(child)
  }

  for (const root of tree) walk(root)

  for (const lbl of sortLabelsByTier(Array.from(selected), severities)) {
    if (!covered.has(lbl)) {
      chips.push({
        key: `lbl:${lbl}`,
        text: shortLabel(lbl, t),
        labels: [lbl],
      })
    }
  }
  return chips
}
