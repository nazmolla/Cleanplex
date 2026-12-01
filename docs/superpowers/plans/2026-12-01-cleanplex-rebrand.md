# Cleanplex Rebrand Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace every user-visible Hayaa name, copy and icon with Cleanplex branding while keeping the community sync feature and all internal identifiers unchanged.

**Architecture:** The portal renders all copy from `frontend/src/i18n/{en,ar}.ts`, so the rename is a dictionary-value change plus two icon PNGs and the HTML title/favicon links. No Python, API route, CSS token or behaviour changes are involved; the Docker image rebuilds the frontend from source, so generated bundles are not committed.

**Tech Stack:** TypeScript/React, Vitest, Vite, Tailwind, Pillow (icon generation), Docker/GHCR for publishing.

**Spec:** `docs/superpowers/specs/2026-12-01-cleanplex-rebrand-design.md`

**Issue:** `nazmolla/Cleanplex#247`

## Global Constraints

- Change dictionary **values only** in `frontend/src/i18n/en.ts` and `ar.ts`. Keep every key and every plural form; `ar.ts` must remain assignable to `DictionarySchema<typeof en>`.
- Internal identifiers stay as they are: `/api/hayaa/*` routes, `hayaa_sync` modules, `hayaa_*` i18n keys, `bg-hayaa-*` CSS tokens, component filenames and test filenames.
- No behaviour change to scanning, filtering, community sync, the front door or enforcement.
- The Docker image builds the frontend itself (`Dockerfile:4-10`); do not commit generated bundles. Only source icons and HTML are changed.
- All commits reference `Part of #247` except the final one, which uses `Closes #247`.

## Review Focus

- Arabic dictionary must still type-check against the English schema — covered by Task 1's `npm run build` and a dedicated type assertion test.
- Copy assertions in existing tests still reference old text — covered by Task 1 test updates and full `npm test`.
- Browser tab, favicon and apple-touch icon must be Cleanplex — covered by Task 2's `branding-assets.test.ts`.
- Icon files must be valid PNGs at the original 64×180 sizes — covered by Task 2's dimension/signature assertions.
- Internal routes/CSS must survive untouched — covered by Task 3's grep verification that `/api/hayaa/` and `bg-hayaa-` are still present.

---

### Task 1: Rename user-facing dictionary copy

**Files:**
- Modify: `frontend/src/i18n/en.ts` (47 values), `frontend/src/i18n/ar.ts` (47 values)
- Create: `frontend/src/__tests__/i18n/branding.test.ts`
- Modify: `frontend/src/__tests__/components/EnforcementPanel.test.tsx`, `frontend/src/__tests__/components/HayaaBanner.test.tsx`, `frontend/src/__tests__/components/HayaaSync.test.tsx`

**Interfaces:**
- Consumes: `en` and `ar` objects from `frontend/src/i18n/en.ts` / `ar.ts`.
- Produces: same keys and types, with no `/hayaa|حياء/i` match in any value. Later tasks rely on this.

- [ ] **Step 1: Write the failing test** in `frontend/src/__tests__/i18n/branding.test.ts`:

```ts
import { describe, it, expect } from 'vitest'
import { en } from '../../i18n/en'
import { ar } from '../../i18n/ar'

describe('user-facing branding', () => {
  it('has no Hayaa wording in English or Arabic values', () => {
    for (const dict of [en, ar]) {
      for (const [key, value] of Object.entries(dict)) {
        expect(`${key}=${String(value)}`).not.toMatch(/hayaa|حياء/i)
      }
    }
  })

  it('uses the pinned brand copy', () => {
    expect(en.brand_name).toBe('Cleanplex')
    expect(en.brand_formerly).toBe('for Plex')
    expect(en.about_meaning_title).toBe('What "Cleanplex" means')
    expect(en.about_disclaimer).toBe('Cleanplex is an independent project. It works with Plex but is not made or endorsed by Plex.')
    expect(en.enf_frontdoor_inactive).toBe('Front door not installed: only clients Cleanplex can control are filtered.')
    expect(en.settings_sec_hayaa_sync).toBe('Community Sync')
  })

  it('keeps the Arabic dictionary assignable to the English schema', () => {
    const typed: typeof en = ar
    expect(typed.brand_name).toBe('Cleanplex')
  })
})
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd frontend && npm test -- --run src/__tests__/i18n/branding.test.ts`
Expected: FAIL with values still containing Hayaa.

- [ ] **Step 3: Rewrite the dictionary values**

In both `en.ts` and `ar.ts`, keep keys unchanged and apply these pinned values:

- `brand_name: 'Cleanplex'`
- `brand_formerly: 'for Plex'` (Arabic: `'لـ Plex'`)
- `about_meaning_title: 'What "Cleanplex" means'` (Arabic: `'ما معنى "Cleanplex"'`)
- `about_meaning_1: 'Cleanplex is a local companion for Plex: it scans your library on this server and hides the scenes you choose to skip. "Clean" is the clean playback you get; "plex" is the Plex library it works with.'`
- `about_meaning_2: 'The icon is the Cleanplex mark: a clean view in front of your Plex library.'`
- `about_disclaimer: 'Cleanplex is an independent project. It works with Plex but is not made or endorsed by Plex.'`
- `about_vision_intro`: replace `Hayaa for Plex` / `Hayaa for Plex (formerly Cleanplex)` with `Cleanplex`.
- `enf_frontdoor_active: 'Front door active: every client reaches Plex through Cleanplex.'`
- `enf_frontdoor_inactive: 'Front door not installed: only clients Cleanplex can control are filtered.'`
- `settings_sec_hayaa_sync: 'Community Sync'`, `settings_sec_hayaa: 'Community Sync'`
- `hayaa_banner_title: 'New: community sync'`
- `hayaa_banner_body: 'Scanning a film takes hours. With community sync, a title scanned on one server helps every server with the same file. Only time ranges and labels are shared, never titles, file names or frames.'`
- `hayaa_desc`: replace `Hayaa community sync` with `community sync`.

For every remaining affected key in the inventory, replace the product word with `Cleanplex` (Arabic: `Cleanplex` in place of `حياء`) and adjust surrounding grammar; do not restructure sentences otherwise. For `about_meaning_1`/`about_meaning_2` in Arabic use a short Arabic description of Cleanplex rather than a definition of the Arabic word.

Update the existing copy assertions: `EnforcementPanel.test.tsx` to the new inactive string, `HayaaBanner.test.tsx` to `'New: community sync'`, and `HayaaSync.test.tsx`'s test name to `says why community sync held titles back`.

- [ ] **Step 4: Run tests and build**

Run: `cd frontend && npm test && npm run build`
Expected: all tests pass, TypeScript build succeeds (proves the Arabic dictionary still matches the schema).

- [ ] **Step 5: Commit**

```bash
git add frontend/src/i18n frontend/src/__tests__/i18n frontend/src/__tests__/components
git commit -m "feat: rename user-facing copy to Cleanplex

Part of #247"
```

### Task 2: Rebrand browser title and icons

**Files:**
- Modify: `frontend/index.html:6-8`
- Modify (binary, keep filenames): `frontend/src/assets/hayaa-icon-64.png`, `frontend/src/assets/hayaa-icon-180.png`
- Create: `frontend/src/__tests__/branding-assets.test.ts`

**Interfaces:**
- Consumes: `docs/images/cleanplex-logo.png` (256×256 RGBA) as the source mark.
- Produces: HTML title `Cleanplex`, icon links via the existing paths, PNGs at 64×64 and 180×180.

- [ ] **Step 1: Write the failing test** in `frontend/src/__tests__/branding-assets.test.ts`:

```ts
import { readFileSync } from 'node:fs'
import { describe, it, expect } from 'vitest'

describe('branding assets', () => {
  it('uses the Cleanplex title and favicon', () => {
    const html = readFileSync('index.html', 'utf8')
    expect(html).toContain('<title>Cleanplex</title>')
    expect(html).not.toMatch(/hayaa/i)
  })

  it('ships valid icons at the expected sizes', () => {
    for (const [path, size] of [['src/assets/hayaa-icon-64.png', 64], ['src/assets/hayaa-icon-180.png', 180]] as const) {
      const png = readFileSync(path)
      expect(png.subarray(0, 8)).toEqual(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]))
      expect(png.readUInt32BE(16)).toBe(size)
      expect(png.readUInt32BE(20)).toBe(size)
    }
  })
})
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd frontend && npm test -- --run src/__tests__/branding-assets.test.ts`
Expected: FAIL on the old title.

- [ ] **Step 3: Replace the title and regenerate icons**

Set `frontend/index.html:6` to `<title>Cleanplex</title>`; keep lines 7-8' hrefs pointing at the existing asset paths. Use Pillow to resize `docs/images/cleanplex-logo.png` to 64×64 and 180×180 with `Image.Resampling.LANCZOS`, preserving alpha, and overwrite the two PNGs in `frontend/src/assets/`.

- [ ] **Step 4: Run tests and build**

Run: `cd frontend && npm test && npm run build`
Expected: all tests pass and the built bundle is written to `../cleanplex/web/static/`.

- [ ] **Step 5: Commit**

```bash
git add frontend/index.html frontend/src/assets frontend/src/__tests__/branding-assets.test.ts
git commit -m "feat: replace browser icon and title with Cleanplex mark

Part of #247"
```

### Task 3: Verify shipped assets, document, publish and close

**Files:**
- Modify: `README.md` (only if the profile/branding section needs a wording touch-up; otherwise none)
- Modify: `.superpowers/sdd/...` ledger if present (local only, not committed)

**Interfaces:**
- Consumes: the rebuilt `cleanplex/web/static/` bundle from Task 2.
- Produces: updated fork `main`, updated PR #245 head, published image tags, closed issue #247.

- [ ] **Step 1: Verify the built assets no longer contain Hayaa in user-visible copy**

Run from repo root:

```bash
grep -rni 'hayaa' frontend/src/i18n frontend/index.html || echo 'clean'
grep -rni 'hayaa' cleanplex/web/static/assets | head -5 || echo 'bundle clean'
grep -rn '/api/hayaa/\|bg-hayaa-' frontend/src | head -5   # internal identifiers must remain
```

Expected: first two commands print `clean`; the third still lists internal routes/CSS tokens.

- [ ] **Step 2: Run full verification**

Run: `cd frontend && npm test && npm run build`, then from repo root `.venv312/bin/python -m pytest tests/ -q --ignore=tests/unit/test_siglip_detector.py`.
Expected: 237+ frontend tests pass, build exits 0, backend has only the known environment failures (nudenet/ONNX/cv2).

- [ ] **Step 3: Commit docs/ledger updates, push, update PR**

```bash
git add -A
git commit -m "docs: finish Cleanplex rebrand

Closes #247"
git push origin main
```

Expected: PR #245 head advances and remains mergeable.

- [ ] **Step 4: Publish the image**

Build and push `ghcr.io/loukaniko85/cleanplex:0.2.6`, `:0.2` and `:latest` with the corrected frontend.

- [ ] **Step 5: Close the issue with a resolution comment**

Post a comment on `nazmolla/Cleanplex#247` using the §8.1 template, then close it as completed.
