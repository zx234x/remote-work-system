"""Real MySQL/auth/W1 + explicit synthetic authoritative-event review callback.

No shared DB, baseline/event reconstruction or finalized deployment is tested.
Run only with the owned runner under Tests/DeadlineConnection.Tests.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
from threading import Event, Thread

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.engine import make_url
from werkzeug.serving import WSGIRequestHandler, make_server

from remotework import create_app
from remotework.auth import authenticated_transaction
from remotework.db import transaction
from remotework.models import AdminGuard, AuditEvent, Base, SchemaVersion
from remotework.features import results
from remotework.features.tasks.models import TaskAssignment, TaskRecord
from remotework.features.tasks.lifecycle_models import TaskCancellation
from remotework.features.deadline_alerts import install_review_connection
from remotework.features.deadline_alerts.connection import ACTION, DeadlineEvent, confirmations
from remotework.write_requests import WriteReceipt
import test_task_deadline_facts as helpers

ROOT = Path(__file__).resolve().parents[2]
DDL = ROOT / "RemoteWork.Server/remotework/features/deadline_alerts/confirmation.proposed.mysql.sql"


def config():
    return dict(TESTING=True, DATABASE_URL=os.environ["MYSQL_TEST_URL"],
        SECRET_KEY="owned-deadline-connection-" + "a" * 40, ENABLE_COMMON_WRITE_DRAFT=True,
        ENABLE_TASK_QUERY_DRAFT=False, ENABLE_RESULTS_DRAFT=False,
        ENABLE_COLLABORATION_DRAFT=False, ENABLE_COLLABORATION_RESULT_READS_DRAFT=False,
        ENABLE_TASK_CREATE_DRAFT=False, ENABLE_TASK_START_DRAFT=False,
        ENABLE_TASK_MANAGEMENT_DRAFT=False, ENABLE_TASK_LIFECYCLE_DRAFT=False,
        COOKIE_SECURE=False, WRITE_REQUEST_TTL_SECONDS=86400)


def clock(db):
    return db.scalar(text("SELECT UTC_TIMESTAMP(6)")).replace(tzinfo=timezone.utc)


def current_event(db, fact):
    from flask import current_app
    assert db is __import__('remotework.db', fromlist=['get_db']).get_db()
    env = current_app.extensions["deadline_fixture"]
    value = env.events.get(env.current.get(fact.task_id))
    if env.pause is not None:
        entered, release = env.pause
        entered.set()
        assert release.wait(10)
    return value


def find_event(db, identifier):
    from flask import current_app
    return current_app.extensions["deadline_fixture"].events.get(identifier)


@pytest.fixture(scope="module")
def app():
    url = os.environ.get("MYSQL_TEST_URL", "")
    if not url.startswith("mysql"):
        pytest.skip("Use the explicit owned MySQL runner; no database fallback")
    parsed = make_url(url)
    assert parsed.host == "127.0.0.1" and (parsed.database or "").startswith("remote_work_test_m2http_")
    app = create_app(config())
    engine = app.extensions["db_engine"]
    migration_root = ROOT / "RemoteWork.Server/migrations"
    scripts = ["\n".join(line for line in (migration_root / name).read_text(encoding="utf-8").splitlines()
                         if not line.lstrip().startswith("--")) for name in helpers.MIGRATIONS]
    owner_tables = {name for script in scripts for name in re.findall(r"CREATE TABLE\s+(\w+)", script)}
    Base.metadata.create_all(engine, tables=[t for t in Base.metadata.sorted_tables if t.name not in owner_tables])
    with engine.begin() as db:
        for script in scripts + [DDL.read_text(encoding="utf-8")]:
            for statement in script.split(";"):
                if statement.strip():
                    db.exec_driver_sql(statement)
    with app.app_context(), transaction() as db:
        db.add_all([AdminGuard(id=1), SchemaVersion(version=1)])
    install_review_connection(app, current_event=current_event, find_event=find_event, server_utc=clock, writes=True)
    yield app
    engine.dispose()


@pytest.fixture
def env(app):
    from types import SimpleNamespace
    from remotework.auth import create_user
    with app.app_context(), transaction() as db:
        db.execute(confirmations.delete())
        for table in reversed(Base.metadata.sorted_tables):
            if table.name not in {"admin_guard", "schema_versions"}:
                db.execute(delete(table))
        ids = {}
        for name, role in (("admin1", "admin"), ("staff1", "employee"), ("staff2", "employee")):
            user = create_user(db, dict(login_id=name, password=helpers.PASSWORD, display_name="TEST-"+name,
                employee_no="TEST-"+name, department="TEST", role=role))
            ids[name] = user.id
    env = SimpleNamespace(app=app, ids=ids, tokens={}, events={}, current={}, pause=None)
    app.extensions["deadline_fixture"] = env
    return env


def seed(env, task=100, event_id="synthetic-event-A", owner="staff1", **kw):
    due = kw.pop("due", datetime.now(timezone.utc).date())
    helpers.add_task(env, task_id=task, owner=owner, due=due, **kw)
    ev = DeadlineEvent(event_id, task, 1, env.ids[owner], due)
    env.events[event_id] = ev
    env.current[task] = event_id
    return ev


def call(env, path="deadline-alerts", method="get", body=None, key=None, name="staff1"):
    headers = helpers.headers(env, name)
    if key: headers["Idempotency-Key"] = key
    with env.app.test_client() as client:
        return getattr(client, method)("/api/v1/"+path, json=body, headers=headers)


def issue(env, identifier="synthetic-event-A", name="staff1"):
    r = call(env, "write-requests/keys", "post", {"action":ACTION,"target":identifier}, name=name)
    assert r.status_code == 201, r.json
    return r.json["data"]["request_key"]


def confirm(env, key, identifier="synthetic-event-A", body=None):
    return call(env, "deadline-alerts/"+identifier+"/confirm", "post", body if body is not None else
        {"expected_row_version":"7","expected_assignment_revision":1}, key)


def resolve(env, key, identifier="synthetic-event-A"):
    return call(env, "write-requests/result", "post", {"action":ACTION,"target":identifier}, key)


def counts(env):
    with env.app.app_context(), transaction() as db:
        return (len(db.execute(select(confirmations)).all()),
            len(db.scalars(select(WriteReceipt)).all()),
            len(db.scalars(select(AuditEvent).where(AuditEvent.action == ACTION)).all()))


def test_http_confirmation_persists_across_login_and_two_clients_without_task_version_bump(env):
    seed(env, task=9007199254740993)
    first = call(env).json["data"]
    item = first["items"][0]
    assert item["task_id"] == "9007199254740993" and item["row_version"] == "7"
    assert type(item["assignment_revision"]) is int and item["confirmed_at"] is None
    result = confirm(env, issue(env))
    assert result.status_code == 200, result.json
    assert counts(env) == (1,1,1)
    env.tokens.clear()
    second = call(env).json["data"]["items"][0]
    assert second["confirmed_at"] == result.json["data"]["confirmed_at"]
    assert second["row_version"] == "7"


def test_same_key_replay_and_fingerprint_mismatch(env):
    seed(env)
    key = issue(env)
    first = confirm(env, key)
    assert confirm(env, key).json["data"] == first.json["data"]
    bad = confirm(env, key, body={"expected_row_version":"8","expected_assignment_revision":1})
    assert (bad.status_code,bad.json["error"]["code"]) == (409,"IDEMPOTENCY_KEY_REUSED")
    assert counts(env) == (1,1,1)
    recovered = resolve(env,key)
    assert recovered.status_code == 200 and recovered.json["data"]["state"] == "completed"


def test_two_simultaneous_confirmations_have_one_confirmation_and_one_audit(env):
    seed(env)
    keys = [issue(env),issue(env)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda k: confirm(env,k),keys))
    assert [r.status_code for r in results] == [200,200]
    assert results[0].json["data"] == results[1].json["data"]
    assert counts(env) == (1,2,1)


@pytest.mark.parametrize("change",["due","version","assignment","cancel","submitted","approved"])
def test_current_change_before_confirm_is_not_a_successful_confirmation(env,change):
    ev = seed(env)
    key = issue(env)
    with env.app.app_context(), transaction() as db:
        task = db.get(TaskRecord,100)
        if change == "due":
            task.due_date += timedelta(days=1)
            new = replace(ev,event_id="synthetic-event-B",due_date=task.due_date)
            env.events[new.event_id]=new; env.current[100]=new.event_id
        elif change == "version": task.row_version += 1
        elif change == "assignment":
            task.current_assignment_revision=2
            db.add(TaskAssignment(task_id=100,revision=2,assignee_id=env.ids["staff1"],assigned_by=env.ids["admin1"],assigned_at=datetime.now(timezone.utc).replace(tzinfo=None)))
            new = replace(ev,event_id="synthetic-event-B",assignment_revision=2)
            env.events[new.event_id]=new;env.current[100]=new.event_id
        elif change == "cancel": db.add(TaskCancellation(task_id=100,cancelled_by=env.ids["admin1"],reason="TEST",cancelled_at=datetime.now(timezone.utc).replace(tzinfo=None)))
        else: task.task_status=change
    r=confirm(env,key)
    assert r.status_code == 409, r.json
    assert counts(env)==(0,0,0)


def test_confirmation_and_guarded_change_serialize_in_the_same_transaction(env):
    seed(env);key=issue(env)
    entered,release=Event(),Event();env.pause=(entered,release)
    helpers.headers(env,"admin1")
    def change():
        with helpers.identity(env,"admin1"),authenticated_transaction() as db:
            db.get(TaskRecord,100).task_status="submitted"
    with ThreadPoolExecutor(max_workers=2) as pool:
        confirming=pool.submit(confirm,env,key)
        assert entered.wait(8)
        changing=pool.submit(change)
        assert not changing.done()
        release.set()
        assert confirming.result(timeout=10).status_code==200
        changing.result(timeout=10)
    env.pause=None
    assert call(env).json["data"]["items"][0]["status"]=="submitted"
    assert resolve(env,key).json["data"]["state"]=="completed"


def test_a_to_b_to_a_uses_three_provided_events_and_never_inherits_old_confirmation(env):
    ev=seed(env);assert confirm(env,issue(env)).status_code==200
    for identifier,delta in (("synthetic-event-B",1),("synthetic-event-C",0)):
        new=replace(ev,event_id=identifier,due_date=ev.due_date+timedelta(days=delta))
        with env.app.app_context(),transaction() as db: db.get(TaskRecord,100).due_date=new.due_date
        env.events[identifier]=new;env.current[100]=identifier
        item=call(env).json["data"]["items"][0]
        assert item["event_id"]==identifier and item["confirmed_at"] is None


@pytest.mark.parametrize("failure",["missing","wrong_due","wrong_recipient","wrong_revision","duplicate"])
def test_unknown_or_contradicting_event_fails_whole_snapshot(env,failure):
    ev=seed(env)
    if failure=="missing": env.current.clear()
    elif failure=="wrong_due": env.events[ev.event_id]=replace(ev,due_date=ev.due_date+timedelta(days=1))
    elif failure=="wrong_recipient": env.events[ev.event_id]=replace(ev,recipient_id=env.ids["staff2"])
    elif failure=="wrong_revision": env.events[ev.event_id]=replace(ev,assignment_revision=2)
    else:
        seed(env,101,"synthetic-event-B");env.events["synthetic-event-B"]=ev
    r=call(env)
    assert r.status_code==503 and "data" not in r.json
    assert counts(env)==(0,0,0)


@pytest.mark.parametrize("value",["1",True,0,-1,2147483648,1.5])
def test_assignment_revision_requires_signed_integer_json(env,value):
    seed(env)
    r=confirm(env,issue(env),body={"expected_row_version":"7","expected_assignment_revision":value})
    assert r.status_code==400 and counts(env)==(0,0,0)


@pytest.mark.parametrize("value",[7,"07","0","+7","9223372036854775808"])
def test_bigint_requires_canonical_json_string(env,value):
    seed(env)
    r=confirm(env,issue(env),body={"expected_row_version":value,"expected_assignment_revision":1})
    assert r.status_code==400


def test_unauthorized_foreign_task_and_unknown_event_are_distinct(env):
    seed(env)
    with env.app.test_client() as client: assert client.get('/api/v1/deadline-alerts').status_code==401
    assert call(env,"deadline-alerts/synthetic-event-A",name="staff2").status_code==403
    assert call(env,"deadline-alerts/missing").status_code==404
    assert call(env,name="staff2").json["data"]["items"]==[]


def test_failed_audit_rolls_back_confirmation_and_receipt(env,monkeypatch):
    seed(env);key=issue(env)
    from remotework.features.deadline_alerts import connection
    def broken(*a,**k): raise RuntimeError("explicit synthetic failure")
    monkeypatch.setattr(connection,"audit",broken)
    assert confirm(env,key).status_code==500
    assert counts(env)==(0,0,0)
    assert resolve(env,key).json["data"]["state"]=="not_recorded"


def test_cold_off_result_read_is_independent_and_cannot_issue_new_key(env):
    seed(env);key=issue(env);assert confirm(env,key).status_code==200
    off=create_app(config());off.extensions["deadline_fixture"]=env
    install_review_connection(off,current_event=current_event,find_event=find_event,server_utc=clock,writes=False)
    from types import SimpleNamespace
    off_env=SimpleNamespace(app=off,tokens=env.tokens)
    assert resolve(off_env,key).json["data"]["state"]=="completed"
    assert call(off_env,"write-requests/keys","post",{"action":ACTION,"target":"synthetic-event-A"}).status_code==503
    assert call(off_env).status_code==404
    off.extensions["db_engine"].dispose()


def test_expired_receipt_is_not_not_recorded(env):
    seed(env);key=issue(env);confirm(env,key)
    with env.app.app_context(),transaction() as db:
        db.scalar(select(WriteReceipt)).expires_at=datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(seconds=1)
    assert resolve(env,key).status_code==410


def test_recheck_keeps_other_current_tasks(env):
    seed(env);seed(env,101,"synthetic-event-B")
    assert len(call(env,"deadline-alerts/synthetic-event-A").json["data"]["items"])==2


@pytest.mark.parametrize("status",["not_started","in_progress","submitted","approved","returned"])
@pytest.mark.parametrize("cancelled",[False,True])
def test_all_current_states_and_cancellations_remain_in_complete_snapshot(env,status,cancelled):
    seed(env,status=status,cancelled=cancelled)
    item=call(env).json["data"]["items"][0]
    assert item["status"]==status and item["cancelled"] is cancelled


def test_retained_success_does_not_grant_access_after_reassignment_away(env):
    seed(env);key=issue(env);confirm(env,key)
    with env.app.app_context(),transaction() as db:
        db.get(TaskRecord,100).current_assignment_revision=2
        db.add(TaskAssignment(task_id=100,revision=2,assignee_id=env.ids["staff2"],assigned_by=env.ids["admin1"],assigned_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    assert resolve(env,key).status_code==403
    assert counts(env)==(1,1,1)


def test_same_date_or_body_version_change_does_not_create_an_event(env):
    seed(env);key=issue(env);confirm(env,key)
    with env.app.app_context(),transaction() as db:
        task=db.get(TaskRecord,100);task.description="body-only";task.row_version+=1
    item=call(env).json["data"]["items"][0]
    assert item["event_id"]=="synthetic-event-A" and item["row_version"]=="8" and item["confirmed_at"]
    assert resolve(env,key).json["data"]["state"]=="completed"


@pytest.mark.parametrize("version_changed",[False,True])
def test_not_recorded_original_key_and_body_retry_is_checked_by_server(env,version_changed):
    seed(env);key=issue(env)
    assert resolve(env,key).json["data"]["state"]=="not_recorded"
    assert counts(env)==(0,0,0)  # Result lookup did not execute the business request.
    if version_changed:
        with env.app.app_context(),transaction() as db:
            task=db.get(TaskRecord,100);task.title="body-only newer version";task.row_version=8
    result=confirm(env,key)  # Exact original version7 body; never substitute8.
    assert result.status_code==(409 if version_changed else 200)
    assert counts(env)==((0,0,0) if version_changed else (1,1,1))


def test_missing_storage_is_503_and_is_not_recreated(env):
    seed(env)
    with env.app.extensions["db_engine"].begin() as db:
        db.exec_driver_sql("RENAME TABLE deadline_confirmations_draft TO deadline_confirmations_owned_test_hidden")
    try:
        r=call(env)
        assert r.status_code==503 and r.json["error"]["code"]=="DEADLINE_CONFIRMATION_SCHEMA_REQUIRED"
        from sqlalchemy import inspect
        assert not inspect(env.app.extensions["db_engine"]).has_table("deadline_confirmations_draft")
    finally:
        with env.app.extensions["db_engine"].begin() as db:
            db.exec_driver_sql("RENAME TABLE deadline_confirmations_owned_test_hidden TO deadline_confirmations_draft")


def test_current_clock_must_be_aware_utc_and_in_the_same_tx(env,monkeypatch):
    seed(env)
    callbacks=env.app.extensions["deadline_review_connection"]
    monkeypatch.setitem(env.app.extensions,"deadline_review_connection",(*callbacks[:2],lambda db:datetime.now(),True))
    assert call(env).status_code==503


def test_default_application_does_not_install_proposed_route_or_common_metadata(env):
    plain=create_app(config())
    assert not any("deadline-alerts" in str(rule) for rule in plain.url_map.iter_rules())
    assert confirmations.name not in Base.metadata.tables
    plain.extensions["db_engine"].dispose()


def test_real_http_mysql_and_csharp_alert_scope(env):
    seed(env,event_id="synthetic:event:A")
    run_live_scope(env)


def run_live_scope(env,event_source='synthetic'):
    assert event_source in {'synthetic','reviewed-pr70-journal'}
    class Quiet(WSGIRequestHandler):
        def log_request(self,*a,**k): pass
    server=make_server("127.0.0.1",0,env.app,threaded=True,request_handler=Quiet)
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    child_env=dict(os.environ,DEADLINE_TEST_URL=f"http://127.0.0.1:{server.server_port}",
        DEADLINE_TEST_LOGIN="staff1",DEADLINE_TEST_PASSWORD=helpers.PASSWORD,
        DEADLINE_TEST_EVENT_SOURCE=event_source)
    dll=ROOT/"Tests/DeadlineConnection.Tests/bin/Release/net8.0-windows/DeadlineConnection.Tests.dll"
    try:
        r=subprocess.run(["dotnet",str(dll),"--live"],env=child_env,cwd=ROOT,capture_output=True,
                         text=True,encoding="utf-8",errors="replace",timeout=90)
        assert r.returncode==0, (r.stdout+r.stderr)[-3000:]
        print(r.stdout.strip())
        assert counts(env)==(1,1,1)
    finally:
        server.shutdown();thread.join(timeout=10);server.server_close()
