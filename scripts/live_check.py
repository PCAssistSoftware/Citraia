"""Check Citraia against a real Lemonade Server with one command::

    python scripts/live_check.py

It reads the server address from the app's settings, shows what is loaded, runs the live tests (``tests/test_live.py``)
and says which models are loaded afterwards. **It loads nothing** unless ``--load`` is given, and then only for a job
that has no model of that kind loaded, so a model in use is never replaced. Run it after a Lemonade update, or after
changing how the app talks to Lemonade.

Python ideas used here:

* ``argparse`` builds the command-line options and the ``--help`` text.
* ``subprocess.run`` starts pytest as a program of its own, with a few settings added to its environment.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
from pathlib import Path

from citraia.config import LemonadeSettings, Settings, resolve_data_dir
from citraia.lemonade import LemonadeClient
from citraia.lemonade.client import LemonadeError

ROOT = Path(__file__).resolve().parent.parent


async def loaded_models(settings: LemonadeSettings) -> list[str]:
    async with LemonadeClient(settings) as client:
        return [model.model_name for model in (await client.health()).all_models_loaded]


def main() -> int:
    parser = argparse.ArgumentParser(description="Check Citraia against a real Lemonade Server.")
    parser.add_argument(
        "--base-url", help="Lemonade address (default: the one in the app's settings)"
    )
    parser.add_argument("--data-dir", help="data folder whose settings to use")
    parser.add_argument(
        "--model", help="chat model for --load (default: the one in the app's settings)"
    )
    parser.add_argument(
        "--load",
        action="store_true",
        help="also use downloaded models for jobs that have none loaded (a loaded model is never replaced)",
    )
    args = parser.parse_args()

    settings = Settings.load(resolve_data_dir(args.data_dir) / "settings.json").lemonade
    if args.base_url:
        settings.base_url = args.base_url
    try:
        before = asyncio.run(loaded_models(settings))
    except LemonadeError as error:
        print(f"Could not reach Lemonade at {settings.base_url}: {error}")
        return 1
    print(f"Lemonade:        {settings.base_url}")
    print(f"Loaded before:   {', '.join(before) or 'nothing'}")
    print(f"Loading models:  {'only where nothing of that kind is loaded' if args.load else 'no'}")
    print(flush=True)

    environment = os.environ | {
        "CITRAIA_LIVE": "1",
        "CITRAIA_BASE_URL": settings.base_url,
        "CITRAIA_LIVE_API_KEY": settings.api_key,  # passed on, never printed
        "CITRAIA_MODEL": args.model or settings.chat_model,
        "CITRAIA_EMBEDDING_MODEL": settings.embedding_model,
        "CITRAIA_LIVE_LOAD": "1" if args.load else "",
    }
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_live.py", "-v", "-rs", "--tb=short"],
        cwd=ROOT,
        env=environment,
        check=False,
    )

    try:
        after = asyncio.run(loaded_models(settings))
    except LemonadeError as error:
        print(f"\nLemonade stopped answering during the check: {error}")
        return 1
    print(f"\nLoaded after:    {', '.join(after) or 'nothing'}")
    if gone := [name for name in before if name not in after]:
        print(f"WARNING: no longer loaded: {', '.join(gone)}")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
