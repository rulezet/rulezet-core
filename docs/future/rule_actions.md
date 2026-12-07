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
2. My rules in the hub: modules with `scope: own` for every user — delete, add / remove tag,
   download, bundle, workspace, folder. The server resolves "All rules" to the user's own rules.
   My rules page links to the hub (`?rules=…&module=…`).
3. Quality (validation, quality score, sample tests), GitHub (update from GitHub, similar rules)
   and AI (analysis, tag suggestions) modules; old select-rules templates removed.
4. Undo: undoable jobs keep the value before the change (`rule_action_batch`), "Undo" in My Jobs.

Workflows (scheduled tasks) keep their own rule selection.
