"""The anonymous visitor of the current request (public demo only).

None means "no visitor scope": normal deployments, workers and maintenance code see everything.
"""

from __future__ import annotations

from contextvars import ContextVar

current_visitor: ContextVar[str | None] = ContextVar("current_visitor", default=None)
