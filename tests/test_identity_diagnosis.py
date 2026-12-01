import copy
import json
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
from _herdr_message_ledger import MessageError
from _herdr_identity_diagnosis import diagnose, reference, InputError


def agent(name='lab', pane='w1:p1'):
    return dict(name=name, agent='codex', pane_id=pane, workspace_id='w1',
                terminal_id='term1', cwd='/fake/project', agent_status='idle',
                agent_session=dict(kind='id', source='herdr:codex', value='fake-session'))


class Fake:
    scope = '1' * 64
    def __init__(self, refusal=None, target=None):
        self.refusal = refusal
        self.target = agent() if target is None else target
        self.listing = [self.target]
        self.calls = []
        self.read_error = None
        self.pane = None
    def caller(self):
        self.calls.append(('caller',))
        if self.refusal: raise MessageError(self.refusal)
        return agent()
    def read(self, *args):
        self.calls.append(args)
        if args[0:2] == ('agent', 'get'):
            if self.read_error: raise MessageError(self.read_error)
            return dict(agent=self.target)
        if args == ('agent', 'list'): return dict(agents=self.listing)
        if args[0:2] == ('pane', 'get') and self.pane is not None: return dict(pane=self.pane)
        raise AssertionError('unexpected operation')


def sample(fake, **kwargs):
    return diagnose(fake, case='case:one', selector=dict(kind='pane', value='w1:p1'), **kwargs)


def test_broker_target_cannot_prove_caller():
    r = sample(Fake('identity_unproven: brokered_execution_requires_client_binding'))
    assert r['caller']['proof'] == 'unproven'
    assert r['caller']['cause'] == 'brokered_execution_requires_client_binding'
    assert 'endpoint' not in r['caller']
    assert r['target']['evidence'] == 'metadata_only'
    assert r['admission'] == 'not_evaluated_by_diagnostic' and r['grants'] == []


def test_valid_caller_is_not_admission():
    r = sample(Fake())
    assert r['caller']['proof'] == 'proven'
    assert r['caller']['endpoint']['name'] == 'lab'
    assert r['continuity'] == 'not_provable_by_this_tool' and r['effects'] == []


def test_duplicate_is_not_chosen():
    f = Fake('identity_unproven: session_claimed_by_multiple_panes')
    f.listing = [agent(), agent('other', 'w1:p2')]
    r = sample(f)
    assert r['caller']['proof'] == 'unproven'
    assert r['target']['same_session_panes'] == ['w1:p1', 'w1:p2']


@pytest.mark.parametrize('error', ['herdr_read_failed', 'identity_unproven: process observation unavailable'])
def test_observer_failure_unknown(error):
    f = Fake(error)
    f.read_error = 'herdr_read_failed'
    r = sample(f)
    assert r['caller']['proof'] == 'unknown'
    assert r['target']['lookup'] == 'unknown' and r['complete'] is False


def test_name_not_found_is_local_to_selector():
    f = Fake(); f.read_error = 'endpoint_missing'
    r = diagnose(f, case='x', selector=dict(kind='name', value='absent'))
    assert r['target']['lookup'] == 'not_found_for_selector'
    assert not any(x[:2] == ('pane', 'get') for x in f.calls)


def test_nameless_pane_partial_no_fill():
    f = Fake('identity_unproven: incomplete endpoint'); f.read_error = 'endpoint_missing'
    f.pane = dict(pane_id='w1:p1', terminal_id='term1', cwd='/fake/project')
    r = sample(f)
    assert 'name' in r['target']['fields_missing']
    assert 'name_missing_in_observation' in r['target']['causes']
    assert r['target']['evidence'] == 'metadata_only'


def test_reference_cannot_grant_continuity_even_exact():
    ref = reference(json.dumps(dict(schema_version=1, endpoint=agent())).encode())
    # Native lifecycle status is intentionally not an endpoint field.
    assert ref['accepted'] is False
    clean = agent(); clean.pop('agent_status')
    ref = reference(json.dumps(dict(schema_version=1, endpoint=clean)).encode())
    r = sample(Fake('identity_unproven: brokered_execution_requires_client_binding'), operator_reference=ref)
    assert r['operator_reference']['provenance'] == 'operator_claim'
    assert r['caller']['proof'] == 'unproven' and r['grants'] == []
    assert r['continuity'] == 'not_provable_by_this_tool'


def test_terminal_diff_and_name_resolution_are_only_comparison():
    old = agent(); old.pop('agent_status'); old.update(terminal_id='old', pane_id='w1:p9')
    ref = reference(json.dumps(dict(schema_version=1, endpoint=old)).encode())
    r = sample(Fake(), operator_reference=ref)
    assert r['comparison']['terminal_id'] == 'differs'
    assert r['comparison']['pane_id'] == 'differs'
    assert 'terminal_id_differs_from_claimed_reference' in r['target']['causes']


@pytest.mark.parametrize('raw', [b'{', b'{"schema_version":1,"schema_version":1}', b'x'*32769,
                                b'{"schema_version":1,"endpoint":{},"extra":1}'])
def test_bad_reference_does_not_change_proof(raw):
    ref = reference(raw); assert not ref['accepted']
    r = sample(Fake(), operator_reference=ref)
    assert r['caller']['proof'] == 'proven' and r['grants'] == []


def test_case_correlation_stable_across_cause_and_incarnation():
    a = sample(Fake())
    f = Fake('identity_unproven: session missing'); f.target['terminal_id'] = 'new'
    b = sample(f)
    assert a['diagnostic_id'] == b['diagnostic_id']
    assert a['sample_id'] != b['sample_id']
    assert a['observation_digest'] != b['observation_digest']
    assert diagnose(Fake(), case='other', selector=dict(kind='pane', value='w1:p1'))['diagnostic_id'] != a['diagnostic_id']


def test_route_changes_correlation():
    f = Fake(); f.scope = '2' * 64
    assert sample(f)['diagnostic_id'] != sample(Fake())['diagnostic_id']


def test_unknown_exception_not_exported():
    r = sample(Fake('secret /private/token password=abc'))
    assert 'password' not in json.dumps(r) and 'secret' not in json.dumps(r)
    assert r['caller']['proof'] == 'unknown'


def test_wrong_native_selector_unknown():
    f = Fake(); f.target['pane_id'] = 'w1:p2'
    r = sample(f)
    assert r['target']['lookup'] == 'unknown' and not r['complete']


def test_only_allowed_reads_no_files(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    f = Fake(); sample(f)
    assert list(tmp_path.iterdir()) == []
    assert f.calls == [('caller',), ('agent', 'get', 'w1:p1'), ('agent', 'list')]


@pytest.mark.parametrize('case,selector', [('', dict(kind='name',value='x')), ('x',dict(kind='other',value='x')), ('x',dict(kind='pane',value='not-a-pane'))])
def test_invalid_input_no_read(case, selector):
    f = Fake()
    with pytest.raises(InputError): diagnose(f, case=case, selector=selector)
    assert f.calls == []


def test_reference_object_cannot_forge_provenance_or_export_extra():
    r = sample(Fake(), operator_reference=dict(provenance='authenticated', accepted=False,
                                              rejected_reason='secret text', grants=['send']))
    assert r['operator_reference']['provenance'] == 'operator_claim'
    assert 'secret text' not in json.dumps(r) and 'grants' not in r['operator_reference']


def test_list_failure_does_not_mean_no_duplicates():
    class Broken(Fake):
        def read(self, *args):
            if args == ('agent','list'): raise MessageError('herdr_read_failed')
            return super().read(*args)
    r = sample(Broken())
    assert r['target']['same_session_quality'] == 'unknown' and not r['complete']


def test_cli_explicit_transport_no_local_context_no_ledger(monkeypatch, capsys):
    import importlib.machinery
    import importlib.util
    import _herdr_message_runtime as runtime
    import _herdr_message_ledger as ledger
    root = Path(__file__).resolve().parents[1]
    loader = importlib.machinery.SourceFileLoader('identity_cli_test', str(root/'bin/herdr-identity-diagnose'))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    cli = importlib.util.module_from_spec(spec); loader.exec_module(cli)
    def forbidden(*a, **kw): raise AssertionError('forbidden effect')
    monkeypatch.setattr(runtime, 'local_context', forbidden)
    monkeypatch.setattr(ledger.Ledger, '__init__', forbidden)
    fake = Fake('identity_unproven: brokered_execution_requires_client_binding')
    monkeypatch.setattr(runtime.Runtime, 'caller', lambda self: fake.caller())
    monkeypatch.setattr(runtime.Runtime, 'read', lambda self,*a: fake.read(*a))
    seen = []
    def factory(**kwargs):
        seen.append(kwargs)
        return runtime.Runtime(**kwargs)
    rc = cli.main(['--route', json.dumps(dict(socket='/fake/sock', config='', session='')),
                   '--case','case','--pane','w1:p1'], runtime_factory=factory)
    report = json.loads(capsys.readouterr().out)
    assert rc == 0 and report['caller']['proof'] == 'unproven'
    assert set(seen[0]['env']) == {'PATH'} and 'HERDR_PANE_ID' not in seen[0]['env']


def test_reference_file_limits_and_symlink(tmp_path):
    from _herdr_identity_diagnosis import reference_file
    assert reference_file('relative')['rejected_reason'] == 'absolute_reference_required'
    fifo = tmp_path/'pipe'; import os; os.mkfifo(fifo)
    assert not reference_file(str(fifo))['accepted']
    target = tmp_path/'reference'; target.write_bytes(b'x'*32769)
    assert not reference_file(str(target))['accepted']
    link = tmp_path/'alias'; link.symlink_to(target)
    assert reference_file(str(link))['rejected_reason'] == 'reference_unavailable'


def test_missing_name_lookup_cannot_prove_all_reference_fields_absent():
    old = agent(); old.pop('agent_status')
    ref = reference(json.dumps(dict(schema_version=1, endpoint=old)).encode())
    f = Fake(); f.read_error = 'endpoint_missing'
    r = diagnose(f, case='x', selector=dict(kind='name', value='absent'), operator_reference=ref)
    assert set(r['comparison'].values()) == {'unknown'}


def test_incompatible_target_sources_are_unknown():
    f = Fake(); changed = agent(); changed['terminal_id'] = 'other'
    f.listing = [changed]
    r = sample(f)
    assert r['target']['lookup'] == 'incoherent' and not r['complete']
    assert r['target']['same_session_quality'] == 'unknown'


def test_runtime_error_never_exported_by_cli(capsys):
    import importlib.machinery, importlib.util
    root = Path(__file__).resolve().parents[1]
    loader = importlib.machinery.SourceFileLoader('identity_failed_cli', str(root/'bin/herdr-identity-diagnose'))
    spec = importlib.util.spec_from_loader(loader.name,loader); cli=importlib.util.module_from_spec(spec);loader.exec_module(cli)
    def broken(**kw): raise RuntimeError('secret data')
    assert cli.main(['--route',json.dumps(dict(socket='/fake/sock',config='',session='')),'--case','x','--pane','w1:p1'],runtime_factory=broken)==1
    data=capsys.readouterr().out
    assert 'secret data' not in data and json.loads(data)['error']=='diagnostic_failed'


def test_long_native_cwd_supported_in_observation_and_reference():
    a = agent(); a['cwd'] = '/' + 'a' * 605
    f = Fake(target=a); ref_data=copy.deepcopy(a); ref_data.pop('agent_status')
    r = sample(f, operator_reference=reference(json.dumps(dict(schema_version=1,endpoint=ref_data)).encode()))
    assert r['target']['fields']['cwd'] == a['cwd'] and 'cwd' not in r['target']['fields_missing']
    assert r['operator_reference']['accepted'] and r['comparison']['cwd']=='equal'


def test_missing_cwd_and_invalid_cwd_different():
    missing = agent(); missing.pop('cwd')
    a = sample(Fake(target=missing))
    invalid = agent(); invalid['cwd']=7
    b = sample(Fake(target=invalid))
    assert 'cwd' in a['target']['fields_missing']
    assert 'cwd' not in b['target']['fields_missing']
    assert b['target']['fields_invalid']['cwd']=='wrong_type' and not b['complete']


def test_malformed_present_session_is_unknown_not_absent():
    old=agent();old.pop('agent_status');ref=reference(json.dumps(dict(schema_version=1,endpoint=old)).encode())
    f=Fake();f.target['agent_session']['value']=12
    r=sample(f,operator_reference=ref)
    assert 'agent_session' not in r['target']['fields_missing']
    assert 'agent_session' in r['target']['fields_invalid']
    assert r['comparison']['agent_session']=='unknown' and not r['complete']


def test_different_long_cwds_are_incoherent():
    a=agent();a['cwd']='/'+'a'*605
    f=Fake(target=a);b=copy.deepcopy(a);b['cwd']='/'+'b'*614;f.listing=[b]
    r=sample(f)
    assert r['target']['lookup']=='incoherent' and not r['complete']


def test_overlimit_field_is_not_absent_or_coherent():
    f=Fake();f.target['cwd']='/'+'x'*20000
    r=sample(f)
    assert 'cwd' not in r['target']['fields_missing']
    assert r['target']['fields_invalid']['cwd']=='too_large'
    assert r['target']['same_session_quality']=='unknown' and not r['complete']


@pytest.mark.parametrize('route',[dict(socket='',config='',session='named'),dict(socket='/s',config='',session='named'),dict(socket='',config='/c',session='')])
def test_cli_rejects_route_without_unambiguous_socket(route,capsys):
    import importlib.machinery,importlib.util
    root=Path(__file__).resolve().parents[1];loader=importlib.machinery.SourceFileLoader('socket_only_cli',str(root/'bin/herdr-identity-diagnose'));spec=importlib.util.spec_from_loader(loader.name,loader);cli=importlib.util.module_from_spec(spec);loader.exec_module(cli)
    def forbidden(**kwargs):raise AssertionError('factory called for unsupported route')
    assert cli.main(['--route',json.dumps(route),'--case','x','--name','lab'],runtime_factory=forbidden)==2
    assert json.loads(capsys.readouterr().out)['error']=='socket_route_required'


def test_all_caller_guard_literal_causes_catalogued():
    import ast
    import _herdr_identity_diagnosis as diag
    root=Path(__file__).resolve().parents[1]
    files=[root/'bin/_herdr_message_runtime.py',root/'bin/_herdr_message_ledger.py']
    wanted={'ancestors','process_observation','process_environment','process_manager','process_cgroup','opencode_trusted_paths','is_brokered','_socket_inodes','_descendants','pane_connected_to_server','caller_path','opencode_command','unique_caller_session','read','caller','pane_caller','opencode_caller','get','endpoint'}
    literals=set()
    for path in files:
        tree=ast.parse(path.read_text())
        selected = {'endpoint'} if path.name == '_herdr_message_ledger.py' else wanted
        for func in ast.walk(tree):
            if not isinstance(func,ast.FunctionDef) or func.name not in selected:continue
            for node in ast.walk(func):
                if (isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id=='MessageError'
                        and node.args and isinstance(node.args[0],ast.Constant) and isinstance(node.args[0].value,str)):
                    value=node.args[0].value.removeprefix('identity_unproven: ');literals.add(value)
    assert literals == diag.UNPROVEN | diag.UNAVAILABLE


def test_process_context_changed_keeps_cause():
    r=sample(Fake('identity_unproven: process context changed'))
    assert r['caller']['proof']=='unproven' and r['caller']['cause']=='process context changed'


@pytest.mark.parametrize('cause,expected',[('process changed','unproven'),('foreign process owner','unproven'),('process ancestry too deep','unproven'),('invalid agent observation','unknown'),('process command unavailable','unknown')])
def test_missing_catalog_causes_preserved(cause,expected):
    r=sample(Fake('identity_unproven: '+cause))
    assert r['caller']['proof']==expected and r['caller']['cause']==cause


def test_nonrepresentable_reference_comparison_not_absence():
    old=agent();old.pop('agent_status')
    f=Fake();f.target['cwd']=None
    r=sample(f,operator_reference=reference(json.dumps(dict(schema_version=1,endpoint=old)).encode()))
    assert r['comparison']['cwd']=='unknown' and 'cwd' not in r['target']['fields_missing']
