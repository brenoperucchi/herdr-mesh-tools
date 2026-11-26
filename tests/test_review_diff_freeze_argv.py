"""Regression: freeze_diff must not build an argv-sized untracked file list.

Achado operacional do cerebro-exec, 2026-11-17 13:32 (rodada cerebro-183): o
modo diff padrão falha com `OSError: [Errno 7] Argument list too long` num
repo com uma árvore grande de arquivos não rastreados, porque `git add -N`
e `git reset` recebem a lista inteira de paths como argv."""
import importlib.util
import subprocess
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'
sys.path.insert(0, str(BIN))


def load():
    loader = SourceFileLoader('review_diff_freeze_argv_cli', str(BIN / 'herdr-review-dispatch'))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec); loader.exec_module(module)
    return module


def _make_huge_untracked_tree(root):
    """~3.4MB of combined relative-path bytes: well past the 2MB ARG_MAX on
    this machine (`getconf ARG_MAX`), with few enough files/dirs (1700) to
    stay fast. Component length (245) stays under the 255-byte filesystem
    limit; depth (8) keeps the full path under PATH_MAX (4096)."""
    depth, comp, count = 8, 'a' * 245, 1700
    paths = []
    for i in range(count):
        d = root.joinpath(*[f'{comp}{j}_{i}' for j in range(depth)])
        d.mkdir(parents=True, exist_ok=True)
        f = d / 'f.txt'
        f.write_text('x')
        paths.append(str(f.relative_to(root)))
    return paths


def test_freeze_diff_survives_huge_untracked_tree(tmp_path):
    mod = load()
    root = tmp_path / 'repo'
    root.mkdir()
    subprocess.run(['git', 'init', str(root)], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(root), '-c', 'user.name=T', '-c', 'user.email=t@localhost',
                    'commit', '--allow-empty', '-m', 'init'], check=True, capture_output=True)
    paths = _make_huge_untracked_tree(root)

    round_dir = tmp_path / 'round'
    round_dir.mkdir()
    head = mod.freeze_diff(str(root), 'HEAD', str(round_dir))

    assert len(head) == 40 and all(c in '0123456789abcdef' for c in head)
    worktree = (round_dir / 'worktree.patch').read_text()
    assert paths[0] in worktree and paths[-1] in worktree

    # The `finally: git reset` must also survive the same argv limit and
    # actually restore every one of the 1700 files to untracked.
    status = subprocess.run(['git', '-C', str(root), 'status', '--porcelain'],
                             capture_output=True, text=True, check=True)
    untracked_lines = [line for line in status.stdout.splitlines() if line.startswith('??')]
    assert len(untracked_lines) == len(paths)


def test_freeze_diff_does_not_clobber_unrelated_staging_via_pathspec_magic(tmp_path):
    """rev-2, r172, P3: an untracked file named with pathspec magic (here
    "*") must not make add -N/reset match beyond that literal path, or an
    unrelated staged change gets silently unstaged."""
    mod = load()
    root = tmp_path / 'repo'
    root.mkdir()
    subprocess.run(['git', 'init', str(root)], check=True, capture_output=True)
    (root / 'a.txt').write_text('1\n')
    subprocess.run(['git', '-C', str(root), 'add', 'a.txt'], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(root), '-c', 'user.name=T', '-c', 'user.email=t@localhost',
                    'commit', '-m', 'init'], check=True, capture_output=True)
    (root / 'a.txt').write_text('2\n')
    subprocess.run(['git', '-C', str(root), 'add', 'a.txt'], check=True, capture_output=True)
    (root / '*').write_text('glob-named untracked file\n')

    status_before = subprocess.run(['git', '-C', str(root), 'status', '--porcelain'],
                                    capture_output=True, text=True, check=True).stdout

    round_dir = tmp_path / 'round'
    round_dir.mkdir()
    mod.freeze_diff(str(root), 'HEAD', str(round_dir))

    status_after = subprocess.run(['git', '-C', str(root), 'status', '--porcelain'],
                                   capture_output=True, text=True, check=True).stdout
    assert status_after == status_before == 'M  a.txt\n?? *\n'
    assert '*' in (round_dir / 'worktree.patch').read_text()
