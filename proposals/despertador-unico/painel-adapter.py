"""Proposed panel reader. Import into the existing refresh path after approval."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path.home() / 'Devs/herdr-mesh-tools/bin'))
from _herdr_wake_view import project


def decision_items(directory):
    """Executed on every panel refresh, including when coordinator is closed."""
    return project(directory)['itens']
