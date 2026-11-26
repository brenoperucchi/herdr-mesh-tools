import importlib.machinery
import importlib.util
import json
import hashlib
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import pytest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'bin'))

def load(name,file):
 loader=importlib.machinery.SourceFileLoader(name,str(ROOT/'bin'/file))
 spec=importlib.util.spec_from_loader(name,loader)
 module=importlib.util.module_from_spec(spec);loader.exec_module(module);return module
rd=load('notice_digest','herdr-repo-digest')
import _herdr_digest_notice as notices
from _herdr_message_ledger import Ledger

def endpoint(name):
 return dict(name=name,agent='claude',pane_id='w1:p'+name,workspace_id='w1',terminal_id='term-'+name,cwd='/fake',agent_session=dict(kind='id',source='herdr:claude',value='session-'+name))

def item(number=1,version='v1'):
 return dict(number=number,updatedAt=version,title='example',author={'login':'example'},url='https://example.invalid')
def news(number=1,version='v1',commits=False):
 return dict(prs=[item(number,version)] if number else [],issues=[],commits=commits)

@pytest.fixture
def harness(tmp_path,monkeypatch):
 project=tmp_path/'project';(project/'.git').mkdir(parents=True)
 statepath=tmp_path/'state.json'
 # main uses <project>.json; seed a known baseline so first collection is a novelty.
 statepath=tmp_path/'example.json';statepath.write_text(json.dumps(dict(issues=[],prs=[],head_remoto='h0')))
 monkeypatch.setattr(rd,'STATE_DIR',str(tmp_path))
 source=dict(branch='main',sujo=0,upstream='origin/main',atras=0,adiante=0,head_remoto='h1',novos_commits=[],issues=[],prs=[item()])
 monkeypatch.setattr(rd,'coletar',lambda _:source.copy())
 monkeypatch.setattr(rd,'publicar',lambda *a:'fixed-report')
 calls=[];mode={'send':'queued','status':'submitted'}
 def run(argv,**kw):
  if argv[0]=='date':return SimpleNamespace(returncode=0,stdout='2026-11-14',stderr='')
  assert Path(argv[0]).name=='herdr-message'
  calls.append(argv)
  if argv[1]=='send':
   record=json.loads(statepath.read_text())['coordinator_notices'][-1]
   assert record['stage']=='attempting'
   assert '--notice' in argv and '--file' in argv and '--stdin' not in argv
   assert Path(argv[argv.index('--file')+1]).read_text()==record['body']
   response=mode['send']
   if response=='timeout':raise subprocess.TimeoutExpired(argv,90)
   if response=='oserror':raise OSError('failed')
   if response=='crash':raise KeyboardInterrupt()
   result={'code':response,'id':'n'+str(len(calls))}
   if response=='malformed':return SimpleNamespace(returncode=0,stdout='[]',stderr='')
   if response=='identity':return SimpleNamespace(returncode=1,stdout='',stderr='identity_unproven')
  else:
   result={'code':'status','conversation':{'id':argv[2],'transport':mode['status'],'reason':'test'}}
  return SimpleNamespace(returncode=0,stdout=json.dumps(result),stderr='')
 monkeypatch.setattr(notices.subprocess,'run',run)
 def invoke():return rd.main(['--repo',str(project),'--project','example','--author','test','--notify','coordenador'])
 return source,statepath,calls,mode,invoke

@pytest.mark.parametrize('response',['queued','submitted'])
def test_coordinator_busy_does_not_gate_admission(harness,response):
 source,path,calls,mode,invoke=harness;mode['send']=response
 assert invoke()==0
 assert len(calls)==1 and calls[0][1:3]==['send','coordenador']
 record=json.loads(path.read_text())['coordinator_notices'][0]
 assert record['queue_receipt']=={'code':response,'id':'n1'}
 assert json.loads(path.read_text())['aviso_pendente']==(response=='queued')

@pytest.mark.parametrize('outcome',['identity','unknown','failed','malformed','timeout','oserror'])
def test_failure_or_uncertainty_preserves_body_and_never_replays(harness,outcome):
 source,path,calls,mode,invoke=harness;mode['send']=outcome
 assert invoke()==0
 first=json.loads(path.read_text());record=first['coordinator_notices'][0]
 assert record['stage']=='unreconciled' and first['aviso_pendente']
 assert invoke()==0 and invoke()==0
 last=json.loads(path.read_text())
 assert len(calls)==1 and last['coordinator_notices'][0]==record
 assert last['ultima_novidade']==first['ultima_novidade']
 assert 'queue_receipt' not in record

@pytest.mark.parametrize('transport',['queued','failed','unknown','submitted'])
def test_admitted_notice_status_is_observed_not_replayed(harness,transport):
 source,path,calls,mode,invoke=harness
 assert invoke()==0
 mode['status']=transport
 assert invoke()==0
 state=json.loads(path.read_text())
 assert [a[1] for a in calls]==['send','status']
 assert state['aviso_pendente']==(transport!='submitted')
 assert state['coordinator_notices'][0]['stage']==transport


def test_crash_after_intent_blocks_automatic_repetition(harness):
 source,path,calls,mode,invoke=harness;mode['send']='crash'
 with pytest.raises(KeyboardInterrupt):invoke()
 assert json.loads(path.read_text())['coordinator_notices'][0]['stage']=='attempting'
 mode['send']='queued'
 assert invoke()==0 and len(calls)==1
 assert json.loads(path.read_text())['aviso_pendente']

@pytest.mark.parametrize('change',['number','version','head'])
def test_distinct_occurrence_same_counts_gets_distinct_ledger_id(harness,tmp_path,monkeypatch,change):
 source,path,calls,mode,invoke=harness
 with Ledger(tmp_path/'ledger','test') as db:
  def bridge(argv,**kw):
   if argv[0]=='date':return SimpleNamespace(returncode=0,stdout='2026-11-14',stderr='')
   calls.append(argv)
   if argv[1]=='send':
    message=db.send(endpoint('sender'),endpoint('destination'),'Digest',Path(argv[argv.index('--file')+1]).read_text(),argv[argv.index('--key')+1],requires_reply=False)
    db.db.execute("UPDATE messages SET transport='submitted' WHERE id=?",(message['id'],))
    result={'code':'submitted','id':message['id']}
   else:result={'code':'status','conversation':db.status(argv[2])}
   return SimpleNamespace(returncode=0,stdout=json.dumps(result),stderr='')
  monkeypatch.setattr(notices.subprocess,'run',bridge)
  if change=='head':source['prs']=[]
  assert invoke()==0
  if change=='number':source['prs']=[item(2)]
  elif change=='version':source['prs']=[item(1,'v2')]
  else:source['head_remoto']='h2'
  assert invoke()==0 and invoke()==0
  records=json.loads(path.read_text())['coordinator_notices']
  assert len(records)==2 and records[0]['key']!=records[1]['key']
  assert records[0]['queue_receipt']['id']!=records[1]['queue_receipt']['id']
  assert db.db.execute('SELECT count(*) FROM messages').fetchone()[0]==2
  assert len(calls)==2


def test_legacy_unproven_pending_is_retained_without_submission(harness):
 source,path,calls,mode,invoke=harness
 source['head_remoto']='h0';source['prs']=[]
 state=json.loads(path.read_text());state.update(aviso_pendente=True,ultima_novidade=news())
 path.write_text(json.dumps(state))
 assert invoke()==0 and invoke()==0 and not calls
 assert json.loads(path.read_text())['coordinator_notices'][0]['stage']=='legacy_unreconciled'

def test_other_target_keeps_composition_guard(monkeypatch):
 calls=[]
 def run(argv,**kw):calls.append(argv);return SimpleNamespace(returncode=3,stdout='',stderr='busy')
 monkeypatch.setattr(rd.subprocess,'run',run)
 assert rd.avisar('example-exec','example',news(),'r1') is False
 assert len(calls)==1 and Path(calls[0][0]).name=='herdr-can-send'

def test_injected_policy_explicitly_names_notice_sender():
 core=load('notice_dispatch','_herdr_dispatch.py');note=core.AGENT_REPLY_NOTE
 assert 'send coordenador --notice' in note and 'remetente Codex em modo compartilhado' in note
 assert 'identity_unproven' in note and 'nem fallback direto' in note

def test_notice_does_not_bypass_caller_before_ledger(monkeypatch,tmp_path):
 from _herdr_message_ledger import MessageError
 cli=load('notice_message_cli','herdr-message')
 def caller():raise MessageError('identity_unproven: brokered_execution_requires_client_binding')
 monkeypatch.setattr(cli,'Runtime',lambda **kw:SimpleNamespace(caller=caller,scope='test'))
 def ledger(*a,**kw):raise AssertionError('ledger opened before caller proof')
 monkeypatch.setattr(cli,'Ledger',ledger)
 file=tmp_path/'notice';file.write_text('test')
 assert cli.main(['--state-dir',str(tmp_path/'state'),'send','coordenador','--notice','--subject','test','--key','test-key','--file',str(file)])==1
 assert not (tmp_path/'state').exists()


def test_concurrent_digest_refuses_without_io(harness):
 source,path,calls,mode,invoke=harness
 with notices.notice_lock(path.parent,'example'):
  assert invoke()==1
 assert calls==[] and 'coordinator_notices' not in json.loads(path.read_text())


def test_unreadable_status_keeps_pending_without_new_send(harness,monkeypatch):
 source,path,calls,mode,invoke=harness
 assert invoke()==0
 def refused(argv):return {'error':'identity_unproven'},None
 monkeypatch.setattr(notices,'cli',refused)
 assert invoke()==0
 state=json.loads(path.read_text())
 assert state['aviso_pendente'] and state['coordinator_notices'][0]['stage']=='queued'
 assert len(calls)==1


@pytest.mark.parametrize('target',[None,'other-exec'])
def test_all_state_writers_share_the_project_lock(harness,monkeypatch,target):
 source,path,calls,mode,invoke=harness
 def forbidden(*a):raise AssertionError('unlocked writer reached collection')
 monkeypatch.setattr(rd,'coletar',forbidden)
 args=['--repo',str(path.parent/'project'),'--project','example','--author','test']
 if target:args+=['--notify',target]
 with notices.notice_lock(path.parent,'example'):
  assert rd.main(args)==1
 assert calls==[]

@pytest.mark.parametrize('target',[None,'other-exec'])
@pytest.mark.parametrize('stage',['queued','failed','unknown','attempting','unreconciled','submitted'])
def test_other_modes_cannot_clear_coordinator_obligation(harness,monkeypatch,target,stage):
 source,path,calls,mode,invoke=harness
 assert invoke()==0
 state=json.loads(path.read_text());state['coordinator_notices'][0]['stage']=stage
 record=state['coordinator_notices'][0].copy();path.write_text(json.dumps(state))
 monkeypatch.setattr(rd,'avisar',lambda *a:True)
 args=['--repo',str(path.parent/'project'),'--project','example','--author','test']
 if target:args+=['--notify',target]
 assert rd.main(args)==0
 final=json.loads(path.read_text())
 assert final['coordinator_notices'][0]==record
 assert final['aviso_pendente']==(stage!='submitted')
 assert len(calls)==1


def test_legacy_payload_survives_new_occurrence_and_next_run(harness):
 source,path,calls,mode,invoke=harness
 previous=json.loads(path.read_text());previous.update(aviso_pendente=True,ultima_novidade=news(7,'old'),report_id='old-report')
 path.write_text(json.dumps(previous))
 assert invoke()==0 and invoke()==0
 records=json.loads(path.read_text())['coordinator_notices']
 legacy=records[0]
 assert legacy['stage']=='legacy_unreconciled'
 assert legacy['legacy_payload']==previous['ultima_novidade']
 assert legacy['legacy_report_id']=='old-report'
 assert records[1]['event']['prs']==['1@v1']
 assert [argv[1] for argv in calls]==['send','status']
 assert json.loads(path.read_text())['aviso_pendente']


@pytest.mark.parametrize('stage',['unreconciled','queued','submitted'])
def test_coordinator_obligation_does_not_trigger_repeated_direct_prompts(harness,monkeypatch,stage):
 source,path,calls,mode,invoke=harness
 state=json.loads(path.read_text());state['coordinator_notices']=[{'stage':stage}]
 state['aviso_pendente']=stage!='submitted'
 path.write_text(json.dumps(state))
 direct=[]
 def deliver(*args):direct.append(args);return True
 monkeypatch.setattr(rd,'avisar',deliver)
 args=['--repo',str(path.parent/'project'),'--project','example','--author','test','--notify','other-exec']
 for _ in range(4):assert rd.main(args)==0
 final=json.loads(path.read_text())
 assert len(direct)==1
 assert final['aviso_pendente']==(stage!='submitted')
 assert final['coordinator_notices']==[{'stage':stage}]
 assert calls==[]


def test_direct_guard_refusal_is_retried_without_coordinator_replay(harness,monkeypatch):
 source,path,calls,mode,invoke=harness
 state=json.loads(path.read_text());state['coordinator_notices']=[{'stage':'unreconciled'}];state['aviso_pendente']=True;path.write_text(json.dumps(state))
 direct=[]
 def deliver(*args):direct.append(args);return len(direct)>1
 monkeypatch.setattr(rd,'avisar',deliver)
 args=['--repo',str(path.parent/'project'),'--project','example','--author','test','--notify','other-exec']
 for _ in range(4):assert rd.main(args)==0
 assert len(direct)==2 and direct[0]==direct[1]
 assert json.loads(path.read_text())['aviso_pendente']
 assert calls==[]


def test_ambiguous_old_flag_is_preserved_without_direct_effect(harness,monkeypatch):
 source,path,calls,mode,invoke=harness
 source['prs']=[];source['head_remoto']='h0'
 state=json.loads(path.read_text());state.update(aviso_pendente=True,coordinator_notices=[{'stage':'queued'}],ultima_novidade=news(7,'old'))
 path.write_text(json.dumps(state))
 def forbidden(*a):raise AssertionError('ambiguous flag caused replay')
 monkeypatch.setattr(rd,'avisar',forbidden)
 args=['--repo',str(path.parent/'project'),'--project','example','--author','test','--notify','other-exec']
 assert rd.main(args)==0 and rd.main(args)==0
 state=json.loads(path.read_text())
 assert state['direct_pending_unreconciled']['legacy_payload']==news(7,'old')
 assert state['aviso_pendente'] and state['aviso_pendente_direto'] is False
 assert calls==[]



def test_specific_direct_pending_survives_temporary_coordinator_mode(harness,monkeypatch):
 source,path,calls,mode,invoke=harness
 direct=[]
 def deliver(*args):direct.append(args);return len(direct)>1
 monkeypatch.setattr(rd,'avisar',deliver)
 args=['--repo',str(path.parent/'project'),'--project','example','--author','test','--notify','other-exec']
 assert rd.main(args)==0
 before=json.loads(path.read_text())
 assert before['aviso_pendente_direto'] is True
 assert invoke()==0
 middle=json.loads(path.read_text())
 assert middle['aviso_pendente_direto'] is True
 assert middle['aviso_direto_payload']==before['aviso_direto_payload']
 assert middle['coordinator_notices']==[]
 assert middle['aviso_pendente'] is True
 assert rd.main(args)==0 and rd.main(args)==0
 assert len(direct)==2 and direct[0]==direct[1]
 final=json.loads(path.read_text())
 assert final['aviso_pendente_direto'] is False and not final['aviso_pendente']
 assert not final['aviso_direto_payload'] and final['coordinator_notices']==[]
 assert calls==[]
