# Per-user Filtering Profiles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give every Plex account a visible profile (Adults default, Teens, Kids, Custom); choosing one enables filtering and applies its levels.

**Architecture:** Store the profile on `user_filters`, move the preset data into a shared pure module, and resolve effective levels once in `database.py` so the filter engine, live skipping, proxy and UI all see the same Adults default. The UI gets a picker on each user row; the preset buttons leave the category matrix.

**Tech Stack:** Python 3.11+, FastAPI, aiosqlite, pytest/pytest-asyncio; React/TypeScript, Vitest.

**Spec:** `docs/superpowers/specs/2026-11-30-user-profiles-design.md`

## Global Constraints

- File a GitHub issue with the §2.2 template **before writing any code**; reference its number in each commit.
- All SQL lives in `database.py`; schema changes are additive only.
- All I/O async; no N+1 queries when rendering the user list (one batched read).
- Every Python module starts with a one-line docstring; public async DB helpers get docstrings.
- Desktop-first UI; `Modal`/`toast`/`btn-*` conventions from `CLAUDE.md` §5.6; quiet text uses `text-muted`, never `text-gray-500/600/700`; no `focus:outline-none`.
- New module requires a row in `CLAUDE.md` §1; user-visible behavior requires a README update.
- Full backend and frontend suites plus a clean build before pushing to the open PR.

## Review Focus

- A brand-new Plex account with no DB rows: must behave as Adults (level 3 nudity, not level 4) rather than the old filter-everything default. Test: `test_effective_prefs_for_user_without_row_is_adults` (Task 2) and `test_minimal_nudity_is_not_filtered_for_adults_default` (Task 3).
- A user explicitly switched off who then gets a preset: must be re-enabled. Test: `test_set_user_profile_enables_and_stores_levels` (Task 2).
- A user who tweaks one level after a preset: label must become `custom`, not keep claiming Kids. Test: `test_manual_category_edit_marks_profile_custom` (Task 2).
- The API receiving an unknown profile value: must 422, never write a row. Test: `test_profile_route_rejects_unknown_profile` (Task 4).
- Choosing `Custom` in the picker: must clear the label without changing `enabled`. Test: `test_custom_profile_leaves_enabled_unchanged` (Task 4).

---

### Task 1: Shared profile data and pure resolver

**Files:**
- Create: `cleanplex/user_profiles.py`
- Modify: `cleanplex/web/routes/users.py` (remove local `FILTER_PRESETS`, import shared one)
- Test: `tests/unit/test_user_profiles.py`
- Modify: `CLAUDE.md` (module table row)

**Interfaces:**
- Consumes: nothing new.
- Produces: `PROFILES: dict[str, dict[str, dict]]` with exactly `adults`, `teens`, `kids` (same levels as today's `FILTER_PRESETS`); `PROFILE_NAMES: tuple[str, ...] = ("adults", "teens", "kids", "custom")`; `effective_prefs(profile: str, stored: dict[str, dict]) -> dict[str, dict]` (preset levels for the profile, with stored per-category overrides winning; `custom` and unknown values mean stored prefs only, with missing categories left to the engine default).

- [ ] **Step 1: Create the issue (`gh issue create`) with title `Add visible per-user filtering profiles in Settings`, labels `frontend`, `backend`, `medium-priority`, and the five required sections. Record the issue number.**

- [ ] **Step 2: Write the failing tests**

```python
def test_profile_names_are_adults_teens_kids_custom():
    assert PROFILE_NAMES == ("adults", "teens", "kids", "custom")

def test_effective_prefs_uses_adults_levels_for_unassigned_user():
    prefs = effective_prefs("adults", {})
    assert prefs["nudity"]["level"] == 3
    assert prefs["drugs"]["level"] == 0

def test_effective_prefs_merges_stored_override_over_preset():
    prefs = effective_prefs("kids", {"fear": {"level": 1, "action": "skip"}})
    assert prefs["fear"]["level"] == 1
    assert prefs["nudity"]["level"] == 4
```

- [ ] **Step 3: Run them to verify they fail** (`pytest tests/unit/test_user_profiles.py -q`; expect import error).

- [ ] **Step 4: Create `cleanplex/user_profiles.py` with the three public names above**; move the preset dict verbatim from `users.py`, update `users.py` to import it, and add the `CLAUDE.md` row.

- [ ] **Step 5: Run the tests to verify they pass** (`pytest tests/unit/test_user_profiles.py -q`).

- [ ] **Step 6: Commit** — `feat: share user filtering profiles in a pure module (Closes #N)`.

### Task 2: Store the profile and resolve effective levels in the DB

**Files:**
- Modify: `cleanplex/database.py` (schema migrations at the existing `migrations` list; user filter and category helpers)
- Test: `tests/unit/test_database.py`, `tests/unit/test_database_categories.py`

**Interfaces:**
- Consumes: `PROFILES`, `effective_prefs` from Task 1.
- Produces: `get_all_user_filters() -> list[dict]` now includes `profile`; `upsert_user_filter(username: str, enabled: bool, profile: str | None = None) -> None`; `get_effective_user_category_prefs(username: str) -> dict[str, dict]`; `set_user_profile(username: str, profile: str) -> None`.

- [ ] **Step 1: Write failing tests**

```python
async def test_user_filters_default_profile_is_adults():
    await db.upsert_user_filter("alice", True)
    assert (await db.get_all_user_filters())[0]["profile"] == "adults"

async def test_set_user_profile_enables_and_stores_levels():
    await db.upsert_user_filter("alice", False)
    await db.set_user_profile("alice", "kids")
    assert (await db.get_user_filter("alice"))["enabled"] == 1
    assert (await db.get_effective_user_category_prefs("alice"))["fear"]["level"] == 3

async def test_manual_category_edit_marks_profile_custom():
    await db.set_user_profile("alice", "kids")
    await db.upsert_user_category_pref("alice", "fear", 1)
    assert (await db.get_user_filter("alice"))["profile"] == "custom"

async def test_reset_categories_restores_adults_profile():
    await db.set_user_profile("alice", "kids")
    await db.delete_user_category_prefs("alice")
    assert (await db.get_user_filter("alice"))["profile"] == "adults"

async def test_effective_prefs_for_user_without_row_is_adults():
    prefs = await db.get_effective_user_category_prefs("newcomer")
    assert prefs["nudity"]["level"] == 3
```

- [ ] **Step 2: Run them to verify they fail** (`pytest tests/unit/test_database.py tests/unit/test_database_categories.py -q`).

- [ ] **Step 3: Add the additive migration `ALTER TABLE user_filters ADD COLUMN profile TEXT NOT NULL DEFAULT 'adults'`** to the existing idempotent migration list; return `profile` from `get_all_user_filters`; add optional `profile` to `upsert_user_filter`.

- [ ] **Step 4: Implement `get_effective_user_category_prefs`** — read the user's `profile` (default `adults` when absent), read stored prefs in one query, and pass both to `effective_prefs`.

- [ ] **Step 5: Implement `set_user_profile`** — for a real preset delete stored prefs, insert its levels and set `enabled=1, profile=<name>` in one transaction; for `custom` set only `profile='custom'`, leaving levels and `enabled` untouched; raise `ValueError` for unknown names.

- [ ] **Step 6: Make `upsert_user_category_pref` set `profile='custom'` and `delete_user_category_prefs` set `profile='adults'`** in the same transactions.

- [ ] **Step 7: Run the tests to verify they pass.**

- [ ] **Step 8: Commit** — `feat: store per-user profiles and resolve adults defaults (Closes #N)`.

### Task 3: Make every filtering consumer use effective prefs

**Files:**
- Modify: `cleanplex/filter_engine.py:161`, `cleanplex/stream_proxy.py:416,493`, `cleanplex/web/routes/sessions.py:55`, `cleanplex/web/routes/users.py:73`
- Test: `tests/unit/test_filter_engine.py`, `tests/integration/test_routes_user_categories.py`

**Interfaces:**
- Consumes: `db.get_effective_user_category_prefs(username)` from Task 2.
- Produces: callers see full effective prefs; `get_user_category_prefs` remains for tests that assert stored rows.

- [ ] **Step 1: Write failing tests**

```python
async def test_minimal_nudity_is_not_filtered_for_adults_default(setup_db):
    assert not await filter_engine.is_filtered_for_user(
        {"category": "nudity", "severity": "minimal"}, "newcomer"
    )

async def test_effective_levels_are_returned_for_unconfigured_user(http_client):
    body = (await http_client.get("/api/users/newcomer/categories")).json()
    assert next(c for c in body["categories"] if c["category"] == "nudity")["level"] == 3
```

(If `is_filtered_for_user` does not exist, add that thin async wrapper in `filter_engine.py` as part of this task; do not change `_is_filtered` itself.)

- [ ] **Step 2: Run them to verify they fail.**

- [ ] **Step 3: Replace the five `db.get_user_category_prefs(...)` calls listed above with `db.get_effective_user_category_prefs(...)`**, keeping the `session.username else {}` guards in the proxy (an unidentified viewer must still get the full-strictness fallback). Update the mocked function name in `tests/unit/test_filter_engine.py`.

- [ ] **Step 4: Run the tests to verify they pass**, then the full backend suite (`pytest tests/ -q --ignore=tests/unit/test_siglip_detector.py`); expect only the eight known environment failures.

- [ ] **Step 5: Commit** — `fix: apply adults defaults in every filtering path (Closes #N)`.

### Task 4: HTTP surface for the profile picker

**Files:**
- Modify: `cleanplex/web/routes/users.py`
- Test: `tests/integration/test_routes_user_categories.py`

**Interfaces:**
- Consumes: `db.set_user_profile`, `PROFILE_NAMES`, `db.get_all_user_filters` from earlier tasks.
- Produces: `PUT /api/users/{username}/profile` with body `{"profile": "adults" | "teens" | "kids" | "custom"}`; `GET /api/users` returns `profile` on each user; `PUT /api/users/{username}/preset/{preset}` remains as an alias that also enables filtering.

- [ ] **Step 1: Write failing tests**

```python
async def test_profile_route_applies_preset_and_enables(http_client):
    await db.upsert_user_filter("alice", False)
    resp = await http_client.put("/api/users/alice/profile", json={"profile": "teens"})
    assert resp.status_code == 200
    assert (await db.get_user_filter("alice"))["enabled"] == 1
    assert (await db.get_user_filter("alice"))["profile"] == "teens"

async def test_profile_route_rejects_unknown_profile(http_client):
    resp = await http_client.put("/api/users/alice/profile", json={"profile": "bogus"})
    assert resp.status_code == 422

async def test_custom_profile_leaves_enabled_unchanged(http_client):
    await db.upsert_user_filter("alice", False)
    await http_client.put("/api/users/alice/profile", json={"profile": "custom"})
    assert (await db.get_user_filter("alice"))["enabled"] == 0

async def test_get_users_includes_profile(http_client):
    await db.set_user_profile("alice", "kids")
    users = (await http_client.get("/api/users")).json()["users"]
    assert next(u for u in users if u["username"] == "alice")["profile"] == "kids"

async def test_toggle_leaves_profile_intact(http_client):
    await db.set_user_profile("alice", "kids")
    await http_client.put("/api/users/alice", json={"enabled": False})
    assert (await db.get_user_filter("alice"))["profile"] == "kids"
```

- [ ] **Step 2: Run them to verify they fail.**

- [ ] **Step 3: Add `ProfileUpdate` (pydantic `BaseModel`, `profile: str`), the new route, and validation against `PROFILE_NAMES` with HTTP 422 and a message naming the allowed values.** Publish `users_changed` on success.

- [ ] **Step 4: Add `profile` to `GET /api/users` for both Plex-returned and DB-only users, defaulting to `adults`.** Make the legacy preset route call `db.set_user_profile` (it already enables).

- [ ] **Step 5: Run the tests to verify they pass; commit** — `feat: expose per-user profile selection in the API (Closes #N)`.

### Task 5: Profile picker in the Users page

**Files:**
- Modify: `frontend/src/pages/Users.tsx`, `frontend/src/components/CategoryMatrix.tsx`, affected tests under `frontend/src/__tests__/`

**Interfaces:**
- Consumes: `PUT /api/users/{username}/profile`, `profile` on `GET /api/users`.
- Produces: a per-row `<select>` with options in order Adults, Teens, Kids, Custom; changing it calls the endpoint and updates that row locally.

- [ ] **Step 1: Update/add a failing Vitest test** asserting the four options appear in order for a listed user and that selecting `Kids` calls `/api/users/alice/profile` with `{"profile":"kids"}`.

- [ ] **Step 2: Run it to verify it fails** (`npm test -- --run <file>`).

- [ ] **Step 3: Add `profile: string` to the `User` interface, a `setProfile(username, profile)` handler** using `api.put` and `toast.error` on failure, and render the `<select>` beside the on/off toggle with `e.stopPropagation()` so it does not expand the row. Use existing `hayaa-*`/`text-muted` styling; no uncontrolled dialogs.

- [ ] **Step 4: Remove the preset buttons, `applyPreset`/`applyingPreset` state and `toast` import from `CategoryMatrix.tsx`.**

- [ ] **Step 5: Run the test to verify it passes**, then `npm run build`; commit — `feat: add per-user profile picker to Users (Closes #N)`.

### Task 6: Docs, full verification and PR update

**Files:**
- Modify: `README.md` (Users section), `CLAUDE.md` (already touched in Task 1 — verify row text)

- [ ] **Step 1: Document the picker and the Adults default in the README Users section**, including that choosing a preset enables filtering and that hand-editing a level marks the profile Custom.

- [ ] **Step 2: Run `pytest tests/ -q --ignore=tests/unit/test_siglip_detector.py`** — expect 0 new failures and only the eight known environment failures.

- [ ] **Step 3: Run `npm test` and `npm run build`** — all frontend tests pass, build exits 0.

- [ ] **Step 4: Commit docs** — `docs: describe per-user profiles (Closes #N)`, push `main`, and confirm PR #245 head moved and is still mergeable.

- [ ] **Step 5: Post the issue closing comment using the §8.1 template** and close the issue only after every acceptance criterion is verified.
