"""Row visibility for the public demo, enforced for every ORM SELECT instead of in each endpoint.

A visitor sees shared rows (owner IS NULL: the built-in samples) and rows they created. New rows get the
current visitor as owner through the column default in `Owned`.
"""

from __future__ import annotations

from sqlalchemy import event, or_
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria

from app.core.visitor import current_visitor
from app.db.models import Owned


@event.listens_for(Session, "do_orm_execute")
def _limit_to_visitor(state: ORMExecuteState) -> None:
    visitor = current_visitor.get()
    if visitor is None or not state.is_select:
        return
    state.statement = state.statement.options(
        *(with_loader_criteria(cls, or_(cls.owner.is_(None), cls.owner == visitor)) for cls in Owned.__subclasses__())
    )
