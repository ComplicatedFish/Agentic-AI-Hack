import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def pytest_configure(config):
    # Tests use their own database and the offline memory store.
    os.environ.setdefault("CARELOOP_DB", str(ROOT / "out" / "test.db"))
    os.environ.setdefault("MEMORY_BACKEND", "local")
    (ROOT / "out").mkdir(exist_ok=True)
