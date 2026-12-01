# Cleanplex rebrand: user-facing strings and icon only

## Intent

This fork is Cleanplex, but the portal still shows the upstream name. The user
reported a screenshot at `settings?section=about` showing “Hayaa for Plex”, the
Hayaa explanation, “Community Sync (Hayaa)”, and “Front door not installed:
only clients Hayaa can control are filtered.” The README was rebranded in the
fork; the frontend source was not. Keep the community sync feature, remove its
Hayaa branding from everything a user can see.

## Goals

- Every user-visible string in the English and Arabic dictionaries says
  **Cleanplex**, not Hayaa. This includes brand name, setup wizard, About page,
  sidebar, settings section labels, sync panel, and the enforcement panel.
- The browser tab title, favicon, sidebar icon and setup icon use the
  Cleanplex mark from `docs/images/cleanplex-logo.png`.
- The built assets served by the container reflect the rename.

## Non-goals / anti-goals

- No API route, module, CSS token, database or test-helper rename. `/api/hayaa/*`,
  `hayaa_sync`, `bg-hayaa-*` etc. are internal and not visible in the portal.
- No change to community sync behaviour, settings, quotas or storage.
- No behaviour change to scanning, filtering, the front door or enforcement.

## Constraints

- `frontend/src/i18n/en.ts` and `ar.ts` are keyed dictionaries typed against the
  English dictionary. Keep all keys and plural forms; change only values.
- Some tests assert on copy (e.g. `EnforcementPanel.test.tsx` matching
  “Front door not installed”); those assertions must be updated with the copy.
- `cleanplex/web/static/` is gitignored except `index.html`; rebuilt bundles
  need to be force-added so the image serves the new assets.

## Approaches

1. **User-visible rename (chosen).** Rewrite dictionary values, HTML title and
   icon links, replace the two icon PNGs with Cleanplex artwork, rebuild the
   frontend and republish the image. Small, low risk, fixes the reported portal.
2. Full internal rename of modules/routes/CSS/tests. Rejected: large refactor,
   risks breaking sync, no user-visible benefit.

## Builder calls

- Regenerate `frontend/src/assets/hayaa-icon-64.png` and `...-180.png` from
  `docs/images/cleanplex-logo.png`, keeping their filenames and paths to avoid
  touching internal imports.
- Keep the existing i18n keys, including `hayaa_*` keys; only their values change.
- Republish `ghcr.io/loukaniko85/cleanplex:0.2.6` and `:latest` with corrected
  assets. If you would rather ship a new patch version, say so at approval.

## Verification

- Grep `frontend/src/i18n` and `frontend/index.html` for “Hayaa”: no matches
  outside internal comments/keys.
- `npm test` and `npm run build`; load the UI and confirm brand, About, Users,
  Stream Filtering and Community Sync screens say Cleanplex.
- Confirm the published image serves the new bundle.
