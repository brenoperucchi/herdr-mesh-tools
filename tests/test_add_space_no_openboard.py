"""Adding a space must no longer invoke the retired OpenBoard integration."""
import json
import subprocess
import sys
from test_trust_startup_integration import launch, load


def test_add_space_without_legacy_optout_creates_rest_but_no_openboard(launch, monkeypatch):
    env=launch; add=load('herdr-add-space')
    table=env.home/'bootstrap';table.write_text('SPACES = []\n')
    monkeypatch.setattr(add,'BOOTSTRAP',str(table))
    monkeypatch.setattr(add,'categorias_validas',lambda:['test'])
    monkeypatch.setattr(add,'foco_do_guardian',lambda:None)
    registered=[]; commands=[]
    monkeypatch.setattr(add,'registrar_inventario',lambda *a:registered.append('inventory'))
    monkeypatch.setattr(add,'registrar_guardian',lambda *a:None)
    monkeypatch.setattr(add,'atualizar_catalogo',lambda:registered.append('catalog'))
    monkeypatch.setattr(add,'run',lambda *a,**k:subprocess.CompletedProcess(a,0,'{"result":{"workspaces":[]}}',''))
    monkeypatch.setattr(add.trust,'ensure_trusted',lambda d,k:env.store.ensure_trusted(d,k))
    def forbidden(*a):
        raise AssertionError('retired OpenBoard integration invoked')
    monkeypatch.setattr(add,'ensure_openboard',forbidden,raising=False)
    def run(command,**kwargs):
        commands.append(command)
        assert 'herdr-tsk' not in command and 'OpenBoard' not in command
        return subprocess.CompletedProcess(command,0,'','')
    monkeypatch.setattr(add.subprocess,'run',run)
    monkeypatch.setattr(sys,'argv',['herdr-add-space','sample',str(env.project),'--no-scout','--lean',
                                  '--categoria','test','--no-git','--no-board'])
    assert add.main()==0
    assert 'sample-exec' in table.read_text()
    assert registered==['inventory','catalog']
    assert any(c[:2]==[sys.executable,str(table)] for c in commands)
