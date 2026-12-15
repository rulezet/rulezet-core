---
name: rulezet-v2
description: Porte une page de Rulezet dans l'interface v2 (« Rulezet v2 », le nouveau style à côté du classique), en réutilisant les composants existants (RuleList, BundleList, …) restylés, et en suivant le langage visuel validé par l'utilisateur sur l'index des règles et des bundles. À utiliser dès que l'utilisateur demande de « faire en v2 », « refaire dans le nouveau style / la nouvelle UI », de porter une page (détail règle, bundle, create, compte, coverage…) dans Rulezet v2, ou de retoucher le style v2.
---

# Rulezet v2 — porter une page dans le nouveau style

Référence vivante : **l'index des règles** (`templates/v2/rule/rules_list.html` + `css/v2/rule/rule_list.css`)
et **l'index des bundles** (`templates/v2/bundle/list_bundle.html` + `css/v2/bundle/bundle_list.css`).
Toute nouvelle page v2 doit avoir l'air de faire partie de la même famille. Doc d'architecture :
`docs/design/ui_v2.md` (à tenir à jour : section *Progress*).

## 1. Règles d'architecture (ne jamais les casser)

- **Le classique reste le défaut et doit continuer à marcher à l'identique.** La v2 vit à côté :
  cookie `rz_ui` (`/ui/switch/v2` · `/ui/switch/classic`), `ui_mode` dans les templates.
- **Tout ce qui est v2 dans ses dossiers**, pour pouvoir supprimer l'une ou l'autre interface :
  `app/features/ui/`, `app/templates/v2/<feature>/`, `app/static/css/v2/<feature>/`, `app/static/js/v2/`.
- **Route** : remplacer `render_template("x/y.html", …)` par `render_ui("x/y.html", …)`
  (`from app.features.ui.ui_core import render_ui`). Si `templates/v2/x/y.html` existe et que l'utilisateur
  est en v2, c'est lui qui est rendu ; sinon le classique. Routes, API, `*_core.py` : jamais dupliqués.
- **Template v2** : `{% extends 'base.html' %}` (base.html affiche déjà la barre v2 `v2/_topbar.html` et charge
  `css/v2/topbar.css`, `page.css`, `tags.css` en mode v2). Un commentaire Jinja en tête dit ce que la page
  remplace et quel CSS la restyle. Copier le template classique, puis : en-tête `.v2-ph`, conteneur
  `.v2-page v2-page--wide v2-<feature>`, CSS v2 en plus des CSS classiques du composant.
- **Composants partagés (RuleList, BundleList, exports…)** : on les **réutilise tels quels** et on les restyle
  en CSS scopé (`.v2-<feature> …`). Quand il faut vraiment toucher au JS d'un composant partagé :
  - nouvelle option = **prop avec un défaut qui garde le comportement classique** (`false`, `3`, `[]`), activée
    seulement par le template v2 (ex. `cardChipsMax`, `chipsAddToFilter`, `markdownDescriptions`, `actionsBar`,
    `defaultHiddenColumns`, `tableChipsMax`, `favoritesFilter`) ;
  - nouvel élément seulement visuel = rendu **avec `d-none`** + commentaire
    `<!-- v2 interface only (hidden in the classic one, shown by css/v2/…) -->`, et le CSS v2 l'affiche
    (ex. `li.rl-menu-v2`, `.rl-meta-score-v2`, `.bl-verified-v2`, le squelette `.rlsk`) ;
  - classes de crochet (`bl-card-tags`, `bl-card-footer`…) ou `data-tour` pour cibler en CSS : OK, inertes.
  - Après chaque modif : `node --check <fichier>.js`, et vérifier que les autres pages qui utilisent le
    composant (grep `<rule-list` / `<bundle-list` dans `app/templates`) n'ont pas bougé.
- **Valeurs de config** (limites, listes…) : jamais en dur, un fichier `app/config/<clé>.json` lu par
  `/api/config/settings/<clé>` côté JS (une seule promesse au niveau module). Ex. `bundle.export_limit`.
- Pas de `<style>` inline dans les templates, CSS dans son fichier ; static toujours via `url_for('static', …)`.

## 2. Le langage visuel (validé par l'utilisateur — le respecter)

Couleurs / typo
- Bleu v2 `#1d4ed8` (hover `#1e40af`, foncé `#1e3a8a`). Les `.btn-primary` sont déjà forcés à ce bleu en v2.
- Titres d'objet (règle, bundle) et valeurs techniques (ids ATT&CK, CVE, formats, chiffres clés) en
  **Space Mono**, titres en bleu, ~1.18rem sur les cartes.
- Texte secondaire `var(--subtle-text-color)` ; fonds `var(--card-bg-color)`, `var(--light-bg-color)`,
  bordures `var(--border-color)` (le mode sombre suit tout seul).

En-tête de page (`css/v2/page.css`)
```html
<div class="v2-ph"><div class="v2-ph-inner">
  <span class="v2-ph-icon"><i class="fa-solid fa-…"></i></span>
  <div><h1 class="v2-ph-title">Titre</h1><p class="v2-ph-desc">Une phrase.</p></div>
</div></div>
```
- **Pas de breadcrumb** (Home › Section › Page) : enlevé de toutes les pages v2 à la demande de l'utilisateur (« vraiment moche »), et caché en v2 sur les pages classiques (css/v2/page.css). Ne pas en remettre.
- Tuile icône blanche bordée de bleu avec une ombre décalée bleu pâle ; titre en Space Mono.
- **Bandeau** : aplat bleu à peine teinté `#f4f7fc` (sombre `#161d2a`), d'un bord à l'autre de la fenêtre,
  **sans contour gris ni ombre**, et une **ligne de fond bleu pâle 1px** `#d3ddf0` (sombre `#2a3550`).
- Les ~120 `.explorer-banner` classiques prennent le même look en v2 (css/v2/page.css), sans watermark.
- Pas de bannière à dégradé, pas de grille de points, pas de bandeau blanc.
- Couleur des titres d'objet : `--v2-title` `#1f6feb` (hover `#1158c7`), sombre `#79b8ff`.
- Mode sombre : cibler `html[data-bs-theme="dark"]` (la classe du body manque au rechargement).
- Un `<style>` inline dans un template n'est pas appliqué : toujours un fichier CSS.

Carte d'objet (règle / bundle)
- Plate : bordure 1px, radius 12px, **aucune ombre, aucun effet de survol sauf la bordure** qui passe à
  `rgba(29,78,216,.4)`. Pas de `premium-accent-line`, pas de watermark.
- **Rail gauche** de 150px (`--v2-rail`), fond `--light-bg-color`, bordure droite : en haut l'info
  d'identité (format, accès, release, fork), en bas le chiffre clé (Space Mono bleu) et les votes.
- **Actions en haut à droite** : petits carrés bordés 27–28px (★ favori, ⋮ menu, …). Les actions
  secondaires (Download, Edit, Delete, Report, Fork…) vont dans le ⋮.
- Contenu dans l'ordre : titre → auteur · date (+ petits signes : ✓ vérifié, couronne propriétaire, score)
  → aperçu / description (markdown rendu via `sanitize.js`, 3 lignes, fondu) → **blocs gris étiquetés**.
- **Blocs** : un bloc par type (FORMATS, CVE, ATT&CK, PLATFORMS, MALWARE, TAGS), fond `--light-bg-color`,
  radius 8px, étiquette en `::before` (icône FA + nom en petites capitales), côte à côte et qui passent à
  la ligne ; le bloc tags prend le reste de la largeur. Bloc vide = pas affiché.
- **Tout afficher** (pas de « +N ») sur les cartes v2 : `card-chips-max="999"`. ATT&CK = seulement l'ID.
- Tags : couleurs d'origine, compacts (`css/v2/tags.css`). Sur les règles : seulement taxonomies et
  manuels (pas galaxies ni importés orange), `tlp:clear` / `pap:clear` affichés sur les cartes, cachés dans
  le tableau.
- Toutes les cartes de la même hauteur (min-height sur `.card-body`).
- Clic sur une puce → petit menu (ajouter au filtre, filtre plus large / plus précis, sa page).

Tableau
- Une seule feuille (bordure, radius 12px), en-tête gris discret en petites capitales, **traits entre les
  colonnes**, titre en Space Mono bleu **sur plusieurs lignes** (pas coupé), puces compactes, « — » pour
  une cellule vide (tags compris), défilement horizontal dans son cadre.

Barre d'outils / filtres
- La recherche est le champ principal (42px, radius 10px) ; tri, vue, colonnes en contrôles discrets
  façon texte ; pas de bouton Expand sur les cartes (remplacé par « Show on cards » sur les règles).
- Onglets « Tous / Mes favoris » → **non** : un filtre (All / Mine / Favorites) dans le panneau de filtres.
- Export / Bundle + « Alert me » : **une barre** en pointillé bleu léger, une phrase à gauche, boutons
  compacts au contour bleu à droite (`actions-bar`). Le modal d'export restylé (`#rl-export-modal`).

Chargement, retours
- **Squelette** à la place du spinner : 10 cartes (ou 30 lignes en tableau) qui ont la forme des vraies,
  reflet doux, coupé si `prefers-reduced-motion`.
- Like / dislike pressés : pouce **bleu** (up) / **rouge** (down) sur une teinte légère (jamais du blanc).
- Like / dislike : **seulement un « +1 » / « −1 »** qui flotte (pas d'anneau qui tourne). Favori : l'étoile
  tourne et devient dorée. Toast (`create_message`) pour chaque vote / favori / erreur.

Téléphone (≤640px)
- Le rail devient une rangée en haut, les blocs prennent toute la largeur, plus de min-height, votes en bas.
  Rien ne doit déborder. Vérifier à 390px.

Pages kit (CVE, technique ATT&CK, plateforme / malware) — `css/v2/kit.css`, scopé `#main-container:has(.kit-toggle)`
- Chaque section = **carte légère** (bordure fine, radius 10px, petit padding, pas d'ombre) avec le titre v2.
- Actions en une rangée de boutons v2 (le premier bleu plein), **Discuss au bout de la rangée**.
- Onglets soulignés. « Write a rule from » : chaque partie en petite carte sur fond gris pâle, titre v2.
- **Couleur et logo de chaque format** (setting `formats.catalog` via `formatLook()` de `rule/formatChip.js`) :
  tuiles « Coverage by format » (barre gauche + nom en couleur), Best fit, barres « What Rulezet's rules say ».
- Tuiles assez larges (min 200px) pour garder « Write it » / « Draft with AI » **en texte**.
- Clic sur une tuile couverte → défile jusqu'à la liste des règles avec le filtre de format actif
  (`ref="kitRules"`, `ruleType` + `onFilterChange()` exposés par RuleList).
- Bundles : composant `components/KitBundleList.js`, même vue que l'onglet Bundles de la règle (rb-*).
- Liste de règles : la même version que l'index (wrapper `.v2-rules` + props v2), pas l'ancienne.
- Squelette à la place du spinner. Pas de graphiques en vedette, pas de barres de densité.

Listes (index CVE, coverage) : identifiants via `components/VulnId.js` (badge CVE / GHSA / autre), listes
plates avec défilement, aucun graphe ni barre.

## 3. Ce que l'utilisateur a refusé (ne pas le refaire)

En-tête sombre ; Rulezy dans l'en-tête ; breadcrumb ; fond quadrillé ; traits / lignes d'accent bleus dans
les grandes sections ; carte en deux colonnes ; fond sombre pour le code ; puces neutres sans couleur ;
lignes de panneau étiquetées ; survol qui soulève / ombre ; tags avec le gros bloc d'icône sombre ;
marque TLP/PAP dans le rail ; « +N » sur les cartes ; anneau qui tourne sur les boutons ; trop de bleu
« classique Bootstrap » ; en-tête avec dégradé + grille de points + trait bleu (« trop de choses ») ;
en-tête blanc avec contour gris et ombre ; boutons format en icônes seules ; légende de densité ATT&CK ;
graphiques sur les pages kit / ATT&CK ; grosses cartes de chiffres ; trop d'infos d'un coup (préférer un menu « Show on cards » / le ⋮).

## 4. Déroulé pour porter une page

1. Lire le template classique, ses composants et leur CSS ; lister **toutes** ses features (pour n'en
   oublier aucune : filtres, onglets, actions, modals, modes select / manage / read, états vides).
2. `render_ui` dans la route ; créer `templates/v2/<feature>/<page>.html` et `css/v2/<feature>/<page>.css`.
3. Restyler en CSS scopé ; n'ajouter des props / éléments `d-none` au composant partagé que si le CSS ne
   suffit pas (et vérifier le classique).
4. Vérifier par captures (déconnecté, ne cliquent pas) :
   ```bash
   google-chrome --headless=new --disable-gpu --hide-scrollbars --user-data-dir=<scratchpad>/chromeprof \
     --window-size=1500,1300 --virtual-time-budget=9000 --screenshot=<scratchpad>/x.png "http://127.0.0.1:<port>/<page>"
   ```
   (le profil doit avoir le cookie `rz_ui=v2` : ouvrir une fois `/ui/switch/v2`), à 1500 et 390px ; pour lire
   un style calculé, `--dump-dom` + un `setTimeout` temporaire qui écrit `getComputedStyle` dans un attribut.
   Dire clairement à l'utilisateur ce qui n'a pas été vu (connecté, clics, modals, mode sombre).
5. Mettre à jour `docs/design/ui_v2.md` (*Progress*).
6. Pas de pytest, pas de commit / push sans que l'utilisateur le demande ; messages `fix: [ui] …`,
   jamais de mention d'IA.


## Titre de section (choisi par l'utilisateur, à réutiliser partout)
`<header class="v2-sec"><h2>Titre</h2><span class="v2-sec__note">note optionnelle</span></header>` — Space Mono, court trait bleu Rulezet (2.2rem × 3px) posé sur un filet gris 1px qui sépare la section (css/v2/page.css). Même look pour `.cov-section-title` et les titres des pages kit. Refusés : barre verticale bleue, tuile icône bleu pâle, petites majuscules + filet.
