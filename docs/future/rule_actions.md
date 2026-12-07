# Rule actions — one place to act on rules

Goal: every "pick rules, then do something with them" page of Rulezet becomes one page,
`/rule-actions/` (`app/features/rule_actions/`), with the same three steps everywhere:

1. **Rules** — All rules (shortcut) or Choose rules (RuleList in select mode).
2. **Action** — the modules the user may use, grouped (Manage, Enrich, Quality, Export, GitHub, AI).
3. **Settings & launch** — the module's own panel, launched through the shared `BulkImportRunner`
   as a background job (My Jobs).

## Who sees what

Setting `rule_actions.modules` (`app/config/rule_actions.modules.json`, Admin → Configuration),
one entry per module:

| field        | values |
|--------------|--------|
| `access`     | `all` (everyone the permission allows) · `admins` (administrators only) · `off` (hidden and refused) — switched globally |
| `permission` | `admin` · a role permission key (`rule.tag_any`, `github.manage`, `ai.use`…) · `null` (any logged-in user) |
| `scope`      | `any` (every rule) · `own` (only the user's own rules; admins: every rule) |

`rule_actions_core.modules_for(user)` gives the page its list; every module endpoint checks again
with `module_allowed(user, key)` — the browser's list is never trusted.

## Steps

1. **Done** — registry + hub + role filter; the five Bulk Field Parser modules (Fields & CVEs,
   Platform tags, Imported tags, References & metadata, Malware & tools) moved in;
   `/account/admin/bulk_parse_fields` redirects; both admin navs and the Tag Manager menu point here.
2. **Done** — every logged-in user: Add / remove tags and Delete (`scope: own`), Download & bundle and
   Add to folder (`scope: any`), `static/js/rule_actions/userModules.js`. "My rules" shortcut
   (`POST /rule-actions/resolve` with `MINE`, at most 50 000 ids); modules limited to the user's own
   rules leave the others out and say how many. My rules → "More actions…" hands the selection over
   (`?rules=session`). Still to do: workspace module; "all matching" of the picker for these modules
   (today they need ids); move the admin module JS from `static/js/admin/` to `static/js/rule_actions/`.
3. **Done (part)** — job modules (`static/js/rule_actions/jobModules.js`, `POST /rule-actions/run/job/<key>`,
   `JOB_MODULES` in rule_actions.py): Transfer ownership, Quality score, AI analysis (ai.use; run caps only for
   admins / ai.manage), and Similar rules (its own session page). They take any scope (ids, My rules, all
   matching + filters). The rule pickers of Quality Score, Similar rules, AI → Rule analysis and
   Requests → Manual Ownership are replaced by a link to the module (`macros/rule_actions.html`,
   `picker_moved`); those pages keep their figures, history and whole-instance buttons.
   Still to do: validation and sample tests (panels with their own result views).
4. Undo: undoable jobs keep the value before the change (`rule_action_batch`), "Undo" in My Jobs.

Workflows (scheduled tasks) keep their own rule selection.

## One section (2026-12-07)

The pages Duplicates (`/admin/similar_rules`), Quality Score (`/rule/quality/admin`) and Bulk Tag
(`/rule/bulk_tag`) are gone: their URLs redirect to their module, their menu entries are removed.
Each module now has a 4th card, "Stats & history": `panels/qualityPanel.js` (figures, distribution,
run history, Analyze all / Reset all), `panels/similarPanel.js` (running scans, pairs found, scan
history, Scan new rules only), and `panels/jobHistoryPanel.js` for every module with `job_types`
(its recent runs). Tag managers (rule.tag_any) tag any rule: `scope_any_permission`.
AI → Rule analysis stays in the AI section (agent settings, requests).

