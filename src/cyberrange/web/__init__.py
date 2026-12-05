"""Serves the unified web application and topology designer (tasks T17, T49; amendments A2, A3).

The web app is a Vue 3 + Vue Flow + Vue Router single-page app in ``frontend/``; ``npm run build``
writes it to ``src/cyberrange/web/static/`` (git-ignored build output). :func:`mount_designer` and
:func:`mount_web` add the read-only routes that serve it at ``/`` while preserving ``/designer``
compatibility, and answer with a clear message when it has not been built. The app talks to the
REST API on its own origin only; nothing here proxies, stores, or issues credentials.
"""

from cyberrange.web.designer import (
    DESIGNER_CSP,
    DESIGNER_PREFIX,
    NOT_BUILT_CODE,
    WEB_CSP,
    default_static_dir,
    designer_built,
    mount_designer,
    mount_web,
    web_built,
)

__all__ = [
    "DESIGNER_CSP",
    "DESIGNER_PREFIX",
    "NOT_BUILT_CODE",
    "WEB_CSP",
    "default_static_dir",
    "designer_built",
    "mount_designer",
    "mount_web",
    "web_built",
]
