"""Read-only byte-exact receipt observations in temporary directories."""
import os
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'bin'))
from _herdr_role_receipt_reader import ReceiptRefused, read_receipt


def test_read_receipt_is_byte_exact_and_effect_free(tmp_path):
    directory=tmp_path/'state';directory.mkdir(mode=0o700)
    path=directory/'op.json';raw=b'{"phase":"queued"}\n';path.write_bytes(raw);path.chmod(0o600)
    result=read_receipt(path)
    assert result['bytes']==raw and result['authority']=='none_read_only' and result['effects']==[]
    assert path.read_bytes()==raw


def test_symlink_or_hardlink_receipt_is_refused(tmp_path):
    directory=tmp_path/'state';directory.mkdir(mode=0o700)
    path=directory/'op.json';path.write_bytes(b'{}');path.chmod(0o600)
    link=directory/'link.json';link.symlink_to(path)
    with pytest.raises(ReceiptRefused):read_receipt(link)
    link.unlink();os.link(path,link)
    with pytest.raises(ReceiptRefused):read_receipt(path)


def test_public_directory_or_oversized_receipt_is_refused(tmp_path):
    directory=tmp_path/'state';directory.mkdir(mode=0o755)
    path=directory/'op.json';path.write_bytes(b'{}');path.chmod(0o600)
    with pytest.raises(ReceiptRefused,match='unsafe_directory'):read_receipt(path)
    directory.chmod(0o700);path.write_bytes(b'x'*32769)
    with pytest.raises(ReceiptRefused,match='unsafe_receipt'):read_receipt(path)


def test_replacement_during_read_is_refused(tmp_path,monkeypatch):
    directory=tmp_path/'state';directory.mkdir(mode=0o700)
    path=directory/'op.json';path.write_bytes(b'{"old":true}');path.chmod(0o600)
    real_stat=os.stat;seen=0
    def swap_on_final(name,*args,**kwargs):
        nonlocal seen
        if name=='op.json' and kwargs.get('dir_fd') is not None:
            seen+=1
            if seen==2:
                replacement=directory/'new.json';replacement.write_bytes(b'{"new":true}');replacement.chmod(0o600)
                os.replace(replacement,path)
        return real_stat(name,*args,**kwargs)
    monkeypatch.setattr(os,'stat',swap_on_final)
    with pytest.raises(ReceiptRefused,match='receipt_changed'):read_receipt(path)


def test_ancestor_replaced_with_symlink_after_resolution_is_refused(tmp_path,monkeypatch):
    parent=tmp_path/'parent';sub=parent/'state';sub.mkdir(parents=True,mode=0o700)
    path=sub/'op.json';path.write_bytes(b'{"safe":true}');path.chmod(0o600)
    alternative=tmp_path/'alternative';alt_sub=alternative/'state';alt_sub.mkdir(parents=True,mode=0o700)
    evil=alt_sub/'op.json';evil.write_bytes(b'{"other":true}');evil.chmod(0o600)
    real_resolve=Path.resolve; swapped=False
    def swap_after_resolution(value,*args,**kwargs):
        nonlocal swapped
        result=real_resolve(value,*args,**kwargs)
        if value==path and not swapped:
            swapped=True;parent.rename(tmp_path/'old-parent');parent.symlink_to(alternative,target_is_directory=True)
        return result
    monkeypatch.setattr(Path,'resolve',swap_after_resolution)
    with pytest.raises(ReceiptRefused):read_receipt(path)


def test_fifo_substitution_does_not_block(tmp_path):
    import subprocess
    directory=tmp_path/'state';directory.mkdir(mode=0o700)
    path=directory/'op.json';path.write_bytes(b'{}');path.chmod(0o600)
    module_dir=Path(__file__).resolve().parents[1]/'bin'
    code='''import os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from _herdr_role_receipt_reader import read_receipt,ReceiptRefused
path=Path(sys.argv[2]);real=os.open
def replace(name,flags,*args,**kwargs):
    if name==path.name and kwargs.get("dir_fd") is not None:
        path.unlink();os.mkfifo(path,0o600)
    return real(name,flags,*args,**kwargs)
os.open=replace
try:read_receipt(path)
except ReceiptRefused:sys.exit(0)
sys.exit(2)
'''
    try:
        result=subprocess.run([sys.executable,'-c',code,str(module_dir),str(path)],capture_output=True,timeout=3)
    except subprocess.TimeoutExpired:
        pytest.fail('receipt reader blocked on FIFO')
    assert result.returncode==0, result.stderr.decode(errors='replace')
