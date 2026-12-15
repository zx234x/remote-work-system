"""Real PR70 event reader + own facts + confirmation/W1/HTTP prototype.

Provider/draft SQL are exported unchanged from the pinned unmerged owner PR to
an explicit external directory. No provider copy/hook/default deployment here.
The old confirmation schema is still a prototype, not generation support.
"""
from datetime import timedelta
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys

import pytest
from sqlalchemy import select,text

from remotework.auth import authenticated_transaction
from remotework.db import transaction
from remotework.features.deadline_alerts.journal_bridge import build_review_journal_callbacks
from remotework.features.tasks.models import TaskAssignment,TaskRecord
import test_deadline_connection as base
from test_deadline_connection import app,env

PIN='6302dbe89ad36a0a1833c0fb909fbe0dafde5652'
pytestmark=pytest.mark.skipif(not os.getenv('DEADLINE_REVIEW_PROVIDER_ROOT'),
    reason='Explicit unchanged PR70 review provider required; no fallback/default installation')


@pytest.fixture(scope='module')
def provider(app):
    path=Path(os.environ['DEADLINE_REVIEW_PROVIDER_ROOT'])
    assert path.is_absolute()
    manifest=json.loads((path/'manifest.json').read_text(encoding='utf-8'))
    assert manifest['source_sha']==PIN
    assert set(manifest['files'])=={'deadline_events.py','deadline_events.mysql.sql'}
    for name,record in manifest['files'].items():
        assert hashlib.sha256((path/name).read_bytes()).hexdigest()==record['sha256']
    spec=importlib.util.spec_from_file_location('remotework.deadline_events',path/'deadline_events.py')
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
    sql='\n'.join(line for line in (path/'deadline_events.mysql.sql').read_text(encoding='utf-8').splitlines()
                  if not line.lstrip().startswith('--'))
    with app.extensions['db_engine'].begin() as db:
        for statement in sql.split(';'):
            if statement.strip():db.exec_driver_sql(statement)
    yield module
    sys.modules.pop(spec.name,None)


@pytest.fixture(autouse=True)
def clear_journal(app,provider):
    # Runs before the base env fixture resets its owned task/user rows.
    with app.extensions['db_engine'].begin() as db:
        db.exec_driver_sql('DELETE FROM deadline_event_heads_draft')
        db.exec_driver_sql('DELETE FROM deadline_event_journal_draft')


@pytest.fixture
def live(env,provider,monkeypatch):
    current,retained=build_review_journal_callbacks(read_current=provider.read_current,read_event=provider.read_event)
    monkeypatch.setitem(env.app.extensions,'deadline_review_connection',(current,retained,base.clock,True))
    env.provider=provider
    return env


def create(env,task=100,owner='staff1'):
    base.seed(env,task=task,owner=owner)
    with base.helpers.guarded(env,'admin1') as db:
        row=db.get(TaskRecord,task);row.row_version=1;db.flush()
        event=env.provider.record_change(db,task_id=task,source_row_version=1,
            source_action='task.created',before_due_date=None,due_date=row.due_date)
    return event


def change_due(env,delta):
    with base.helpers.guarded(env,'admin1') as db:
        task=db.get(TaskRecord,100);before=task.due_date
        task.due_date+=timedelta(days=delta);task.row_version+=1;db.flush()
        return env.provider.record_change(db,task_id=100,source_row_version=task.row_version,
            source_action='task.updated',before_due_date=before,due_date=task.due_date)


def confirm(env,event):
    key=base.issue(env,event.event_id)
    with env.app.app_context(),transaction() as db:version=db.get(TaskRecord,100).row_version
    result=base.confirm(env,key,event.event_id,body={'expected_row_version':str(version),'expected_assignment_revision':1})
    return key,result


def test_real_journal_current_event_reaches_current_snapshot(live):
    event=create(live)
    page=base.call(live)
    assert page.status_code==200,page.json
    item=page.json['data']['items'][0]
    assert item['event_id']==event.event_id and item['assignment_revision']==1
    assert item['row_version']=='1' and item['confirmed_at'] is None
    assert 'recipient_id' not in event.__dict__ and 'assignment_revision' not in event.__dict__


def test_real_journal_confirmation_and_retained_w1_read(live):
    event=create(live);key,result=confirm(live,event)
    assert result.status_code==200,result.json
    assert base.resolve(live,key,event.event_id).json['data']['state']=='completed'
    live.tokens.clear()
    assert base.call(live).json['data']['items'][0]['confirmed_at']==result.json['data']['confirmed_at']


def test_real_a_to_b_to_a_has_distinct_journal_events_without_confirmation_inheritance(live):
    a=create(live);key,result=confirm(live,a);assert result.status_code==200
    b=change_due(live,1);c=change_due(live,-1)
    assert len({a.event_id,b.event_id,c.event_id})==3
    assert [a.event_order,b.event_order,c.event_order]==[1,2,3]
    item=base.call(live).json['data']['items'][0]
    assert item['event_id']==c.event_id and item['confirmed_at'] is None
    assert base.resolve(live,key,a.event_id).json['data']['state']=='completed'


def test_same_date_and_title_edit_keep_real_event(live):
    event=create(live)
    assert change_due(live,0) is None
    with base.helpers.guarded(live,'admin1') as db:
        row=db.get(TaskRecord,100);row.title='title only';row.row_version+=1
    assert base.call(live).json['data']['items'][0]['event_id']==event.event_id


def test_legacy_task_without_head_is_explicit_unknown_not_baseline(live):
    base.seed(live)
    r=base.call(live)
    assert r.status_code==503 and r.json['error']['code']=='DEADLINE_EVENT_UNKNOWN'
    with live.app.extensions['db_engine'].connect() as db:
        assert db.scalar(text('SELECT COUNT(*) FROM deadline_event_journal_draft'))==0


def test_one_unknown_own_task_fails_whole_snapshot(live):
    create(live);base.seed(live,task=101,event_id='unused-synthetic')
    r=base.call(live)
    assert r.status_code==503 and 'data' not in r.json


def test_old_unknown_operation_without_retained_binding_is_not_fabricated_not_recorded(live):
    old=create(live);key=base.issue(live,old.event_id)
    change_due(live,1)
    r=base.resolve(live,key,old.event_id)
    assert r.status_code==503 and r.json['error']['code']=='DEADLINE_EVENT_BINDING_REQUIRED'
    assert base.counts(live)==(0,0,0)


def test_retained_success_authorizes_exact_task_before_trusted_event_reader(live,monkeypatch):
    event=create(live);key,result=confirm(live,event);assert result.status_code==200
    with base.helpers.guarded(live,'admin1') as db:
        row=db.get(TaskRecord,100);row.current_assignment_revision=2
        db.add(TaskAssignment(task_id=100,revision=2,assignee_id=live.ids['staff2'],assigned_by=live.ids['admin1'],assigned_at=event.recorded_at))
    observed=[]
    current,retained=build_review_journal_callbacks(read_current=live.provider.read_current,
        read_event=lambda *a,**k:observed.append('read') or live.provider.read_event(*a,**k))
    monkeypatch.setitem(live.app.extensions,'deadline_review_connection',(current,retained,base.clock,True))
    assert base.resolve(live,key,event.event_id).status_code==403
    assert observed==[]


def test_same_uuid_new_assignment_is_not_an_artificial_due_change_or_old_confirmation(live):
    event=create(live);_,r=confirm(live,event);assert r.status_code==200
    with base.helpers.guarded(live,'admin1') as db:
        task=db.get(TaskRecord,100);task.current_assignment_revision=3;task.row_version+=1
        db.add(TaskAssignment(task_id=100,revision=3,assignee_id=live.ids['staff1'],assigned_by=live.ids['admin1'],assigned_at=event.recorded_at))
    with base.helpers.guarded(live) as db:
        assert live.provider.read_current(db,task_id=100).event_id==event.event_id
    # Old draft's two-column key cannot support this generation. Block; never
    # call it full generation support or copy old confirmed state into generation3.
    r=base.call(live)
    assert r.status_code==503 and r.json['error']['code']=='DEADLINE_CONFIRMATION_INCONSISTENT'


def test_retained_success_does_not_depend_on_unrelated_unknown_current_task(live):
    event=create(live);key,r=confirm(live,event);assert r.status_code==200
    base.seed(live,task=101,event_id='unused-synthetic')
    assert base.call(live).status_code==503
    assert base.resolve(live,key,event.event_id).json['data']['state']=='completed'


@pytest.mark.parametrize('value',['synthetic:event:A','00000000-0000-0000-0000-00000000000G'])
def test_noncanonical_journal_uuid_is_400(live,value):
    create(live)
    r=base.call(live,'deadline-alerts/'+value)
    assert r.status_code==400


def test_real_journal_http_csharp_scope_mysql_confirmation(live):
    create(live)
    base.run_live_scope(live,event_source='reviewed-pr70-journal')
