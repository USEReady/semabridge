"""Render-refusal exceptions shared by the SQL renderer and its helpers."""

from __future__ import annotations


class SIRRenderError(ValueError):
    """Raised when attempting to render a non-deployable or invalid SIR subtree."""


class SIRWindowRenderError(SIRRenderError):
    """A time-intelligence / analytic window that has no faithful flat-SQL aggregate form.

    Such metrics may still deploy as a native warehouse window measure (see ``sql_ast.windows``).
    """
