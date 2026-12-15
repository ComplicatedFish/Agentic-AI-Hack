"""Cognee success check from the problem statement: `load` once, quit, then `ask` in a fresh process."""
import asyncio
import os
import pathlib
import sys

from dotenv import load_dotenv

load_dotenv()  # reads ./.env (LLM_API_KEY etc.) before cognee loads its config

# dlt (used by cognee) serializes data with orjson by default. orjson has unfixed
# heap-overflow bugs in dumps() (SNYK-PYTHON-ORJSON-24169316, -24223713), so use
# dlt's simplejson backend instead. Must be set before cognee/dlt is imported.
os.environ.setdefault("DLT_USE_JSON", "simplejson")

import cognee  # noqa: E402

DATASET = "starter"


async def load():
    for path in sorted(pathlib.Path("data").glob("*")):
        text = path.read_text()
        await cognee.remember(f"Source: {path.name}\n\n{text}", dataset_name=DATASET)
        print(f"Loaded {path.name}")
    print("Done. You can quit now; memory is stored on disk.")


async def ask(question):
    results = await cognee.recall(question)
    for result in results:
        print(result)


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "load":
        asyncio.run(load())
    elif command == "ask":
        asyncio.run(ask(" ".join(sys.argv[2:])))
    else:
        print('Usage: python memory_app.py load | ask "your question"')
