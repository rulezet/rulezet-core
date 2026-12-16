import io
import functools
import os
import secrets
import hashlib
from werkzeug.utils import secure_filename


import datetime , random
from datetime import timezone, timedelta
from typing import  Tuple
from flask_login import current_user
from sqlalchemy import func, or_
from flask_mail import Message
from app import mail

from ... import db
from app.core.db_class.attack import RuleAttackAssociation
from app.core.db_class.bundle import Bundle, BundleVote
from app.core.db_class.connector import Connector
from app.core.db_class.gamification import Gamification, UserBadge
from app.core.db_class.job import BackgroundJob
from app.core.db_class.rule import RequestOwnerRule, Rule, RuleFavoriteUser, RuleUpdateHistory, RuleVote
from app.core.db_class.rule_proposal import RuleEditProposal
from app.core.db_class.rule_tester import RuleTest
from app.core.db_class.tag import Tag
from app.core.db_class.user import CustomTheme, User, UserConfig
from .badges import BADGES
from ...core.utils.utils import as_db_id, generate_api_key
from ..rule import rule_core as RuleModel
import uuid
from app.core.utils.app_settings import setting


AVATAR_UPLOAD_FOLDER = os.path.join("app", "static", "uploads", "avatars")
ALLOWED_AVATAR_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp"}

# ── Built avatars (Rulezy pose or Font Awesome icon) ───────────────────
# Instead of uploading a picture, a user can build one on /account/edit: a
# Rulezy pose (static/images/rulezy/<pose>.png) or a Font Awesome icon, on a
# background, with an optional coloured outline. The result is rendered once
# into a PNG in AVATAR_UPLOAD_FOLDER, so it is stored and shown exactly like
# an uploaded avatar everywhere. Every choice is whitelisted here.
RULEZY_IMAGE_FOLDER = os.path.join("app", "static", "images", "rulezy")
FONTAWESOME_DIR = os.path.join("app", "static", "fontawesome-7.3.1")   # the bundled Font Awesome (base.html)
AVATAR_BACKGROUNDS = setting('account.avatar_backgrounds')  # app/config/account.avatar_backgrounds.json
AVATAR_BORDERS = setting('account.avatar_borders')  # app/config/account.avatar_borders.json
AVATAR_ICONS = setting('account.avatar_icons')  # app/config/account.avatar_icons.json


def get_rulezy_poses() -> list:
    """Pose names available for Rulezy avatars (file stems in RULEZY_IMAGE_FOLDER)."""
    try:
        return sorted(f[:-4] for f in os.listdir(RULEZY_IMAGE_FOLDER) if f.lower().endswith(".png"))
    except OSError:
        return []


@functools.lru_cache(maxsize=1)
def _fontawesome_codepoints() -> dict:
    """icon name -> character, read from Font Awesome's own CSS."""
    import re
    try:
        with open(os.path.join(FONTAWESOME_DIR, "css", "fontawesome.css"), encoding="utf-8") as fp:
            css = fp.read()
    except OSError:
        return {}
    # FA 7: `.fa-user { --fa: "\f007"; }` — FA 6: `.fa-user::before { content: "\f007"; }`; a rule may list aliases
    out = {}
    for selectors, code in re.findall(r'([^{}]+)\{\s*(?:--fa|content):\s*"\\([0-9a-f]+)"', css):
        for name in re.findall(r'\.fa-([a-z0-9-]+)', selectors):
            out.setdefault(name, chr(int(code, 16)))
    return out


def get_avatar_icons() -> list:
    """The offered icons that the bundled Font Awesome actually has."""
    known = _fontawesome_codepoints()
    return [name for name in AVATAR_ICONS if name in known]


def _hex_rgb(color: str) -> tuple:
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


@functools.lru_cache(maxsize=512)
def render_built_avatar(kind: str, choice: str, background: str, border: str = "none", size: int = 256):
    """PNG bytes of a built avatar — kind "rulezy" (choice = pose) or "icon"
    (choice = Font Awesome icon name) — on a gradient `background`, with an
    optional `border` ring. None for anything not offered. Cached: the
    choices are a small finite set."""
    from PIL import Image, ImageDraw, ImageFont
    if background not in AVATAR_BACKGROUNDS or border not in AVATAR_BORDERS:
        return None
    if kind == "rulezy" and choice not in get_rulezy_poses():
        return None
    if kind == "icon" and choice not in get_avatar_icons():
        return None
    if kind not in ("rulezy", "icon"):
        return None

    _, top, bottom = AVATAR_BACKGROUNDS[background]
    (r1, g1, b1), (r2, g2, b2) = _hex_rgb(top), _hex_rgb(bottom)
    canvas = Image.new("RGBA", (size, size))
    for y in range(size):
        t = y / (size - 1)
        canvas.paste((round(r1 + (r2 - r1) * t), round(g1 + (g2 - g1) * t), round(b1 + (b2 - b1) * t), 255),
                     (0, y, size, y + 1))

    if kind == "rulezy":
        mascot = Image.open(os.path.join(RULEZY_IMAGE_FOLDER, f"{choice}.png")).convert("RGBA")
        box = mascot.getchannel("A").getbbox()
        if box:
            mascot = mascot.crop(box)
        # ~78% of the avatar, up or down (the sources are ~190 px: sharp at 256).
        scale = (size * 0.78) / max(mascot.width, mascot.height)
        mascot = mascot.resize((max(1, round(mascot.width * scale)), max(1, round(mascot.height * scale))), Image.LANCZOS)
        canvas.alpha_composite(mascot, ((size - mascot.width) // 2, size - mascot.height - int(size * 0.06)))
    else:
        glyph = _fontawesome_codepoints()[choice]
        fonts = os.path.join(FONTAWESOME_DIR, "webfonts")
        font_file = next((os.path.join(fonts, f) for f in ("fa-solid-900.ttf", "fa-solid-900.woff2")
                          if os.path.exists(os.path.join(fonts, f))), None)
        font = ImageFont.truetype(font_file, int(size * 0.46))
        colour = (30, 41, 59, 255) if background in ("white", "sky", "gold") else (255, 255, 255, 255)
        layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        left, top_, right, bottom_ = draw.textbbox((0, 0), glyph, font=font)
        draw.text(((size - (right - left)) / 2 - left, (size - (bottom_ - top_)) / 2 - top_), glyph, font=font, fill=colour)
        canvas.alpha_composite(layer)

    ring = AVATAR_BORDERS[border][1]
    if ring:
        # Drawn on the inscribed circle: avatars are shown cropped round.
        width = max(2, round(size * 0.055))
        ImageDraw.Draw(canvas).ellipse((width / 2, width / 2, size - 1 - width / 2, size - 1 - width / 2),
                                       outline=_hex_rgb(ring) + (255,), width=width)

    out = io.BytesIO()
    canvas.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


def generate_built_avatar(kind: str, choice: str, background: str, border: str = "none"):
    """Save a built avatar into AVATAR_UPLOAD_FOLDER and return its filename
    (None if any choice isn't one of those offered)."""
    data = render_built_avatar(kind, choice, background, border)
    if data is None:
        return None
    os.makedirs(AVATAR_UPLOAD_FOLDER, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.png"
    with open(os.path.join(AVATAR_UPLOAD_FOLDER, filename), "wb") as fp:
        fp.write(data)
    return filename
MAX_AVATAR_SIZE_MB = 2


#####################
#   User actions    #
#####################

# CRUD

TIME_EMAIL_EXPIRATION = timedelta(minutes=30)
TIME_RESET_EXPIRATION = timedelta(hours=1)

# Create

def add_user_core(form_dict) -> tuple:
    """Add a user to the DB with email verification logic."""
    api_key = form_dict.get("key")
    if not api_key:
        api_key = generate_api_key()
 
    code = str(random.randint(100000, 999999))
    from datetime import timezone, timedelta, datetime as dt
    now = dt.now(timezone.utc).replace(tzinfo=None)
    expires = now + TIME_EMAIL_EXPIRATION
 
    user = User(
        first_name=form_dict["first_name"],
        last_name=form_dict["last_name"],
        email=form_dict["email"],
        password=form_dict["password"],
        api_key=api_key,
        verification_code=code,
        verification_expiration=expires,
        is_verified=False,
        auth_provider="local",
        created_at=now,          # set on registration
    )
 
    db.session.add(user)
    db.session.commit()

    try:
        from ..config.config_core import create_default_config_core
        create_default_config_core(user.id)
    except Exception:
        pass

    success, message = send_verify_email(user, code)
    if not success:
        return message, False
 
    return user, True


ACCOUNT_TEXT_FIELDS_MAX = {"first_name": 64, "last_name": 64, "email": 64}


def account_fields_error(data: dict, with_password: bool) -> str | None:
    """What's wrong with the name / email / password sent to the account API,
    or None. Same limits as the web forms (the DB columns are 64 long)."""
    for field, max_length in ACCOUNT_TEXT_FIELDS_MAX.items():
        value = data.get(field)
        if not isinstance(value, str) or not value.strip():
            return f"{field} is required and must be text"
        if len(value) > max_length:
            return f"{field} must be at most {max_length} characters"
    password = data.get("password")
    if (with_password or password is not None) and not isinstance(password, str):
        return "password must be text"
    return None


def resend_verification_code_core(user_id) -> bool:
    """Resend the verification code to the user"""
    user = get_user(user_id)
    if user:
        # An already-verified account has no legitimate reason to receive a
        # new code — allowing it lets an unauthenticated caller manufacture a
        # verification_expiration timestamp for an arbitrary verified user
        # (one that never had one set), which the /verify/<id> route would
        # then delete once that timestamp passed. See the guard added there.
        if user.is_verified:
            return False, "Account is already verified"
        user.verification_code = str(random.randint(100000, 999999))
        user.verification_expiration = datetime.datetime.now(timezone.utc).replace(tzinfo=None) + TIME_EMAIL_EXPIRATION
        db.session.commit()
        
        success , message = send_verify_email(user, user.verification_code)
        if not success:
            return False , message

        return True , "Verification code resent"
    else:
        return False , "User not found"

def send_verify_email(user, code):
   try:
        msg = Message(
            "Your Verification Code",
            sender="noreply@your-app.com",
            recipients=[user.email]
        )

        msg.body = f"Hello {user.first_name}, your verification code is: {code}. It expires in 30 minutes."

        msg.html = f"""
        <div style="font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; max-width: 600px; margin: 0 auto; border: 1px solid #eeeeee; border-radius: 12px; overflow: hidden;">

            <div style="text-align: center; margin: 20px 0;">
                <img src="https://rulezet.org/static/image/logo.png" 
                    alt="Rulezet Logo" 
                    style="display: inline-block; width: 150px; height: auto;">
            </div>
            <div style="background-color: #2c3e50; padding: 30px; text-align: center;">
                <h1 style="color: #ffffff; margin: 0; font-size: 24px; letter-spacing: 1px;">Confirm Your Email </h1>
            </div>
            
            <div style="padding: 40px 30px; line-height: 1.6; color: #333333; background-color: #ffffff;">
                <p style="font-size: 16px;">Hi {user.first_name},</p>
                <p style="font-size: 16px;">Thank you for joining our community! To secure your account, please enter the following verification code on the registration page:</p>
                
                <div style="text-align: center; margin: 40px 0;">
                    <div style="display: inline-block; padding: 20px 40px; font-size: 36px; font-weight: bold; letter-spacing: 8px; color: #3498db; background-color: #f7f9fc; border: 2px solid #3498db; border-radius: 8px;">
                        {code}
                    </div>
                </div>
                
                <p style="font-size: 14px; color: #7f8c8d; text-align: center;">
                    This code is valid for <strong>30 minutes</strong>.<br>
                    If you did not request this code, you can safely ignore this email.
                </p>
            </div>
            
            <div style="background-color: #f8f9fa; padding: 20px; text-align: center; font-size: 12px; color: #bdc3c7; border-top: 1px solid #eeeeee;">
                <p style="margin: 5px 0;">&copy; 2026 Rulezet. All rights reserved.</p>
            </div>
        </div>
        """
        
        mail.send(msg)

        return True , "Email sent successfully"

   except Exception as e:
        return False , str(e)


def request_password_reset_core(email: str) -> bool:
    """Generate a password reset token and email it. Always returns True to prevent enumeration."""
    user = User.query.filter_by(email=email).first()
    if not user or not user.is_verified:
        return True  # silent — prevent email enumeration
    if (user.auth_provider or 'local') != 'local':
        # SSO accounts have no Rulezet password: a reset would create one and
        # let the account log in without the IdP (and keep access after being
        # removed from the IdP groups). Silent, like the cases above.
        return True
    raw_token = secrets.token_urlsafe(32)
    hashed    = hashlib.sha256(raw_token.encode()).hexdigest()
    user.password_reset_token      = hashed
    user.password_reset_expiration = datetime.datetime.now(timezone.utc).replace(tzinfo=None) + TIME_RESET_EXPIRATION
    db.session.commit()
    send_reset_email(user, raw_token)
    return True


def reset_password_core(raw_token: str, new_password: str) -> tuple:
    """Validate reset token and set new password. Returns (success, message)."""
    hashed = hashlib.sha256(raw_token.encode()).hexdigest()
    user = User.query.filter_by(password_reset_token=hashed).first()
    if not user:
        return False, "Invalid or expired link."
    if (user.auth_provider or 'local') != 'local':
        user.password_reset_token      = None
        user.password_reset_expiration = None
        db.session.commit()
        return False, "This account signs in through single sign-on and has no password."
    now = datetime.datetime.now(timezone.utc).replace(tzinfo=None)
    if not user.password_reset_expiration or now > user.password_reset_expiration:
        user.password_reset_token      = None
        user.password_reset_expiration = None
        db.session.commit()
        return False, "This link has expired. Please request a new one."
    user.password              = new_password
    user.password_reset_token  = None
    user.password_reset_expiration = None
    db.session.commit()
    return True, "Password reset successfully."


def send_reset_email(user, raw_token: str) -> tuple:
    from flask import url_for
    try:
        reset_url = url_for('account.reset_password', token=raw_token, _external=True)
        msg = Message(
            "Reset your Rulezet password",
            sender="noreply@rulezet.org",
            recipients=[user.email]
        )
        msg.body = (
            f"Hello {user.first_name},\n\n"
            f"Click the link below to reset your password. It expires in 1 hour.\n\n"
            f"{reset_url}\n\n"
            "If you didn't request this, you can safely ignore this email."
        )
        msg.html = f"""
        <div style="font-family:'Segoe UI',Tahoma,Geneva,Verdana,sans-serif;max-width:600px;margin:0 auto;border:1px solid #eeeeee;border-radius:12px;overflow:hidden;">
            <div style="text-align:center;padding:20px 0 0;">
                <img src="https://rulezet.org/static/image/logo.png" alt="Rulezet" style="width:140px;height:auto;">
            </div>
            <div style="background:#0a58ca;padding:30px;text-align:center;">
                <h1 style="color:#fff;margin:0;font-size:22px;letter-spacing:1px;">Password Reset Request</h1>
            </div>
            <div style="padding:40px 30px;line-height:1.7;color:#333;background:#fff;">
                <p style="font-size:16px;">Hi {user.first_name},</p>
                <p style="font-size:15px;">We received a request to reset your password. Click the button below — the link expires in <strong>1 hour</strong>.</p>
                <div style="text-align:center;margin:36px 0;">
                    <a href="{reset_url}" style="display:inline-block;padding:14px 36px;background:linear-gradient(135deg,#0a58ca,#0d6efd);color:#fff;text-decoration:none;border-radius:8px;font-weight:600;font-size:15px;letter-spacing:.3px;">Reset Password</a>
                </div>
                <p style="font-size:13px;color:#888;text-align:center;">If you didn't request this, you can safely ignore this email. Your password won't change.</p>
                <p style="font-size:12px;color:#aaa;word-break:break-all;">Or copy this link: {reset_url}</p>
            </div>
            <div style="background:#f8f9fa;padding:20px;text-align:center;font-size:12px;color:#bdc3c7;border-top:1px solid #eee;">
                <p style="margin:5px 0;">&copy; 2026 Rulezet. All rights reserved.</p>
            </div>
        </div>
        """
        mail.send(msg)
        return True, "Email sent"
    except Exception as e:
        return False, str(e)


def verify_user_core(id) -> bool:
    """Verify the user in the DB"""
    user = get_user(id)
    if user:
        user.is_verified = True
        user.verification_code = None
        user.verification_expiration = None
        db.session.commit()
        return True
    else:
        return False

# Update
def update_last_seen(user_id) -> None:
    """Update the last_seen timestamp for the user."""
    user = get_user(user_id)
    if user:
        user.last_seen = datetime.datetime.utcnow()
        db.session.commit()



def edit_user_core(form_dict, id, avatar_file=None, remove_avatar=False, is_sso=False, built_avatar=None) -> tuple:
    """Edit the user in the DB. Returns (success, pending_email_or_None).
    If the email changed, the new address is NOT applied immediately — caller must
    call request_email_change_core() to send the confirmation link."""
    user = get_user(id)
    if not user:
        return False, None

    user.first_name = form_dict["first_name"]
    user.last_name  = form_dict["last_name"]
    pending_email = None

    # First login of a new instance (the route checked both are given): the email is applied at once
    # — mail is often not set up yet, a confirmation link could never arrive — and the setup ends.
    first_setup = user.must_change_password and not is_sso and bool(form_dict.get("password"))

    # SSO accounts have their identity managed externally; disallow email changes.
    if not is_sso:
        # Detect email change but don't apply it yet
        new_email = form_dict["email"]
        if new_email != user.email and not first_setup:
            pending_email = new_email
        else:
            user.email = new_email

    if form_dict.get("password") and not is_sso:
        user.password = form_dict["password"]
        if first_setup:
            user.must_change_password = False

    # Profile fields: only those sent are changed (the API edit sends none).
    for field in ("username", "bio", "location", "website_url", "github_url", "twitter_url", "mastodon_url"):
        if field in form_dict:
            setattr(user, field, form_dict[field] or None)
    # The other profile links, sent as {"social_links": {"linkedin": url, …}} (API) — checked like the form;
    # an invalid one is left unchanged
    if isinstance(form_dict.get("social_links"), dict):
        from app.features.account.social_links_core import clean_links, save_links
        cleaned, _errors = clean_links({k: v for k, v in form_dict["social_links"].items() if isinstance(v, str)})
        save_links(user, cleaned)

    if remove_avatar and user.profile_picture:
        _delete_avatar_file(user.profile_picture)
        user.profile_picture = None
    elif built_avatar:
        # (kind, choice, background, border) picked in the avatar builder
        filename = generate_built_avatar(*built_avatar)
        if filename:
            if user.profile_picture:
                _delete_avatar_file(user.profile_picture)
            user.profile_picture = filename
    elif avatar_file and avatar_file.filename:
        ext = avatar_file.filename.rsplit(".", 1)[-1].lower()
        if ext in ALLOWED_AVATAR_EXTENSIONS:
            os.makedirs(AVATAR_UPLOAD_FOLDER, exist_ok=True)
            if user.profile_picture:
                _delete_avatar_file(user.profile_picture)
            filename = f"{uuid.uuid4().hex}.{ext}"
            avatar_file.save(os.path.join(AVATAR_UPLOAD_FOLDER, filename))
            user.profile_picture = filename

    db.session.commit()
    return True, pending_email


def regenerate_api_key_core(user_id: int) -> str | None:
    """Replace the user's API key with a freshly generated one.

    Immediately invalidates the old key -- any integration still using it
    starts getting 401s from @api_required until updated with the new one.
    """
    user = get_user(user_id)
    if not user:
        return None
    user.api_key = generate_api_key()
    db.session.commit()
    return user.api_key


def request_email_change_core(user_id: int, new_email: str) -> bool:
    """Store a pending email change and send a confirmation link to the new address."""
    user = get_user(user_id)
    if not user:
        return False
    conflict = User.query.filter(User.email == new_email, User.id != user_id).first()
    if conflict:
        return False
    raw_token = secrets.token_urlsafe(32)
    hashed    = hashlib.sha256(raw_token.encode()).hexdigest()
    user.pending_email          = new_email
    user.email_change_token     = hashed
    user.email_change_expiration = (
        datetime.datetime.now(timezone.utc).replace(tzinfo=None) + TIME_RESET_EXPIRATION
    )
    db.session.commit()
    send_email_change_email(user, new_email, raw_token)
    return True


def confirm_email_change_core(raw_token: str, user_id: int) -> tuple:
    """Validate an email-change token of account `user_id` (the one logged in)
    and apply the new address. Returns (success, message)."""
    hashed = hashlib.sha256(raw_token.encode()).hexdigest()
    user   = User.query.filter_by(email_change_token=hashed).first()
    if not user or user.id != user_id:
        return False, "Invalid or expired link."
    now = datetime.datetime.now(timezone.utc).replace(tzinfo=None)
    if not user.email_change_expiration or now > user.email_change_expiration:
        user.email_change_token      = None
        user.email_change_expiration = None
        user.pending_email           = None
        db.session.commit()
        return False, "This confirmation link has expired. Please update your email again."
    new_email = user.pending_email
    conflict  = User.query.filter(User.email == new_email, User.id != user.id).first()
    if conflict:
        user.email_change_token      = None
        user.email_change_expiration = None
        user.pending_email           = None
        db.session.commit()
        return False, "This email address is already in use by another account."
    user.email               = new_email
    user.pending_email       = None
    user.email_change_token  = None
    user.email_change_expiration = None
    db.session.commit()
    return True, "Email address updated successfully."


def send_email_change_email(user, new_email: str, raw_token: str) -> tuple:
    from flask import url_for
    try:
        confirm_url = url_for('account.confirm_email_change', token=raw_token, _external=True)
        msg = Message(
            "Confirm your new Rulezet email address",
            sender="noreply@rulezet.org",
            recipients=[new_email]
        )
        msg.body = (
            f"Hello {user.first_name},\n\n"
            f"Someone requested to change the email address on your Rulezet account to this address.\n\n"
            f"Click the link below to confirm the change. It expires in 1 hour.\n\n"
            f"{confirm_url}\n\n"
            "If you didn't request this, you can safely ignore this email — "
            "your current email address will not change."
        )
        msg.html = f"""
        <div style="font-family:'Segoe UI',Tahoma,Geneva,Verdana,sans-serif;max-width:600px;margin:0 auto;border:1px solid #eeeeee;border-radius:12px;overflow:hidden;">
            <div style="text-align:center;padding:20px 0 0;">
                <img src="https://rulezet.org/static/image/logo.png" alt="Rulezet" style="width:140px;height:auto;">
            </div>
            <div style="background:#0a58ca;padding:30px;text-align:center;">
                <h1 style="color:#fff;margin:0;font-size:22px;letter-spacing:1px;">Confirm New Email Address</h1>
            </div>
            <div style="padding:40px 30px;line-height:1.7;color:#333;background:#fff;">
                <p style="font-size:16px;">Hi {user.first_name},</p>
                <p style="font-size:15px;">Click the button below to confirm <strong>{new_email}</strong> as your new email address. The link expires in <strong>1 hour</strong>.</p>
                <div style="text-align:center;margin:36px 0;">
                    <a href="{confirm_url}" style="display:inline-block;padding:14px 36px;background:linear-gradient(135deg,#0a58ca,#0d6efd);color:#fff;text-decoration:none;border-radius:8px;font-weight:600;font-size:15px;letter-spacing:.3px;">Confirm Email Change</a>
                </div>
                <p style="font-size:13px;color:#888;text-align:center;">If you didn't request this, ignore this email — your current address remains unchanged.</p>
                <p style="font-size:12px;color:#aaa;word-break:break-all;">Or copy this link: {confirm_url}</p>
            </div>
            <div style="background:#f8f9fa;padding:20px;text-align:center;font-size:12px;color:#bdc3c7;border-top:1px solid #eee;">
                <p style="margin:5px 0;">&copy; 2026 Rulezet. All rights reserved.</p>
            </div>
        </div>
        """
        mail.send(msg)
        return True, "Email sent"
    except Exception as e:
        return False, str(e)
 
 
def _delete_avatar_file(filename: str) -> None:
    """Delete an avatar file from disk if it exists."""
    if not filename:
        return
    path = os.path.join(AVATAR_UPLOAD_FOLDER, filename)
    if os.path.isfile(path):
        os.remove(path)



def connected(user) -> bool:
    """connected an user"""
    if not user.is_connected:
        user.is_connected = True
        db.session.commit()
    return user.is_connected

def disconnected(user) -> bool:
    """disconnected an user"""
    if user.is_connected:
        user.is_connected = False
        db.session.commit()
    return not user.is_connected

def promote_remove_user_admin(user_id , action) -> bool:
    """Promote or remove user to admin right"""
    if current_user.is_admin():
        user = get_user(user_id)
        if not user or user.id == current_user.id:
            return False
        if action == 'remove':
            user.admin = False
            db.session.commit()
            return True
        elif action == 'promote':
            user.admin = True
            db.session.commit()
            return True
        else:
            return False

    else:
        return False


def toggle_user_verified(user_id: int) -> tuple[bool, bool]:
    """Flip a user's is_verified flag. Returns (success, new_verified_value).
    No self-exclusion like promote_remove_user_admin — an admin toggling
    their own verified badge isn't a privilege-escalation risk the way
    self-promoting to admin would be."""
    if not current_user.is_admin():
        return False, False
    user = get_user(user_id)
    if not user:
        return False, False
    user.is_verified = not user.is_verified
    db.session.commit()
    return True, user.is_verified

# Delete

def is_protected_system_user(user) -> bool:
    """True for a system connector's shadow user (e.g. 'Rulezet Official')
    — the account that owns content synced by that connector. Deleting it
    would leave Connector.shadow_user_id pointing at nothing, and
    _get_or_create_shadow_user would then silently mint a brand new shadow
    user on the next sync, orphaning every rule the old one owned."""
    if not user:
        return False
    return Connector.query.filter_by(shadow_user_id=user.id, is_system=True).first() is not None


def delete_user_core(id) -> bool:
    """Delete the user from the DB and clean up their avatar file."""
    user = get_user(id)
    if not user or is_protected_system_user(user):
        return False

    rules = RuleModel.get_rules_of_user_with_id(id)
    RuleModel.give_all_right_to_admin(rules)

    # Resolve FK constraints before deleting the user row.
    # UserConfig has non-nullable user_id → must delete the row.
    UserConfig.query.filter(
        (UserConfig.user_id == id) | (UserConfig.created_by == id)
    ).delete(synchronize_session=False)

    # Tag.created_by and BackgroundJob.created_by are NOT NULL → reassign to admin.
    admin = get_admin_user()
    if admin and admin.id != id:
        Tag.query.filter_by(created_by=id).update(
            {'created_by': admin.id}, synchronize_session=False
        )
        BackgroundJob.query.filter_by(created_by=id).update(
            {'created_by': admin.id}, synchronize_session=False
        )

    # CustomTheme.created_by is nullable → set NULL.
    CustomTheme.query.filter_by(created_by=id).update(
        {'created_by': None}, synchronize_session=False
    )

    # Personal folders (features/collection)
    from app.features.collection.collection_core import purge_user
    purge_user(id)

    # clean up avatar file before DB delete
    if user.profile_picture:
        _delete_avatar_file(user.profile_picture)

    db.session.delete(user)
    db.session.commit()
    return True


# Read

def get_default_user()-> id:
    """Return the default user"""
    return User.query.filter_by(email='default@default.default').first()

def get_admin_user()-> id:
    """Return the default user"""
    return User.query.filter_by(email='admin@admin.admin').first()

def get_user(id) -> id:
    """Return the user, or None — also for an id that can't be one (None,
    text, out of the database's integer range)."""
    user_id = as_db_id(id)
    return db.session.get(User, user_id) if user_id is not None else None


def search_users_lite(query: str, limit: int = 5, exclude_id: int = None) -> list[dict]:
    """Lightweight user lookup for the global nav search and the @mention
    picker — caller must only invoke this for authenticated visitors;
    returns only fields already considered public elsewhere (see
    /account/user_mini/<id>): id, username, avatar. Never email/admin/any
    other field from User.to_json().
    """
    like_pattern = f"%{query}%"
    matches = (
        User.query.filter(or_(
            User.first_name.ilike(like_pattern),
            User.last_name.ilike(like_pattern),
            User.username.ilike(like_pattern),
        ))
        .limit(limit + (1 if exclude_id else 0))
        .all()
    )

    exact_id = as_db_id(query)
    exact = db.session.get(User, exact_id) if exact_id else None

    results = []
    seen_ids = set()
    for user in ([exact] if exact else []) + matches:
        if not user or user.id in seen_ids or user.id == exclude_id:
            continue
        seen_ids.add(user.id)
        results.append({
            "id": user.id,
            "username": user.get_username(),
            "avatar": user.get_avatar_url(),
        })
        if len(results) >= limit:
            break
    return results

def get_user_rules(user_id: int) -> list:
    """Return all the user's rules, trashed ones excluded."""
    return RuleModel._active().filter_by(user_id=user_id).all()

def get_user_votes_summary(user_id: int) -> dict:
    """
    Return the total vote_up and vote_down from all rules and bundles created by the user.
    Uses SQL SUM — never loads full objects into memory.
    """

    r = db.session.query(
        func.coalesce(func.sum(Rule.vote_up), 0),
        func.coalesce(func.sum(Rule.vote_down), 0)
    ).filter(Rule.user_id == user_id, Rule.is_deleted == False).one()

    b = db.session.query(
        func.coalesce(func.sum(Bundle.vote_up), 0),
        func.coalesce(func.sum(Bundle.vote_down), 0)
    ).filter(Bundle.user_id == user_id).one()

    return {
        "total_upvotes":     r[0] + b[0],
        "total_downvotes":   r[1] + b[1],
        "rules_upvotes":     r[0],
        "rules_downvotes":   r[1],
        "bundles_upvotes":   b[0],
        "bundles_downvotes": b[1],
    }
def get_user_rule_formats(user_id: int) -> list:
    """Return the list of unique formats used by the user in their rules."""
    rules = get_user_rules(user_id)
    return list(set(r.format for r in rules if r.format))

def get_user_favorite_rules(user_id: int) -> Tuple[int]:
    """Return list of rule IDs favorited by the user."""
    return [fav.rule_id for fav in RuleFavoriteUser.query.filter_by(user_id=user_id).all()]

def get_user_data_full(user_id: int) -> dict:
    """Compile all user activity metadata into a single dictionary."""
    user = get_user(user_id)
    if not user:
        return None

    rules = get_user_rules(user_id)
    votes = get_user_votes_summary(user_id) 
    formats = get_user_rule_formats(user_id)
    favorites = get_user_favorite_rules(user_id)
    types = RuleModel.get_rule_type_count(user_id)

    return {
        "user": user.to_json(),
        "rule_count": len(rules),
        "total_upvotes": votes["total_upvotes"],      
        "total_downvotes": votes["total_downvotes"],  
        "rules_upvotes": votes["rules_upvotes"],     
        "rules_downvotes": votes["rules_downvotes"],
        "bundles_upvotes": votes["bundles_upvotes"],  
        "bundles_downvotes": votes["bundles_downvotes"],
        "formats_used": formats,
        "favorite_rule_ids": favorites,
        "rule_detail": types.get_json()
    }

def get_users_page_filter(page, search=None, connected=None, admin=None):
    """Get paginated users with optional filters"""
    per_page = 30
    query = User.query  

    if search:
        search_lower = f"%{search.lower()}%"
        query = query.filter(
            or_(
                User.first_name.ilike(search_lower),
                User.last_name.ilike(search_lower),
                User.email.ilike(search_lower)
            )
        )

    if admin is not None:
        if admin.lower() == "true":
            query = query.filter(User.admin.is_(True))
        elif admin.lower() == "false":
            query = query.filter(User.admin.is_(False))

    if connected is not None:
        if connected.lower() == "true":
            query = query.filter(User.is_connected.is_(True))
        elif connected.lower() == "false":
            query = query.filter(User.is_connected.is_(False))

    query = query.order_by(User.id.asc())

    return query.paginate(page=page, per_page=per_page, error_out=False)

def get_username_by_id(user_id) -> str:
    """Return user's firstname """
    user = get_user(user_id)
    return user.first_name 

#####################
#   User Favorite   #
#####################

# CREATE

def add_favorite(user_id: int, rule_id: int) -> RuleFavoriteUser:
    """Adds a rule to the user's favorites"""
    import datetime 
    exists = is_rule_favorited_by_user(user_id=user_id, rule_id=rule_id)
    if not exists:
        favorite = RuleFavoriteUser(user_id=user_id, rule_id=rule_id, created_at=datetime.datetime.now(tz=datetime.timezone.utc))
        db.session.add(favorite)
        db.session.commit()
        try:
            from app.features.rule.rule_quality.quality_score_core import refresh_engagement_boost
            rule = Rule.query.get(rule_id)
            if rule:
                refresh_engagement_boost(rule)
        except Exception:
            pass
        return favorite
    return exists

# READ

def is_rule_favorited_by_user(user_id: int, rule_id: int) -> bool:
    """Checks if a rule is favorited by a user"""
    return RuleFavoriteUser.query.filter_by(user_id=user_id, rule_id=rule_id).first() is not None


# DELETE

def remove_favorite(user_id: int, rule_id: int) -> bool:
    """Delete a favorite if found"""
    favorite = RuleFavoriteUser.query.filter_by(user_id=user_id, rule_id=rule_id).first()
    if favorite:
        db.session.delete(favorite)
        db.session.commit()
        try:
            from app.features.rule.rule_quality.quality_score_core import refresh_engagement_boost
            rule = Rule.query.get(rule_id)
            if rule:
                refresh_engagement_boost(rule)
        except Exception:
            pass
        return True
    return False

#######################
#   Request Section   #
#######################

def create_request(rule_id, source):
    """Create or update an ownership request."""
    if source == "":
        # request for one rule
        rule = RuleModel.get_rule(rule_id)
        existing_request = RequestOwnerRule.query.filter_by(
            user_id=current_user.id,
            title=f"Request for ownership of rule {rule.title} "
        ).first()

        if existing_request:
            existing_request.content = f"{current_user.first_name} {current_user.last_name} wants to become the owner of '{rule.title}'"
            existing_request.status = "pending"
            existing_request.updated_at = datetime.datetime.now(tz=datetime.timezone.utc)
            db.session.commit()
            return existing_request
        
        new_request = RequestOwnerRule(
            user_id_to_send=rule.user_id,
            user_id=current_user.id,
            uuid=str(uuid.uuid4()),
            title=f"Request for ownership of rule {rule.title}",
            content=f"{current_user.first_name} {current_user.last_name} wants to become the owner of '{rule.title}'",
            status="pending",
            created_at=datetime.datetime.now(tz=datetime.timezone.utc),
            updated_at=datetime.datetime.now(tz=datetime.timezone.utc),
            rule_id=rule.id
        )
        db.session.add(new_request)
        db.session.commit()
        return new_request

    else:
        # Request for a source
        rules_for_source = Rule.query.filter_by(source=source).all()
        unique_editors = set(rule.user_id for rule in rules_for_source if rule.user_id)
        created_requests = []

        for editor_id in unique_editors:
            if editor_id == current_user.id:
                continue  

            existing_request = RequestOwnerRule.query.filter_by(
                user_id=current_user.id,
                user_id_to_send=editor_id,
                rule_source=source,
                title=f"Request for ownership of the rule(s) in '{source}' "
            ).first()

            if existing_request:
                existing_request.content = f"{current_user.first_name} {current_user.last_name} wants to become the owner of the rule(s) in '{source}'"
                existing_request.status = "pending"
                existing_request.updated_at = datetime.datetime.now(tz=datetime.timezone.utc)
                db.session.commit()
                created_requests.append(existing_request)
            else:
                new_request = RequestOwnerRule(
                    user_id_to_send=editor_id,
                    user_id=current_user.id,
                    uuid=str(uuid.uuid4()),
                    title=f"Request for ownership of the rule(s) in '{source}' ",
                    content=f"{current_user.first_name} {current_user.last_name} wants to become the owner of the rule(s) in '{source}' ",
                    status="pending",
                    created_at=datetime.datetime.now(tz=datetime.timezone.utc),
                    updated_at=datetime.datetime.now(tz=datetime.timezone.utc),
                    rule_source=source
                )
                db.session.add(new_request)
                created_requests.append(new_request)

        db.session.commit()
        return created_requests

def get_requests_page(page, per_page=20) -> dict:
    """Return all requets by page"""
    return (RequestOwnerRule.query.filter(RequestOwnerRule.status == "pending")
            .order_by(RequestOwnerRule.created_at.desc())
            .paginate(page=page, per_page=per_page, max_per_page=100))

def get_process_requests_page(page, per_page=20) -> dict:
    """Return all process requets by page"""
    return (RequestOwnerRule.query.filter(RequestOwnerRule.status != "pending")
            .order_by(RequestOwnerRule.updated_at.desc())
            .paginate(page=page, per_page=per_page, max_per_page=100))

def update_request_status(request_id, status):
    req = RequestOwnerRule.query.get(request_id)
    if req:
        req.status = status
        db.session.commit()
        return True
    return False

def get_request_by_id(request_id):
    if not request_id:
        return None
    return RequestOwnerRule.query.get(request_id)

def get_all_requests_one_rule_with_rule_id(_rule_id) -> list:
    """Get all the request with rule_id"""
    return RequestOwnerRule.query.filter(RequestOwnerRule.rule_id == _rule_id , RequestOwnerRule.rule_source == None , RequestOwnerRule.status == "pending").all()

def get_all_requests_with_source(_source) -> list:
    """Get all the request with source. None = no source: never "every request about a single rule" (accepting one
    request used to refuse all the others)."""
    if not _source:
        return []
    return RequestOwnerRule.query.filter(RequestOwnerRule.rule_source == _source , RequestOwnerRule.status == "pending").all()

def get_made_requests_page(page, per_page=20) -> dict:
    """Return all requests made by the current user, paginated."""
    return (RequestOwnerRule.query.filter(RequestOwnerRule.user_id == current_user.id)
            .order_by(RequestOwnerRule.created_at.desc())
            .paginate(page=page, per_page=per_page, max_per_page=100))

def get_total_requests_to_check() -> int:
    """Return the total count of pending requests for rules owned by the current user."""
    return RequestOwnerRule.query.filter(
        RequestOwnerRule.status == "pending",
        RequestOwnerRule.user_id_to_send == current_user.id
    ).count()

def get_requests_page_user(page, per_page=20) -> dict:
    """Return all 'pending' requests that are relevant to the current user (received or sent), paginated."""
    return (RequestOwnerRule.query.filter(
        db.or_(RequestOwnerRule.user_id_to_send == current_user.id,
               RequestOwnerRule.user_id == current_user.id),
        RequestOwnerRule.status == "pending"
    ).order_by(RequestOwnerRule.created_at.desc())
      .paginate(page=page, per_page=per_page, max_per_page=100))

def get_process_requests_page_user(page, per_page=20) -> dict:
    """Return all 'process' requests that are relevant to the current user (received or sent), paginated."""
    return (RequestOwnerRule.query.filter(
        db.or_(RequestOwnerRule.user_id_to_send == current_user.id,
               RequestOwnerRule.user_id == current_user.id),
        RequestOwnerRule.status != "pending"
    ).order_by(RequestOwnerRule.updated_at.desc())
      .paginate(page=page, per_page=per_page, max_per_page=100))

def is_the_owner(request_id) -> bool:
    """
    Return True if the current user is the owner of the single rule this
    request concerns.

    Source-scoped (bulk, multi-rule) requests are deliberately NOT
    self-approvable here — `source` is a free-text field any user can set on
    their own rule at creation time, so "is an editor of a rule with this
    source" used to mean "typed the same source string on a throwaway rule",
    letting anyone claim ownership of every rule sharing that source. Bulk
    transfers by source now always require an admin (both call sites already
    `or` this with `current_user.is_admin()` — see app/home.py), matching how
    the Manual Ownership admin tool handles the same kind of bulk transfer.
    """
    request = RequestOwnerRule.query.get(request_id)
    if not request:
        return False

    if request.rule_source is None:
        rule = RuleModel.get_rule(request.rule_id)
        if rule and rule.user_id == current_user.id:
            return True
        return False

    return False

def get_total_requests_to_check_admin() -> int:
    """Return the total count of requests with status 'pending'."""
    return RequestOwnerRule.query.filter_by(status="pending").count()


###################
#   Gamification  #
###################

def get_or_create_gamification_profile(user_id: int) -> Gamification:
    """Retrieves the Gamification profile for a user, or creates one if it doesn't exist."""
    user = get_user(user_id)
    if not user:
        return None
    
    profile = Gamification.query.filter_by(user_id=user_id).first()
    if not profile:
        profile = Gamification(user_id=user_id, uuid=str(uuid.uuid4()))
        db.session.add(profile)
        db.session.commit()
    return profile

def get_gamification_by_id(gamification_id: int) -> Gamification:
    return Gamification.query.get(gamification_id)


def apply_vote_gamification(voter_gamif_id, rule_owner_id, like_delta, dislike_delta):
    """
    Update gamification for voter and rule owner in a single commit.
    like_delta / dislike_delta: -1, 0, or +1
    """
    try:
        voter_gamif = get_gamification_by_id(voter_gamif_id)
        if voter_gamif:
            voter_gamif.rules_liked    = max(0, (voter_gamif.rules_liked    or 0) + like_delta)
            voter_gamif.rules_disliked = max(0, (voter_gamif.rules_disliked or 0) + dislike_delta)

        owner_gamif = Gamification.query.filter_by(user_id=rule_owner_id).first()
        if not owner_gamif:
            owner_gamif = Gamification(user_id=rule_owner_id, uuid=str(uuid.uuid4()))
            db.session.add(owner_gamif)

        total_rules = RuleModel.get_count_rules_by_user_id(rule_owner_id)
        owner_gamif.rules_owned = total_rules

        votes = get_user_votes_summary(rule_owner_id)
        popular_score = max(0, votes['total_upvotes'] - votes['total_downvotes'])
        owner_gamif.rules_popular_score = popular_score

        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        return False

#-----------
#   Like
#-----------

def update_like_gamification(gamification_id, action) -> None:
    """Increment the like section"""
    try:
        if not gamification_id:
            return
        gamification = get_gamification_by_id(gamification_id)
        if action == "add_one_to_like":
            gamification.rules_liked = gamification.rules_liked + 1
        elif action == "remove_one_to_like":
            gamification.rules_liked = gamification.rules_liked - 1
        elif action == "add_one_to_dislike":
            gamification.rules_disliked = gamification.rules_disliked + 1
        elif action == "remove_one_to_dislike":
            gamification.rules_disliked = gamification.rules_disliked - 1
        db.session.commit()
        
        return True
    except Exception as e:
        return False


#-----------
#   Suggest
#-----------

def update_propose_edit_gamification(gamification_id, action) -> None:
    """Increment the suggestion section"""
    try:
        if not gamification_id:
            return
        gamification = get_gamification_by_id(gamification_id)

        if action == "add_one_to_suggested":
            gamification.suggestions_submitted = gamification.suggestions_submitted + 1
        elif action == "add_one_to_accepted":
            gamification.suggestions_accepted = gamification.suggestions_accepted + 1
        elif action == "add_one_to_rejected":
            gamification.suggestions_rejected = gamification.suggestions_rejected + 1
           
        
        db.session.commit()
        
        return True
    except Exception as e:
        return False
    
#--------------
# Rules owned
#--------------
def update_rules_owned_gamification(gamification_id , user_id) -> None:
   """Update the value for the rules owned section"""
   try:
        if not gamification_id:
            return False
        if not user_id:
            return False
        
        # get the total number of rules for the user
        total_rules = RuleModel.get_count_rules_by_user_id(user_id)

        gamification = get_gamification_by_id(gamification_id)
        if not gamification:
            return False

        gamification.rules_owned = total_rules


        db.session.commit()

        # update the total points of rules_popular_score 
        # get the total number of like and dislike (rule/bundle)for the user
        dict = get_user_votes_summary(user_id)
        if not dict:
            
            return False
        total_like = dict['total_upvotes']
        total_dislike = dict['total_downvotes']

        # calcule of the popular score
        popular_score = total_like  - total_dislike 
        
        if popular_score < 0:
            popular_score = 0
        gamification.rules_popular_score = popular_score
       
        db.session.commit()

       
        
        return True
   except Exception as e:
        return False


#-----------------------
#  Contribution streak
#-----------------------

def _record_contribution(gamification: Gamification) -> None:
    """Stamps last_contribution_date = now, and bumps consecutive_days_active
    when the previous contribution was exactly yesterday (resets to 1 on a
    gap of 2+ days or on the very first contribution ever; a repeat
    contribution on the same day leaves the streak unchanged). Call this
    from any function that just incremented a point-earning metric."""
    now = datetime.datetime.now(timezone.utc).replace(tzinfo=None)
    last = gamification.last_contribution_date
    if last:
        gap_days = (now.date() - last.date()).days
        if gap_days == 1:
            gamification.consecutive_days_active = (gamification.consecutive_days_active or 0) + 1
        elif gap_days > 1:
            gamification.consecutive_days_active = 1
        # gap_days == 0 (already contributed today) -> streak unchanged
    else:
        gamification.consecutive_days_active = 1
    gamification.last_contribution_date = now


#-----------------------
#  Bundles owned
#-----------------------

def update_bundles_owned_gamification(gamification_id, user_id) -> bool:
    """Update the value for the bundles-owned section — mirrors
    update_rules_owned_gamification's shape."""
    try:
        if not gamification_id or not user_id:
            return False
        gamification = get_gamification_by_id(gamification_id)
        if not gamification:
            return False

        gamification.bundles_owned = Bundle.query.filter_by(user_id=user_id).count()
        _record_contribution(gamification)
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        return False


#-----------------------
#  Rule tests contributed
#-----------------------

def update_rule_tests_gamification(gamification_id, user_id) -> bool:
    """Counts distinct calendar days the user ran at least one rule test —
    not the raw test count, since a test is cheap/ungated and would
    otherwise be trivial to spam for points."""
    try:
        if not gamification_id or not user_id:
            return False
        gamification = get_gamification_by_id(gamification_id)
        if not gamification:
            return False

        distinct_days = (
            db.session.query(func.count(func.distinct(func.date(RuleTest.created_at))))
            .filter(RuleTest.user_id == user_id)
            .scalar()
        ) or 0
        gamification.rule_tests_contributed = distinct_days
        _record_contribution(gamification)
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        return False


#-----------------------
#  ATT&CK mappings contributed
#-----------------------

def update_attack_mappings_gamification(gamification_id, user_id) -> bool:
    """Only manual mappings count (source='manual') — auto-parsed
    associations aren't a user contribution."""
    try:
        if not gamification_id or not user_id:
            return False
        gamification = get_gamification_by_id(gamification_id)
        if not gamification:
            return False

        gamification.attack_mappings_contributed = (
            RuleAttackAssociation.query
            .filter(RuleAttackAssociation.user_id == user_id, RuleAttackAssociation.source == 'manual')
            .count()
        )
        _record_contribution(gamification)
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        return False


#-----------------------
#  Badges
#-----------------------

def evaluate_badges(gamification: Gamification) -> list:
    """Checks the badge catalog against this profile, persists any newly
    met one as a UserBadge row, and returns just the ones that were new
    this run (empty most of the time) — that's what the caller uses to
    trigger a one-time "you just unlocked X" moment instead of recomputing
    the same badge list fresh on every page load."""
    if not gamification:
        return []

    already = {
        b.badge_key for b in UserBadge.query.filter_by(user_id=gamification.user_id).all()
    }
    newly_unlocked = []
    for badge in BADGES:
        if badge['key'] in already:
            continue
        try:
            if badge['check'](gamification):
                db.session.add(UserBadge(user_id=gamification.user_id, badge_key=badge['key']))
                newly_unlocked.append(badge['key'])
        except Exception:
            continue

    if newly_unlocked:
        db.session.commit()
    return newly_unlocked


_LEADERBOARD_SORT_COLUMNS = {
    'total_points':                 Gamification.total_points,
    'suggestions_accepted':         Gamification.suggestions_accepted,
    'rules_owned':                  Gamification.rules_owned,
    'rules_popular_score':          Gamification.rules_popular_score,
    'last_contribution_date':       Gamification.last_contribution_date,
    'bundles_owned':                Gamification.bundles_owned,
    'rule_tests_contributed':       Gamification.rule_tests_contributed,
    'attack_mappings_contributed':  Gamification.attack_mappings_contributed,
}

_ACTIVE_SINCE_DAYS = {'week': 7, 'month': 30, 'year': 365}


def get_leaderboard_paginated(page: int, per_page: int, sort_by: str = 'total_points',
                               direction: str = 'desc', search: str = None,
                               active_since: str = None) -> dict:
    """Generic paginated/sortable/searchable Gamification leaderboard — the
    single source for the Global Ranking, Quality Masters, and Popularity
    Leaders tables, which just differ by default sort column.

    `rank` is computed with a window function over the FULL sort order
    before any search/date filtering is applied, so a name search never
    shifts what number shows next to a contributor — it only changes which
    rows are visible, never their true position.
    """
    col = _LEADERBOARD_SORT_COLUMNS.get(sort_by, Gamification.total_points)
    order_expr = col.desc() if direction == 'desc' else col.asc()

    # Competition ranking (issue #91): equal scores share a rank and leave a gap — 1, 2, 2, 4.
    # The window orders by the score only (a tie-breaker there would erase the ties); the page
    # itself adds Gamification.id so tied contributors always come in the same order and no one
    # is shown twice or skipped from one page to the next.
    ranked = db.session.query(
        Gamification.id.label('gid'),
        func.rank().over(order_by=order_expr).label('rank'),
    ).subquery()

    query = (
        db.session.query(Gamification, ranked.c.rank)
        .join(User)
        .join(ranked, ranked.c.gid == Gamification.id)
    )

    if search:
        pattern = f"%{search}%"
        query = query.filter(or_(
            User.first_name.ilike(pattern), User.last_name.ilike(pattern), User.username.ilike(pattern),
        ))

    if active_since in _ACTIVE_SINCE_DAYS:
        cutoff = datetime.datetime.utcnow() - timedelta(days=_ACTIVE_SINCE_DAYS[active_since])
        query = query.filter(Gamification.last_contribution_date >= cutoff)

    query = query.order_by(order_expr, Gamification.id.asc())

    pagination = query.paginate(page=page, per_page=per_page, error_out=False)

    leaderboard_data = []
    for stats, rank in pagination.items:
        leaderboard_data.append({
            "user_id": stats.user_id,
            "first_name": stats.user.first_name,
            "last_name": stats.user.last_name,
            "username": stats.user.get_username(),
            "avatar": stats.user.get_avatar_url(),
            "rank": rank,
            "total_points": stats.total_points,
            "suggestions_accepted": stats.suggestions_accepted,
            "rules_owned": stats.rules_owned,
            "rules_popular_score": stats.rules_popular_score,
            "bundles_owned": stats.bundles_owned,
            "rule_tests_contributed": stats.rule_tests_contributed,
            "attack_mappings_contributed": stats.attack_mappings_contributed,
            "last_contribution_date": (
                stats.last_contribution_date.strftime('%Y-%m-%d') if stats.last_contribution_date else None
            ),
        })

    return {
        "leaderboard": leaderboard_data,
        "total_pages": pagination.pages,
        "current_page": pagination.page,
        "total_items": pagination.total,
    }

def get_user_contributions_data(user_id: int) -> dict:
    """
    Retrieves a single user's stats plus their badges. `new_badges` lists
    only badges unlocked by this very call (evaluate_badges persists as it
    goes) — that's what the frontend uses to show a one-time "you just
    unlocked X" moment instead of just re-showing the same badge list.
    """
    stats = Gamification.query.filter_by(user_id=user_id).first()

    if not stats:
        return {"user_stats": None}

    new_badges = evaluate_badges(stats)
    unlocked = UserBadge.query.filter_by(user_id=user_id).all()

    # Secret badges aren't in the public catalog — send the ones this
    # profile has, so they show up (and only them).
    from .badges import badges_catalog_json
    unlocked_keys = {b.badge_key for b in unlocked}
    secret_badges = [b for b in badges_catalog_json(unlocked_keys) if b['secret']]

    return {
        "user_stats": stats.to_json(),
        "badges": [b.to_json() for b in unlocked],
        "new_badges": new_badges,
        "secret_badges": secret_badges,
    }

def recompute_gamification_batch(user_ids: list) -> int:
    """Authoritative resync of every count-based gamification metric for a
    batch of users, using one GROUP BY query per metric across the whole
    batch instead of ~6 unbatched queries PER user (what the old
    update_gamification_profiles()/refreshData() did — looping User.query.all()
    with a handful of single-user queries each is exactly the N+1 shape
    that turned a full recompute into a multi-hour synchronous HTTP
    request as the user base grew). Same reasoning as
    compute_rule_quality_score's build_batch_context.

    Does NOT touch last_contribution_date/consecutive_days_active — those
    reflect real-time activity as it happens (see _record_contribution),
    not a periodic resync; touching them here would wrongly bump/reset
    everyone's streak just because this job ran.

    Also runs evaluate_badges() per user against the resynced numbers —
    still one query per user (checking already-unlocked badges), but that
    alone is far cheaper than the per-user metric queries this replaces.

    Returns the number of profiles touched.
    """
    if not user_ids:
        return 0

    rules_owned = dict(
        db.session.query(Rule.user_id, func.count(Rule.id))
        .filter(Rule.user_id.in_(user_ids), Rule.is_deleted == False)
        .group_by(Rule.user_id).all()
    )
    bundles_owned = dict(
        db.session.query(Bundle.user_id, func.count(Bundle.id))
        .filter(Bundle.user_id.in_(user_ids))
        .group_by(Bundle.user_id).all()
    )
    test_days = dict(
        db.session.query(RuleTest.user_id, func.count(func.distinct(func.date(RuleTest.created_at))))
        .filter(RuleTest.user_id.in_(user_ids))
        .group_by(RuleTest.user_id).all()
    )
    attack_mappings = dict(
        db.session.query(RuleAttackAssociation.user_id, func.count(RuleAttackAssociation.id))
        .filter(RuleAttackAssociation.user_id.in_(user_ids), RuleAttackAssociation.source == 'manual')
        .group_by(RuleAttackAssociation.user_id).all()
    )

    rule_vote_sums = {
        uid: (up, down) for uid, up, down in
        db.session.query(
            Rule.user_id,
            func.coalesce(func.sum(Rule.vote_up), 0),
            func.coalesce(func.sum(Rule.vote_down), 0),
        ).filter(Rule.user_id.in_(user_ids), Rule.is_deleted == False)
        .group_by(Rule.user_id).all()
    }
    bundle_vote_sums = {
        uid: (up, down) for uid, up, down in
        db.session.query(
            Bundle.user_id,
            func.coalesce(func.sum(Bundle.vote_up), 0),
            func.coalesce(func.sum(Bundle.vote_down), 0),
        ).filter(Bundle.user_id.in_(user_ids))
        .group_by(Bundle.user_id).all()
    }

    # rules_liked/rules_disliked = votes this user CAST on others' rules or
    # bundles (see apply_vote_gamification) — not votes received (that's
    # rules_popular_score, from the sums above).
    cast_votes = {}
    for uid, vote_type, cnt in (
        db.session.query(RuleVote.user_id, RuleVote.vote_type, func.count(RuleVote.id))
        .filter(RuleVote.user_id.in_(user_ids)).group_by(RuleVote.user_id, RuleVote.vote_type).all()
    ) + (
        db.session.query(BundleVote.user_id, BundleVote.vote_type, func.count(BundleVote.id))
        .filter(BundleVote.user_id.in_(user_ids)).group_by(BundleVote.user_id, BundleVote.vote_type).all()
    ):
        bucket = cast_votes.setdefault(uid, {'up': 0, 'down': 0})
        bucket[vote_type] = bucket.get(vote_type, 0) + cnt

    proposal_counts = {}
    for uid, status, cnt in (
        db.session.query(RuleEditProposal.user_id, RuleEditProposal.status, func.count(RuleEditProposal.id))
        .filter(RuleEditProposal.user_id.in_(user_ids))
        .group_by(RuleEditProposal.user_id, RuleEditProposal.status).all()
    ):
        proposal_counts.setdefault(uid, {})[status] = cnt

    existing_profiles = {g.user_id: g for g in Gamification.query.filter(Gamification.user_id.in_(user_ids)).all()}

    touched = 0
    for user_id in user_ids:
        profile = existing_profiles.get(user_id)
        if not profile:
            profile = Gamification(user_id=user_id, uuid=str(uuid.uuid4()))
            db.session.add(profile)

        r_up, r_down = rule_vote_sums.get(user_id, (0, 0))
        b_up, b_down = bundle_vote_sums.get(user_id, (0, 0))
        popular_score = (r_up + b_up) - (r_down + b_down)

        votes = cast_votes.get(user_id, {'up': 0, 'down': 0})
        statuses = proposal_counts.get(user_id, {})

        profile.rules_owned = rules_owned.get(user_id, 0)
        profile.bundles_owned = bundles_owned.get(user_id, 0)
        profile.rule_tests_contributed = test_days.get(user_id, 0)
        profile.attack_mappings_contributed = attack_mappings.get(user_id, 0)
        profile.rules_popular_score = max(0, popular_score)
        profile.rules_liked = votes['up']
        profile.rules_disliked = votes['down']
        profile.suggestions_accepted = statuses.get('accepted', 0)
        profile.suggestions_rejected = statuses.get('rejected', 0)
        profile.suggestions_submitted = sum(c for s, c in statuses.items() if s not in ('accepted', 'rejected'))

        touched += 1

    db.session.commit()

    for user_id in user_ids:
        profile = existing_profiles.get(user_id) or Gamification.query.filter_by(user_id=user_id).first()
        if profile:
            evaluate_badges(profile)

    return touched


def get_total_users():
    return User.query.count()

# ── Leaderboard cache ────────────────────────────────────────────────────────
# The rankings only change for good when an admin runs Refresh (job recompute_gamification),
# so their pages are cached until then: every key carries a version the job bumps.
_LEADERBOARD_VERSION_KEY = 'leaderboard_version'


def reset_leaderboard_cache():
    from app import cache
    try:
        cache.set(_LEADERBOARD_VERSION_KEY, (cache.get(_LEADERBOARD_VERSION_KEY) or 0) + 1, timeout=0)
    except Exception:
        pass


def get_leaderboard_cached(**kwargs) -> dict:
    """get_leaderboard_paginated(), cached until the next Refresh (see reset_leaderboard_cache)."""
    from app import cache
    try:
        version = cache.get(_LEADERBOARD_VERSION_KEY) or 0
        key = 'leaderboard:%s:%s' % (version, ':'.join(f'{k}={kwargs[k]}' for k in sorted(kwargs)))
        hit = cache.get(key)
        if hit is not None:
            return hit
    except Exception:
        return get_leaderboard_paginated(**kwargs)
    data = get_leaderboard_paginated(**kwargs)
    try:
        cache.set(key, data, timeout=7 * 24 * 3600)
    except Exception:
        pass
    return data
