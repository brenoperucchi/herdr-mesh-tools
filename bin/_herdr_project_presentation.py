"""New composite openings only. Child journal never migrates a legacy parent."""
import hashlib
import json
from pathlib import Path
import time
import uuid

from _herdr_message_ledger import endpoint
from _herdr_project_cerebro import (Refused,KnownRefusal,OutcomeUnknown,digest,read_private,
                                    write_private,transaction,read_source)
from _herdr_project_strip import BINDING_SCHEMA,snapshot,validate_binding

SCHEMA='herdr.project-presentation/1'
PHASES={'prepared','parent_intent','parent_rejected','parent_pending','parent_update_intent','parent_update_pending','binding_ready','launch_intent','launched',
        'move_intent','attached','without_panel','unknown'}


class Composite:
    # Lock order: child -> parent. Parent methods never acquire the child lock.
    def __init__(self,role,backend,state):
        self.role=role;self.backend=backend;self.state=Path(state)

    def directory(self,config):return self.state/self.role._directory(config).name

    def options(self,value):
        if not isinstance(value,dict) or set(value)!= {'anchor','origin','without','reason'}:
            raise Refused('explicit_presentation_options_required')
        if type(value['without']) is not bool:raise Refused('invalid_presentation_options')
        if value['without']:
            if value['anchor'] is not None or value['origin'] is not None or not isinstance(value['reason'],str) or not 1<=len(value['reason'].strip())<=180:
                raise Refused('explicit_optout_reason_required')
        elif value['anchor'] not in ('papel','coordenador') or value['origin'] not in ('papel','executor','coordenador') or value['reason'] is not None:
            raise Refused('explicit_anchor_and_origin_required')
        return dict(value)

    def load(self,path):
        value=read_private(path)
        try:
            if (value['schema']!=SCHEMA or str(uuid.UUID(value['id']))!=value['id']
                    or value['phase'] not in PHASES or not isinstance(value['config'],dict)):
                raise ValueError()
            self.options(value['options'])
        except (ValueError,KeyError,TypeError,AttributeError) as exc:raise Refused('invalid_panel_receipt') from exc
        return value

    def plan(self,config,options):
        result=self.role.plan(config)
        return dict(code='presentation_plan',role=result,options=self.options(options) if options is not None else None,
                    selection_required=options is None,active=False,goal=False)

    def binding(self,record,parent,live_binding):
        selector=record['options']['origin']
        origin=(parent['target'] if selector=='papel' else live_binding['executor'] if selector=='executor'
                else live_binding['owner'])
        token=digest(dict(domain='herdr.project-origin/1',scope=self.backend.scope,endpoint=origin))
        binding_id=digest(dict(domain=SCHEMA,presentation=record['id'],parent_original=record['parent_original_operation'],
                               target=parent['target'],root=record['config']['root']))
        source=str(Path(record['config']['root'])/'.herdr/project-cerebro'/self.backend.scope/
                   self.role._directory(record['config']).name/'panel-source.json')
        spec=dict(schema=BINDING_SCHEMA,binding_id=binding_id,
                  project={k:record['config'][k] for k in ('root','space')}|dict(id=record['config']['project']),
                  origin=dict(name=origin['name'],kind=origin['agent'],session_ref=token),source=source)
        validate_binding(spec)
        return spec,origin

    def open(self,config,options=None,*,apply=False,rehydrate=False):
        self.role.plan(config)
        if not apply:return self.plan(config,options)
        actor=self.backend.actor();live=self.role._binding(config,actor)
        directory=self.directory(config);path=directory/'current.json'
        refused_parent=(path.exists() and self.load(path)['phase']=='parent_rejected')
        if options is None and (not path.exists() or refused_parent):
            if not path.exists() and directory.exists() and any(p.name!='lock' for p in directory.iterdir()):
                raise Refused('panel_state_lost')
            parent_path=self.role._directory(config)/'current.json'
            if not parent_path.exists():raise Refused('new_open_requires_panel_selection_or_explicit_optout')
            previous=self.role._current_record(parent_path.parent)
            legacy=self.role.open(config,apply=True,rehydrate=rehydrate,expected_operation=previous['id'])
            return dict(legacy,panel_status='legacy_unmanaged',ready=False)
        with transaction(directory):
            created_here=False
            if path.exists():
                record=self.load(path)
                if record['phase']=='parent_rejected':raise Refused('existing_parent_not_adopted')
                selected=record['options'] if options is None else self.options(options)
                if record['config']!=config or record['options']!=selected or self.role.binding_key(live)!=self.role.binding_key(record['owner_binding']):
                    raise Refused('presentation_binding_diverged')
                if record['phase'] in ('parent_intent','parent_update_intent','launch_intent','move_intent','unknown'):
                    return dict(code='unknown',operation=record['id'],phase=record['phase'],retry=False,
                                next_owner=live['owner']['name'],next_action='conferir recibos sem repetir efeitos')
                if record['phase'] in ('attached','without_panel') and not rehydrate:return self.check(config)
                if record['phase']=='attached':
                    current_parent=self.role._current_record(self.role._directory(config))
                    expected,_=self.binding(record,current_parent,live)
                    if expected!=record['binding']:raise Refused('source_contract_changed_rebind_required')
            else:
                selected=self.options(options)
                if any(p.name!='lock' for p in directory.iterdir()):raise Refused('panel_state_lost')
                if (self.role._directory(config)/'current.json').exists():raise Refused('existing_parent_not_adopted')
                if not selected['without']:self.backend.panel_preflight(live,config,selected['anchor'])
                record=dict(schema=SCHEMA,id=str(uuid.uuid4()),config=dict(config),options=selected,
                            phase='prepared',created=time.time(),owner_binding=live)
            def persist(phase):
                record['phase']=phase;write_private(path,record)
            def known_parent(exc,*,allow_queued=None):
                # Only the exclusive parent call can attest which safe operation it created.
                parent_dir=self.role._directory(config)
                with transaction(parent_dir):
                    refused=self.role._current_record(parent_dir)
                    if (getattr(exc,'operation',None)!=refused['id']
                            or getattr(exc,'safe_phase',None)!=refused['phase']
                            or not (refused['phase'] in ('prepared','pane_created','started','seed_submitted','target_ready')
                                    or refused['phase']=='queued' and refused['id']==allow_queued)
                            or refused.get('last_refusal')!=str(exc) or refused['config']!=config
                            or self.role.binding_key(refused['binding'])!=self.role.binding_key(live)):
                        raise Refused('safe_parent_provenance_missing')
                    return refused
            def fresh(*,allow_fiche_change=False):
                observed=self.role._binding(config,self.backend.actor())
                if self.role.binding_key(observed)!=self.role.binding_key(record['owner_binding']):
                    raise KnownRefusal('presentation_authority_changed')
                if record.get('parent_target'):
                    current_parent=self.role._current_record(self.role._directory(config))
                    if (current_parent.get('target')!=record['parent_target'] or
                            current_parent.get('process')!=record['parent_process']):
                        raise KnownRefusal('parent_identity_changed')
                    checking=current_parent
                    if allow_fiche_change:
                        checking=dict(current_parent,source=read_source(current_parent['source']['path']))
                    self.role._refresh(checking,guard=False)
                    if record.get('binding'):
                        current_spec,_=self.binding(record,current_parent,observed)
                        if current_spec!=record['binding'] or endpoint(self.backend.get(record['origin_pin']['name']))!=record['origin_pin']:
                            raise KnownRefusal('source_contract_changed_rebind_required')
                return observed
            def effect(intent,safe,callback):
                persist(intent)
                try:return callback()
                except KnownRefusal as exc:
                    record['last_refusal']=str(exc);persist(safe);raise
                except Exception as exc:
                    persist('unknown');raise OutcomeUnknown(record['id']) from exc
            if record['phase']=='prepared':
                fresh();persist('parent_intent')
                try:result=self.role.open(config,apply=True,create_only=True)
                except KnownRefusal as exc:
                    record['last_refusal']=str(exc)
                    parent_dir=self.role._directory(config)
                    with transaction(parent_dir):
                        parent_path=parent_dir/'current.json'
                        if not parent_path.exists() and not any(p.name!='lock' for p in parent_dir.iterdir()):
                            persist('prepared');raise
                        if parent_path.exists():
                            refused=self.role._current_record(parent_dir)
                            if (getattr(exc,'operation',None)==refused['id']
                                    and getattr(exc,'safe_phase',None)==refused['phase']
                                    and refused['phase'] in ('prepared','pane_created','started','seed_submitted','target_ready')
                                    and refused.get('last_refusal')==str(exc) and refused['config']==config
                                    and self.role.binding_key(refused['binding'])==self.role.binding_key(live)):
                                record['parent_original_operation']=refused['id']
                                record['parent_latest_operation']=refused['id']
                                persist('parent_pending');raise
                    persist('unknown');raise OutcomeUnknown(record['id']) from exc
                except Refused as exc:
                    record['last_refusal']=str(exc)
                    if str(exc)=='existing_parent_not_adopted':
                        record['last_refusal']=str(exc);persist('parent_rejected');raise
                    persist('unknown');raise OutcomeUnknown(record['id']) from exc
                except Exception as exc:
                    persist('unknown');raise OutcomeUnknown(record['id']) from exc
                parent=self.role._current_record(self.role._directory(config))
                if parent['id']!=result.get('operation'):
                    persist('unknown');raise OutcomeUnknown(record['id'])
                record['parent_original_operation']=parent['id'];record['parent_latest_operation']=parent['id']
                created_here=True
                persist('parent_pending')
            else:parent=self.role._current_record(self.role._directory(config))
            if parent['id']!=record['parent_latest_operation']:raise Refused('parent_operation_changed')
            updating=record['phase']=='parent_update_pending' or (rehydrate and record['phase'] in ('attached','without_panel'))
            if updating:
                fresh(allow_fiche_change=rehydrate)
                if record['phase']!='parent_update_pending':
                    record['update_return_phase']=record['phase']
                    record['update_from_operation']=parent['id']
                persist('parent_update_intent')
                try:
                    result=self.role.open(config,apply=True,rehydrate=rehydrate,expected_operation=parent['id'])
                except KnownRefusal as exc:
                    record['last_refusal']=str(exc)
                    if getattr(exc,'before_parent',False):
                        with transaction(self.role._directory(config)):
                            unchanged=self.role._current_record(self.role._directory(config))==parent
                        if unchanged:
                            persist(record['update_return_phase']);raise
                    try:refused=known_parent(exc,allow_queued=record['update_from_operation'])
                    except (OSError,ValueError,KeyError,RuntimeError) as error:
                        persist('unknown');raise OutcomeUnknown(record['id']) from error
                    record['parent_latest_operation']=refused['id']
                    persist(record['update_return_phase'] if refused['phase']=='queued' else 'parent_update_pending');raise
                except Exception as exc:
                    persist('unknown');raise OutcomeUnknown(record['id']) from exc
                parent=self.role._current_record(self.role._directory(config))
                if parent['id']!=result.get('operation') or parent['phase']!='queued':
                    persist('unknown');raise OutcomeUnknown(record['id'])
                record['parent_latest_operation']=parent['id']
                persist(record['update_return_phase'])
            if record['phase'] in ('parent_pending','attached','without_panel'):
                if not created_here and not updating and (record['phase']!='parent_pending' or parent['phase']!='queued'):
                    fresh(allow_fiche_change=rehydrate)
                    self.role.open(config,apply=True,rehydrate=rehydrate,expected_operation=parent['id'])
                    parent=self.role._current_record(self.role._directory(config))
                    record['parent_latest_operation']=parent['id']
                if parent['phase']!='queued':
                    persist('parent_pending');return self.check(config)
                if 'parent_target' in record and (record['parent_target']!=parent['target'] or record['parent_process']!=parent['process']):
                    raise Refused('parent_identity_changed')
                record['parent_target']=parent['target'];record['parent_process']=parent['process']
                if selected['without']:
                    persist('without_panel');return self.check(config)
                spec,origin=self.binding(record,parent,fresh())
                if 'binding' in record and record['binding']!=spec:raise Refused('source_contract_changed_rebind_required')
                record['binding']=spec;record['origin_pin']=origin
                if record['phase']=='attached':persist('attached');return self.check(config)
                record['anchor']=self.backend.panel_anchor(parent,live,selected['anchor'])
                record['binding_path']=str(directory/'binding.json')
                write_private(Path(record['binding_path']),spec)
                record['binding_sha256']=hashlib.sha256(Path(record['binding_path']).read_bytes()).hexdigest()
                persist('binding_ready')
            if record['phase']=='binding_ready':
                fresh()
                record['pane']=effect('launch_intent','binding_ready',lambda:self.backend.panel_launch(
                    record['binding_path'],record['binding_sha256'],record['anchor'],config))
                persist('launched')
            if record['phase']=='launched':
                try:observed=self.backend.panel_observe(record)
                except Exception as exc:
                    persist('unknown');raise OutcomeUnknown(record['id']) from exc
                if not observed['process_observed']:return self.check(config)
                if record.get('renderer_process') is not None and record['renderer_process']!=observed['process']:
                    raise Refused('renderer_process_changed')
                record['renderer_process']=observed['process'];persist('launched')
                fresh()
                record['pane']=effect('move_intent','launched',lambda:self.backend.panel_move(record))
                persist('attached')
            return self.check(config)

    def check(self,config):
        actor=self.backend.actor()
        parent_observed=self.role._current_record(self.role._directory(config))
        if actor==parent_observed.get('target'):
            # Read-only participation, never impersonation of the coordinator.
            # The canonical role check below revalidates the actual target.
            live=parent_observed['binding']
        else:live=self.role._binding(config,actor)
        try:agent=self.role.check(config)
        except (OSError,ValueError,KeyError,RuntimeError) as exc:
            agent=dict(confirmed=False,error=type(exc).__name__)
        result=dict(code='project_presentation_status',presentation_schema=SCHEMA,role=agent,
                    agent_hydrated=(agent.get('ack_matches_operation') is True and agent.get('delivery')=='submitted'
                                    and agent.get('source_is_current') is True),
                    agent_settled=agent.get('turn_settled') is True,panel_opened=False,process_observed=False,
                    source_readable=False,data_unknown=True,ready=False)
        path=self.directory(config)/'current.json'
        if not path.exists():
            directory=path.parent
            lost=directory.exists() and any(p.name!='lock' for p in directory.iterdir())
            return dict(result,panel_status='unknown_receipt_missing' if lost else 'legacy_unmanaged',
                        next_owner=live['owner']['name'],next_action='conferir recibos sem recriar panes' if lost else
                        'manter operação existente; migração não autorizada')
        record=self.load(path)
        if record['config']!=config or self.role.binding_key(live)!=self.role.binding_key(record['owner_binding']):
            raise Refused('presentation_binding_diverged')
        result.update(presentation_operation=record['id'],panel_status=record['phase'],
                      next_owner=live['owner']['name'],next_action='conferir componente pendente')
        if record['phase']=='without_panel':return dict(result,optout_reason=record['options']['reason'],
                                                        completed_without_panel=result['agent_hydrated'])
        if not record.get('pane'):return result
        if record.get('binding_path')!=str(self.directory(config)/'binding.json'):
            raise Refused('panel_binding_path_changed')
        parent=self.role._current_record(self.role._directory(config))
        if parent.get('target')!=record['parent_target'] or parent.get('process')!=record['parent_process']:
            raise Refused('parent_identity_changed')
        spec,_=self.binding(record,parent,live)
        if spec!=record['binding']:raise Refused('source_contract_changed_rebind_required')
        if endpoint(self.backend.get(record['origin_pin']['name']))!=record['origin_pin']:
            raise Refused('source_contract_changed_rebind_required')
        if Path(record['binding_path']).resolve()!=Path(record['binding_path']) or hashlib.sha256(Path(record['binding_path']).read_bytes()).hexdigest()!=record['binding_sha256']:
            raise Refused('binding_file_changed')
        observed=self.backend.panel_observe(record)
        if record.get('renderer_process') is not None and observed['process_observed'] and observed['process']!=record['renderer_process']:
            raise Refused('renderer_process_changed')
        source=snapshot(spec)
        result.update(panel_opened=True,process_observed=observed['process_observed'],
                      source_readable=source.get('source_readable',False),data_unknown=not source['valid'] or source['declared_state']=='unknown',
                      projection=source,frame=observed.get('frame'),source_path=spec['source'],
                      live_panel=observed.get('pane'),projection_binding=spec)
        frame=observed.get('frame')
        frame_ok=bool(frame and frame.get('valid') is True and frame.get('source_sha256')==source['source_sha256']
                      and type(observed.get('viewport_rows')) is int and observed['viewport_rows']>=4
                      and frame.get('rows')==observed['viewport_rows'] and frame.get('columns',0)>=40)
        result['source_data_unknown']=not source['valid'] or source['declared_state']=='unknown'
        result['data_unknown']=result['source_data_unknown'] or not frame_ok or frame.get('data_unknown') is not False
        result['ready']=(result['agent_hydrated'] and record['phase']=='attached' and result['process_observed']
                         and not result['data_unknown'] and frame_ok and not agent.get('participants_unverified'))
        return result
