"""Zero-install entry point: `python run.py run --repo … --log …`.

Prefer `pip install -e .` and then `python -m duty.main …`; this shim
exists so the agent runs straight from a fresh clone.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from duty.main import main

if __name__ == "__main__":
    raise SystemExit(main())
