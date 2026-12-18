from __future__ import annotations

from pathlib import Path
from typing import Optional
import logfire

from jinja2 import Environment, FileSystemLoader, select_autoescape, TemplateNotFound

from .models import DigestEmailData
from .email_theme import THEME
from .config import settings

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates" / "email"

_env: Optional[Environment] = None


def _get_env() -> Environment:
    global _env
    if _env is None:
        _env = Environment(
            loader=FileSystemLoader(str(TEMPLATES_DIR)),
            autoescape=select_autoescape(enabled_extensions=("html", "jinja")),
            trim_blocks=True,
            lstrip_blocks=True,
        )
        _env.globals["theme"] = THEME
        logfire.info(f"Initialized Jinja2 environment with templates from: {TEMPLATES_DIR}")
    _env.globals["feedback_cta_url"] = (
        settings.feedback_form_url if settings.feedback_cta_enabled else None
    )
    return _env


def _inline_css_if_enabled(html: str) -> str:
    if not getattr(settings, "inline_email_css", False):
        return html

    try:
        from premailer import transform  # type: ignore

        return transform(html)
    except Exception as e:
        logfire.warn(f"CSS inlining failed, returning non-inlined HTML: {e}")
        return html


def render_digest_html(digest: DigestEmailData) -> str:
    try:
        env = _get_env()
        template = env.get_template("digest.html.jinja")

        digest_dict = digest.model_dump()

        html = template.render(**digest_dict)
        html = _inline_css_if_enabled(html)

        logfire.info(
            "Rendered digest HTML",
            template="digest.html.jinja",
            html_length=len(html),
            article_count=len(digest.directly_relevant) + len(digest.expand_knowledge) + len(digest.quick_scan),
            highlight_count=len(digest.highlights),
        )

        return html

    except TemplateNotFound as e:
        logfire.error(f"Template not found: {e}")
        raise
    except Exception as e:
        logfire.error(f"Failed to render digest HTML: {e}")
        raise


def render_digest_html_safe(digest: DigestEmailData, fallback_html: str = "") -> str:
    try:
        return render_digest_html(digest)
    except Exception as e:
        logfire.error(f"Safe render failed, using fallback: {e}")
        return fallback_html


def get_template_path() -> Path:
    return TEMPLATES_DIR
