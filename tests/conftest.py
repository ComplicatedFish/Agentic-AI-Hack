import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def pytest_configure(config):
    # Tests get their own SQLite file and their own Cognee folders, so they never touch the
    # demo's memory. The memory backend comes from .env (MEMORY_BACKEND=cognee runs the suite
    # against real Cognee); set CARELOOP_TEST_MEMORY=local for the fast offline run.
    os.environ.setdefault("CARELOOP_DB", str(ROOT / "out" / "test.db"))
    os.environ.setdefault("DATA_ROOT_DIRECTORY", str(ROOT / "out" / "test_cognee_data"))
    os.environ.setdefault("SYSTEM_ROOT_DIRECTORY", str(ROOT / "out" / "test_cognee_system"))
    if os.environ.get("CARELOOP_TEST_MEMORY"):
        os.environ["MEMORY_BACKEND"] = os.environ["CARELOOP_TEST_MEMORY"]
    (ROOT / "out").mkdir(exist_ok=True)
