# ------------------------------------------------------------------------------------------------------------------- #
#                                       PRIVATE ENDPOINT (auth required)                                              # 
# ------------------------------------------------------------------------------------------------------------------- #

import asyncio
import json
from flask_restx import Resource, Namespace

from app.api.utils.rule_validation import *
from app.core.db_class.rule import Rule

from app.features.rule.rule_format.main_format import extract_rule_from_repo, verify_syntax_rule_by_format
from app.features.rule.rule_format.utils_format.utils_import_update import clone_or_access_repo, delete_existing_repo_folder, repo_cache_in_use, generic_repo_metadata, github_repo_metadata, valider_repo_github
from app.core.utils import utils
from app.core.utils.decorators import api_required
from app.core.utils.activity_log import log_activity
from ...features.rule import rule_core as RuleModel
from ...features.account import account_core as AccountModel
from flask_restx import Namespace, Resource
from flask import current_app, request

rule_private_ns = Namespace(
    "Private action on Rule 🔑 (with api key)",
    description="Private rule operations"
)


######################
#   TEST connection  #
######################

@rule_private_ns.route('/me')
@rule_private_ns.doc(
    description="""
Try to connect with your **API KEY**. You can found it in your personnal profil on rulezet.org .

### Query Parameters

| Parameter  | Type    | Description                                                                 |
|------------|---------|-----------------------------------------------------------------------------|
| search     | string  | Your api KEY ************************************************************   |

### Example cURL Request

```bash
curl -X GET http://127.0.0.1:7009/api/rule/private/me -H "X-API-KEY: ************************************************************ "
```
"""
)
class HelloPrivate(Resource):
    @api_required
    def get(self):
        """Get the current user information"""
        user = utils.get_user_from_api(request.headers)
        return {
            "message": f"Welcome {user.first_name}!",
            "user_id": user.id
        }

#####################
#   Create a rule   #
#####################
@rule_private_ns.route('/create')
@rule_private_ns.doc(
    description="""
Create a new detection rule in the system. You must authenticate using your **API KEY**, which can be found in your personal profile on rulezet.org.

### Query Parameters

| Parameter       | Type    | Required | Description                                                                                  | Constraints / Notes                                              |
|-----------------|---------|----------|----------------------------------------------------------------------------------------------|-----------------------------------------------------------------|
| X-API-KEY       | string  | Yes      | Your personal API key for authentication                                                     | Must be valid. Found in your user profile                        |
| title           | string  | Yes      | Title of the rule                                                                             | Must be unique, non-empty                                        |
| description     | string  | No       | Description of the rule                                                                       | Optional. If not provided, defaults to "No description provided"|
| version         | string  | No      | Version of the rule                                                                           | Must be non-empty                                                |
| format          | string  | Yes      | Rule format                                                                                   | Supported: yara, sigma, suricata, zeek, crs, nova, nse, wazuh, splunk, elastic |
| license         | string  | No      | License applied to the rule                                                                   | Must be non-empty                                                |
| source          | string  | No       | Source or origin of the rule                                                                  | Optional. Defaults to the user's name                            |
| to_string       | string  | Yes      | String representation of the rule content                                                    | Must be valid syntax for the specified format                    |
| original_uuid   | string  | No       | Original UUID of the rule                                                                    | Optional. Only provide if preserving original UUID               |
| author          | string  | Auto     | Author of the rule                                                                            | Automatically filled from API key user                            |
| cve_id          | string  | No       | CVE ID associated with the rule                                                              | Must be a valid CVE ID format (e.g., CVE-2023-12345)            |

### Example cURL Request

```bash
curl -X POST http://127.0.0.1:7009/api/rule/private/create \
-H "Content-Type: application/json" \
-H "X-API-KEY: <YOUR_API_KEY>" \
-d '{
    "title": "My N Rule",
    "format": "yara",
    "version": "1.0",
    "to_string": "rule example { condition: true }",
    "license": "MIT",
    "original_uuid": "wd334sda",
    "description": "This is a test rule",
    "source": "unit-test",
    "cve_id": "CVE-2023-12345"
}'

"""
)
class CreateRule(Resource):
    @api_required
    @rule_private_ns.doc(params={
    "title": "Required. The title of the rule. Must be unique and non-empty.",
    "description": "Optional. Description of the rule. Defaults to 'No description provided'.",
    "version": "Required. Version of the rule. Must be non-empty.",
    "format": "Required. Rule format (e.g., yara, sigma, suricata, zeek, crs, nova, nse, wazuh, splunk, elastic).",
    "license": "Required. License applied to the rule. Must be non-empty.",
    "source": "Optional. Source or origin of the rule. Defaults to your name if not provided.",
    "to_string": "Required. String representation of the rule content. Must be valid syntax for the format.",
    "original_uuid": "Optional. Original UUID of the rule if you want to preserve it.",
    "author": "Automatically filled from the API key user.",
    "cve_id": "Optional. CVE ID associated with the rule. Must be a valid CVE format, e.g., CVE-2023-12345."
    })
    def post(self):
        """Create a new rule"""
        user = utils.get_user_from_api(request.headers)

        data = request.get_json(silent=True) or request.args.to_dict()
        if not isinstance(data, dict):
            return {"message": "The body must be a JSON object"}, 400

        # Every field is text; a version may also be sent as a plain number.
        if isinstance(data.get("version"), int) and not isinstance(data.get("version"), bool):
            data["version"] = str(data["version"])
        text_fields = ["title", "format", "to_string", "version", "license", "description",
                       "source", "original_uuid", "cve_id"]
        wrong_type = [f for f in text_fields if data.get(f) is not None and not isinstance(data.get(f), str)]
        if wrong_type:
            return {"message": f"These fields must be text: {', '.join(wrong_type)}"}, 400

        # Required fields
        required_fields = ["title", "format", "to_string", "version", "license"]

        missing_fields = [f for f in required_fields if not data.get(f) or not str(data.get(f)).strip()]
        if missing_fields:
            return {"message": f"Missing or empty fields: {', '.join(missing_fields)}"}, 400

        title = data.get("title").strip()

        # Same rule as the web form (and the API docs): a title used by an
        # active rule is refused.
        same_title = RuleModel._active().filter(Rule.title == title).first()
        if same_title:
            return {"message": f'A rule with this title already exists: "{same_title.title}".',
                    "rule": same_title.to_json()}, 409


        cve_id = data.get("cve_id")
        matches = []

        if cve_id:
            valid, matches_json = utils.detect_cve(str(cve_id).strip())
            if not valid:
                return {"message": "Invalid CVE ID format or not recognized"}, 400
            matches = json.loads(matches_json)
            if not matches:
                return {"message": "Invalid CVE ID format: no recognized vulnerability patterns found"}, 400

        form_dict = {
            'title': title,
            'format': data.get("format").strip(),
            'description': (data.get("description") or "").strip() or "No description provided",
            'version': data.get("version").strip(),
            'source': (data.get("source") or f"{user.first_name}, {user.last_name}").strip(),
            'to_string': data.get("to_string").strip(),
            'license': data.get("license").strip(),
            'original_uuid': data.get("original_uuid") or None,
            'author': user.first_name,
            'vulnerabilities': matches if matches else '[]'
        }

        is_valid, error_msg = verify_syntax_rule_by_format(form_dict)

        if not is_valid:
            return {"message": "Invalid rule", "error": error_msg}, 400

        verif, msg = RuleModel.add_rule_core(form_dict, user)
        if isinstance(verif, Rule):
            log_activity(
                "rule.create",
                f"Created rule '{verif.title}' [{verif.format}] via API",
                target_type="rule", target_id=verif.id, target_uuid=verif.uuid,
                extra={"format": verif.format, "source": "api", "user_id": user.id},
                is_public=True,
            )
            return {"message": msg, "rule": verif.to_json()}, 200

        msg_str = str(msg)
        if msg_str.startswith("DUPLICATE:") or msg_str.startswith("UUID_DUPLICATE:"):
            is_uuid_dup = msg_str.startswith("UUID_DUPLICATE:")
            parts = msg_str.split(":", 3)
            dup_id = parts[2] if len(parts) > 2 else ''
            dup_title = parts[3] if len(parts) > 3 else 'this rule'
            dup_rule = RuleModel.get_rule(int(dup_id)) if dup_id.isdigit() else None
            reason = 'this UUID' if is_uuid_dup else 'this exact content'
            response = {"message": f'A rule with {reason} already exists: "{dup_title}".'}
            if dup_rule:
                response["rule"] = dup_rule.to_json()
            return response, 409

        if "already exists" in msg_str:
            return {"message": msg_str}, 409

        return {"message": msg_str}, 400

        
         

###################
#   Edit a rule   #
###################

def _last_modif_iso(rule):
    return rule.last_modif.isoformat() if rule.last_modif else None


@rule_private_ns.route('/edit/<int:rule_id>')
@rule_private_ns.doc(
    description="""
Change a rule's content with your API key.

- **You own the rule** (or you are an admin): choose `"mode": "edit"` (the rule itself is
  updated — the same save as the web edit page: version bumped, history entry) or
  `"mode": "proposal"` (an edit proposal, reviewed on Rulezet).
- **You don't own it**: an edit proposal is always created (`mode` is ignored), exactly like
  "Propose an edit" on the website — the owner is notified and reviews it.

The new content is validated first (same check as the web, referenced YARA rules resolved).

### Conflict check (direct edit)

Send what you last read from `GET /api/rule/public/detail/<id>`: `base_last_modif` (its
`last_modif`) and/or `base_version` (its `version`). If the rule changed on Rulezet since,
the edit is refused with **409** and the current values, so nothing is overwritten silently.

### JSON body

| Field            | Type   | Required | Description                                                    |
|------------------|--------|----------|----------------------------------------------------------------|
| content          | string | yes      | The new rule content                                           |
| mode             | string | no       | `edit` (owner/admin only) or `proposal` (default `proposal`)   |
| message          | string | no       | Why — the proposal's message (shown to the owner)              |
| base_last_modif  | string | no       | `last_modif` you based the change on (ISO 8601)                |
| base_version     | string | no       | `version` you based the change on                              |

### Responses

Direct edit — 200:
```json
{"success": true, "mode": "edit", "rule_id": 12, "version": "1.1",
 "last_modif": "2026-11-11T10:24:03.120934", "url": "https://rulezet.org/rule/detail_rule/12"}
```
Proposal — 201 (`owner`: whether you could have edited directly):
```json
{"success": true, "mode": "proposal", "rule_id": 12, "proposal_id": 345, "owner": false,
 "url": "https://rulezet.org/rule/proposal_content_discuss?id=345"}
```
Errors: `{"success": false, "message": "..."}` — 400 (invalid body / syntax error / same
content), 403 (`mode: edit` on a rule you don't own), 404 (rule not found), 409 (conflict
or an identical open proposal; a conflict also returns `current_version` and
`current_last_modif`).

### Example cURL

```bash
curl -X POST http://127.0.0.1:7009/api/rule/private/edit/12 \\
  -H "Content-Type: application/json" -H "X-API-KEY: <YOUR_API_KEY>" \\
  -d '{"content": "rule x { condition: true }", "mode": "edit", "message": "Fix condition",
       "base_last_modif": "2026-11-10T08:00:00"}'
```
"""
)
class EditRule(Resource):
    @api_required
    def post(self, rule_id):
        """Edit a rule (owner) or propose an edit (anyone)"""
        user = utils.get_user_from_api(request.headers)
        if not user:
            return {"success": False, "message": "Unauthorized"}, 403

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return {"success": False, "message": "The body must be a JSON object"}, 400

        content = data.get("content")
        message = data.get("message")
        mode = (data.get("mode") or "proposal")
        if not isinstance(content, str) or not content.strip():
            return {"success": False, "message": "'content' is required (text)"}, 400
        if message is not None and not isinstance(message, str):
            return {"success": False, "message": "'message' must be text"}, 400
        if mode not in ("edit", "proposal"):
            return {"success": False, "message": "'mode' must be 'edit' or 'proposal'"}, 400
        content = content.replace('\r\n', '\n').replace('\r', '\n')

        rule = RuleModel.get_rule(rule_id)
        if not rule or rule.is_deleted:
            return {"success": False, "message": "Rule not found"}, 404

        base = (request.host_url or "").rstrip("/")
        is_owner_or_admin = user.id == rule.user_id or user.is_admin()

        # ── Not the owner, or the owner asked for a proposal ─────────────────
        if mode == "proposal" or not is_owner_or_admin:
            proposal_id, error, code = RuleModel.submit_edit_proposal(
                rule, user.id, content, message, "content_update", source="api")
            if error:
                return {"success": False, "message": error}, code
            return {
                "success": True, "mode": "proposal", "rule_id": rule.id, "proposal_id": proposal_id,
                "owner": is_owner_or_admin,
                "url": f"{base}/rule/proposal_content_discuss?id={proposal_id}",
            }, 201

        # ── Direct edit (owner / admin) ──────────────────────────────────────
        base_last_modif = data.get("base_last_modif")
        base_version = data.get("base_version")
        conflict = False
        if base_last_modif:
            from datetime import datetime
            try:
                sent = datetime.fromisoformat(str(base_last_modif).replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                return {"success": False, "message": "'base_last_modif' must be an ISO 8601 date"}, 400
            current = rule.last_modif.replace(tzinfo=None) if rule.last_modif else None
            # a value read at minute precision (older responses) still matches its minute
            if current and sent != current and not (sent.second == 0 and sent.microsecond == 0
                                                   and sent == current.replace(second=0, microsecond=0)):
                conflict = True
        if base_version is not None and str(base_version) != str(rule.version):
            conflict = True
        if conflict:
            return {
                "success": False,
                "message": "The rule changed on Rulezet since your version — reload it and apply your change again.",
                "current_version": rule.version,
                "current_last_modif": _last_modif_iso(rule),
            }, 409

        if "".join((rule.to_string or "").split()) == "".join(content.split()):
            return {"success": False, "message": "The content is the same as the current content (ignoring formatting)."}, 400

        rule_dict = rule.to_json()
        rule_dict["to_string"] = content
        valid, error = verify_syntax_rule_by_format(rule_dict, rule=rule)
        if not valid:
            return {"success": False, "message": f"Syntax error: {error}"}, 400

        rule_dict["cve_id"] = rule.cve_id      # kept as is (to_json may turn it into [])
        saved = RuleModel.save_rule_edit(rule, rule_dict, user.id)
        return {
            "success": True, "mode": "edit", "rule_id": saved.id, "version": saved.version,
            "last_modif": _last_modif_iso(saved),
            "url": f"{base}/rule/detail_rule/{saved.id}",
        }, 200


#####################
#   Delete a rule   #
#####################

@rule_private_ns.route('/delete')
@rule_private_ns.doc(
    description="""
Delete an existing rule by its **ID**. You must authenticate using your **API KEY**, which can be found in your personal profile on rulezet.org.

### Query Parameters

| Parameter   | Type    | Required | Description                                                                 | Constraints / Notes                                  |
|-------------|---------|----------|-----------------------------------------------------------------------------|-----------------------------------------------------|
| X-API-KEY   | string  | Yes      | Your personal API key for authentication                                     | Must be valid. Found in your user profile          |
| rule_id     | int     | Yes      | ID of the rule to delete                                                     | Must match an existing rule ID in the system       |

### Example cURL Request

```bash
curl -X POST http://127.0.0.1:7009/api/rule/private/delete \
-H "Content-Type: application/json" \
-H "X-API-KEY: <YOUR_API_KEY>" \
-d '{"rule_id": <RULE_ID>}'

"""
)
class DeleteRule(Resource):
    @api_required
    @rule_private_ns.doc(params={
    "rule_id": "Required. ID of the rule to delete. Must match an existing rule."
    })
    def post(self):
        """Delete a rule by ID"""
        user = utils.get_user_from_api(request.headers)
        if not user:
            return {
                "success": False,
                "message": "Unauthorized: invalid or missing API key"
            }, 401

        data = request.get_json(silent=True)
        if not data or not isinstance(data, dict):
            return {
                "success": False,
                "message": "Missing JSON body"
            }, 400

        rule_id = utils.as_db_id(data.get('rule_id'))
        if not rule_id:
            return {
                "success": False,
                "message": "Missing or empty 'rule_id' parameter"
            }, 400

        # Ensure rule exists
        rule_owner_id = RuleModel.get_rule_user_id(rule_id)
        if rule_owner_id is None:
            return {
                "success": False,
                "message": f"No rule found with ID '{rule_id}'"
            }, 404

        # Permission check: owner or admin
        if user.id == rule_owner_id or user.is_admin():
            success = RuleModel.delete_rule_core(rule_id, user_id=user.id)
            if success:
                log_activity(
                    "rule.delete",
                    f"Deleted rule id={rule_id} via API",
                    target_type="rule", target_id=rule_id,
                    extra={"source": "api", "user_id": user.id},
                    is_public=False,
                )
                return {
                    "success": True,
                    "message": f"Rule with ID '{rule_id}' deleted successfully"
                }, 200
            else:
                return {
                    "success": False,
                    "message": "An error occurred while deleting the rule"
                }, 500
        else:
            return {
                "success": False,
                "message": "Access denied: you are not the owner or an admin"
            }, 403

######################
#   favorite  rule   #
######################

@rule_private_ns.route('/favorite/<int:rule_id>')
@rule_private_ns.doc(
    description="""
Add or remove a rule from the authenticated user's **favorites** list.  
If the rule is already in the user's favorites, it will be removed; otherwise, it will be added.

### Path Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| rule_id   | int  | Yes      | ID of the rule to add or remove from favorites |

### Headers

| Header     | Type   | Required | Description |
|------------|--------|----------|-------------|
| X-API-KEY  | string | Yes      | Your personal API key for authentication (found in your profile) |

### Responses

- **200 OK** – Rule successfully added or removed from favorites.  
  ```json
  {"success": true, "message": "Rule added to favorites"}

{"success": true, "message": "Rule removed from favorites"}

    403 Forbidden – Invalid or missing API key.

    {"success": false, "message": "Unauthorized"}

Example cURL Request

curl -X GET http://127.0.0.1:7009/api/rule/private/favorite/4 \
-H "X-API-KEY: <YOUR_API_KEY>"

"""
)
class FavoriteRule(Resource):
    @api_required
    def get(self, rule_id):
        """Toggle favorite status of a rule for the authenticated user"""
        user = utils.get_user_from_api(request.headers)
        if not user:
            return {"success": False, "message": "Unauthorized"}, 403

        existing = AccountModel.is_rule_favorited_by_user(rule_id=rule_id, user_id=user.id)
        if existing:
            AccountModel.remove_favorite(rule_id=rule_id, user_id=user.id)
            return {"success": True, "message": "Rule removed from favorites", "is_favorited": False}, 200
        else:
            if not RuleModel.get_rule(rule_id):
                return {"success": False, "message": "Rule not found"}, 404
            AccountModel.add_favorite(rule_id=rule_id, user_id=user.id)
            return {"success": True, "message": "Rule added to favorites", "is_favorited": True}, 200


@rule_private_ns.route('/favorite_status/<int:rule_id>')
@rule_private_ns.doc(description="""
Whether the authenticated user has this rule in their favorites (without changing it).
Favorited rules notify their users when their content changes — preference `favorite_rule_update`,
see `GET /api/account/private/notification_preferences`.

**Response:** `{"rule_id": 4, "is_favorited": true}` — **404** if the rule does not exist.
""")
class FavoriteRuleStatus(Resource):
    @api_required
    def get(self, rule_id):
        """Is this rule in the authenticated user's favorites?"""
        user = utils.get_user_from_api(request.headers)
        if not user:
            return {"success": False, "message": "Unauthorized"}, 403
        if not RuleModel.get_rule(rule_id):
            return {"success": False, "message": "Rule not found"}, 404
        return {"rule_id": rule_id,
                "is_favorited": bool(AccountModel.is_rule_favorited_by_user(rule_id=rule_id, user_id=user.id))}, 200

###################################
#   Import rules from a github    #
###################################

@rule_private_ns.route('/import_rules_from_github')
@rule_private_ns.doc(
    description="""
Import detection rules of **any supported format** (e.g., YARA, Sigma, Suricata) from a **git repository** — GitHub, GitLab, Gitea / Forgejo, Bitbucket or any git server — into the system.  
**Only admin users** are allowed to perform this operation.

### Query Parameters

| Parameter | Type   | Required | Description |
|-----------|--------|----------|-------------|
| url       | string | Yes      | URL of the git repository containing the rules to import (any host; private repositories need a token for their host in Manage Git → Git tokens & hosts). |
| license   | string | Yes      | License to apply to the imported rules (e.g., MIT, GPL). |

### Headers

| Header     | Type   | Required | Description |
|------------|--------|----------|-------------|
| X-API-KEY  | string | Yes      | Your personal API key for authentication (must belong to an admin user). |

### Responses

- **200 OK** – Rules successfully imported.
  ```json
  {
    "success": true,
    "imported": 10,
    "skipped": 2,
    "failed": 0
  }


- **200 OK** Multi-Status – Some rules failed to import.
    ```json
    {
    "success": true,
    "imported": 8,
    "skipped": 2,
    "failed": 2
    }

- **400 Bad Request** – Invalid parameters or non-admin user.
    ```json
    {"success": false, "message": "Missing 'url' parameter"}

    {"success": false, "message": "You have to be an admin to import"}

- **500 Internal Server Error** – Error while cloning/accessing the repository or during rule extraction.
    ```json
    {
      "success": false,
      "message": "An error occurred while importing from: <repo_url>",
      "error": "<error details>"
    }

Example cURL Request

curl -X POST http://127.0.0.1:7009/api/rule/private/import_rules_from_github \
-H "Content-Type: application/json" \
-H "X-API-KEY: <ADMIN_API_KEY>" \
-d '{
    "url": "https://github.com/ecrou-exact/Test-pour-regle-yara-.git",
    "license": "MIT"
}'

"""
)
class ImportRulesFromGithub(Resource):
    @api_required
    @rule_private_ns.doc(params={
    "url": "Required. URL of the git repository to import rules from — GitHub, GitLab, Gitea / Forgejo, Bitbucket or any git server (host detected from the URL)",
    "license": "Required. License to apply to the imported rules (e.g., MIT, GPL)",
    "branch": "Optional. Branch to clone (default branch if omitted).",
    "is_generic_source": "Optional, legacy. The host is detected from the URL; true additionally "
                          "accepts a flat https://host/repo URL (some plain git servers).",
    })
    def post(self):
        """Import rules of any supported format from a git repository — GitHub, GitLab, Gitea… (admin only)"""
        user = utils.get_user_from_api(request.headers)
        if not user:
            return {"success": False, "message": "Unauthorized"}, 403

        if not user.is_admin():
            return {"success": False, "message": "You have to be an admin to import"}, 403

        body = request.get_json(silent=True)
        if body is None:
            data = request.args.to_dict()
        elif isinstance(body, dict):
            data = body
        else:
            return {"success": False, "message": "The JSON body must be an object"}, 400
        if not all(isinstance(data.get(k), (str, type(None))) for k in ('url', 'license', 'branch')):
            return {"success": False, "message": "'url', 'license' and 'branch' must be text"}, 400
        repo_url = data.get('url')
        selected_license = (data.get('license') or '').strip()
        branch = (data.get('branch') or '').strip() or None
        is_generic_source = bool(data.get('is_generic_source'))

        # Validation
        if not repo_url:
            return {"success": False, "message": "Missing 'url' parameter"}, 400
        if not selected_license:
            return {"success": False, "message": "Missing 'license' parameter"}, 400
        if not valider_repo_github(repo_url, is_generic_source=is_generic_source):
            return {"success": False, "message": "Invalid repository URL"}, 400

        # Clone or access repo
        # An unreachable repository or an unknown / invalid branch is the
        # caller's input, not a server error.
        try:
            repo_dir, exists = clone_or_access_repo(repo_url, branch=branch, is_generic_source=is_generic_source)
            if is_generic_source:
                info = generic_repo_metadata(repo_url, selected_license, user)
            else:
                info = github_repo_metadata(repo_url, selected_license)
        except Exception as e:
            return {"success": False, "message": f"Could not access the repository: {str(e)[:300]}"}, 400
        if not repo_dir:
            return {"success": False, "message": "Failed to clone or access the repository"}, 400
        if branch:
            info['branch'] = branch
        try:
            with repo_cache_in_use():
                bad_rules, imported, skipped = asyncio.run(extract_rule_from_repo(repo_dir, info , user))
            delete_existing_repo_folder("Rules_Github")
            log_activity(
                "github.import_started",
                f"Imported rules from '{repo_url}' via API: {imported} imported, {skipped} skipped, {bad_rules} failed",
                extra={"repo_url": repo_url, "imported": imported, "skipped": skipped,
                       "failed": bad_rules, "source": "api"},
                is_public=True,
            )
            response = {
                "success": True,
                "imported": imported,
                "skipped": skipped,
                "failed": bad_rules
            }

            return response, 200
        except Exception as e:
            return {
                "success": False,
                "message": f"An error occurred while importing from: {repo_url}",
                "error": str(e)
            }, 500

###################################
#   update rules from a github    #
###################################

# @rule_private_ns.route("/check_updates")
# @rule_private_ns.doc(
#     description="""
# Check if the selected rules have updates in their respective repositories.  
# This endpoint allows users to verify whether the rules they are tracking have been updated upstream.

# **Authentication:** Requires a valid **API Key** in the request headers.

# ### Query Parameters

# | Parameter | Type       | Required | Description |
# |-----------|------------|----------|-------------|
# | rules     | list[dict] | Yes      | A list of rules to check for updates. Each rule should be represented as an object containing `id` (integer, required) and optionally `title` (string). |

# ### Headers

# | Header     | Type   | Required | Description |
# |------------|--------|----------|-------------|
# | X-API-KEY  | string | Yes      | Your personal API key for authentication. |

# ### Responses

# - **200 OK** – Successfully checked updates.
#     ```json
#     {
#     "message": "Search completed successfully. All selected rules have been processed without issues.",
#     "nb_update": 3,
#     "results": [
#         {
#         "id": 2,
#         "title": "Example Rule 2",
#         "success": true,
#         "message": "Rule updated successfully",
#         "new_content": "rule example { condition: true }",
#         "old_content": "rule example { condition: false }",
#         "history_id": 101
#         }
#     ],
#     "success": true,
#     "toast_class": "success"
#     }

# - **403 Forbidden** – Missing or invalid API key.
#     ```json
#     {"success": false, "message": "Unauthorized"}

# - **400 Bad Request** – Invalid or missing rules parameter.
#     ```json
#     {"success": false, "message": "Missing or empty 'rules' parameter"}

# Example cURL Request

# curl -X POST http://127.0.0.1:7009/api/rule/private/check_updates \
# -H "Content-Type: application/json" \
# -H "X-API-KEY: <USER_API_KEY>" \
# -d '{
#     "rules": [
#         {"id": 2},{"id": 3}, {"id": 4},{"id": 5},{"id": 6},{"id": 7},{"id":8},{"id": 9},{"id": 10}
#     ]
# }'

# """
# )
# class RuleUpdateCheck(Resource):
#     @api_required
#     def post(self):
#         """Check updates for selected rules"""
#         user = utils.get_user_from_api(request.headers)
#         if not user:
#             return {"success": False, "message": "Unauthorized"}, 403

#         data = request.get_json()
#         rule_items = data.get("rules", [])
#         if not rule_items:
#             return {"success": False, "message": "Missing or empty 'rules' parameter"}, 400

#         results = []
#         for item in rule_items:
#             rule_id = item.get("id")
#             title = item.get("title", "Unknown Title")
#             rule = RuleModel.get_rule(rule_id)
#             message_dict, success, new_rule_content = Check_for_rule_updates(rule_id)

#             if success and new_rule_content:
#                 result = {
#                     "id": rule_id,
#                     "title": title,
#                     "success": success,
#                     "message": message_dict.get("message", "No message"),
#                     "new_content": new_rule_content,
#                     "old_content": rule.to_string if rule else "Error loading the rule"
#                 }

#                 history_id = RuleModel.create_rule_history(result)
#                 result["history_id"] = history_id if history_id is not None else None
#                 results.append(result)

#         return {
#             "message": "Search completed successfully. All selected rules have been processed without issues.",
#             "nb_update": len(results),
#             "results": results,
#             "success": True,
#             "toast_class": "success"
#         }, 200

#####################################################
#        dump of all the rules as open data         #
#####################################################
@rule_private_ns.route("/dumpRules")
@rule_private_ns.doc(
    description="""
Provide a complete structured JSON dump of all rules for analysis or integration.  
This endpoint is intended for advanced users, researchers, and analysts who want to access all rules as open data.

**Authentication:** Requires a valid **API Key** in the request headers.

### Headers

| Header     | Type   | Required | Description |
|------------|--------|----------|-------------|
| X-API-KEY  | string | Yes      | Your personal API key for authentication |

### Optional JSON Body Parameters

| Parameter       | Type                 | Required | Description |
|-----------------|--------------------|----------|-------------|
| format_name      | string or list      | No       | Filter rules by format(s). Example: `"yara"` or `["yara", "sigma"]`. Use `"all"` for all available formats. |
| created_after    | string (datetime)   | No       | Include rules created on or after this date. Format: `"YYYY-MM-DD"` or `"YYYY-MM-DD HH:MM"`. |
| created_before   | string (datetime)   | No       | Include rules created on or before this date. Format: `"YYYY-MM-DD"` or `"YYYY-MM-DD HH:MM"`. |
| updated_after    | string (datetime)   | No       | Include rules updated on or after this date. Format: `"YYYY-MM-DD"` or `"YYYY-MM-DD HH:MM"`. |
| updated_before   | string (datetime)   | No       | Include rules updated on or before this date. Format: `"YYYY-MM-DD"` or `"YYYY-MM-DD HH:MM"`. |
| top_liked        | integer             | No       | Return only the top N most liked rules. |
| top_disliked     | integer             | No       | Return only the top N most disliked rules. |

### Response

- **200 OK** – Successfully generated rules dump.
    ```json
    {
    "success": true,
    "message": "Rules dump successfully generated.",
    "filters_applied": {
        "format_name": ["yara", "sigma"],
        "created_after": "2025-10-01 00:00",
        "created_before": "2025-11-01 23:59",
        "updated_after": "2025-10-05",
        "updated_before": "2025-11-02",
        "top_liked": 10,
        "top_disliked": 5
    },
    "data": {
        "summary_by_format": {
        "yara": 120,
        "sigma": 75,
        "total_rules": 195
        },
        "rules": [
        {
            "id": 1,
            "title": "Example YARA Rule",
            "format": "yara",
            "author": "Alice",
            "created_at": "2025-10-02 15:30",
            "updated_at": "2025-10-20 12:00",
            "likes": 12,
            "dislikes": 0,
            "to_string": "rule example { condition: true }",
            "cve_id": "CVE-2025-1234"
        }
        ]
    }
    }

- **403 Forbidden** – Missing or invalid API key.
    ```json
    {"success": false, "message": "Unauthorized"}

- **400 Bad Request** – Invalid JSON body or filter parameters.
    ```json
    {"success": false, "message": "Invalid JSON body"}

- **404 Not Found** – No rules match the specified filters.
    ```json
    {"success": false, "message": "No rules found to dump."}

Example cURL Requests

- **Dump all rules :** 
    ```json
    curl -X POST http://127.0.0.1:7009/api/rule/private/dumpRules \
    -H "Content-Type: application/json" \
    -H "X-API-KEY: <USER_API_KEY>" \
    -d '{}'

- **Filter by multiple formats and date ranges :**
    ```json
    curl -X POST http://127.0.0.1:7009/api/rule/private/dumpRules \
    -H "Content-Type: application/json" \
    -H "X-API-KEY: <USER_API_KEY>" \
    -d '{
        "format_name": ["yara", "sigma"],
        "created_after": "2025-10-01 00:00",
        "created_before": "2025-11-01 23:59",
        "updated_after": "2025-10-05",
        "updated_before": "2025-11-02",
        "top_liked": 10,
        "top_disliked": 5
        }'

- **Dump all formats without filtering:**
    ```json
    curl -X POST http://127.0.0.1:7009/api/rule/private/dumpRules \
    -H "Content-Type: application/json" \
    -H "X-API-KEY: <USER_API_KEY>" \
    -d '{
        "format_name": ["all"]
        }'

"""
)
class DumpRules(Resource):
    @api_required

    def post(self):
        """Generate a full dump of all rules for analysis or integration"""
        user = utils.get_user_from_api(request.headers)
        if not user:
            return {"success": False, "message": "Unauthorized"}, 403

        data = request.get_json() or {}
        if not isinstance(data, dict):
            return {"success": False, "message": "Invalid JSON body"}, 400

        arg_dict = RuleModel.get_arg_filter_dump_rule(data)
        if arg_dict is None:
            return {"success": False, "message": "Failed to parse arguments"}, 400

        rules_data = RuleModel.get_all_rules_in_json_dump(arg_dict)
        if not rules_data or not rules_data.get("summary_by_format", {}).get("total_rules"):
            return {"success": False, "message": "No rules found to dump."}, 404

        safe_filters = RuleModel.make_json_safe(arg_dict)
        safe_data = RuleModel.make_json_safe(rules_data)

        return {
            "success": True,
            "message": "Rules dump successfully generated.",
            "filters_applied": safe_filters,
            "data": safe_data
        }, 200
    

#####################
#   Search rules    #
#####################

@rule_private_ns.route('/search')
@rule_private_ns.doc(
    description="""
Search and filter rules with the same power as the web interface.

All parameters are optional. Combining them applies AND logic between filters.

### Headers

| Header    | Type   | Required | Description            |
|-----------|--------|----------|------------------------|
| X-API-KEY | string | Yes      | Your personal API key  |

### Body Parameters (JSON)

| Parameter       | Type            | Description                                                                 |
|-----------------|-----------------|-----------------------------------------------------------------------------|
| search          | string          | Free-text search across title, description, format, author, content, uuid   |
| search_field    | string          | Target field: `all` (default), `title`, `content`                           |
| exact_match     | boolean         | If true, title uses strict equality, content uses case-sensitive LIKE       |
| author          | string          | Filter by author name (partial, case-insensitive)                           |
| rule_type       | string          | Filter by format (e.g. `yara`, `sigma`)                                     |
| source          | string          | Filter by source — comma-separated for OR (e.g. `"github.com,internal"`)   |
| license         | string          | Filter by license — comma-separated for OR (e.g. `"MIT,GPL"`)              |
| vulnerabilities | list[string]    | Filter by CVE IDs (e.g. `["CVE-2021-44228"]`)                              |
| tags            | list[string]    | Filter by tag names (e.g. `["malware", "apt"]`)                             |
| mine            | boolean         | If true, only the rules you own (the API key's user)                        |
| sort_by         | string          | `newest` (default), `oldest`, `most_likes`, `least_likes`                  |
| page            | integer         | Page number, default 1                                                      |
| per_page        | integer         | Results per page, default 20, max 100. Ignored if `paginate` is false       |
| paginate        | boolean         | If false, return all results without pagination (default: true)             |
| fields          | list[string]    | Return only these fields. Omit for all fields. Use `["content"]` for rules-only |

**fields available**(id, title, format, author, license, description, version, source, uuid, original_uuid, creation_date, last_modif, vote_up, vote_down,to_string, cve_id, github_path)


### Response

```json
{
  "success": true,
  "total": 142,
  "page": 1,
  "per_page": 20,
  "pages": 8,
  "rules": [ ... ]
}
```

### Example cURL

```bash
curl -X POST http://127.0.0.1:7009/api/rule/private/search \\
-H "Content-Type: application/json" \\
-H "X-API-KEY: <YOUR_API_KEY>" \\
-d '{
    "search": "mimikatz",
    "rule_type": "yara",
    "tags": ["credential_access"],
    "sort_by": "most_likes",
    "page": 1,
    "per_page": 20
}'
```
"""
)
class SearchRules(Resource):
    @api_required
    def post(self):
        """Search rules with full filter support (same as the web interface)"""
        user = utils.get_user_from_api(request.headers)
        if not user:
            return {"success": False, "message": "Unauthorized"}, 403

        data = request.get_json(silent=True)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            return {"success": False, "message": "Request body must be a JSON object"}, 400

        # ── Pagination ────────────────────────────────────────────────────────
        try:
            page = int(data.get("page", 1))
            if page < 1:
                return {"success": False, "message": "'page' must be >= 1"}, 400
        except (TypeError, ValueError):
            return {"success": False, "message": "'page' must be an integer"}, 400

        try:
            per_page = int(data.get("per_page", 20))
            if not (1 <= per_page <= 100):
                return {"success": False, "message": "'per_page' must be between 1 and 100"}, 400
        except (TypeError, ValueError):
            return {"success": False, "message": "'per_page' must be an integer"}, 400

        # ── search / search_field / exact_match ───────────────────────────────
        search      = data.get("search")
        search_field = data.get("search_field", "all")
        exact_match  = data.get("exact_match", False)

        if search is not None:
            if not isinstance(search, str):
                return {"success": False, "message": "'search' must be a string"}, 400
            search = search.strip()
            if not search:
                search = None

        VALID_SEARCH_FIELDS = {"all", "title", "content"}
        if search_field not in VALID_SEARCH_FIELDS:
            return {
                "success": False,
                "message": f"'search_field' must be one of: {', '.join(sorted(VALID_SEARCH_FIELDS))}"
            }, 400

        if not isinstance(exact_match, bool):
            if str(exact_match).lower() in ("true", "1"):
                exact_match = True
            elif str(exact_match).lower() in ("false", "0", ""):
                exact_match = False
            else:
                return {"success": False, "message": "'exact_match' must be a boolean"}, 400

        # ── sort_by ───────────────────────────────────────────────────────────
        sort_by = data.get("sort_by", "newest")
        VALID_SORT = {"newest", "oldest", "most_likes", "least_likes"}
        if sort_by not in VALID_SORT:
            return {
                "success": False,
                "message": f"'sort_by' must be one of: {', '.join(sorted(VALID_SORT))}"
            }, 400

        # ── scalar string fields ──────────────────────────────────────────────
        author    = data.get("author")
        rule_type = data.get("rule_type")
        source    = data.get("source")
        license_  = data.get("license")

        for name, value in [("author", author), ("rule_type", rule_type),
                             ("source", source), ("license", license_)]:
            if value is not None and not isinstance(value, str):
                return {"success": False, "message": f"'{name}' must be a string"}, 400

        author    = author.strip()    if author    else None
        rule_type = rule_type.strip() if rule_type else None
        source    = source.strip()    if source    else None
        license_  = license_.strip()  if license_  else None

        # ── list fields ───────────────────────────────────────────────────────
        vulnerabilities = data.get("vulnerabilities")
        tags            = data.get("tags")

        def _coerce_list(value, param_name):
            """Accept a list or a comma-separated string. Return list or error tuple."""
            if value is None:
                return None, None
            if isinstance(value, str):
                value = [v.strip() for v in value.split(",") if v.strip()]
            if not isinstance(value, list):
                return None, ({"success": False, "message": f"'{param_name}' must be a list or comma-separated string"}, 400)
            cleaned = [str(v).strip() for v in value if str(v).strip()]
            return cleaned if cleaned else None, None

        vulnerabilities, err = _coerce_list(vulnerabilities, "vulnerabilities")
        if err:
            return err

        tags, err = _coerce_list(tags, "tags")
        if err:
            return err

        # ── pagination flag ───────────────────────────────────────────────────
        paginate_flag = data.get("paginate", True)
        if not isinstance(paginate_flag, bool):
            if str(paginate_flag).lower() in ("true", "1"):
                paginate_flag = True
            elif str(paginate_flag).lower() in ("false", "0"):
                paginate_flag = False
            else:
                return {"success": False, "message": "'paginate' must be a boolean"}, 400

        # ── fields selection ──────────────────────────────────────────────────
        AVAILABLE_FIELDS = {
            "id", "title", "format", "author", "license", "description",
            "version", "source", "uuid", "original_uuid", "creation_date",
            "last_modif", "vote_up", "vote_down", "to_string", "cve_id", "github_path"
        }

        requested_fields = data.get("fields")
        if requested_fields is not None:
            requested_fields, err = _coerce_list(requested_fields, "fields")
            if err:
                return err
            if requested_fields:
                invalid = set(requested_fields) - AVAILABLE_FIELDS
                if invalid:
                    return {
                        "success": False,
                        "message": f"Unknown field(s): {', '.join(sorted(invalid))}. "
                                   f"Available: {', '.join(sorted(AVAILABLE_FIELDS))}"
                    }, 400
            else:
                requested_fields = None  # empty list → return all


        if vulnerabilities:
            import re
            cve_pattern = re.compile(r'^CVE-\d{4}-\d{4,7}$', re.IGNORECASE)
            bad_cves = [v for v in vulnerabilities if not cve_pattern.match(v)]
            if bad_cves:
                return {
                    "success": False,
                    "message": f"Invalid CVE format(s): {', '.join(bad_cves)}. Expected format: CVE-YYYY-NNNNN"
                }, 400

        mine = data.get("mine", False)
        if not isinstance(mine, bool):
            if str(mine).lower() in ("true", "1"):
                mine = True
            elif str(mine).lower() in ("false", "0", ""):
                mine = False
            else:
                return {"success": False, "message": "'mine' must be a boolean"}, 400

        # ── Run query ─────────────────────────────────────────────────────────
        try:
            query = RuleModel.filter_rules(
                user_id         = user.id if mine else None,
                search          = search,
                search_field    = search_field,
                exact_match     = exact_match,
                author          = author,
                rule_type       = rule_type,
                source          = source,
                license         = license_,
                vulnerabilities = vulnerabilities,
                tags            = tags,
                sort_by         = sort_by,
            )
        except Exception as e:
            current_app.logger.exception(f"rule search query failed: {e}")
            return {"success": False, "message": "The search failed. Check the filters and try again."}, 500

        # ── Serialize ─────────────────────────────────────────────────────────
        ALL_FIELDS = {
            "id":            lambda r: r.id,
            "title":         lambda r: r.title,
            "format":        lambda r: r.format,
            "author":        lambda r: r.author,
            "license":       lambda r: r.license,
            "description":   lambda r: r.description,
            "version":       lambda r: r.version,
            "source":        lambda r: r.source,
            "uuid":          lambda r: r.uuid,
            "original_uuid": lambda r: r.original_uuid,
            "creation_date": lambda r: r.creation_date.strftime('%Y-%m-%d %H:%M') if r.creation_date else None,
            "last_modif":    lambda r: r.last_modif.strftime('%Y-%m-%d %H:%M')    if r.last_modif    else None,
            "vote_up":       lambda r: r.vote_up,
            "vote_down":     lambda r: r.vote_down,
            "to_string":     lambda r: r.to_string,
            "cve_id":        lambda r: r.cve_id if r.cve_id is not None else [],
            "github_path":   lambda r: r.github_path,
            "is_code_format": lambda r: r.is_code_format(),
        }

        fields_to_use = requested_fields if requested_fields else list(ALL_FIELDS.keys())

        def _serialize(rule):
            return {f: ALL_FIELDS[f](rule) for f in fields_to_use}

        # ── No pagination ─────────────────────────────────────────────────────
        if not paginate_flag:
            try:
                rules = query.all()
            except Exception as e:
                current_app.logger.exception(f"rule search query failed: {e}")
                return {"success": False, "message": "The search failed. Check the filters and try again."}, 500
            return {
                "success":  True,
                "total":    len(rules),
                "paginate": False,
                "rules":    [_serialize(r) for r in rules],
            }, 200

        # ── Paginated ─────────────────────────────────────────────────────────
        try:
            paginated = query.paginate(page=page, per_page=per_page, max_per_page=100, error_out=False)
        except Exception as e:
            current_app.logger.exception(f"rule search query failed: {e}")
            return {"success": False, "message": "The search failed. Check the filters and try again."}, 500

        return {
            "success":  True,
            "total":    paginated.total,
            "page":     paginated.page,
            "per_page": paginated.per_page,
            "pages":    paginated.pages,
            "paginate": True,
            "rules":    [_serialize(r) for r in paginated.items],
        }, 200