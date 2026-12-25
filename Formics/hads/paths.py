"""Where Formics keeps state and local runtimes. A copy of Formics keeps them inside its own folder. A workspace
for developing it keeps them two levels above."""
from pathlib import Path

CONTROLLER = Path(__file__).resolve().parents[1]
WORKSPACE = CONTROLLER.parents[1] if CONTROLLER.parent.name == 'HADS-Codex-Setup' else CONTROLLER
