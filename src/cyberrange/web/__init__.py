"""Serves the built topology designer (task T17; amendment A2).

The designer is a Vue 3 + Vue Flow single-page app in ``frontend/``; ``npm run build`` writes it
to ``src/cyberrange/web/static/`` (git-ignored build output). :func:`mount_designer` adds the
read-only routes that serve it under ``/designer`` and answers with a clear message when it has
not been built. The app talks to the REST API on its own origin only; nothing here proxies,
stores, or issues credentials.
"""

from cyberrange.web.designer import (
    DESIGNER_CSP,
    DESIGNER_PREFIX,
    NOT_BUILT_CODE,
    default_static_dir,
    designer_built,
    mount_designer,
)

__all__ = [
    "DESIGNER_CSP",
    "DESIGNER_PREFIX",
    "NOT_BUILT_CODE",
    "default_static_dir",
    "designer_built",
    "mount_designer",
]
