import os
from typing import Any, Optional

import logfire

_initialized = False


def _before_send(event: dict, hint: dict) -> Optional[dict]:
    event.pop("user", None)
    event.pop("request", None)
    contexts = event.get("contexts")
    if isinstance(contexts, dict):
        contexts.pop("request", None)
    return event


def init_sentry() -> bool:
    global _initialized
    if _initialized:
        return True

    dsn = os.getenv("SENTRY_DSN")
    if not dsn:
        return False

    try:
        import sentry_sdk
    except ImportError:
        logfire.warn("SENTRY_DSN is set but sentry-sdk is not installed; Sentry disabled")
        return False

    sentry_sdk.init(
        dsn=dsn,
        environment=os.getenv("SENTRY_ENVIRONMENT", "production"),
        traces_sample_rate=0.0,
        send_default_pii=False,
        include_local_variables=False,
        max_request_body_size="never",
        before_send=_before_send,
    )
    _initialized = True
    logfire.info("Sentry initialized")
    return True


def capture_exception(exc: BaseException, **tags: Any) -> None:
    if not _initialized:
        return
    try:
        import sentry_sdk
    except ImportError:
        return

    scope_cm = getattr(sentry_sdk, "new_scope", None) or getattr(sentry_sdk, "push_scope")
    with scope_cm() as scope:
        for key, value in tags.items():
            if value is not None:
                scope.set_tag(key, str(value))
        sentry_sdk.capture_exception(exc)
