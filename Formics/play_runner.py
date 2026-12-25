"""Detached local native player, started by the monitor only on operator request."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from hads.store import Store
from hads.play import run

if __name__=='__main__':
    run(Store(sys.argv[2],Path(sys.argv[1])))
