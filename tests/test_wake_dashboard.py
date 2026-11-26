import sys,json,copy
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bin'))
import _herdr_wake_dashboard as d
BOOT="11111111-2222-3333-4444-555555555555"


def cycle(at=1000,action='wait',reason='collecting_evidence',kind='idle',number=1):
    return {'schema':'herdr-spaces-wake-summary-v1','mode':'dry-run','boot':BOOT,'cycles':number,'finished_at':at,'next_expected_at':at+300,'rows':[{'space':'lastro-rust','incident':'incident','kind':kind,'action':action,'reason':reason}]}


def state_for(c):
    return {'finished_at':c['finished_at'],'cycles':c['cycles'],'boot':c['boot'],'observations':{'lastro-rust':{'binding':'opaque','step':'step','availability':'stopped','boot':BOOT,'last':1000,'since':0,'intervals':3}},'incidents':{},'schema':'herdr-spaces-wake-state-v1','mode':c['mode'],'_vigia_generation_verified':True}


def test_unknown_missing_details_are_not_invented():
    r=d.project_cycle(cycle(),None)['rows'][0]
    assert r['agent'] is None and r['parado_desde'] is None and r['esquecido_min'] is None


def test_simulation_is_not_real_delivery():
    c=cycle(action='would_touch',reason='idle_over_threshold');s=state_for(c)
    s['incidents']['incident']={'space':'lastro-rust','binding':'opaque','attempts':[{'at':1000,'outcome':'simulated'}]}
    row=d.project_cycle(c,s)['rows'][0]
    assert row['decision']=='simulacao' and row['received'] is False and row['esquecido_min']==0


def test_forgotten_only_with_evidence_and_without_valid_block():
    c=cycle();s=state_for(c)
    assert d.project_cycle(c,s)['rows'][0]['esquecido_min']==pytest.approx(1000/60)
    c['rows'][0]['reason']='guard_refused'
    assert d.project_cycle(c,s)['rows'][0]['esquecido_min']==0


def test_history_never_gets_current_details():
    c=cycle();s=state_for(c);s['cycles']=99
    assert d.project_cycle(c,s)['rows'][0]['parado_desde'] is None


def test_journal_measures_service_duration_and_rejects_bad_rows():
    c=cycle();raw=[{'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'1000000','MESSAGE':'Starting unit'}, {'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'2000000','MESSAGE':json.dumps(c)}, {'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'4000000','MESSAGE':'Finished unit'}]
    values,errors=d.decode_journal([json.dumps(x) for x in raw]+['bad'])
    assert values[0]['duration_seconds']==3 and errors


def test_stale_health_without_coordinator_and_problem_filter():
    c=cycle();view=d.dashboard([d.project_cycle(c)],now=1901,boot=BOOT)
    assert not view['healthy'] and '15 min' in d.render(view)
    assert '\x1b[31m' in d.render(view,color=True)
    assert d.dashboard([d.project_cycle(c)],now=1100,boot='new')['healthy'] is False


def test_log_idempotent_and_private(tmp_path):
    p=tmp_path/'private/log.jsonl';rows=d.records(d.project_cycle(cycle(action='would_touch')))
    assert d.append_log(p,rows)==len(rows)
    assert d.append_log(p,rows)==0
    assert p.stat().st_mode&0o077==0
    assert all(json.loads(x)['schema']=='herdr-wake-vigia-log-v1' for x in p.read_text().splitlines())


def test_log_symlink_refused(tmp_path):
    p=tmp_path/'private';p.mkdir(mode=0o700)
    other=tmp_path/'outside';other.write_text('')
    alias=p/'log.jsonl';alias.symlink_to(other)
    with pytest.raises((OSError,ValueError)):d.append_log(alias,[])
    assert other.read_text()==''


@pytest.mark.parametrize('number',[174,176,177])
def test_lastro_replay_late_touch_and_review_intervals(number):
    c=cycle(action='would_touch',kind='review');c['rows'][0]['review_round']=f'lastro-rust-{number}'
    view=d.dashboard([d.project_cycle(c)],now=1000,boot=BOOT)
    text=d.render(view)
    assert f'lastro-rust-{number}' in text and 'simul' in text.lower()
    assert view['reviews'][0]['published_at'] is None


def test_terminal_escapes_never_render():
    c=cycle();c['rows'][0]['space']='evil\x1b[2J\nname'
    assert '\x1b' not in d.render(d.dashboard([d.project_cycle(c)],now=1000,boot=BOOT))


def test_log_corruption_never_overwrites_history(tmp_path):
    p=tmp_path/'private/log.jsonl';d.append_log(p,[])
    p.write_text('{\n')
    with pytest.raises(ValueError):d.append_log(p,d.records(d.project_cycle(cycle())))
    assert p.read_text()=='{\n'


def test_journal_boot_mismatch_is_not_evidence():
    row={'_BOOT_ID':'wrong','__REALTIME_TIMESTAMP':'1000000','MESSAGE':json.dumps(cycle())}
    values,errors=d.decode_journal([json.dumps(row)])
    assert not values and errors


def test_real_receipt_never_claims_work_completed():
    c=cycle(action='submitted');c['mode']='emit'
    row=d.project_cycle(c)['rows'][0]
    assert row['received'] and row['delivery_proof']=='submission_receipt_not_consumption'
    assert row['reaction_seen_at'] is None


def test_cli_fixture_and_log_do_not_contact_herdr(tmp_path,monkeypatch,capsys):
    import runpy,time
    monkeypatch.setenv('HOME',str(tmp_path))
    cli=runpy.run_path(str(Path(__file__).resolve().parents[1]/'bin/herdr-spaces-vigia'))
    folder=tmp_path/'state';folder.mkdir(mode=0o700)
    boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    c=cycle(at=time.time());c['boot']=boot
    s=state_for(c);s['observations']['lastro-rust']['boot']=boot
    (folder/'state.json').write_text(json.dumps(s));(folder/'summary.json').write_text(json.dumps(c))
    (folder/'escalations.json').write_text(json.dumps({'schema':'herdr-spaces-wake-alerts-v1','itens':[]}))
    registry=tmp_path/'registry.json';registry.write_text(json.dumps({'spaces':[]}))
    journal=tmp_path/'journal.jsonl';journal.write_text(json.dumps({'_BOOT_ID':boot.replace('-',''),'__REALTIME_TIMESTAMP':str(int(c['finished_at']*1000000)),'MESSAGE':json.dumps(c)})+'\n')
    cli['main'].__globals__['journal_lines']=lambda:pytest.fail('real journal called')
    args=['--once','--json','--state-dir',str(folder),'--registry',str(registry),'--journal-file',str(journal)]
    assert cli['main'](args)==0
    view=json.loads(capsys.readouterr().out)
    assert view['healthy'] and (folder/'vigia.jsonl').exists()
    before=(folder/'vigia.jsonl').read_bytes();assert cli['main'](args)==0
    assert (folder/'vigia.jsonl').read_bytes()==before


def test_review_waiting_its_first_cycle_is_not_forgotten():
    c=cycle(kind='review');s=state_for(c);s['observations']['lastro-rust']['review_since']=990
    assert d.project_cycle(c,s)['rows'][0]['esquecido_min']==0


def test_duration_prefers_same_boot_monotonic_over_civil_jump():
    c=cycle();lines=[{'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'1000000','__MONOTONIC_TIMESTAMP':'1000000','MESSAGE':'Starting unit'},
      {'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'2000000','__MONOTONIC_TIMESTAMP':'2000000','MESSAGE':json.dumps(c)},
      {'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'3604000000','__MONOTONIC_TIMESTAMP':'4000000','MESSAGE':'Finished unit'}]
    result,_=d.decode_journal([json.dumps(x) for x in lines])
    assert result[0]['duration_seconds']==3


def test_real_uuid_boot_representations_match():
    c=cycle();c['boot']='ea7981a2-794c-45b5-b54b-427b660475d4'
    row={'_BOOT_ID':c['boot'].replace('-',''),'__REALTIME_TIMESTAMP':'1000000','MESSAGE':json.dumps(c)}
    values,errors=d.decode_journal([json.dumps(row)])
    assert len(values)==1 and not errors


def test_failed_cycle_is_preserved_after_good_cycle():
    raw=[{'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'1000000','MESSAGE':'Starting unit'},
         {'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'2000000','MESSAGE':'{"code":"wake_failed"}'},
         {'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'3000000','MESSAGE':'Failed to start unit'},
         {'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'4000000','MESSAGE':json.dumps(cycle())}]
    values,_=d.decode_journal([json.dumps(x) for x in raw])
    projected=[d.project_cycle(v) for v in values]
    assert any(r['event']=='cycle_failed' for c in projected for r in d.records(c))
    assert 'FALHOU' in d.render(d.dashboard(projected,now=1000,boot=BOOT))


def test_old_unknown_visible_beside_human_row():
    c=cycle(action='human',reason='human_item_recorded',kind='human');s=state_for(c)
    s['incidents']['old']={'space':'lastro-rust','binding':'opaque','resolved':False,'attempts':[{'at':900,'outcome':'unknown'}]}
    view=d.dashboard([d.project_cycle(c,s)],now=1000,boot=BOOT,pending=d.pending_records(s,[]))
    assert view['pending'] and 'incerto' in d.render(view,problems=True)


def test_torn_tail_recovery_preserves_complete_lines(tmp_path):
    p=tmp_path/'private/log.jsonl';rows=d.records(d.project_cycle(cycle()))
    d.append_log(p,rows);before=p.read_bytes()
    with p.open('ab') as f:f.write(b'{"partial"')
    assert d.append_log(p,[])>=0
    assert p.read_bytes().startswith(before)
    assert b'log_tail_recovered' in p.read_bytes()
    assert list(p.parent.glob('*.tail-*'))


def test_intermediate_state_is_not_attributed_to_old_summary(tmp_path):
    import runpy,os
    cli=runpy.run_path(str(Path(__file__).resolve().parents[1]/'bin/herdr-spaces-vigia'))
    c=cycle();s=state_for(c)
    p=tmp_path/'summary.json';q=tmp_path/'state.json'
    q.write_text(json.dumps(s));p.write_text(json.dumps(c))
    registry=tmp_path/'registry.json';registry.write_text('{"spaces":[]}')
    _,ready,_,_=cli['load_current'](tmp_path,registry)
    assert ready['_vigia_generation_verified']
    s['observations']['lastro-rust']['last']+=300
    q.write_text(json.dumps(s))
    summary,current,_,errors=cli['load_current'](tmp_path,registry)
    assert errors and not current['_vigia_generation_verified']
    assert d.project_cycle(summary,current)['rows'][0]['esquecido_min'] is None
    s['mode']='emit';q.write_text(json.dumps(s));p.write_text(json.dumps(c))
    assert not cli['load_current'](tmp_path,registry)[1]['_vigia_generation_verified']


@pytest.mark.parametrize('bad',[[],None])
def test_cli_invalid_health_source_is_diagnostic_not_traceback(tmp_path,monkeypatch,capsys,bad):
    import runpy,time
    monkeypatch.setenv('HOME',str(tmp_path))
    cli=runpy.run_path(str(Path(__file__).resolve().parents[1]/'bin/herdr-spaces-vigia'))
    c=cycle(time.time());c['boot']=Path('/proc/sys/kernel/random/boot_id').read_text().strip();s=state_for(c)
    (tmp_path/'state.json').write_text(json.dumps(s));(tmp_path/'summary.json').write_text(json.dumps(c))
    (tmp_path/'escalations.json').write_text(json.dumps(bad))
    registry=tmp_path/'registry.json';registry.write_text('{"spaces":[]}')
    journal=tmp_path/'journal.jsonl';journal.write_text('')
    assert cli['main'](['--once','--json','--no-log','--state-dir',str(tmp_path),'--registry',str(registry),'--journal-file',str(journal)])==1
    output=json.loads(capsys.readouterr().out)
    assert not output['healthy'] and output['errors']


def test_missing_finish_never_fabricates_duration():
    raw=[{'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'1000000','MESSAGE':'Starting unit'},
         {'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'2000000','MESSAGE':json.dumps(cycle())},
         {'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'300000000','MESSAGE':'Starting unit'}]
    values,_=d.decode_journal([json.dumps(x) for x in raw])
    assert all(v.get('duration_seconds') is None for v in values)


def test_manual_log_limit_preserves_history(tmp_path,monkeypatch):
    p=tmp_path/'private/log.jsonl';rows=d.records(d.project_cycle(cycle()))
    d.append_log(p,rows);old=p.read_bytes()
    monkeypatch.setattr(d,'MAX_LOG',len(old)+1)
    with pytest.raises(ValueError):d.append_log(p,d.records(d.project_cycle(cycle(number=2))))
    assert p.read_bytes()==old


def test_stable_log_lock_refuses_competing_writer(tmp_path):
    import fcntl,os
    folder=tmp_path/'private';folder.mkdir(mode=0o700)
    path=folder/'log.jsonl';fd=os.open(str(path)+'.lock',os.O_CREAT|os.O_RDWR,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):d.append_log(path,[])
    finally:os.close(fd)


def test_no_log_reread_without_new_cycle(tmp_path,monkeypatch,capsys):
    import runpy,time
    monkeypatch.setenv('HOME',str(tmp_path))
    cli=runpy.run_path(str(Path(__file__).resolve().parents[1]/'bin/herdr-spaces-vigia'))
    c=cycle(time.time());c['boot']=Path('/proc/sys/kernel/random/boot_id').read_text().strip();s=state_for(c)
    (tmp_path/'state.json').write_text(json.dumps(s));(tmp_path/'summary.json').write_text(json.dumps(c))
    (tmp_path/'escalations.json').write_text('{"schema":"herdr-spaces-wake-alerts-v1","itens":[]}')
    reg=tmp_path/'reg.json';reg.write_text('{"spaces":[]}');journal=tmp_path/'journal.jsonl';journal.write_text('')
    calls=[];cli['main'].__globals__['append_log']=lambda *a:calls.append(1)
    sleeps=[]
    def pause(*a):
        sleeps.append(1)
        if len(sleeps)==2:raise KeyboardInterrupt()
    monkeypatch.setattr(time,'sleep',pause)
    assert cli['main'](['--state-dir',str(tmp_path),'--registry',str(reg),'--journal-file',str(journal)])==0
    assert len(calls)==1


def test_in_progress_is_transient_not_failed_health_or_persistent_event():
    raw={'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'1000000','MESSAGE':'Starting unit'}
    c=d.project_cycle(d.decode_journal([json.dumps(raw)])[0][0])
    view=d.dashboard([c],now=2,boot=BOOT)
    assert view['healthy'] and 'andamento' in view['health_reason']
    assert not d.records(c)


def test_health_item_is_not_an_escalations_file_event():
    assert not d.pending_records(None,[{'id':'wake-cycle-unavailable','space_id':'herdr-mesh-tools'}])


def test_in_flight_is_not_reported_as_unknown():
    state={'incidents':{'k':{'space':'lastro-rust','attempts':[{'outcome':'in_flight'}]}}}
    assert d.pending_records(state,[])[0]['kind']=='submission_in_flight'
    state['incidents']['k']['attempts'][0]['outcome']='unknown'
    assert d.pending_records(state,[])[0]['kind']=='effect_uncertain'


def test_no_duration_when_start_was_not_observed():
    raw=[{'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'2000000','MESSAGE':'{"code":"wake_failed"}'},
         {'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':'3000000','MESSAGE':'Failed to start unit'}]
    c=d.decode_journal([json.dumps(x) for x in raw])[0][0]
    assert c.get('duration_seconds') is None


def test_tail_repair_capacity_refusal_leaves_original_untouched(tmp_path,monkeypatch):
    p=tmp_path/'private/log.jsonl';d.append_log(p,d.records(d.project_cycle(cycle())))
    with p.open('ab') as f:f.write(b'{"tail"')
    original=p.read_bytes();monkeypatch.setattr(d,'MAX_LOG',len(original)+1)
    with pytest.raises(ValueError):d.append_log(p,[])
    assert p.read_bytes()==original


def test_tail_repair_crash_before_publish_keeps_original(tmp_path,monkeypatch):
    p=tmp_path/'private/log.jsonl';d.append_log(p,d.records(d.project_cycle(cycle())))
    with p.open('ab') as f:f.write(b'{"tail"')
    original=p.read_bytes()
    with monkeypatch.context() as context:
        context.setattr(d.os,'replace',lambda *a:(_ for _ in ()).throw(OSError('injected')))
        with pytest.raises(OSError):d.append_log(p,[])
    assert p.read_bytes()==original
    d.append_log(p,[])
    assert p.read_bytes().startswith(original[:original.rfind(b'\n')+1])
    assert p.read_bytes().count(b'log_tail_recovered')==1


def test_follow_sees_failed_cycle_without_new_summary(tmp_path,monkeypatch,capsys):
    import runpy,time
    monkeypatch.setenv('HOME',str(tmp_path))
    cli=runpy.run_path(str(Path(__file__).resolve().parents[1]/'bin/herdr-spaces-vigia'))
    c=cycle(time.time());c['boot']=Path('/proc/sys/kernel/random/boot_id').read_text().strip();s=state_for(c)
    (tmp_path/'state.json').write_text(json.dumps(s));(tmp_path/'summary.json').write_text(json.dumps(c))
    (tmp_path/'escalations.json').write_text('{"schema":"herdr-spaces-wake-alerts-v1","itens":[]}')
    reg=tmp_path/'reg.json';reg.write_text('{"spaces":[]}');j=tmp_path/'journal.jsonl'
    base={'_BOOT_ID':c['boot'].replace('-',''),'__REALTIME_TIMESTAMP':str(int(c['finished_at']*1e6)),'MESSAGE':json.dumps(c)}
    j.write_text(json.dumps(base)+'\n');calls=[]
    def pause(*args):
        calls.append(1)
        if len(calls)>1:raise KeyboardInterrupt()
        with j.open('a') as f:
            for idx,msg in enumerate(['Starting unit','{"code":"wake_failed"}','Failed to start unit'],1):
                f.write(json.dumps({**base,'__REALTIME_TIMESTAMP':str(int(c['finished_at']*1e6)+idx*1000000),'MESSAGE':msg})+'\n')
    monkeypatch.setattr(time,'sleep',pause)
    assert cli['main'](['--json','--state-dir',str(tmp_path),'--registry',str(reg),'--journal-file',str(j)])==0
    views=[json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert views[-1]['latest']['cycle_status']=='failed' and 'falhou' in views[-1]['health_reason']
    assert b'cycle_failed' in (tmp_path/'vigia.jsonl').read_bytes()


@pytest.mark.parametrize('timestamp',['invalid',None,{}])
def test_invalid_summary_timestamp_does_not_crash_beside_good_journal(tmp_path,monkeypatch,capsys,timestamp):
    import runpy,time
    monkeypatch.setenv('HOME',str(tmp_path))
    cli=runpy.run_path(str(Path(__file__).resolve().parents[1]/'bin/herdr-spaces-vigia'))
    c=cycle(time.time());c['boot']=Path('/proc/sys/kernel/random/boot_id').read_text().strip();s=state_for(c)
    (tmp_path/'state.json').write_text(json.dumps(s));bad=copy.deepcopy(c);bad['finished_at']=timestamp
    (tmp_path/'summary.json').write_text(json.dumps(bad));(tmp_path/'escalations.json').write_text('{"schema":"herdr-spaces-wake-alerts-v1","itens":[]}')
    reg=tmp_path/'reg.json';reg.write_text('{"spaces":[]}');j=tmp_path/'journal.jsonl'
    j.write_text(json.dumps({'_BOOT_ID':c['boot'].replace('-',''),'__REALTIME_TIMESTAMP':str(int(c['finished_at']*1e6)),'MESSAGE':json.dumps(c)})+'\n')
    assert cli['main'](['--once','--json','--no-log','--state-dir',str(tmp_path),'--registry',str(reg),'--journal-file',str(j)])==1
    view=json.loads(capsys.readouterr().out)
    assert not view['healthy'] and view['errors'] and len(view['cycles'])==1


def test_late_duration_has_append_only_idempotent_evidence(tmp_path):
    c=cycle();first=d.project_cycle(c);p=tmp_path/'private/log.jsonl'
    d.append_log(p,d.records(first))
    c.update(duration_seconds=1.25,duration_source='systemd_monotonic_start_to_finish')
    later=d.project_cycle(c);d.append_log(p,d.records(later));d.append_log(p,d.records(later))
    values=[json.loads(x) for x in p.read_text().splitlines()]
    assert len([v for v in values if v['event']=='space_cycle'])==1
    assert len([v for v in values if v['event']=='cycle_duration_observed'])==1


def test_current_counter_wins_after_civil_clock_reversal():
    old=cycle(at=2000,number=1);new=cycle(at=1000,number=2)
    view=d.dashboard([d.project_cycle(old),d.project_cycle(new)],now=1100,boot=BOOT)
    assert view['latest']['number']==new['cycles'] and view['healthy']
    assert view['latest']['mode']==new['mode']
    # Even a caller that gives reverse civil order cannot make the older counter current.
    view=d.dashboard([d.project_cycle(new),d.project_cycle(old)],now=1100,boot=BOOT)
    assert view['latest']['number']==2


def test_old_boot_with_future_civil_time_never_hides_current_boot():
    previous=cycle(at=999999,number=100);previous['boot']='22222222-3333-4444-5555-666666666666'
    current=cycle(at=1000,number=2)
    view=d.dashboard([d.project_cycle(current),d.project_cycle(previous)],now=1100,boot=BOOT)
    assert view['latest']['boot']==BOOT and view['healthy']


def test_follow_records_late_finish_without_duplicate_space_cycles(tmp_path,monkeypatch,capsys):
    import runpy,time
    monkeypatch.setenv('HOME',str(tmp_path))
    cli=runpy.run_path(str(Path(__file__).resolve().parents[1]/'bin/herdr-spaces-vigia'))
    c=cycle(time.time());c['boot']=Path('/proc/sys/kernel/random/boot_id').read_text().strip();s=state_for(c)
    (tmp_path/'state.json').write_text(json.dumps(s));(tmp_path/'summary.json').write_text(json.dumps(c))
    (tmp_path/'escalations.json').write_text('{"schema":"herdr-spaces-wake-alerts-v1","itens":[]}')
    reg=tmp_path/'reg.json';reg.write_text('{"spaces":[]}');j=tmp_path/'journal.jsonl'
    def row(msg,at,mono):return {'_BOOT_ID':c['boot'].replace('-',''),'__REALTIME_TIMESTAMP':str(int(at*1e6)),'__MONOTONIC_TIMESTAMP':str(mono),'MESSAGE':msg}
    j.write_text('\n'.join(json.dumps(v) for v in [row('Starting unit',c['finished_at']-1,1000000),row(json.dumps(c),c['finished_at'],2000000)])+'\n')
    sleeps=[]
    def pause(*a):
        sleeps.append(1)
        if len(sleeps)==2:raise KeyboardInterrupt()
        with j.open('a') as f:f.write(json.dumps(row('Finished unit',c['finished_at']+1,3000000))+'\n')
    monkeypatch.setattr(time,'sleep',pause)
    args=['--json','--state-dir',str(tmp_path),'--registry',str(reg),'--journal-file',str(j)]
    assert cli['main'](args)==0
    views=[json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert views[0]['latest']['duration_seconds'] is None
    assert views[1]['latest']['duration_seconds']==2
    assert cli['main'](args+['--once'])==0
    values=[json.loads(x) for x in (tmp_path/'vigia.jsonl').read_text().splitlines()]
    assert len([v for v in values if v['event']=='space_cycle'])==1
    assert len([v for v in values if v['event']=='cycle_duration_observed'])==1


@pytest.mark.parametrize('reset,snapshot_missing',[(False,False),(True,False),(True,True)])
def test_cli_selects_current_counter_after_civil_reversal(tmp_path,monkeypatch,capsys,reset,snapshot_missing):
    import runpy,time
    monkeypatch.setenv('HOME',str(tmp_path));monkeypatch.setattr(time,'time',lambda:1100)
    cli=runpy.run_path(str(Path(__file__).resolve().parents[1]/'bin/herdr-spaces-vigia'))
    boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    old=cycle(at=2000,number=20 if reset else 1);old['boot']=boot
    new=cycle(at=1000,number=1 if reset else 2);new['boot']=boot
    if reset:new['mode']='emit'
    s=state_for(new)
    (tmp_path/'state.json').write_text(json.dumps(s));(tmp_path/'summary.json').write_text(json.dumps(new))
    (tmp_path/'escalations.json').write_text('{"schema":"herdr-spaces-wake-alerts-v1","itens":[]}')
    reg=tmp_path/'reg.json';reg.write_text('{"spaces":[]}');j=tmp_path/'journal.jsonl'
    j.write_text('\n'.join(json.dumps({'_BOOT_ID':boot.replace('-',''),'__REALTIME_TIMESTAMP':str(c['finished_at']*1000000),'__MONOTONIC_TIMESTAMP':str(n*1000000),'MESSAGE':json.dumps(c)}) for n,c in ([(1,old)] if snapshot_missing else [(1,old),(2,new)]))+'\n')
    assert cli['main'](['--once','--json','--no-log','--state-dir',str(tmp_path),'--registry',str(reg),'--journal-file',str(j)])==0
    view=json.loads(capsys.readouterr().out)
    assert view['latest']['number']==new['cycles'] and view['healthy']
    assert view['latest']['mode']==new['mode']


def test_counter_reset_for_emit_does_not_choose_old_dry_run():
    raw=[]
    for number,mode,mono in [(288,'dry-run',100),(1,'emit',200),(2,'emit',300),(3,'emit',400)]:
        c=cycle(at=mono,number=number);c['mode']=mode
        raw.append(json.dumps({'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':str(mono*1000000),'__MONOTONIC_TIMESTAMP':str(mono*1000000),'MESSAGE':json.dumps(c)}))
    values,_=d.decode_journal(raw)
    view=d.dashboard([d.project_cycle(c) for c in values],now=450,boot=BOOT)
    assert view['latest']['mode']=='emit' and view['latest']['number']==3 and view['healthy']
    assert 'SIMULAÇÃO' not in d.render(view)


def test_different_modes_do_not_collide_with_identical_counter_and_time():
    observation=cycle();emission=copy.deepcopy(observation);emission['mode']='emit'
    assert d.cycle_id(observation)!=d.cycle_id(emission)


def test_lifecycle_order_uses_monotonic_across_counter_reset():
    old=cycle(at=2000,number=20);first=cycle(at=1000,number=1);first['mode']='emit'
    second=cycle(at=1100,number=2);second['mode']='emit'
    rows=[]
    for mono,message in [(10,json.dumps(old)),(20,json.dumps(first)),(21,'Starting unit'),(22,'{"code":"wake_failed"}'),(23,'Failed to start unit'),(30,json.dumps(second))]:
        rows.append(json.dumps({'_BOOT_ID':BOOT.replace('-',''),'__REALTIME_TIMESTAMP':str((1000+mono)*1000000),'__MONOTONIC_TIMESTAMP':str(mono*1000000),'MESSAGE':message}))
    values,_=d.decode_journal(rows)
    view=d.dashboard([d.project_cycle(v) for v in values],now=1150,boot=BOOT)
    assert [c['number'] for c in view['cycles']]==[20,1,None,2]
    assert view['latest']['mode']=='emit' and view['healthy']
