"""MFC location exported by the actual read-only catalog, with isolated HOME."""
import json
import os
from pathlib import Path
import subprocess
import sys


def test_mfc_default_root_is_current_project_location(tmp_path):
    home=tmp_path/'home';home.mkdir()
    root=home/'Devs/miqueias/MFC';root.mkdir(parents=True)
    env={'HOME':str(home),'PATH':os.defpath,'PYTHONDONTWRITEBYTECODE':'1'}
    cli=Path(__file__).resolve().parents[1]/'bin/herdr-role-catalog'
    route={'config':'','session':'','socket':str(home/'not-a-real.sock')}
    result=subprocess.run([sys.executable,'-B',str(cli),'--route',json.dumps(route)],env=env,capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stderr+result.stdout
    value=json.loads(result.stdout)
    assert value['spaces']['mfc']['root']==str(root)
    assert value['spaces']['mfc']['executor']['name']=='mfc-exec'
    assert value['observation']=='unobserved' and value['route_verification']=='not_observed'
    assert value['effects']==[]
    assert not (home/'Devs/mfc').exists()
    assert not (home/'.config').exists() and not (home/'.local').exists()


def test_mfc_explicit_override_remains_a_declaration(tmp_path):
    home=tmp_path/'home';home.mkdir()
    override=home/'custom-mfc';override.mkdir()
    cli=Path(__file__).resolve().parents[1]/'bin/herdr-role-catalog'
    env={'HOME':str(home),'PATH':os.defpath,'PYTHONDONTWRITEBYTECODE':'1','HERDR_MFC_CWD':str(override)}
    result=subprocess.run([sys.executable,'-B',str(cli),'--route',json.dumps({'config':'','session':'','socket':str(home/'not-a-real.sock')})],env=env,capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stderr+result.stdout
    value=json.loads(result.stdout)
    assert value['spaces']['mfc']['root']==str(override)
    assert value['effects']==[] and value['observation']=='unobserved'
