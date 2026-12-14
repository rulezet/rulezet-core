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
- [ ] Create rule
- [ ] Rule detail, bundle detail, …

How to port a page (rules, visual language, what the owner turned down): the project skill
`.claude/skills/rulezet-v2/SKILL.md`.
