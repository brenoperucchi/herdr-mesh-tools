"""Static catalog tests: no running agents and no runtime authority inferred."""
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'bin'))
import _herdr_role_catalog as roles


def entry(slug, options=None):
    return (slug, '/projects/'+slug, (slug+'-exec','codex',[]),
            (slug+'-scout','claude',[]), slug, options or {})


def test_optional_supervisor_and_global_reference_do_not_create_agents():
    items=[entry('cerebro',{'supervisor':{'name':'cerebro-sup','kind':'codex'},
                             'global_coordinator':'coordenador'}), entry('other')]
    result=roles.catalog(items, {'name':'coordenador','hosting_space':'cerebro'}, 'a'*64)
    assert result['spaces']['cerebro']['supervisor']['name']=='cerebro-sup'
    assert result['spaces']['cerebro']['supervisor']['preferred_kind']=='codex'
    assert result['spaces']['cerebro']['executor']['name']=='cerebro-exec'
    assert result['spaces']['cerebro']['controller_candidate']=='cerebro-exec'
    assert result['spaces']['cerebro']['reviewers'] is None
    assert result['observation']=='unobserved'
    assert result['spaces']['other']['supervisor'] is None
    assert result['global']['name']=='coordenador' and result['scope']=='a'*64
    assert result['effects']==[]


def test_global_reference_can_be_unavailable_without_creating_it():
    result=roles.catalog([entry('lab',{'global_coordinator':'coordenador'})],None,'a'*64)
    assert result['global'] is None and result['spaces']['lab']['global_reference']=='coordenador'
    assert result['effects']==[]


@pytest.mark.parametrize('case', ['bad_scope','duplicate_space','duplicate_global_name','bad_supervisor','bad_host'])
def test_inconsistent_declarations_fail_closed(case):
    entries=[entry('lab')];global_role={'name':'coordenador','hosting_space':'lab'};scope='a'*64
    if case=='bad_scope':scope='invalid'
    elif case=='duplicate_space':entries.append(entry('lab'))
    elif case=='duplicate_global_name':global_role['name']='lab-exec'
    elif case=='bad_supervisor':entries=[entry('lab',{'supervisor':{'name':'other-sup','kind':'codex'}})]
    elif case=='bad_host':global_role['hosting_space']='unknown'
    with pytest.raises(roles.CatalogError):roles.catalog(entries,global_role,scope)


def test_preferred_kind_is_declaration_not_identity_or_process_creation():
    value=roles.catalog([entry('lab')],
        {'name':'coordenador','hosting_space':'lab','preferred_kind':'claude'},'a'*64)
    assert value['global']['preferred_kind']=='claude' and value['effects']==[]


def test_bootstrap_declares_single_global_without_starting_it(tmp_path, monkeypatch):
    import runpy
    fictitious_home=tmp_path/'home';fictitious_home.mkdir()
    monkeypatch.setenv('HOME',str(fictitious_home))
    path=Path(__file__).resolve().parents[1]/'bin/herdr-bootstrap'
    data=runpy.run_path(str(path))
    result=roles.catalog(data['SPACES'],data['GLOBAL_COORDINATOR'],'a'*64)
    assert result['global']=={'name':'coordenador','hosting_space':'cerebro','preferred_kind':'claude'}
    assert result['observation']=='unobserved' and result['effects']==[]


def test_reviewers_are_explicit_and_not_inferred_from_suffix():
    declared={'lab': {'rev-1': {'name':'legacy-review','kind':'codex'},
                      'rev-2': {'name':'second-review','kind':'claude'}}}
    value=roles.catalog([entry('lab')],None,'a'*64,reviewer_roles=declared)
    assert value['spaces']['lab']['reviewers']['rev-1']['name']=='legacy-review'
    assert value['observation']=='unobserved' and value['effects']==[]


def test_duplicate_reviewer_or_unknown_space_fails_closed():
    reviewer={'rev-1': {'name':'lab-exec','kind':'codex'},
              'rev-2': {'name':'lab-rev-2','kind':'claude'}}
    with pytest.raises(roles.CatalogError):
        roles.catalog([entry('lab')],None,'a'*64,reviewer_roles={'lab':reviewer})
    with pytest.raises(roles.CatalogError):
        roles.catalog([entry('lab')],None,'a'*64,reviewer_roles={'other':reviewer})


def test_present_but_empty_role_is_not_misreported_as_absent():
    with pytest.raises(roles.CatalogError):
        roles.catalog([entry('lab',{'supervisor':None})],None,'a'*64)
    with pytest.raises(roles.CatalogError):
        roles.catalog([entry('lab',{'global_coordinator':None})],None,'a'*64)


def test_catalog_preserves_options_without_mutating_source():
    opts={'lean':True,'additional_repositories':['/projects/other'],
          'supervisor':{'name':'lab-sup','kind':'claude'}, 'global_coordinator':'coordenador'}
    result=roles.catalog([entry('lab',opts)],None,'a'*64)
    assert result['spaces']['lab']['options']==opts
    result['spaces']['lab']['options']['additional_repositories'].append('/mutated')
    assert opts['additional_repositories']==['/projects/other']


@pytest.mark.parametrize('bad', [{'nested': {1:'value'}}, {'nested': (1, 2)}, {'nested': float('nan')}])
def test_catalog_rejects_non_json_options_instead_of_reinterpreting_them(bad):
    with pytest.raises(roles.CatalogError):roles.catalog([entry('lab',bad)],None,'a'*64)


def test_declared_supervisor_requires_explicit_global_parent_reference():
    with pytest.raises(roles.CatalogError,match='parent'):
        roles.catalog([entry('lab',{'supervisor':{'name':'lab-sup','kind':'codex'}})],None,'a'*64)


def test_catalog_cli_is_a_readonly_declared_scope_preview(tmp_path,monkeypatch,capsys):
    import importlib.util
    from importlib.machinery import SourceFileLoader
    import json
    path=Path(__file__).resolve().parents[1]/'bin/herdr-role-catalog'
    loader=SourceFileLoader('role_catalog_cli_test',str(path))
    module=importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name,loader));loader.exec_module(module)
    class Runtime:
        def __init__(self,route):
            assert route=={'socket':'/example/socket','config':'','session':''};self.scope='a'*64
    monkeypatch.setattr(module,'Runtime',Runtime)
    monkeypatch.setattr(module.runpy,'run_path',lambda path:{'SPACES':[entry('lab')],
        'GLOBAL_COORDINATOR':{'name':'coordenador','hosting_space':'lab'}})
    assert module.main(['--route',json.dumps({'socket':'/example/socket','config':'','session':''})])==0
    result=json.loads(capsys.readouterr().out)
    assert result['observation']=='unobserved' and result['route_verification']=='not_observed'
    assert result['effects']==[] and result['global']['name']=='coordenador'
    assert not list(tmp_path.iterdir())
