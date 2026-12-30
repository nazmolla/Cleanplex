import { describe, it, expect } from 'vitest'
import { translate } from '../../i18n'
import { GEN4_LABEL_SET } from '../../utils/labelMeta'
import { buildLabelTree, GEN4_LABEL_TREE, summarizeSelectedLabels } from '../../utils/labelTree'

const t = (key: Parameters<typeof translate>[1], vars?: Record<string, string | number>) =>
  translate('en', key, vars)

describe('labelTree', () => {
  it('covers all 55 Gen 4 labels with zero duplicates or orphans', () => {
    const all = GEN4_LABEL_TREE.flatMap(n => [
      ...(n.labels ?? []),
      ...(n.children ?? []).flatMap(c => c.labels ?? []),
    ])
    expect(all.length).toBe(55)
    expect(new Set(all).size).toBe(55)
    expect(new Set(all)).toEqual(GEN4_LABEL_SET)
  })

  it('groups non-Gen-4 labels into a separate Legacy branch', () => {
    const roots = buildLabelTree(['FEMALE_BREASTS_BARE', 'FEMALE_BREAST_EXPOSED', 'BUTTOCKS_EXPOSED'])
    expect(roots.map(r => r.id)).toEqual(['body', 'legacy'])
    expect(roots[1].allLabels).toContain('FEMALE_BREAST_EXPOSED')
    expect(roots[1].allLabels).toContain('BUTTOCKS_EXPOSED')
  })

  it('collapses fully-selected subgroups into compact summary chips', () => {
    const avail = ['BLOWJOB', 'LICKING_PUSSY', 'LICKING_ANUS', 'BRA', 'LINGERIE']
    const sel = new Set(['BLOWJOB', 'LICKING_PUSSY', 'LICKING_ANUS', 'BRA'])
    const chips = summarizeSelectedLabels(sel, avail, t)
    expect(chips.map(c => c.text)).toEqual(['Oral Sex (3)', 'Bra'])
    expect(chips[0].labels).toHaveLength(3)
  })
})
