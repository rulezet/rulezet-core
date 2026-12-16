Flask + Vue.js 3 + PostgreSQL. Community platform for cybersecurity detection rules (YARA, Sigma, Suricata, Zeek, etc.). Live at rulezet.org.

Preferred entrypoint is `manage.py` (wraps everything below): `python3 manage.py start-dev` (dev server, auto-reload), `python3 manage.py test`, `python3 manage.py update` (post-`git pull` deps+db sync), `python3 manage.py deploy` (prod backup+update+restart), `python3 manage.py db-init` / `db-reload`, `python3 manage.py backup` / `restore`. Full list: `python3 manage.py --help`.
Python dependencies: uv — `pyproject.toml` + `uv.lock`, virtualenv `.venv/` (manage.py runs `uv sync --frozen --inexact`; after changing a dependency run `uv lock` and commit uv.lock; CI runs `uv sync --locked`). `requirements.txt` is generated (`uv export`, see its header), never edited. The app installs packages at runtime (AI SDKs, admin package updates) through `app/core/utils/python_packages.py` (`uv pip`, a uv venv has no pip). A pip-era `env/` is moved to `.venv/` once by manage.py (`env` becomes a symlink).
Lower-level equivalents still used directly in dev: `source .venv/bin/activate && ./launch.sh -l` (run dev), `./launch.sh -t` or `FLASKENV=testing pytest tests` (run tests), `python3 app.py -i` (DB init) / `-r` (DB reset).
Single test: `FLASKENV=testing pytest tests/rules/test_rule.py -k "test_name"`
Test rework in progress: `tests/` = current suite run by CI on every commit; `tests_new/` = new suite by feature (access / CRUD / API / robustness), run with `FLASKENV=testing pytest tests_new` — plan and progress in `docs/design/test_restructure.md`. Never run two pytest processes in the same checkout (they share the SQLite file).
Migrations: `flask db migrate -m "desc" && flask db upgrade`
Environments via `FLASKENV`: `development` (pg, debug), `testing` (sqlite, no csrf), `production` (pg).
App runs on `127.0.0.1:7009` by default. Secrets in `.env` — see `.env_default` for the full set (includes `GITHUB_TOKEN` for GitHub rule import/issue filing, `MAIL_SERVER`/`MAIL_PORT`/etc., `INSTANCE_PUBLIC_URL`); chatbot feature also reads `OLLAMA_URL`/`OLLAMA_MODEL` from `config.py`.
CI: `.github/workflows/main.yml` runs `./launch.sh -t` on every push; `.github/workflows/codeql.yml` runs CodeQL security scanning.

Configuration values (lists, tables, labels, icons, prices…) never go in the code: one JSON file per setting in `app/config/<key>.json` — `{"label", "category", "description", "public", "value"}` (+ optional `"python_type": "tuple" | "set" | "dict_int_keys"`, + optional `"form"`: hints for the v2 Configuration form — labels, choices, widget, free names — see the header of `static/js/v2/admin/ValueEditor.js`; never part of the value). Read it with `CONST = setting('<key>')` (live value, behaves like the dict/list; `.value` for a real object) or `get_setting('<key>')` from `app/core/utils/app_settings.py`. A new file appears automatically on Admin → Configuration (`/admin/configuration`); admin changes are stored in the `app_setting` table with the file value they were made from (`base_value`) — the file stays the default and is never rewritten (keeps `git pull` clean). When an update changes the file, the value in use is a three-way merge (`merge_values`: new file + the admin's own changes; new keys/items from the update show up) and the page offers "Keep the merge" / "Use the file". Every change is in `app_setting_history` and can be restored from the page. So: to ship a new default, just edit the JSON file — never write a migration for a setting value. `public: true` exposes it at `GET /api/config/settings/<key>` for the front end — JS must fetch it there instead of keeping its own copy. Formats: `GET /api/config/formats`. Only values the code branches on (parser keywords, statuses, sort columns, upload types) stay as constants.
SQLAlchemy models in `app/core/db_class/`, one module per feature (`rule.py`, `bundle.py`, `git.py`, `user.py`, `tag.py`, …). Import from the feature module: `from app.core.db_class.rule import Rule`. The package `__init__.py` loads every module (relationships are declared by class name); a new model module must be added there.
Feature logic split: blueprint in `app/features/<feature>/<feature>.py`, DB logic in `*_core.py`.
Bundle forks & merge requests ("GitHub for bundles", plan + status in `docs/future/bundle_forks.md`): engine `app/features/bundle/bundle_fork_core.py` (three-way diff against the fork's common ancestor `fork_base_snapshot`, copy-on-write rule copies `BundleForkRule`, merge all-or-nothing), routes `bundle_fork_routes.py`, page `templates/bundle/merge_request.html`, UI `static/js/bundle/BundleForkPanel.js`. Rights only through its `can_*` functions.
"Kit" pages — one subject, every rule for it: CVE response kit (`/vulnerability/<CVE|GHSA…>`, `features/vulnerability/`) and ATT&CK technique page (`/attack/technique/<T…>`, `features/attack/attack_kit_core.py`). Shared logic (coverage per format + gaps, chart stats, zip, bundle) in `app/features/rule/kit_core.py`, shared CSS `css/components/rule-kit.css`, collapsible h-cards via `static/js/components/collapsible-cards.js` (charts card closed by default and its data fetched only when opened). Expected formats per kit are settings in `app/config/`.
Feature folders under `app/features/`: `account`, `admin`, `attack`, `blog`, `bundle`, `chatbot` (Ollama-backed assistant), `community`, `config`, `coverage` (top menu Coverage: `/coverage/platforms` and `/coverage/malware` overviews — search, by kind, most covered, top sources, data cached 6h; one kit page per platform / malware kind or family `/coverage/<kind>/<Name[:Detail]>` like the CVE / ATT&CK kits, `coverage_kit_core.py`; malware documented from the MISP galaxies — description, aliases, refs, ATT&CK techniques, actors — `coverage_doc.py`; expected formats in settings `malware_kit.*` / `platform_kit.*`), `connector`, `dashboard`, `docs`, `editor` (server side of the rule editor, see below), `jobs`, `misp`, `notification`, `report`, `rule`, `rule_tester`, `starfield` (hidden game at `/starfield`; each run is reported to `/starfield/run`, admins see every player's runs in a panel under the game), `tags`, `tour` (Tutorial icon next to the settings gear on every page: the page's tour + the full tour, steps filtered by role on the server; texts are settings `tour.*` — `tour.page.<endpoint>`, `tour.full`, `tour.roles`, `tour.demo`; pages are targeted through `data-tour="…"` attributes; demo rule/bundle pages `/tour/demo/<kind>` when the instance is empty), `velociraptor`, `workspace`.
REST API (Flask-RESTX, CSRF exempt) under `/api/`, swagger at `/api/`. Public/private namespaces per feature: `rule`, `bundle`, `connector`, `account`, `comment`, `config`, `log`, `instance`, `rule_tester`, `utils`.
API key auth via `@api_required` decorator, key in `X-API-KEY` header.
Background jobs: `BackgroundJob` rows, handlers registered with `@register_handler('type')` in `app/features/jobs/job_handlers.py` (~20 types, e.g. `bulk_add_tag_to_rules`, `delete_github_rules`, `connector_pull`, `update_misp_data`, `bulk_parse_attack_rules`, `trash_restore_bulk`), worker in `job_worker.py` polls every 2s.
AI agents (`app/features/ai/agents/`, one `AIAgent` class each, admin pages under `/ai/admin/`): chatbot, rule_analysis, bundle_analysis, rule_generator, rule_fixer, tag_suggest — a new agent also goes in `_KNOWN_AGENT_KEYS` (ai.py), `insert_default_ai_agent_configs()`, both AI navs, the overview and How it works. Tag suggestions (admins, `ai.use`, `ai.manage`): token trie over the tag sources / families of setting `ai.tag_suggest` + generic tags per format (`ai.tag_suggest_formats`: context, tags, regex signals) + AI pick among those candidates only (`simulate_ai` for a slow local Ollama) — `docs/design/ai_tag_suggest.md`.
Collections (private folders of rules/bundles with note, status, reminder): `features/collection/`, picker component `static/js/components/CollectionPicker.js`, browser `static/js/collection/` (only in the My rules "My Folders" tab), setting `collection`, reminders fired by the task-scheduler ticker — `docs/design/collections.md`.
Activity log everywhere: `from app.core.utils.activity_log import log_activity` — action dot-namespaced e.g. `rule.create`; its title, icon and public visibility come from the setting `logs.actions` (a new action key can be added there, else it gets a title from its name and stays private).

CRITICAL: never use `Rule.query` directly — always use `_active()` from `rule_core.py` which filters `is_deleted == False`.
Rules are soft-deleted (fields: `is_deleted`, `deleted_at`, `deleted_by_id`, `delete_batch_uuid`). Trash admin at `/rule/trash`.
Platforms / malware set by hand (create / edit form, closed "Platforms & malware" section, `components/classification-picker.js`): `Rule.locked_fields` ("|platforms|malware|") — the `set` events and the bulk jobs leave a locked field alone until "Back to automatic" (`rule_metadata_core.apply_hand_fields`).
Default tags `tlp:clear` and `pap:clear` auto-attached to every new rule via `_attach_default_tags()` (list in `app/config/tags.defaults.json`).

Vue.js 3 UMD (not build step), ES modules, delimiters `['[[', ']]']` in templates.
Static files are cached for good via versioned URLs (`app/core/utils/static_versions.py`): always reference them with `url_for('static', filename=…)` (adds `?v=<mtime>`, served `immutable`), never a hard-coded `/static/…` in a template. ES modules keep plain imports (`import X from '/static/js/…'`) — the import map in `base.html` versions them. A component rendered once per row (lists, tables) must never fetch on mount: share one module-level promise and fetch lazily (see `ReportModal.js`, `UserChip.js`).
Toasts via `create_message(msg, class)` from `/static/js/toaster.js` — never inline alert divs.
Pagination: use `PaginationComponent` from `/static/js/rule/paginationComponent.js`.
`ChartViewer` needs `window.echarts` (ECharts CDN) loaded globally; data format: `{ categories: [...], series: [{ name, values: [...] }] }`.

Page layout pattern — breadcrumb inside the banner, then cards:
Breadcrumb goes inside `.explorer-banner`, above the icon+title row. Truncate page title at 40 chars in breadcrumb, 60 in `<h2>`.
```html
<nav aria-label="breadcrumb" class="mb-2">
  <ol class="breadcrumb mb-0" style="font-size:0.75rem;text-transform:uppercase;letter-spacing:0.03em;">
    <li class="breadcrumb-item"><a href="/" class="text-decoration-none text-muted">Home</a></li>
    <li class="breadcrumb-item"><a href="/section" class="text-decoration-none text-muted">Section</a></li>
    <li class="breadcrumb-item active text-muted" aria-current="page">{% if title|length > 40 %}{{ title[:40] }}…{% else %}{{ title }}{% endif %}</li>
  </ol>
</nav>
```

Main detail card (used on rule/bundle/user detail pages):
```html
<div class="card h-100 border-0 card_detail border-top shadow-lg position-relative mb-4" style="border-radius:12px;">
  <div class="card-watermark-detail"><i class="fa-solid fa-[icon]"></i></div>
  <div class="position-absolute top-0 end-0 mt-3 me-3 d-flex gap-2" style="z-index:2;">
    <!-- badges here -->
  </div>
  <div class="card-body p-4 p-md-5">
    <!-- content -->
  </div>
</div>
```
CSS for detail pages: always include `css/rule/base/detail_rule.css` — shared between rule, bundle, and any detail page.
`.card_detail` = deep shadow. `.card-watermark-detail` = decorative oversized icon (18rem, blue 3% opacity, top-right).
`.card-security-premium` = hover lift effect (translateY -12px). Add on cards in list views.
`.premium-accent-line` = thin blue gradient line at top of a card (absolute, top 0, 80% width).

Secondary content cards (panels/sections inside a detail page): `<div class="card border-0 shadow-sm rounded-3 mb-4">` with `<div class="card-body p-4">`.
Inline section separators inside a card: `<div class="rounded-3 border p-3 mb-4" style="background:var(--light-bg-color);">`.

Page banner structure (all nav pages use this):
```html
<div class="explorer-banner mb-4">
  <i class="fa-solid fa-[icon] banner-watermark"></i>
  <div class="d-flex align-items-center gap-3 mb-3">
    <div class="banner-icon"><i class="fa-solid fa-[icon]"></i></div>
    <div><h2 class="fw-bold mb-1">Title</h2><div class="banner-accent"></div></div>
  </div>
  <p class="text-muted mb-0" style="max-width:600px;font-size:.95rem;">Description.</p>
</div>
```
Banner gradient uses only blue tones: `#0d6efd → #0a58ca`.

Style reference for new pages: `app/templates/account/detail_user.html` + `app/static/css/account/user_detail.css`.
KPI cards: `.ud-kpi-card.ud-kpi-card--blue/teal/green/gold/purple/orange`
Info cells: `.ud-info-cell` in a `.ud-info-grid` container
Section headers: `.ud-section-header` with `.ud-section-icon`, `.ud-section-title`, `.ud-section-sub`
Chart cards: `.ud-chart-card.ud-chart-card--accent-blue/teal/purple/orange/green/gold`

Dark mode CSS vars: `--text-color`, `--subtle-text-color`, `--card-bg-color`, `--border-color`, `--light-bg-color`.
Use `var(--subtle-text-color)` for secondary text — `var(--color-text)` does not exist.

Shared components in `app/static/js/components/` (ES modules, each has matching CSS in `css/components/`):
`SmartEditor` — multi-mode editor (code/markdown/text), used on rule create/edit pages.
`CodeViewer` — read-only syntax-highlighted code display, props: `code`, `language`, `filename`. Used everywhere a rule is shown.
`DiffViewer` — side-by-side diff, props: `old_content`, `new_content`. Used on edit proposals and rule history.
`ChartViewer` — ECharts wrapper, chart types: line/area/bar/bar-h/pie/donut/scatter. Used on stats/analytics pages.
`CalendarView` — FullCalendar wrapper (month/week/day/list, drag & drop, external draggables), from `components/calendar-view.js`; props `events`, `editable`, `selectable`, `droppable`; emits `range`, `select`, `event-click`, `event-drop`, `drop`. Used on the workflows calendar (`/admin/tasks/?view=calendar`).
`Timeline` — vertical event list, prop: `events [{date, label, icon, color}]`. Used in connector history, activity feeds.
`AnsiTerminal` — renders ANSI color codes, prop: `content`. Used in job logs.
`FileTree` — recursive tree, prop: `node`, emits `select`. Used in bundle structure.
`UserChip` — user avatar + name badge, prop: `user`. Used almost everywhere a user is referenced.
`CommentThread` — full comment thread (reactions, replies), from `components/comments/comment-thread.js`. Used on rule and bundle detail pages.
`LoadingBar` — thin progress bar, from `components/loading-bar.js`. Used during async operations.
`KeyValue` — simple key/value display row, from `components/key-value.js`.
`DataTable` — generic sortable table, from `components/table/data-table.js`.
`LogTable` — log entry table, from `components/log-table.js`. Used on admin logs page.
`ReportModal` — user report/flag dialog, from `components/ReportModal.js`. Used on rule and bundle pages.
`JobTracker` — live background job progress, from `/static/js/jobs/JobTracker.js`. Used on job detail page.
`TagInput` — tag selector with autocomplete, from `/static/js/tags/tagInput.js`. Used on rule/bundle create+edit.
`AttackInput` — ATT&CK technique selector, from `/static/js/attack/attackInput.js`. Used on rule create/edit.
`BundleRuleSelector` — pick rules to add to a bundle, from `/static/js/bundle/BundleRuleSelector.js`.
`BundleStructureEditor` — drag-and-drop tree editor for bundle folders, from `/static/js/bundle/BundleStructureEditor.js`.
`AttackMatrix` — MITRE ATT&CK matrix heatmap, from `/static/js/components/attack-matrix.js`.
`AttackDisplay` — single technique badge/card, from `/static/js/components/AttackDisplay.js`.

RuleList component (`app/static/js/rule/ruleList.js`) — always register with TagsDisplaysList + VulnerabilityDisplaysList.
RuleList CSS deps: `dataTable.css`, `code-viewer.css`, `ruleList.css`.
RuleList modes: `read`, `select`, `manage`. Bulk actions `delete`/`download`/`bundle` are internal.
ATT&CK chips use `AttackDisplayList` from `/static/js/attack/attackDisplayList.js` — CSS is in `ruleList.css` (adl-* classes).
MultiAttackFilter `apiEndpoint` prop must return `{ id: technique_id_string, name, tactic_keys, count }` — id must be the string like "T1068", not the integer PK.

Roles & permissions — always enforce, never skip:
3 levels: anonymous (read-only public), authenticated user (create/vote/comment/favorite), admin (`user.admin=True`, checked via `current_user.is_admin()`).
Owner = the user whose `id` matches the resource's `user_id` field. Owner and admin can edit/delete; nobody else can.
Backend guard pattern: `@login_required` on the route, then `if current_user.id != resource.user_id and not current_user.is_admin(): return jsonify(...), 403`.
Never allow a user to act on another user's resource without `is_admin()` check.
Jinja: `{% if current_user.is_authenticated %}` — for logged-in only. `{% if current_user.id == rule.user_id %}` — owner only. `{% if current_user.is_authenticated and (current_user.id == rule.user_id or current_user.is_admin()) %}` — owner or admin.
Vue: pass auth state via Jinja into `const is_admin = {{ current_user.is_admin() | tojson }}` and `const currentUserId = {{ current_user.id if current_user.is_authenticated else 'null' }}`. Owner check in Vue: `parseInt('{{ current_user.id }}') === resource.user_id || is_admin`.
CommentThread props: `:can-create`, `:can-edit-own`, `:can-delete-own` (all = `is_authenticated`), `:can-moderate` (= `is_admin()`).
RuleList props: `:current-user-id`, `:current-user-is-admin`, `:current-user-is-authenticated` — edit/delete buttons appear automatically when owner or admin.
Admin-only pages: use `before_request` hook returning 403 for non-admins, not inline checks per route.
Two separate admin navs exist and must be updated together when adding/moving an admin page: `app/templates/macros/admin_nav.html` (the collapsible `{{ anav.admin_nav_toggle() }}` / `admin_nav_panel()` quick-nav embedded inline on individual admin pages) and `app/templates/sidebar.html`'s admin mega-menu (the real, persistent "Admin" dropdown in the site's actual top nav, sitewide). Same four groups (People & moderation / Content / Automation & AI / Integrations & system) in both, hand-duplicated markup — no shared partial.

Tag tooltips use Vue `<teleport to="body">` with `position:fixed` to escape overflow:hidden parents.
Connectors (federation sync) admin-only. Pull modes: soft (skip existing) / hard (update in place). Match by uuid only.
Instance telemetry: phone-home to rulezet.org every 24h. `IS_OFFICIAL_INSTANCE=true` only on rulezet.org.
Tests: SQLite, no CSRF. `conftest.py` calls `create_user_test()`, `create_admin_test()`, `create_rule_test()` (defined in `app/core/utils/init_db.py`) inside the `app` fixture.

File organisation — never put files in the wrong place:
Python blueprints → `app/features/<feature>/`  |  DB logic → `app/features/<feature>/<feature>_core.py`  |  API → `app/api/<feature>/`
Templates → `app/templates/<feature>/`  — one subfolder per feature, mirrors the blueprint structure.
JS components (reusable across features) → `app/static/js/components/`  — their CSS goes in `app/static/css/components/`.
JS feature code (specific to one feature) → `app/static/js/<feature>/`  — their CSS goes in `app/static/css/<feature>/`.
Shared/global CSS → `app/static/css/core.css`  — only add here if truly global (new CSS var, banner class, card class, etc.).
Never put inline `<style>` blocks in templates unless it's a one-off animation that belongs nowhere else.
Never put feature JS in `components/` and never put reusable components in a feature folder.
New feature = new subfolder in templates + js + css, named identically (e.g. `attack/`, `connector/`).

Rule editor: `app/modules/rulezet-editor` (submodule, its own repo, installed editable by uv — `[tool.uv.sources]` in pyproject.toml; update.sh / manage.py float it to its remote branch, launch.sh / start-dev install it if missing). `app/features/editor/` mounts its blueprint on `/editor-api` with Rulezet's own functions (`editor_core.py`: `validate_rule_syntax` with dependencies, rule lookup through `_active()`), logged-in users only; the editor JS/CSS is served from `/editor-api/assets/`. Never call rulezet.org from it. Create page: "YARA editor" and "Sigma editor" tabs (`static/js/rule/YaraEditorPanel.js`, prop `format`; Create = `/editor-api/<yara|sigma>/plan|jobs`, `editor_core.plan(fmt, …)`; Sigma: one rule per `---` document, validated one by one, lint aligned on Rulezet's schema + pySigma — `app/modules/rulezet-editor/docs/rulezet/sigma.md`). External checks — an extra layer, never replacing Rulezet's validation: YARA-X, CCCS YARA standard and yaraQA (`app/features/editor/external_checks.py`, `POST /editor-api/external-checks`, shown in the editor's own Checks panel next to Rulezet's check, non-blocking `external` step of the Create job, setting `editor.external_checks`; yaraQA is the submodule `app/modules/yaraQA`). How each editor feature is wired: `app/modules/rulezet-editor/docs/rulezet/`.
Rule tester: `app/modules/rulezet-tester` (submodule, own repo, installed editable like the editor): runs rules on sample sets in a bubblewrap sandbox (one driver per format, YARA first), CLI + HTTP API; the editor mounts it on `/editor-api/test` when given `tests=TestService(...)`. Needs `bubblewrap` on the server. Design: `app/modules/rulezet-tester/docs/design.md`, Rulezet view: `docs/future/test_panel.md`.
