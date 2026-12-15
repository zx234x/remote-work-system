"""Explicit member1 PR70 reader consumer; no writer hook or default install.

The immutable task deadline event is independent of recipient/assignment facts.
DeadlineEvent below is only the old review port's projection, not a journal row.
The final generation-aware confirmation/wire contract remains separate.
"""
from datetime import date, datetime
import uuid

from flask import g
from sqlalchemy import select

from ...common import AppError
from ..tasks.deadline_facts import read_own_deadline_fact, read_own_deadline_facts
from .connection import DeadlineEvent, confirmations, guard, storage


def missing_binding():
    raise AppError(503, "DEADLINE_EVENT_BINDING_REQUIRED",
                   "원 사건의 사용자·배정 연결 근거를 확인해 주세요.")


def identifier(value):
    try:
        if type(value) is not str or str(uuid.UUID(value)) != value:
            raise ValueError()
    except (ValueError, AttributeError):
        raise AppError(400, "INVALID_INPUT", "정규 사건 UUID를 확인해 주세요.") from None
    return value


def checked(change, *, task_id):
    """Validate the consumed native PR70 view, never synthesize an event."""
    if change is None:
        missing_binding()
    try:
        valid = (type(change.task_id) is int and change.task_id == task_id
            and type(change.event_order) is int and 1 <= change.event_order <= 9223372036854775807
            and type(change.source_row_version) is int and 1 <= change.source_row_version <= 9223372036854775807
            and type(change.source_action) is str and change.source_action in {"task.created", "task.updated", "task.deadline_extension_approved"}
            and type(change.due_date) is date and change.due_date.year >= 1000
            and (change.before_due_date is None or type(change.before_due_date) is date)
            and type(change.recorded_at) is datetime and change.recorded_at.tzinfo is None
            and type(change.actor_id) is int and 1 <= change.actor_id <= 2147483647)
        identifier(change.event_id)
    except (AttributeError, AppError):
        missing_binding()
    if not valid:
        missing_binding()
    return change


def build_review_journal_callbacks(*, read_current, read_event):
    """Pass member1's exact same-session readers explicitly during app setup.

    No import/copy/registration of the unmerged provider. Callbacks do not create
    baseline/events, commit, perform network IO or grant task/file permission.
    Missing own evidence fails closed. Retained unconfirmed operations still
    need the owner's original actor/assignment/W1 binding contract.
    """
    if not callable(read_current) or not callable(read_event):
        raise ValueError("Explicit owner journal readers required")

    def current(db, fact):
        guard(db)
        # Do not treat caller-supplied DTOs as authorization or current truth.
        verified = read_own_deadline_fact(db, fact.task_id)
        if verified != fact:
            missing_binding()
        change = checked(read_current(db, task_id=fact.task_id), task_id=fact.task_id)
        if change.due_date != fact.due_date or change.source_row_version > fact.row_version:
            missing_binding()
        return DeadlineEvent(change.event_id, fact.task_id, fact.assignment_revision,
                             fact.assignee_id, change.due_date)

    def retained(db, event_id):
        guard(db)
        identifier(event_id)
        storage(db)
        # Non-locking discovery of this actor's OWN confirmation only. Lock the
        # authorized task/assignment first, then provider journal, then confirm.
        # A retained row binds the old generation; current ownership alone cannot.
        row = db.execute(select(confirmations).where(confirmations.c.event_id == event_id,
            confirmations.c.user_id == g.user.id)).mappings().first()
        if row is not None:
            read_own_deadline_fact(db, row.task_id)
            change = checked(read_event(db, event_id=event_id), task_id=row.task_id)
            if change.event_id != event_id or change.due_date != row.due_date:
                missing_binding()
            return DeadlineEvent(change.event_id, row.task_id, row.assignment_revision,
                                 g.user.id, change.due_date)
        # New/current actions may use current own bindings. Never read/expose an
        # arbitrary retained task event before proving the actor's own access.
        for fact in read_own_deadline_facts(db):
            change = checked(read_current(db, task_id=fact.task_id), task_id=fact.task_id)
            if change.event_id == event_id:
                if change.due_date != fact.due_date or change.source_row_version > fact.row_version:
                    missing_binding()
                return DeadlineEvent(change.event_id, fact.task_id, fact.assignment_revision,
                                     fact.assignee_id, change.due_date)
        # Absence from the current own set is NOT proof of globally absent UUID
        # or not_recorded. The retained operation binding is not supplied yet.
        missing_binding()

    return current, retained
