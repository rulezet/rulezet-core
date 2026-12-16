# Rulezet v2 interface

A second, simpler interface (look and simplicity inspired by detections.ai), living next to the
classic one. The classic UI stays the default. Anyone can switch, with the magic-wand icon in
the classic top bar (`/ui/switch/v2`) or the clock icon in v2 (`/ui/switch/classic`). The choice
is kept in the `rz_ui` cookie for one year.

## Rule: never mix the two
Everything v2 lives in its own folders, so either interface can be removed one day:

| What | Where |
|---|---|
| Switch + `render_ui()` | `app/features/ui/` |
| Top bar + menu (every page in v2 mode) | `templates/v2/_topbar.html`, `_menu.html`, `css/v2/topbar.css` |
| Templates | `app/templates/v2/` (same sub-folders as the classic ones) |
| CSS | `app/static/css/v2/` |
| JS | `app/static/js/v2/` |

The only things touching classic code: `render_ui` used in place of `render_template` in the
routes of pages that have a v2 version, the blueprint registration in `app/__init__.py`, and
the switch icon in `sidebar.html`. Routes, API and `*_core.py` are shared and never duplicated.

`render_ui("rule/rules_list.html", …)` renders `v2/rule/rules_list.html` in v2 mode when the file
exists, otherwise the classic page. Pages move to v2 one at a time.

- Remove v2: delete the four folders, `render_ui` → `render_template`, drop the icon.
- Keep only v2: move `templates/v2/*` over the classic templates, then the same.

## Not in v2
- The home page stays the classic one.

## Progress
- [x] Switch, `base_v2.html`, `css/v2/base.css`
- [x] Top menu on every page in v2 mode (base.html includes `v2/_topbar.html` instead of `sidebar.html`), same GlobalSearch, phone menu
- [x] Rule index: the classic RuleList component as it is, simpler page header, cards and chips restyled by `css/v2/rule/rule_list.css` (scoped to `.v2-rules`)
- [x] Rule index polish: chip menus (add to filter), "Show on cards", skeleton, markdown descriptions, table in the v2 style, Export / Bundle + Alert me bar, export modal
- [x] Bundle index (`v2/bundle/list_bundle.html`, `css/v2/bundle/bundle_list.css`): BundleList restyled (rail, blocks, everything shown), Favorites as a filter instead of a tab
- [x] Kit pages (CVE, ATT&CK technique, platform / malware), CVE index, ATT&CK page, coverage overviews, dashboard
- [x] My work: My rules (tabs in the header, Folders browser), My tags (Columns menu, TagFields in the create / edit windows), My jobs (Issues tab instead of the alerts panel)
- [x] Workspaces (`v2/workspace/my_rules.html`, `v2/workspace/workspace_detail.html`, `css/v2/workspace/`): Vue app and windows shared with the classic pages (`workspace/_workspace_*_script.html`, `_workspace_detail_modals.html`); pieces in `js/workspace/` — WorkspaceCard, WorkspaceStatusBar, WorkspaceDocList, WorkspaceLinks — and `components/KitBundleList.js` (slots `badges` / `actions`) for the bundles; the open tab is kept in the address (#notes, #links…)
- [x] Edit proposals (`v2/rule/rule_propose_edit.html`, `css/v2/rule/proposals.css`): Vue app and windows shared with the classic page (`rule/_rule_propose_edit_script.html`, `_rule_propose_edit_modals.html`); Review queue / My submissions as header tabs, figures on one line; ProposalHistoryTable prop `columnFilters`: GitHub-style menus per column (Rule, Author, Type, Status, Reviewer, Sort — `components/FilterMenu.js`, also used by the log table, CSS `components/filter-menu.css`) fed by `/rule/get_proposal_facets`, active filters as chips; author / reviewer / rule filters also honoured by "select all matching" bulk actions
- [x] Invalid rules (`v2/rule/bad_rules_summary.html`, `css/v2/rule/bad_rules.css`): BadRuleList inside `.v2-rules` (rule list v2 look), v2 header with the count and How validation works
- [x] Git sources (`v2/rule/url_github/list_url_github.html`, `css/v2/rule/git_sources.css`, in the Explore menu): new component `js/rule/github/GitRepoList.js` (cards with the owner picture / host / rule count / stars rail, table, filter menus, export, per-repo menu); host details stored on `github_repo` (description, picture downloaded to `static/uploads/git_avatars/`, stars, forks, topics, language, last push — `github_repo_meta.py`, job `git_repo_metadata`: toolbar menu, after every import and every update (`Update_class.start`), Workflows task `repo_meta`); a source the host cannot find (401/403/404) turns private (`github_repo.is_private`): hidden from the list, favourites and its page for everyone but admins / git managers, back to public at the next successful fetch, or set by an admin in Edit); admins edit those details by hand (`/rule/github/repo_meta/edit`, picture included; fields set by hand are kept by later fetches, `github_repo.meta_manual`); favourites (`git_repo_favorite`, All / Favourites selector like the bundle index, `?favorites=true`); "Create an alert on its rules" (`/alert/new?github_repos=`); quality score in the rail + "Compute the quality scores"; the classic page keeps githubSelectionTable.js
- [x] New rule (`v2/rule/rule.html`, `css/v2/rule/create_rule.css`, `js/rule/create/createRuleV2.js`; logic shared with the classic page in `rule/_create_rule_script.html`). Starting page: one box (`components/RuleDrop.js`) to paste or write a rule, checked by `POST /rule/analyze_content` (`rule_analyze_core.py`, setting `rule.format_detection`), then one window with the verdict and the next step — add it, fix the error, fill in the missing title / license, claim ownership of an existing copy, edit or propose an edit to a rule with the same title (`js/rule/carriedRule.js` brings the text along). Several rules in one paste, of one or several formats (`rule_paste_core.py`, at most `max_rules`): one window (`js/rule/create/PastedRules.js`) lists them, adds the ticked ones in the order their links need (YARA conditions, Sigma correlations, Kunai `rule()`, Wazuh `if_sid`, flowbits), keeps the broken ones in Invalid rules or opens them in the YARA / Sigma editor. Files (admins / Git managers only; only the extensions of `formats.catalog`, listed by `components/AcceptedFiles.js`, .zip and .json) never go through the form: a window asks for their license, then the import runs; a JSON (file or pasted) is checked in the same window: add it, or Fix this error → the JSON section; a Git link opens the import, or a proposal for everyone else. Under the box: the formats' logos (the YARA / Sigma editor when the user has it, else the full form with that format) and what can be added — a click writes a small text to fill in (setting `rule.paste_starters`). Git links are read by `js/rule/gitLink.js` (owner and repository required, the branch of a `/tree/…` link filled in). Other ways below: full form (as high as the window: a long rule scrolls in its editor, the validator's answer in the line under it with the link to the faulty line; the validator's line right under its title; the rule checked on Ctrl+S / Check / a paste, then again on every change; the details in two tabs — Essentials (identity, then ATT&CK, CVE with its kind, platforms, malware, tags) and Origin and links; ATT&CK, platforms, malware and tags chosen in the column browser of the rules list filters (`rule/ruleFilterBrowser.js`, props `tagsOnly` / `only`; tags from `GET /tags/picker/usage`, every technique from `/attack/techniques/usage?all=1`), each pick added at once, a Clear on each field; platforms / malware only known values; YARA / Sigma: a button to their editor when the user has it — the details follow the rule until one is changed by hand, then a button offers the rule's values again), YARA / Sigma editors, AI draft, JSON (tree view, `components/JsonTree.js`), Git, ZIP. Shared form look in `css/v2/forms.css` (inline chip fields: prop `inline` of the tag / CVE / ATT&CK / platform pickers)
- [x] Top bar: notifications and messages with their unread number (also in the browser tab's title) and a side panel of the latest ones (`js/notification/notificationBell.js`, `js/messages/messagesBell.js`)
- [x] Git sync (menu, was Import & update / Git: Sync history, Changes to review, Git access). Sync history (`v2/rule/url_github/manage_github.html`, `/rule/github/manage`) lists every import — a Git repository, a ZIP or rule files (`ImporterResult.source_kind`) — every update, the sync schedules and the proposed repositories: the four tabs are one component, `js/rule/github/ImportHistoryList.js` (search, GitHub-style filter menus whose values come from the server with their count — `/rule/history_github_importer/facet` —, active filters as chips, card / table, sortable headers in step with the Sort menu, skeletons, optional selection with a bulk bar), logic shared with the classic page (`rule/url_github/_manage_script.html`). The page of one import (`v2/rule/url_github/import_loading.html`, logic `rule/url_github/_import_loading_script.html`) follows its source (repository details, or the file and who sent it) and has three tabs: imported, skipped (`js/rule/github/ImportSkipped.js`, `GET /rule/import/<sid>/skipped`: each skipped rule with the rule it matches — same content, same id, name already used — and its differences when they differ; kept by the import in `ImporterResult.skipped_rules`, at most 5000, migration `e3b8f1c6a2d9`), unreadable. CSS `css/v2/rule/imports.css`, `css/rule/github/import_history_list.css`.
- [x] Changes to review (`v2/rule/update_github/update_rules_from_github.html`, script `js/v2/rule/pendingUpdatesPage.js`, CSS `css/v2/rule/pending_updates.css`): the pending updates of imported rules and the out-of-date repositories, both as ImportHistoryList; filters Format / Repository / Status / Checked by (admins) from `/rule/update_github/facet`, selection + Accept / Reject / Delete (`bulk_decision`, "Select all N" = every update matching the filters), counts in the header instead of KPI cards. A repository links to `?repo=…`.
- [x] Git access (`v2/rule/url_github/git_settings.html`, same script as the classic page `js/rule/github/gitSettings.js`, CSS `css/v2/rule/git_access.css`): GitHub token / host, other hosts and their tokens, clone cache — one light card per section, a row per setting, skeleton while loading.
- [ ] Create rule
- [ ] Rule detail, bundle detail, …

How to port a page (rules, visual language, what the owner turned down): the project skill
`.claude/skills/rulezet-v2/SKILL.md`.
- Shared window of the v2 pages: `components/V2Window.js` (`css/components/v2-window.css`) — title, one sentence, content, buttons. Use it for every new v2 window.
- Other shared pieces: `css/components/skeleton.css` (`.v2-sk` blocks, `.v2-sk-page` shown until Vue is there), `css/components/action-bar.css` (`.v2-actions`: what is selected, what to do with it), `components/CopyButton.js`, `components/TypingDemo.js` (examples typed in an empty field, setting `rule.paste_examples`), `components/AcceptedFiles.js`.
