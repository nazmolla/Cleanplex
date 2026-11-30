# Per-user filtering profiles — design

**Date:** 2026-11-30
**Status:** awaiting approval

## Intent

An admin should be able to look at Settings → Users and see what each Plex account is: **Adults** by default, or Kids / Teens / Adults explicitly. Choosing a profile must do the whole job in one action — turn filtering on for that account and set its category levels — instead of the present two-step dance (toggle on, then click preset buttons buried in the category matrix).

The why: "Alice = Kids" should be visible at a glance and should describe what actually happens at playback. A label that disagrees with the levels would be worse than no label.

## Goals

- A stored, visible profile per user, in this order: `adults` (default), `teens`, `kids`, `custom`.
- Choosing a preset enables filtering and writes that preset's levels.
- Unassigned users behave as Adults, not as today's level-4 "filter everything" default.
- Editing any level by hand marks the profile `custom`.
- Selecting `custom` in the picker clears the assignment but leaves filtering on.

## Non-goals

- No new filtering behavior or thresholds; the front door keeps reading `enabled` plus effective levels.
- No per-device or per-client profiles.
- No change to the category matrix itself beyond removing its preset buttons.

## Constraints

- All SQL stays in `database.py`; schema changes are additive only.
- All I/O async; no N+1 reads when rendering the user list.
- Desktop UI rules from `CLAUDE.md` §5.6 apply (Modal/Toast/`btn-*` conventions, quiet text colors).
- New module requires a row in `CLAUDE.md` §1.

## Approaches considered

1. **Add `profile` to `user_filters`** — chosen. One row already exists per user, so the list needs one batched query and no join. Additive `ALTER TABLE ... DEFAULT 'adults'`; existing rows become Adults.
2. **Pseudo-category row in `user_category_prefs`** — rejected. Every consumer that iterates categories would need to skip the fake row.
3. **Derive the label by comparing levels to the presets** — rejected. Cannot distinguish "assigned Kids" from "manually set to Kids", and the label disappears on the first tweak.

## How it will work

### Shared presets

Move `FILTER_PRESETS` out of `cleanplex/web/routes/users.py` into a new `cleanplex/user_profiles.py`, next to a pure helper that merges a profile's levels with stored per-category overrides. `database.py`, `filter_engine.py` and the routes import it; no web layer is imported from the domain layer. Add the module to `CLAUDE.md` §1.

### Database

- Migration: `ALTER TABLE user_filters ADD COLUMN profile TEXT NOT NULL DEFAULT 'adults'`.
- `get_all_user_filters()` returns `profile` too; `upsert_user_filter()` accepts optional `profile`.
- New `get_effective_user_category_prefs(username)`: stored prefs over the stored profile's levels (default Adults), returning all categories. This replaces `get_user_category_prefs()` in the three filtering consumers, so new Plex accounts behave as Adults without a DB backfill.
- `apply_user_profile(username, profile)`: for a real preset, delete stored prefs, insert the preset's levels, set `enabled=1` and `profile=...`; for `custom`, set `profile='custom'` without touching levels or `enabled`.
- Editing a category (`upsert_user_category_pref`) sets `profile='custom'`; resetting all categories sets it back to `adults`.

### HTTP

- `PUT /api/users/{username}/profile` with `{profile}`; 422 for an unknown value. The existing `/preset/{preset}` route stays as a thin alias.
- `GET /api/users` includes `profile` (default `adults` for rows not yet stored).
- The on/off toggle route stays unchanged; it does not alter the profile.

### Frontend

- `Users.tsx`: a profile picker on each user row beside the on/off toggle; changing it calls the new endpoint and refreshes the row. The label is visible without expanding the row.
- `CategoryMatrix.tsx`: remove the Kids/Teens/Adults buttons and their state; the matrix shows the effective levels for that user.

### Tests

- Unit: effective prefs fall back to Adults; preset apply enables filtering and stores the profile; manual edit marks custom; reset returns to adults; toggle leaves profile intact.
- Integration: new profile route happy path + 422; GET users returns profile; preset alias still works.
- Frontend: update existing Users/CategoryMatrix tests for the picker and removed buttons.

### Docs and process

- File a GitHub issue before code, using the `CLAUDE.md` §2.2 template, then work from that issue number in the commit.
- README: document the per-user picker and the Adults default in the Users section.
- `CLAUDE.md`: add `user_profiles.py` to the module table.
- Full backend + frontend suites, then a clean build, before pushing to the open PR.

## Left to the implementer

- Exact placement of the picker in the row and the label wording ("Custom" vs "Adults (edited)") — use the existing row styling and keep it desktop-first.
- Whether to keep the preset alias endpoint long-term; keep it for this change.
