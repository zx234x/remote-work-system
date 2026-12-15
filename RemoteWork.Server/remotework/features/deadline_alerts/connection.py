"""Executable review proposal, not a finalized endpoint/DTO/event source.

Consumes member2's real current-facts reader and member1's real auth/TX/W1.
Never reconstructs historical events or installs a default/baseline source.
"""
from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
import re

from flask import Blueprint, current_app, g, request
from sqlalchemy import BigInteger, Date, DateTime, Integer, String, column, inspect, select, table

from ...auth import authenticated_transaction, login_required
from ...common import AppError, audit, success
from ...db import get_db
from ...models import iso
from ...write_contract import positive_bigint
from ...write_requests import WriteResult, perform_once
from ..tasks.deadline_facts import read_own_deadline_fact, read_own_deadline_facts

ACTION = "deadline_alert.confirmed"
bp = Blueprint("deadline_review_connection", __name__, url_prefix="/api/v1/deadline-alerts")
# Separate lightweight SQL expression: never enters common Base.metadata/create_all.
confirmations = table("deadline_confirmations_draft",
    column("event_id", String(80)), column("user_id", Integer), column("task_id", BigInteger),
    column("assignment_revision", Integer), column("due_date", Date), column("confirmed_at", DateTime))


@dataclass(frozen=True)
class DeadlineEvent:
    event_id: str
    task_id: int
    assignment_revision: int
    recipient_id: int
    due_date: date


def fail(code="DEADLINE_EVENT_SOURCE_REQUIRED"):
    raise AppError(503, code, "마감 사건·확인 저장 연결의 검토 및 준비 상태를 확인해 주세요.")


def guard(db):
    if not getattr(g, "write_transaction_active", False) or db is not get_db():
        raise RuntimeError("Use the caller's current authenticated_transaction session")


def token(value):
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9:_-]{1,80}", value) is None:
        raise AppError(400, "INVALID_INPUT", "마감 사건 식별자를 확인해 주세요.")
    return value


def event(value):
    if (type(value) is not DeadlineEvent or not isinstance(value.event_id, str)
            or re.fullmatch(r"[A-Za-z0-9:_-]{1,80}", value.event_id) is None
            or type(value.task_id) is not int or not 1 <= value.task_id <= 9223372036854775807
            or type(value.assignment_revision) is not int or not 1 <= value.assignment_revision <= 2147483647
            or type(value.recipient_id) is not int or not 1 <= value.recipient_id <= 2147483647
            or type(value.due_date) is not date or value.due_date.year < 1000):
        fail()
    return value


def now(db):
    guard(db)
    stamp = current_app.extensions["deadline_review_connection"][2](db)
    if type(stamp) is not datetime or stamp.utcoffset() != timezone.utc.utcoffset(stamp):
        fail("DEADLINE_SERVER_TIME_REQUIRED")
    return stamp.replace(tzinfo=None)


def storage(db):
    guard(db)
    i = inspect(db.connection())
    name = confirmations.name
    if db.bind.dialect.name != "mysql" or not i.has_table(name):
        fail("DEADLINE_CONFIRMATION_SCHEMA_REQUIRED")
    columns = {c["name"]: c for c in i.get_columns(name)}
    expected = {"event_id": "VARCHAR", "user_id": "INTEGER", "task_id": "BIGINT",
                "assignment_revision": "INTEGER", "due_date": "DATE", "confirmed_at": "DATETIME"}
    fks = i.get_foreign_keys(name)
    if (set(columns) != set(expected)
            or any(type(columns[n]["type"]).__name__ != t or columns[n]["nullable"]
                   or getattr(columns[n]["type"], "unsigned", False) for n, t in expected.items())
            or columns["event_id"]["type"].length != 80
            or columns["event_id"]["type"].collation != "ascii_bin"
            or getattr(columns["confirmed_at"]["type"], "fsp", None) != 6
            or i.get_pk_constraint(name)["constrained_columns"] != ["event_id", "user_id"]
            or not any(idx.get("column_names") == ["user_id", "confirmed_at"] for idx in i.get_indexes(name))
            or str(i.get_table_options(name).get("mysql_engine", "")).lower() != "innodb"
            or len(fks) != 2 or any(fk.get("referred_schema") not in (None, i.default_schema_name)
                or str(fk.get("options", {}).get("ondelete", "RESTRICT")).upper() not in ("RESTRICT", "NO ACTION")
                or str(fk.get("options", {}).get("onupdate", "RESTRICT")).upper() not in ("RESTRICT", "NO ACTION")
                for fk in fks)
            or {(tuple(f["constrained_columns"]), f["referred_table"], tuple(f["referred_columns"])) for f in fks}
               != {(("user_id",), "users", ("id",)),
                   (("task_id", "assignment_revision"), "task_assignments", ("task_id", "revision"))}):
        fail("DEADLINE_CONFIRMATION_SCHEMA_REQUIRED")


def current(db, fact):
    value = event(current_app.extensions["deadline_review_connection"][0](db, fact))
    if (value.task_id, value.assignment_revision, value.recipient_id, value.due_date) != (
            fact.task_id, fact.assignment_revision, fact.assignee_id, fact.due_date):
        fail()
    return value


def original(db, identifier):
    value = current_app.extensions["deadline_review_connection"][1](db, token(identifier))
    if value is None:
        raise AppError(404, "DEADLINE_EVENT_NOT_FOUND", "조회 가능한 마감 사건이 없습니다.")
    value = event(value)
    if value.event_id != identifier:
        fail()
    if value.recipient_id != g.user.id:
        raise AppError(403, "FORBIDDEN", "이 마감 사건을 조회할 권한이 없습니다.")
    return value


def authorize_result(db, identifier):
    storage(db)
    value = original(db, identifier)
    # Proposed boundary: original recipient AND CURRENT own-task access, including
    # retained success after due/state change. Reassignment away is denied.
    # Eligibility/current event/version are checked in mutate, not before replay.
    read_own_deadline_fact(db, value.task_id)
    return True


def stored(db, value):
    row = db.execute(select(confirmations).where(confirmations.c.event_id == value.event_id,
        confirmations.c.user_id == g.user.id).with_for_update()).mappings().first()
    if row is not None and (row.task_id, row.assignment_revision, row.due_date) != (
            value.task_id, value.assignment_revision, value.due_date):
        fail("DEADLINE_CONFIRMATION_INCONSISTENT")
    return row


def snapshot(db):
    storage(db)
    facts = read_own_deadline_facts(db)
    items, seen = [], set()
    for fact in facts:
        value = current(db, fact)  # None/unknown/partial is never an empty success.
        if value.event_id in seen:
            fail()
        seen.add(value.event_id)
        confirmation = stored(db, value)
        items.append(dict(event_id=value.event_id, task_id=str(fact.task_id), title=fact.title,
            assignee_id=fact.assignee_id, status=fact.task_status, cancelled=fact.is_cancelled,
            due_date=fact.due_date.isoformat(), row_version=str(fact.row_version),
            assignment_revision=fact.assignment_revision,
            confirmed_at=iso(confirmation.confirmed_at) if confirmation else None))
    return {"server_time": iso(now(db)), "items": items}


@bp.get("")
@bp.get("/<identifier>")
@login_required
def read(identifier=None):
    if request.args:
        raise AppError(400, "INVALID_INPUT", "현재 전체 목록은 페이지·필터 입력을 받지 않습니다.")
    with authenticated_transaction() as db:
        if identifier is not None:
            original(db, identifier)
        result = snapshot(db)  # Recheck also returns the full authoritative set.
    return success(result)


def input_body():
    def unique(pairs):
        value = {}
        for k, v in pairs:
            if k in value:
                raise ValueError()
            value[k] = v
        return value
    try:
        if request.args or not request.is_json:
            raise ValueError()
        body = json.loads(request.get_data().decode("utf-8"), object_pairs_hook=unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if type(body) is not dict or set(body) != {"expected_row_version", "expected_assignment_revision"}:
            raise ValueError()
    except (ValueError, UnicodeError, RecursionError):
        raise AppError(400, "INVALID_INPUT", "중복 없는 확인 입력을 확인해 주세요.") from None
    positive_bigint(body["expected_row_version"], "expected_row_version")
    if type(body["expected_assignment_revision"]) is not int or not 1 <= body["expected_assignment_revision"] <= 2147483647:
        raise AppError(400, "INVALID_INPUT", "배정 차수는 signed INTEGER JSON 정수여야 합니다.")
    return body


@bp.post("/<identifier>/confirm")
@login_required
def confirm(identifier):
    token(identifier)
    body = input_body()
    with authenticated_transaction() as db:
        def mutate(db):
            old = original(db, identifier)
            fact = read_own_deadline_fact(db, old.task_id)
            value = current(db, fact)
            if (value != old or str(fact.row_version) != body["expected_row_version"]
                    or fact.assignment_revision != body["expected_assignment_revision"]
                    or fact.is_cancelled or fact.task_status not in ("not_started", "in_progress", "returned")):
                raise AppError(409, "DEADLINE_EVENT_CHANGED", "마감 사건·업무 상태가 변경됐습니다. 다시 조회해 주세요.")
            stamp = now(db)
            # A1: not before previous-day 09:00 KST. Overdue unread confirmation
            # remains possible. No client clock participates in the decision.
            from datetime import timedelta
            occurs = datetime.combine(fact.due_date - timedelta(days=1), datetime.min.time())
            if stamp < occurs:  # 09:00 KST == 00:00 UTC
                raise AppError(409, "DEADLINE_NOT_OCCURRED", "아직 확인할 마감 알림이 아닙니다.")
            row = stored(db, value)
            if row is None:
                db.execute(confirmations.insert().values(event_id=value.event_id, user_id=g.user.id,
                    task_id=value.task_id, assignment_revision=value.assignment_revision,
                    due_date=value.due_date, confirmed_at=stamp))
                audit(ACTION, "deadline_alert", value.event_id)
            else:
                stamp = row.confirmed_at
            return WriteResult({"event_id": value.event_id, "confirmed_at": iso(stamp)})
        result = perform_once(db, key=request.headers.get("Idempotency-Key"), action=ACTION,
            target=identifier, body=body, authorize=authorize_result, mutate=mutate)
    return success(result.data, result.status)
