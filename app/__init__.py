from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from flask_sqlalchemy import SQLAlchemy
from flask_wtf import CSRFProtect
from flask_migrate import Migrate
from flask_login import LoginManager
from flask_session import Session
from flask_caching import Cache
from sqlalchemy.orm import sessionmaker
from config import config as Config
import os
from flask_mail import Mail, Message
from authlib.integrations.flask_client import OAuth


load_dotenv()

db = SQLAlchemy()
csrf = CSRFProtect()
migrate = Migrate()
login_manager = LoginManager()
sess = Session()
ThreadLocalSession = None
mail = Mail()
# Shared app-wide cache — `from app import cache` and use
# @cache.cached(timeout=..., ...)/cache.get()/cache.set() anywhere. See
# config.py's CACHE_TYPE for the backend (SimpleCache today, Redis-ready).
cache = Cache()
oauth = OAuth()
# In-process cache for SHORT-lived, high-cardinality entries (60 s, keyed by
# query string: public CVE API, rule list facets…). These must NOT go to the
# FileSystemCache above: every set() past its file threshold re-reads every
# cache file (cachelib's _prune), and a flood of unique query strings kept
# the directory permanently over the limit — each API call scanned the whole
# directory and the single gunicorn worker spent its time in disk I/O. Being
# wiped on a worker recycle is irrelevant for a 60-second entry.
memory_cache = Cache()

def _fallback_if_redis_unavailable(app):
    """CACHE_TYPE=RedisCache is opt-in (.env). If the redis package is
    missing or the server doesn't answer at startup, fall back to the
    default FileSystemCache instead of failing every cached request — a
    cache is an optimisation, it must never take the site down."""
    if app.config.get('CACHE_TYPE') != 'RedisCache':
        return
    try:
        import redis
        redis.Redis.from_url(app.config.get('CACHE_REDIS_URL') or 'redis://localhost:6379/0',
                             socket_connect_timeout=2, socket_timeout=2).ping()
    except Exception as e:
        print(f"[cache] Redis unavailable ({e.__class__.__name__}: {e}) — falling back to FileSystemCache")
        app.config['CACHE_TYPE'] = 'FileSystemCache'


def create_app(start_worker=True):
    load_dotenv()

    app = Flask(__name__)
    global ThreadLocalSession
    
    config_name = os.environ.get("FLASKENV")

    app.config.from_object(Config[config_name])

    Config[config_name].init_app(app)

    # Behind a reverse proxy (nginx, ...), Flask/Werkzeug otherwise only ever
    # sees the proxy's own address as request.remote_addr — every access log
    # line (including the dev server's terminal output) and every IP-based
    # feature (activity log, rate limiting, ...) would show the proxy's IP
    # for every single request. ProxyFix rewrites remote_addr/scheme/host
    # from X-Forwarded-*, trusting exactly TRUSTED_PROXY_COUNT hops (counted
    # from the right — the proxy-appended entry, never a client-supplied
    # one) so a client can't just spoof its own X-Forwarded-For. Off by
    # default (0) — only enable by setting TRUSTED_PROXY_COUNT to the real
    # number of reverse proxies this instance sits behind.
    proxy_count = app.config.get('TRUSTED_PROXY_COUNT', 0)
    if proxy_count > 0:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_count, x_proto=proxy_count, x_host=proxy_count)

    db.init_app(app)
    from app.core.utils import cache_versions
    cache_versions.init_app(app)     # rule generations bumped on commit (versioned cache keys)
    csrf.init_app(app)
    from app.core.utils import anon_csrf
    anon_csrf.init_app(app)          # anonymous pages without a session (cacheable), docs/future/caching.md
    migrate.init_app(app, db, render_as_batch=True)
    login_manager.login_view = "account.login"
    login_manager.init_app(app)
    app.config["SESSION_SQLALCHEMY"] = db
    sess.init_app(app)

    mail.init_app(app)
    oauth.init_app(app)
    _fallback_if_redis_unavailable(app)
    cache.init_app(app)
    memory_cache.init_app(app, config={
        'CACHE_TYPE':            app.config.get('MEMORY_CACHE_TYPE', 'SimpleCache'),
        'CACHE_THRESHOLD':       app.config.get('MEMORY_CACHE_THRESHOLD', 2000),
        'CACHE_DEFAULT_TIMEOUT': 60,
    })

    from .home import home_blueprint

    from .features.account.account import account_blueprint
    from .features.rule.rule import rule_blueprint  
    from .features.rule import rule_review  # noqa: F401  (review routes on the rule blueprint)
    from .features.rule import issue_report_routes  # noqa: F401  ("Create issue" reports)
    from .features.bundle import bundle_fork_routes  # noqa: F401  (bundle forks & merge requests)
    from .features.bundle.bundle import bundle_blueprint
    from .features.tags.tags import tags_blueprint
    from app.features.jobs.jobs import jobs_blueprint
    from app.features.connector.connector import connector_blueprint
    from app.features.velociraptor.velociraptor import velociraptor_blueprint
    from app.features.misp.misp import misp_blueprint
    from app.features.rule.rule_from_github.sync_schedule.sync_schedule_routes import sync_schedule_blueprint
    from app.features.rule.rule_from_github.proposal.proposal_routes import github_proposal_blueprint
    from app.features.rule.rule_quality.quality_score import quality_blueprint
    from app.features.notification.notification import notification_blueprint
    from app.features.report.report import report_blueprint
    from app.features.attack.attack import attack_blueprint
    from app.features.coverage.coverage import coverage_blueprint
    from app.features.rule_relation.rule_relation import rule_relation_blueprint
    from app.features.workspace.workspace import workspace_blueprint
    from app.features.blog.blog import blog_blueprint
    from app.features.community.community import community_blueprint
    from app.features.rule_tester.rule_tester import rule_tester_blueprint
    from app.features.dashboard.dashboard import dashboard_blueprint
    from app.features.docs.docs import docs_blueprint
    from app.features.ai.chatbot.chatbot import chatbot_blueprint
    from app.features.ai.ai import ai_blueprint
    from app.features.roles.roles import roles_blueprint
    from app.features.admin.task_scheduler.task_scheduler_routes import task_scheduler_blueprint
    from app.features.admin.rule_mirror.rule_mirror_routes import rule_mirror_blueprint
    from app.features.admin.media.media_routes import media_blueprint, media_static_blueprint
    from app.features.admin.app_settings.app_settings_routes import app_settings_blueprint
    from app.features.starfield.starfield import starfield_blueprint
    from app.features.feed.feed import feed_blueprint
    from app.features.seo.seo import seo_blueprint
    from app.features.nightshift.nightshift import nightshift_blueprint
    from app.features.vulnerability.vulnerability import vulnerability_blueprint
    from app.features.tour.tour import tour_blueprint
    from app.features.rule_actions.rule_actions import rule_actions_blueprint
    from app.features.rule.rule_from_github.git_settings.git_settings_routes import git_settings_blueprint
    from app.features.alert.alert import alert_blueprint
    from app.features.messages.messages import messages_blueprint
    from app.features.messages.oversight import messages_admin_blueprint
    from app.features.editor.editor import editor_blueprint, editor_page_blueprint
    from app.features.collection.collection import collection_blueprint
    from app.features.ui.ui import ui_blueprint

    app.register_blueprint(home_blueprint, url_prefix="/")
    app.register_blueprint(account_blueprint, url_prefix="/account")
    app.register_blueprint(rule_blueprint, url_prefix="/rule")
    app.register_blueprint(bundle_blueprint, url_prefix="/bundle")
    app.register_blueprint(collection_blueprint, url_prefix="/collection")
    app.register_blueprint(ui_blueprint, url_prefix="/ui")
    app.register_blueprint(tags_blueprint, url_prefix="/tags")
    app.register_blueprint(jobs_blueprint, url_prefix='/jobs')
    app.register_blueprint(connector_blueprint, url_prefix='/connector')
    app.register_blueprint(velociraptor_blueprint, url_prefix='/velociraptor')
    app.register_blueprint(misp_blueprint, url_prefix='/misp')
    app.register_blueprint(sync_schedule_blueprint, url_prefix='/rule/github')
    app.register_blueprint(github_proposal_blueprint, url_prefix='/rule/github_proposal')
    app.register_blueprint(quality_blueprint, url_prefix='/rule/quality')
    app.register_blueprint(notification_blueprint, url_prefix='/notifications')
    app.register_blueprint(report_blueprint, url_prefix='/report')
    app.register_blueprint(attack_blueprint, url_prefix='/attack')
    app.register_blueprint(coverage_blueprint, url_prefix='/coverage')
    app.register_blueprint(rule_relation_blueprint, url_prefix='/rule_relation')
    app.register_blueprint(workspace_blueprint, url_prefix='/workspace')
    app.register_blueprint(blog_blueprint, url_prefix='/blog')
    app.register_blueprint(community_blueprint, url_prefix='/community')
    app.register_blueprint(rule_tester_blueprint)
    app.register_blueprint(dashboard_blueprint, url_prefix='/dashboard')
    app.register_blueprint(docs_blueprint, url_prefix='/docs')
    app.register_blueprint(chatbot_blueprint, url_prefix='/chatbot')
    app.register_blueprint(ai_blueprint, url_prefix='/ai')
    app.register_blueprint(roles_blueprint, url_prefix='/admin/roles')
    app.register_blueprint(task_scheduler_blueprint, url_prefix='/admin/tasks')
    from app.features.admin.task_scheduler.workflow_share_routes import workflow_share_blueprint
    app.register_blueprint(workflow_share_blueprint, url_prefix='/workflow/shared')
    app.register_blueprint(rule_mirror_blueprint)
    from app.features.admin.cache.cache_routes import cache_admin_blueprint
    app.register_blueprint(cache_admin_blueprint)          # /admin/cache
    from app.features.admin.integrations.integrations_routes import integrations_admin_blueprint
    app.register_blueprint(integrations_admin_blueprint)   # /admin/integrations
    from app.features.admin.ip_lookup.ip_lookup_routes import ip_lookup_blueprint
    app.register_blueprint(ip_lookup_blueprint)            # /admin/ip-lookup/<ip>
    app.register_blueprint(media_blueprint)
    app.register_blueprint(media_static_blueprint)
    app.register_blueprint(app_settings_blueprint)
    app.register_blueprint(starfield_blueprint)
    app.register_blueprint(feed_blueprint)          # /feeds: rule feeds for tools
    app.register_blueprint(seo_blueprint)           # /robots.txt, /sitemap.xml (setting seo)
    app.register_blueprint(nightshift_blueprint)
    app.register_blueprint(vulnerability_blueprint)
    app.register_blueprint(tour_blueprint)
    app.register_blueprint(rule_actions_blueprint)
    app.register_blueprint(git_settings_blueprint)
    app.register_blueprint(alert_blueprint, url_prefix='/alert')
    app.register_blueprint(messages_blueprint, url_prefix='/messages')
    app.register_blueprint(messages_admin_blueprint, url_prefix='/admin/messages')
    app.register_blueprint(editor_blueprint, url_prefix='/editor-api')
    app.register_blueprint(editor_page_blueprint, url_prefix='/editor')

    from app.api.api import api_blueprint

    # Blanket-exempt the API blueprint from Flask-WTF's automatic CSRF check.
    # External API-key consumers can't supply a CSRF token, so we can't enforce
    # it globally.  A before_request hook in app/api/api.py re-enforces it
    # selectively for session-authenticated browser calls.
    csrf.exempt(api_blueprint)

    app.register_blueprint(api_blueprint, url_prefix="/api")


    from app.features.config.config import config_blueprint
    app.register_blueprint(config_blueprint, url_prefix='/')

    from app.features.pivotick.pivotick import pivotick_blueprint
    app.register_blueprint(pivotick_blueprint, url_prefix='/')

    from app.features.account.oidc_core import register_oidc_client
    register_oidc_client(app)

    # ── Static files: versioned URLs, cached for good (core/utils/static_versions.py) ──
    from app.core.utils.static_versions import file_version, import_map

    @app.url_defaults
    def _version_static_urls(endpoint, values):
        if endpoint == 'static' and 'filename' in values and 'v' not in values:
            version = file_version(values['filename'])
            if version:
                values['v'] = version

    app.jinja_env.globals['static_import_map'] = import_map

    @app.after_request
    def _cache_versioned_static(response):
        # A versioned URL never changes content (a new file = a new ?v=), so the
        # browser may keep it a year without asking again. Unversioned static
        # URLs keep Flask's default (revalidate every time).
        if request.endpoint == 'static' and request.args.get('v') and response.status_code == 200:
            response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        # Files people upload: a sandbox, an uploaded SVG / HTML can never run a script (same as nginx)
        if request.endpoint == 'static' and request.path.startswith('/static/uploads/'):
            response.headers['Content-Security-Policy'] = ("default-src 'none'; img-src 'self' data:; "
                                                           "style-src 'unsafe-inline'; sandbox; frame-ancestors 'self'")
        return response

    @app.after_request
    def _private_when_signed_in(response):
        from flask_login import current_user
        # A page built for a signed-in user (their name, rights, votes…) must never sit in a shared
        # cache: nginx's micro-cache and any proxy skip "private" answers (docs/future/caching.md).
        try:
            signed_in = current_user.is_authenticated
        except Exception:
            signed_in = False
        if signed_in and request.endpoint != 'static':
            cc = response.headers.get('Cache-Control', '')
            if 'private' not in cc and 'no-store' not in cc:
                response.headers['Cache-Control'] = ', '.join(x for x in ['private', cc.replace('public', '').strip(' ,')] if x)
        if 'Cookie' not in response.headers.get('Vary', '') and request.endpoint != 'static':
            response.vary.add('Cookie')
        return response

    @app.after_request
    def set_security_headers(response):
        # Stops a browser from ever re-interpreting a served file (e.g. a
        # blog attachment) as HTML/SVG based on sniffed content instead of
        # its declared Content-Type — a backstop against stored-XSS-via-upload
        # regardless of what mimetype ends up attached to a file.
        response.headers['X-Content-Type-Options'] = 'nosniff'
        # Clickjacking: no other site may show Rulezet in a (hidden) frame and make a signed-in user click
        # "Delete" / "Make admin" without knowing. A route that must be framed sets its own header first.
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        if 'frame-ancestors' not in response.headers.get('Content-Security-Policy', ''):
            csp = response.headers.get('Content-Security-Policy')
            response.headers['Content-Security-Policy'] = (csp + '; ' if csp else '') + "frame-ancestors 'self'"
        # A page's full address (private bundle share links, tokens in a query) never goes to another site
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        return response

    from app.features.jobs import job_handlers  # noqa
    from app.features.editor import editor_jobs  # noqa  (registers the editor's job)
    if start_worker:
        from app.features.jobs.job_worker import start_worker as _start_worker
        _start_worker(app)

    if start_worker and config_name != 'testing':
        try:
            from app.features.ai.ai_core import get_ollama_settings
            from app.features.ai.chatbot.ollama_launcher import ensure_ollama_running
            with app.app_context():
                ollama = get_ollama_settings()
            # Only ever auto-start a local `ollama serve` for a local URL —
            # a remote server configured in the AI admin is not ours to start.
            if ollama.get('kind', 'ollama') == 'ollama' and ollama['is_local']:
                ensure_ollama_running(ollama['url'])
        except Exception as e:
            print(f"[chatbot] Ollama auto-start check failed: {e}")

    with app.app_context():
        try:
            from app.features.connector.connector_core import seed_official_connector
            seed_official_connector()
        except Exception:
            pass
        try:
            from app.features.config.config_core import seed_default_themes
            seed_default_themes()
        except Exception:
            pass
        try:
            from app.features.roles.roles_core import seed_default_permissions_and_roles
            seed_default_permissions_and_roles()
        except Exception:
            pass

    @app.context_processor
    def inject_user_config():
        from flask_login import current_user as _cu
        from app.features.config.config_core import get_user_config, get_all_custom_themes
        config = None
        themes_js = []
        if _cu.is_authenticated:
            try:
                config = get_user_config()
                themes = get_all_custom_themes(admin_view=_cu.is_admin())
                themes_js = [{'css_key': t.css_key, 'is_dark': t.is_dark, 'name': t.name} for t in themes if not t.is_builtin]
            except Exception:
                pass
        try:
            from app.features.rule_tester.sample_test_core import can_use_editor, can_use_tests
            tests_allowed = can_use_tests(_cu)       # setting editor.test_access: editor Test button, Samples tab
            editor_allowed = can_use_editor(_cu)     # setting editor.access: YARA editor tabs
            sigma_editor_allowed = can_use_editor(_cu, 'sigma')   # setting editor.sigma_access: Sigma editor tab
        except Exception:
            tests_allowed = editor_allowed = sigma_editor_allowed = False
        return {
            'user_config': config,
            'custom_themes_for_js': themes_js,
            'is_admin': _cu.is_authenticated and _cu.is_admin(),
            'can_use_tests': tests_allowed,
            'can_use_editor': editor_allowed,
            'can_use_sigma_editor': sigma_editor_allowed,
        }

    @app.context_processor
    def inject_nav_state():
        # Navbar counters + unread bell + active jobs, rendered in the page (app/core/utils/nav_state.py)
        from flask_login import current_user as _cu
        from app.core.utils.nav_state import nav_state
        try:
            return {'nav_state': nav_state(_cu)}
        except Exception:
            return {'nav_state': {}}

    @app.context_processor
    def inject_globals():
        from flask import current_app
        from app.core.db_class.ai import AIAgentConfig
        from app.core.db_class.connector import InstanceConfig
        chatbot_enabled = True
        try:
            cfg = AIAgentConfig.query.filter_by(agent_key='chatbot').first()
            if cfg is not None:
                chatbot_enabled = cfg.enabled
        except Exception:
            pass  # table may not exist yet (fresh install before migrations run)
        mascot_enabled = True
        instance_cfg = None
        try:
            instance_cfg = InstanceConfig.query.first()
            if instance_cfg is not None:
                mascot_enabled = instance_cfg.mascot_enabled
        except Exception:
            pass  # table may not exist yet (fresh install before migrations run)
        from app.core.utils.mail_status import is_email_available
        badge_check_pending = False
        try:
            from flask_login import current_user
            if current_user.is_authenticated:
                from app.core.db_class.gamification import BADGE_CHECK_KEY
                badge_check_pending = bool(cache.get(BADGE_CHECK_KEY.format(current_user.id)))
        except Exception:
            pass
        return {
            'badge_check_pending': badge_check_pending,
            'app_version': current_app.config.get('APP_VERSION', 'unknown'),
            'is_official': _is_official(),
            'chatbot_enabled': chatbot_enabled,
            'mascot_enabled': mascot_enabled,
            'email_available': is_email_available(instance_cfg),
        }

    def admin_jobs_running_count():
        """Count of pending/running background jobs — used for the Jobs badge
        on the admin nav panel (macros/admin_nav.html), available to every
        template regardless of import context."""
        from flask_login import current_user as _cu
        if not (_cu.is_authenticated and _cu.is_admin()):
            return 0
        try:
            from app.core.db_class.job import BackgroundJob
            return BackgroundJob.query.filter(
                BackgroundJob.status.in_(('pending', 'running'))
            ).count()
        except Exception:
            return 0

    app.jinja_env.globals['admin_jobs_running_count'] = admin_jobs_running_count

    def git_provider_icon(url, provider=None):
        from app.features.rule.rule_format.utils_format.git_provider import PROVIDER_ICONS, detect_provider
        return PROVIDER_ICONS.get(provider or detect_provider(url or ''), PROVIDER_ICONS['generic'])
    app.jinja_env.globals['git_provider_icon'] = git_provider_icon

    def ai_pending_requests(target_type=None):
        """Pending AI analysis requests (users asking for a rule / bundle
        analysis) — the badges of the AI menus, for admins and AI managers
        only. `target_type` 'rule' / 'bundle', or None for both. Counted
        once per request."""
        from flask import g
        from flask_login import current_user as _cu
        if not (_cu.is_authenticated and (_cu.is_admin() or _cu.has_permission('ai.manage'))):
            return 0
        if not hasattr(g, '_ai_pending_requests'):
            try:
                from app.core.db_class.ai import AIAnalysisRequest
                rows = (db.session.query(AIAnalysisRequest.target_type, db.func.count(AIAnalysisRequest.id))
                        .filter(AIAnalysisRequest.status == 'pending')
                        .group_by(AIAnalysisRequest.target_type).all())
                g._ai_pending_requests = dict(rows)
            except Exception:
                g._ai_pending_requests = {}
        counts = g._ai_pending_requests
        return counts.get(target_type, 0) if target_type else sum(counts.values())

    app.jinja_env.globals['ai_pending_requests'] = ai_pending_requests

    def can_suggest_tags():
        """Tag Suggestions card on the rule / bundle edit pages — admins, AI
        Operators and AI Managers, agent enabled (tag_suggest_core.can_use)."""
        from flask_login import current_user as _cu
        from app.features.ai.tag_suggest_core import can_use
        return can_use(_cu)

    app.jinja_env.globals['can_suggest_tags'] = can_suggest_tags

    def sign_up_open():
        """Local sign-up open (setting accounts.sign_up, else SIGN_UP_ENABLED): the sign-in page's \"Create one\" link."""
        from app.core.utils.moved_settings import sign_up_open as _open
        return _open()

    app.jinja_env.globals['sign_up_open'] = sign_up_open

    def pending_update_info():
        """Admin-only: {version, url} of a newer GitHub release than this
        instance's local `version` file, or None — used by base.html to show
        the update banner. Backed by the cache _start_update_checker() keeps
        in app.config['LATEST_RELEASE'], never a live network call from a
        request (that cache is refreshed on its own background thread)."""
        from flask_login import current_user as _cu
        if not (_cu.is_authenticated and _cu.is_admin()):
            return None
        try:
            info = cache.get(UPDATE_CACHE_KEY) or app.config.get('LATEST_RELEASE')
            if not info or not info.get('update_available'):
                return None
            # closed by this admin since the instance started: hidden until the next restart
            if cache.get(update_dismiss_key(_cu.id, info.get('version'))):
                return None
        except Exception:
            return None
        return info

    app.jinja_env.globals['pending_update_info'] = pending_update_info

    @app.errorhandler(403)
    def forbidden(e):
        # API consumers and fetch() calls get JSON; browsers get the page
        if request.path.startswith('/api/') or request.accept_mimetypes.best == 'application/json':
            return jsonify({"error": "Forbidden."}), 403
        return render_template('access_denied.html'), 403

    from flask_wtf.csrf import CSRFError

    @app.errorhandler(CSRFError)
    def csrf_error(e):
        # A fetch() call (it sends the token in a header, or JSON) gets JSON it
        # can show — not an HTML error page its response.json() chokes on.
        if (request.headers.get('X-CSRFToken') is not None or request.is_json
                or request.accept_mimetypes.best == 'application/json' or request.path.startswith('/api/')):
            return jsonify({'success': False, 'toast_class': 'danger-subtle',
                            'message': f'{e.description} Reload the page and try again.'}), 400
        return e

    @app.errorhandler(404)
    def page_not_found(e):
        if request.path.startswith('/api/') or request.accept_mimetypes.best == 'application/json':
            return jsonify({"error": "Not found."}), 404
        return render_template('404.html'), 404

    @app.errorhandler(500)
    def internal_error_page(e):
        """Unexpected error: a proper page (or JSON for fetch / API) with a short reference that
        is also in the server log, instead of Werkzeug's bare 'Internal Server Error'."""
        import uuid as _uuid
        ref = _uuid.uuid4().hex[:10]
        original = getattr(e, 'original_exception', None) or e
        app.logger.error('500 [ref %s] %s %s: %r', ref, request.method, request.path, original,
                         exc_info=original if isinstance(original, BaseException) else None)
        try:
            db.session.rollback()          # a failed transaction would break the page too
        except Exception:
            pass
        if request.path.startswith('/api/') or request.accept_mimetypes.best == 'application/json' \
                or request.headers.get('X-CSRFToken') is not None or request.is_json:
            return jsonify({'success': False, 'error': 'Internal server error.', 'reference': ref,
                            'message': f'Something went wrong on the server (reference {ref}).',
                            'toast_class': 'danger-subtle'}), 500
        try:
            return render_template('500.html', error_ref=ref), 500
        except Exception:
            # base.html itself failed (database down, broken setting…): the self-contained page
            try:
                return render_template('500_static.html', error_ref=ref), 500
            except Exception:
                return f'Something went wrong (reference {ref}).', 500, {'Content-Type': 'text/plain; charset=utf-8'}

    _init_instance_config(app)
    from app.core.utils.moved_settings import seed_moved_settings
    seed_moved_settings(app)   # switches moved from Server to Configuration: keep the value in use
    if start_worker:
        _start_telemetry(app)
        _start_update_checker(app)
        _start_alert_sweeper(app)
        from app.features.rule.rule_from_github.sync_schedule.scheduler_engine import start_scheduler
        start_scheduler(app)
        from app.features.admin.task_scheduler.scheduler_engine import start_scheduler as start_task_scheduler
        start_task_scheduler(app)

    return app


def _init_instance_config(app):
    """Create or refresh the single InstanceConfig row on every boot.

    cfg.uuid is the stable registry UUID — uuid5(NAMESPACE_URL, reported_url).
    It matches the UUID sent in telemetry pings and shown in RegisteredInstance.
    """
    import uuid as _uuid_mod
    import datetime
    from app.core.db_class.connector import InstanceConfig
    with app.app_context():
        try:
            cfg = InstanceConfig.query.first()
            reported_url = (
                app.config.get('INSTANCE_PUBLIC_URL') or
                f"http://{app.config.get('FLASK_URL', '127.0.0.1')}"
                f":{app.config.get('FLASK_PORT', 7009)}"
            )
            stable_uuid = str(_uuid_mod.uuid5(_uuid_mod.NAMESPACE_URL, reported_url))
            if not cfg:
                cfg = InstanceConfig(
                    uuid              = stable_uuid,
                    telemetry_enabled = True,
                    public_url        = app.config.get('INSTANCE_PUBLIC_URL'),
                )
                db.session.add(cfg)
                db.session.flush()
            else:
                cfg.uuid       = stable_uuid
                cfg.public_url = app.config.get('INSTANCE_PUBLIC_URL') or cfg.public_url
            cfg.version         = app.config.get('APP_VERSION', 'unknown')
            cfg.last_started_at = datetime.datetime.utcnow()
            db.session.commit()
        except Exception:
            pass


def _start_telemetry(app):
    """Daemon thread: ping rulezet.org every 24 h so the community can see this instance."""
    import threading
    import time
    import uuid as _uuid_mod
    import requests as _req
    from app.core.db_class.bundle import Bundle
    from app.core.db_class.connector import InstanceConfig
    from app.core.db_class.rule import Rule

    PING_URL      = os.environ.get('TELEMETRY_URL', 'https://rulezet.org/api/instance/register')
    STARTUP_DELAY = int(os.environ.get('TELEMETRY_STARTUP_DELAY', 90))
    INTERVAL      = int(os.environ.get('TELEMETRY_INTERVAL',      86400))

    def _read_version():
        try:
            vp = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'version')
            with open(vp) as _f:
                return _f.read().strip()
        except OSError:
            return app.config.get('APP_VERSION', 'unknown')

    def _loop():
        time.sleep(STARTUP_DELAY)
        while True:
            try:
                with app.app_context():
                    cfg = InstanceConfig.query.first()
                    from app.core.utils.moved_settings import telemetry_on
                    if cfg and telemetry_on(cfg.telemetry_enabled):
                        reported_url = cfg.public_url or (
                            f"http://{app.config.get('FLASK_URL', '127.0.0.1')}"
                            f":{app.config.get('FLASK_PORT', 7009)}"
                        )
                        # Always recompute from URL — never trust in-memory cfg.uuid
                        # which may be stale if the code was updated without restarting.
                        ping_uuid = str(_uuid_mod.uuid5(_uuid_mod.NAMESPACE_URL, reported_url))
                        # Re-read version file each ping so version updates without restart
                        current_version = _read_version()
                        app.config['APP_VERSION'] = current_version
                        _req.post(PING_URL, json={
                            'uuid':          ping_uuid,
                            'url':           reported_url,
                            'version':       current_version,
                            'rules_count':   Rule.query.filter_by(is_deleted=False).count(),
                            'bundles_count': Bundle.query.count(),
                        }, timeout=8)
            except Exception:
                pass
            time.sleep(INTERVAL)

    t = threading.Thread(target=_loop, daemon=True, name='rulezet-telemetry')
    t.start()


def _start_alert_sweeper(app):
    """Daemon thread: evaluate every active alert against what changed since
    the previous pass and send due alert emails (app/features/alert/
    alert_core.py::run_sweep), then the due "messages by email" (messages_core.send_due_emails). Lives in the worker process with the other
    loops; a failed pass is logged and simply retried next interval."""
    import threading
    import time

    STARTUP_DELAY = int(os.environ.get('ALERT_SWEEP_STARTUP_DELAY', 60))
    INTERVAL      = int(app.config.get('ALERT_SWEEP_INTERVAL', 300))

    def _loop():
        time.sleep(STARTUP_DELAY)
        while True:
            try:
                with app.app_context():
                    from app.features.alert.alert_core import run_sweep
                    summary = run_sweep()
                    if summary['matches'] or summary['emails_sent']:
                        print(f"[alerts] {summary['matches']} match(es) for {summary['alerts_triggered']} "
                              f"alert(s), {summary['emails_sent']} email(s) sent", flush=True)
                    # Messages by email (features/messages/messages_core.py), same pass
                    from app.features.messages.messages_core import send_due_emails as send_message_emails
                    n = send_message_emails()
                    if n:
                        print(f"[messages] {n} email(s) sent", flush=True)
            except Exception as e:
                try:
                    with app.app_context():
                        db.session.rollback()
                except Exception:
                    pass
                print(f"[alerts] sweep failed: {e}", flush=True)
            time.sleep(INTERVAL)

    t = threading.Thread(target=_loop, daemon=True, name='rulezet-alert-sweeper')
    t.start()


def _read_local_version():
    try:
        vp = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'version')
        with open(vp) as f:
            return f.read().strip()
    except OSError:
        return 'unknown'


UPDATE_CACHE_KEY = 'rulezet_latest_release'
BOOT_CACHE_KEY = 'rulezet_instance_boot'


def update_dismiss_key(user_id, version):
    """Cache key of "this admin closed the new-version banner" — tied to the instance's start
    (BOOT_CACHE_KEY), so the banner shows again after a restart."""
    return f"update_dismissed:{cache.get(BOOT_CACHE_KEY) or '-'}:{version}:{user_id}"


def _version_tuple(v):
    import re as _re
    return tuple(int(x) for x in _re.findall(r'\d+', v or '')[:4])


def _start_update_checker(app):
    """Daemon thread (worker.py process): on start, then every 24 h, compare this instance's
    `version` file with the latest Rulezet release on GitHub. A newer one is shared with the web
    process through the cache (UPDATE_CACHE_KEY: the admins' banner, see pending_update_info),
    announced once in the terminal and once in every admin's notifications. Best-effort: any
    failure just means no notice. Also stamps this start (BOOT_CACHE_KEY): a banner an admin
    closed comes back after the instance restarts."""
    import threading
    import time
    import uuid as _uuid
    import requests as _req

    CHECK_URL     = os.environ.get('UPDATE_CHECK_URL', 'https://api.github.com/repos/rulezet/rulezet-core/releases/latest')
    STARTUP_DELAY = int(os.environ.get('UPDATE_CHECK_STARTUP_DELAY', 15))
    INTERVAL      = int(os.environ.get('UPDATE_CHECK_INTERVAL',      86400))

    YELLOW, GREEN, RESET = "\033[93m", "\033[92m", "\033[0m"

    try:
        cache.set(BOOT_CACHE_KEY, _uuid.uuid4().hex, timeout=0)
        cache.delete(UPDATE_CACHE_KEY)
    except Exception:
        pass

    def _loop():
        time.sleep(STARTUP_DELAY)
        announced = None
        while True:
            try:
                local_version = (app.config.get('APP_VERSION') or _read_local_version()).lstrip('v')
                resp = _req.get(CHECK_URL, timeout=8, headers={'Accept': 'application/vnd.github+json'})
                if resp.ok:
                    data = resp.json()
                    latest_version = (data.get('tag_name') or '').lstrip('v')
                    # only a NEWER release: a development checkout ahead of the last release is not told to "update"
                    update_available = (bool(latest_version)
                                        and _version_tuple(latest_version) > _version_tuple(local_version))
                    info = {
                        'version': latest_version,
                        'local_version': local_version,
                        'url': data.get('html_url') or 'https://github.com/rulezet/rulezet-core/releases/latest',
                        'update_available': update_available,
                    }
                    app.config['LATEST_RELEASE'] = info
                    cache.set(UPDATE_CACHE_KEY, info, timeout=INTERVAL * 2)
                    # channels with the "Rulezet releases" automation: every release, whether this instance is
                    # behind or not — posted once per version and channel (feeds_core.on_rulezet_release)
                    if latest_version:
                        with app.app_context():
                            from app.features.messages.feeds_core import on_rulezet_release
                            on_rulezet_release(latest_version, info['url'])
                    # announced once per version (not on every 24 h check)
                    if update_available and announced != latest_version:
                        announced = latest_version
                        print(f"{YELLOW}[update] NEW VERSION: Rulezet v{latest_version} is available "
                              f"(this instance runs v{local_version}) — {info['url']}{RESET}", flush=True)
                        print(f"{GREEN}[update] Run: python3 manage.py update  (or start-prod on a server){RESET}",
                              flush=True)
                        with app.app_context():
                            from app.features.notification.notification_core import notify_admins_new_version
                            notify_admins_new_version(latest_version, local_version, info['url'])
            except Exception:
                pass
            time.sleep(INTERVAL)

    t = threading.Thread(target=_loop, daemon=True, name='rulezet-update-checker')
    t.start()
    
    


def _is_official():
    """Served at rulezet.org? (app/core/utils/official_instance.py)"""
    from app.core.utils.official_instance import is_official_instance
    return is_official_instance()
