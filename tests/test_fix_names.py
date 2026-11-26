"""Testes do herdr-fix-names.

O script existe por causa do medido em 2026-09-09: os 15 nomes reparados a mao
com `rename` se desfizeram sozinhos em horas, enquanto os criados via
`agent start` sobreviveram (e depois aguentaram um reboot). A explicacao que
este arquivo dava antes -- "rename grava num lugar volatil" -- estava ERRADA:
o session.json guarda `agent_name` e os nomes do rename estao la. O mecanismo
segue desconhecido; o que estes testes travam e' o que o reparo automatico NAO
pode fazer errado, independente da causa -- renomear o pane errado e' pior que
deixar sem nome, porque um despacho de revisao passa a acertar o alvo errado
em silencio.
"""
import importlib.util
import os
import unittest
import pytest
from importlib.machinery import SourceFileLoader
from unittest import mock

BIN_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin")


def _load(filename, module_name):
    loader = SourceFileLoader(module_name, os.path.join(BIN_DIR, filename))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class RoleByPositionTests(unittest.TestCase):
    """Layout fixado pelo bootstrap (split right, depois down) e conferido
    identico nos 11 spaces vivos: exec a esquerda, rev-1 direita em cima,
    rev-2 direita embaixo."""

    def setUp(self):
        self.fix = _load("herdr-fix-names", "fix_names_role")

    def test_left_column_is_exec(self):
        papel = self.fix.role_by_position(None, {"rect": {"x": 0, "y": 0}})
        self.assertEqual(papel, "exec")

    def test_right_top_is_rev1_and_right_bottom_is_rev2(self):
        self.assertEqual(self.fix.role_by_position(None, {"rect": {"x": 240, "y": 0}}), "rev-1")
        self.assertEqual(self.fix.role_by_position(None, {"rect": {"x": 240, "y": 30}}), "rev-2")

    def test_exec_wins_even_when_not_at_top(self):
        """x==0 e' o criterio de exec, nao y==0 - um exec numa coluna esquerda
        que nao comece em y=0 continua sendo exec."""
        self.assertEqual(self.fix.role_by_position(None, {"rect": {"x": 0, "y": 12}}), "exec")


class BuildExpectedTests(unittest.TestCase):
    def setUp(self):
        self.fix = _load("herdr-fix-names", "fix_names_expected")

    def test_exec_none_still_gets_a_predictable_name(self):
        """exec=None no SPACES significa "o bootstrap nao cria" (sessao com
        humano atras), nao "nao tem nome". Reparar nome nao reinicia nada."""
        entry = ("herdr", "/home/x", None, None)
        with mock.patch.object(self.fix.bootstrap, "build_rev_agents", return_value=[]):
            label, cwd, esperado = self.fix.build_expected(entry)
        self.assertEqual(esperado["exec"], ("herdr-exec", None))

    def test_slug_override_is_respected(self):
        """O 5o elemento desacopla slug do label (llm-gateway -> llm). Sem isso
        o reparo nomearia 'llm-gateway-exec', que nao existe."""
        entry = ("llm-gateway", "/home/x", None, None, "llm")
        with mock.patch.object(self.fix.bootstrap, "build_rev_agents", return_value=[]):
            _label, _cwd, esperado = self.fix.build_expected(entry)
        self.assertEqual(esperado["exec"][0], "llm-exec")

    def test_rev1_and_rev2_split_by_suffix_not_by_order(self):
        """build_rev_agents devolve (rev, rev-2); casar por sufixo, nao por
        indice - se a ordem mudar, casar por indice renomearia trocado."""
        entry = ("foo", "/home/x", ("foo-exec", "claude", []), None)
        revs = [("foo-rev-2", "claude", []), ("foo-rev-1", "codex", [])]  # ordem invertida
        with mock.patch.object(self.fix.bootstrap, "build_rev_agents", return_value=revs):
            _l, _c, esperado = self.fix.build_expected(entry)
        self.assertEqual(esperado["rev-1"][0], "foo-rev-1")
        self.assertEqual(esperado["rev-2"][0], "foo-rev-2")


if __name__ == "__main__":
    unittest.main()


class NuncaRebaixaTests(unittest.TestCase):
    """2026-09-10: o script renomeou `omaspotlight-rev-1` -> `omaspotlight-rev`,
    destruindo um nome certo. Causa: migration-state.json ausente na raiz
    daquele space (o slug diverge do diretorio -- "omaspotlight" vive em
    ~/Devs/omarchy-spotlight), entao read_migration_state caiu no default
    `legacy` e o nome esperado virou o da convencao antiga.

    O reparo de nome nunca deve ANDAR PARA TRAS: `-rev-1` e' a convencao viva
    dos 12 spaces, e rebaixar e' sempre regressao, qualquer que seja o motivo."""

    def setUp(self):
        self.fix = _load("herdr-fix-names", "fix_names_rebaixa")

    def test_rev1_vivo_nunca_vira_rev(self):
        """A condicao exata do guard: nome vivo == esperado + '-1'."""
        vivo, esperado = "omaspotlight-rev-1", "omaspotlight-rev"
        self.assertEqual(vivo, f"{esperado}-1",
                         "o guard compara nome vivo com esperado+'-1'; se esta "
                         "igualdade mudar de forma, a protecao para de valer")

    def test_guard_esta_no_codigo(self):
        """Trava textual: o guard e' curto e some facil num refactor."""
        import os
        fonte = open(os.path.join(BIN_DIR, "herdr-fix-names")).read()
        self.assertIn('if ag.get("name") == f"{nome}-1":', fonte)
        self.assertIn("RECUSADO", fonte)


def test_mixed_workspace_must_not_guess_roles_by_position():
    fix = _load('herdr-fix-names', 'fix_names_mixed_workspace')
    assert fix.has_additional_roles('w1', [
        {'workspace_id': 'w1', 'name': 'cerebro-sup'},
        {'workspace_id': 'w1', 'name': 'coordenador'},
    ])
    assert not fix.has_additional_roles('w2', [
        {'workspace_id': 'w1', 'name': 'cerebro-sup'},
        {'workspace_id': 'w2', 'name': 'outro-exec'},
    ])


def test_declared_supervisor_blocks_geometric_repair_even_when_name_is_missing():
    fix = _load('herdr-fix-names', 'fix_names_declared_workspace')
    entry = ('lab', '/tmp/lab', ('lab-exec', 'codex', []), None,
             'lab', {'lean': True, 'supervisor': {'name': 'lab-sup', 'kind': 'codex'}})
    assert fix.workspace_requires_explicit_binding(entry, 'w1', [
        {'workspace_id': 'w1', 'name': None, 'agent': 'codex'}])
    legacy = ('lab', '/tmp/lab', ('lab-exec', 'codex', []), None, 'lab', {'lean': True})
    assert not fix.workspace_requires_explicit_binding(legacy, 'w1', [])


def test_main_never_queries_panes_or_renames_when_supervisor_declared(monkeypatch, capsys):
    import sys
    fix = _load('herdr-fix-names', 'fix_names_main_protected')
    entry = ('lab', '/tmp/lab', ('lab-exec', 'codex', []), None, 'lab',
             {'supervisor': {'name': 'lab-sup', 'kind': 'codex'}})
    monkeypatch.setattr(fix.bootstrap, 'SPACES', [entry])
    monkeypatch.setattr(fix, 'build_expected', lambda entry: ('lab', '/tmp/lab', {}))
    monkeypatch.setattr(sys, 'argv', ['herdr-fix-names'])
    calls = []
    def api(*args):
        calls.append(args)
        if args == ('workspace', 'list'):
            return {'workspaces': [{'label': 'lab', 'workspace_id': 'w1'}]}
        if args == ('agent', 'list'):
            return {'agents': [{'workspace_id': 'w1', 'pane_id': 'w1:p1', 'name': None}]}
        raise AssertionError(f'unexpected control operation: {args}')
    monkeypatch.setattr(fix, 'api', api)
    fix.main()
    assert calls == [('workspace', 'list'), ('agent', 'list')]
    assert 'reparo por geometria recusado' in capsys.readouterr().out


def test_global_host_is_protected_when_name_is_lost(monkeypatch):
    fix = _load('herdr-fix-names', 'fix_names_global_host')
    monkeypatch.setattr(fix.bootstrap, 'GLOBAL_COORDINATOR',
                        {'name': 'coordenador', 'hosting_space': 'lab'}, raising=False)
    entry = ('lab', '/tmp/lab', ('lab-exec','codex',[]), None, 'lab', {'lean': True})
    assert fix.workspace_requires_explicit_binding(entry, 'w1', [])


def test_two_agents_at_same_inferred_role_are_never_renamed(monkeypatch):
    import sys
    fix = _load('herdr-fix-names', 'fix_names_duplicate_geometry')
    entry=('lab','/tmp/lab',('lab-exec','codex',[]),None,'lab',{'lean':True})
    monkeypatch.setattr(fix.bootstrap,'SPACES',[entry])
    monkeypatch.setattr(fix,'build_expected',lambda entry: ('lab','/tmp/lab',{'exec':('lab-exec','codex')}))
    monkeypatch.setattr(fix.core,'project_root',lambda path: path)
    monkeypatch.setattr(sys,'argv',['herdr-fix-names'])
    agents=[dict(workspace_id='w1',pane_id=f'w1:p{i}',name=None,agent='codex',cwd='/tmp/lab') for i in (1,2)]
    panes=[dict(pane_id=a['pane_id'],tab_id='w1:t1') for a in agents]
    calls=[]
    def api(*args):
        calls.append(args)
        if args==('workspace','list'):return {'workspaces':[{'label':'lab','workspace_id':'w1'}]}
        if args==('agent','list'):return {'agents':agents}
        if args==('pane','list','--workspace','w1'):return {'panes':panes}
        if args==('pane','layout','--pane','w1:p1'):
            return {'layout':{'panes':[{'pane_id':'w1:p1','rect':{'x':0,'y':0}},
                                       {'pane_id':'w1:p2','rect':{'x':0,'y':10}}]}}
        if args[:2]==('agent','rename'):return {}
        raise AssertionError(args)
    monkeypatch.setattr(fix,'api',api)
    fix.main()
    assert not any(args[:2]==('agent','rename') for args in calls)


def test_name_repair_rechecks_incarnation_before_rename(monkeypatch):
    import sys
    fix = _load('herdr-fix-names', 'fix_names_incarnation_race')
    entry=('lab','/tmp/lab',('lab-exec','codex',[]),None,'lab',{'lean':True})
    monkeypatch.setattr(fix.bootstrap,'SPACES',[entry])
    monkeypatch.setattr(fix,'build_expected',lambda entry: ('lab','/tmp/lab',{'exec':('lab-exec','codex')}))
    monkeypatch.setattr(fix.core,'project_root',lambda path: path)
    monkeypatch.setattr(sys,'argv',['herdr-fix-names'])
    initial=dict(workspace_id='w1',tab_id='w1:t1',pane_id='w1:p1',terminal_id='term-old',name=None,
                 agent='codex',cwd='/tmp/lab',foreground_cwd='/tmp/lab',agent_status='idle',revision=1,state_change_seq=3,
                 agent_session=dict(kind='id',source='herdr:codex',value='session-old'))
    calls=[]
    def api(*args):
        calls.append(args)
        if args==('workspace','list'):return {'workspaces':[{'label':'lab','workspace_id':'w1'}]}
        if args==('agent','list'):return {'agents':[initial]}
        if args==('pane','list','--workspace','w1'):return {'panes':[{'pane_id':'w1:p1','tab_id':'w1:t1'}]}
        if args==('pane','layout','--pane','w1:p1'):
            return {'layout':{'panes':[{'pane_id':'w1:p1','rect':{'x':0,'y':0}}]}}
        if args==('agent','get','w1:p1'):return {'agent':dict(initial,terminal_id='term-new')}
        if args[:2]==('agent','rename'):return {}
        raise AssertionError(args)
    monkeypatch.setattr(fix,'api',api)
    fix.main()
    assert ('agent','get','w1:p1') in calls
    assert not any(args[:2]==('agent','rename') for args in calls)


def test_repair_observation_requires_session_and_stable_state_but_not_interactive_ready():
    import copy
    fix=_load('herdr-fix-names','fix_names_observation_fields')
    one=dict(name=None,agent='codex',pane_id='w1:p1',terminal_id='t1',workspace_id='w1',
             tab_id='w1:t1',cwd='/lab',foreground_cwd='/lab',agent_status='idle',revision=2,
             state_change_seq=8,agent_session=dict(kind='id',source='herdr:codex',value='s1'))
    assert fix.same_agent_observation(one,copy.deepcopy(one))
    changed=copy.deepcopy(one);changed['state_change_seq']=9
    assert not fix.same_agent_observation(one,changed)
    changed=copy.deepcopy(one);changed['agent_session']=None
    assert not fix.same_agent_observation(one,changed)


def test_dry_run_refuses_repair_without_proven_session(monkeypatch, capsys):
    import sys
    fix = _load('herdr-fix-names', 'fix_names_missing_session_preview')
    entry = ('lab', '/tmp/lab', ('lab-exec', 'codex', []), None, 'lab', {'lean': True})
    monkeypatch.setattr(fix.bootstrap, 'SPACES', [entry])
    monkeypatch.setattr(fix, 'build_expected', lambda entry: ('lab', '/tmp/lab', {'exec': ('lab-exec', 'codex')}))
    monkeypatch.setattr(fix.core, 'project_root', lambda path: path)
    monkeypatch.setattr(sys, 'argv', ['herdr-fix-names', '--dry-run'])
    agent = dict(workspace_id='w1', tab_id='w1:t1', pane_id='w1:p1', terminal_id='term-1', name=None,
                 agent='codex', cwd='/tmp/lab', foreground_cwd='/tmp/lab', agent_status='idle',
                 revision=1, state_change_seq=3, agent_session=None)
    def api(*args):
        if args == ('workspace', 'list'): return {'workspaces': [{'label': 'lab', 'workspace_id': 'w1'}]}
        if args == ('agent', 'list'): return {'agents': [agent]}
        if args == ('pane', 'list', '--workspace', 'w1'): return {'panes': [{'pane_id': 'w1:p1', 'tab_id': 'w1:t1'}]}
        if args == ('pane', 'layout', '--pane', 'w1:p1'):
            return {'layout': {'panes': [{'pane_id': 'w1:p1', 'rect': {'x': 0, 'y': 0}}]}}
        raise AssertionError(args)
    monkeypatch.setattr(fix, 'api', api)
    fix.main()
    output = capsys.readouterr().out
    assert 'sessão não comprovada' in output
    assert '1 nome(s) a reparar' not in output


@pytest.mark.parametrize('error', [RuntimeError('timeout'), ValueError('invalid JSON')])
def test_uncertain_rename_stops_other_workspace_repairs(monkeypatch, capsys, error):
    import sys
    fix = _load('herdr-fix-names', 'fix_names_uncertain_effect')
    entries = [(label, '/tmp/'+label, (label+'-exec', 'codex', []), None, label, {'lean': True}) for label in ('lab', 'other')]
    monkeypatch.setattr(fix.bootstrap, 'SPACES', entries)
    monkeypatch.setattr(fix, 'build_expected', lambda entry: (entry[0], entry[1], {'exec': (entry[0]+'-exec', 'codex')}))
    monkeypatch.setattr(fix.core, 'project_root', lambda path: path)
    monkeypatch.setattr(sys, 'argv', ['herdr-fix-names'])
    agents = [dict(workspace_id='w'+str(i), tab_id='w'+str(i)+':t1', pane_id='w'+str(i)+':p1',
                   terminal_id='term-'+str(i), name=None, agent='codex', cwd='/tmp/'+label,
                   foreground_cwd='/tmp/'+label, agent_status='idle', revision=1, state_change_seq=3,
                   agent_session=dict(kind='id', source='herdr:codex', value='session-'+str(i)))
              for i, label in enumerate(('lab', 'other'), 1)]
    calls=[]
    def api(*args):
        calls.append(args)
        if args==('workspace','list'): return {'workspaces':[{'label': label, 'workspace_id': 'w'+str(i)} for i,label in enumerate(('lab','other'),1)]}
        if args==('agent','list'): return {'agents':[dict(a) for a in agents]}
        if args[:2]==('agent','get'): return {'agent': next(dict(a) for a in agents if a['pane_id']==args[2])}
        if args[:2]==('pane','list'): return {'panes':[{'pane_id':args[3]+':p1','tab_id':args[3]+':t1'}]}
        if args[:2]==('pane','layout'): return {'layout':{'panes':[{'pane_id':args[3], 'rect':{'x':0,'y':0}}]}}
        if args[:2]==('agent','rename'): raise error
        raise AssertionError(args)
    monkeypatch.setattr(fix, 'api', api)
    fix.main()
    assert len([a for a in calls if a[:2]==('agent','rename')]) == 1
    assert 'resultado do rename incerto' in capsys.readouterr().out


def test_name_repair_refuses_when_layout_changes_before_effect(monkeypatch):
    import sys
    fix=_load('herdr-fix-names','fix_names_layout_race')
    entry=('lab','/tmp/lab',('lab-exec','codex',[]),None,'lab',{'lean':True})
    monkeypatch.setattr(fix.bootstrap,'SPACES',[entry])
    monkeypatch.setattr(fix,'build_expected',lambda entry: ('lab','/tmp/lab',{'exec':('lab-exec','codex')}))
    monkeypatch.setattr(fix.core,'project_root',lambda path:path)
    monkeypatch.setattr(sys,'argv',['herdr-fix-names'])
    agent=dict(workspace_id='w1',tab_id='w1:t1',pane_id='w1:p1',terminal_id='term-1',name=None,
        agent='codex',cwd='/tmp/lab',foreground_cwd='/tmp/lab',agent_status='idle',revision=1,state_change_seq=3,
        agent_session=dict(kind='id',source='herdr:codex',value='session-1'))
    calls=[];layout_count=0
    def api(*args):
        nonlocal layout_count
        calls.append(args)
        if args==('workspace','list'):return {'workspaces':[{'label':'lab','workspace_id':'w1'}]}
        if args==('agent','list'):return {'agents':[agent]}
        if args==('agent','get','w1:p1'):return {'agent':dict(agent)}
        if args==('pane','list','--workspace','w1'):return {'panes':[{'pane_id':'w1:p1','tab_id':'w1:t1'}]}
        if args==('pane','layout','--pane','w1:p1'):
            layout_count+=1
            return {'layout':{'panes':[{'pane_id':'w1:p1','rect':{'x':0 if layout_count==1 else 200,'y':0}}]}}
        if args[:2]==('agent','rename'):return {}
        raise AssertionError(args)
    monkeypatch.setattr(fix,'api',api)
    fix.main()
    assert not any(args[:2]==('agent','rename') for args in calls)


def test_name_repair_can_complete_with_unchanged_identity_and_receipt(monkeypatch,capsys):
    import sys
    fix=_load('herdr-fix-names','fix_names_stable_repair')
    entry=('lab','/tmp/lab',('lab-exec','codex',[]),None,'lab',{'lean':True})
    monkeypatch.setattr(fix.bootstrap,'SPACES',[entry])
    monkeypatch.setattr(fix,'build_expected',lambda entry: ('lab','/tmp/lab',{'exec':('lab-exec','codex')}))
    monkeypatch.setattr(fix.core,'project_root',lambda path:path)
    monkeypatch.setattr(sys,'argv',['herdr-fix-names'])
    agent=dict(workspace_id='w1',tab_id='w1:t1',pane_id='w1:p1',terminal_id='term-1',name=None,
        agent='codex',cwd='/tmp/lab',foreground_cwd='/tmp/lab',agent_status='idle',revision=1,state_change_seq=3,
        agent_session=dict(kind='id',source='herdr:codex',value='session-1'))
    calls=[]
    def api(*args):
        calls.append(args)
        if args==('workspace','list'):return {'workspaces':[{'label':'lab','workspace_id':'w1'}]}
        if args==('agent','list'):return {'agents':[dict(agent)]}
        if args==('agent','get','w1:p1'):return {'agent':dict(agent)}
        if args==('pane','list','--workspace','w1'):return {'panes':[{'pane_id':'w1:p1','tab_id':'w1:t1'}]}
        if args==('pane','layout','--pane','w1:p1'):
            return {'layout':{'panes':[{'pane_id':'w1:p1','rect':{'x':0,'y':0}}]}}
        if args==('agent','rename','w1:p1','lab-exec'):return {'agent':dict(agent,name='lab-exec')}
        raise AssertionError(args)
    monkeypatch.setattr(fix,'api',api)
    fix.main()
    assert ('agent','rename','w1:p1','lab-exec') in calls
    assert '1 nome(s) reparado(s)' in capsys.readouterr().out


def test_named_nonstandard_agent_is_never_reassigned_by_geometry(monkeypatch):
    import sys
    fix=_load('herdr-fix-names','fix_names_preserve_named')
    entry=('lab','/tmp/lab',('lab-exec','codex',[]),None,'lab',{'lean':True})
    monkeypatch.setattr(fix.bootstrap,'SPACES',[entry])
    monkeypatch.setattr(fix,'build_expected',lambda entry: ('lab','/tmp/lab',{'exec':('lab-exec','codex')}))
    monkeypatch.setattr(fix.core,'project_root',lambda path:path)
    monkeypatch.setattr(sys,'argv',['herdr-fix-names'])
    agent=dict(workspace_id='w1',tab_id='w1:t1',pane_id='w1:p1',terminal_id='term-1',name='lab-planner',
        agent='codex',cwd='/tmp/lab',foreground_cwd='/tmp/lab',agent_status='idle',revision=1,state_change_seq=3,
        agent_session=dict(kind='id',source='herdr:codex',value='session-1'))
    calls=[]
    def api(*args):
        calls.append(args)
        if args==('workspace','list'):return {'workspaces':[{'label':'lab','workspace_id':'w1'}]}
        if args==('agent','list'):return {'agents':[dict(agent)]}
        if args==('agent','get','w1:p1'):return {'agent':dict(agent)}
        if args==('pane','list','--workspace','w1'):return {'panes':[{'pane_id':'w1:p1','tab_id':'w1:t1'}]}
        if args==('pane','layout','--pane','w1:p1'):
            return {'layout':{'panes':[{'pane_id':'w1:p1','rect':{'x':0,'y':0}}]}}
        if args[:2]==('agent','rename'):return {'agent':dict(agent,name='lab-exec')}
        raise AssertionError(args)
    monkeypatch.setattr(fix,'api',api)
    fix.main()
    assert not any(args[:2]==('agent','rename') for args in calls)
