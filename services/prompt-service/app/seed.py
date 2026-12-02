"""Load the seed prompts into MongoDB. Safe to run again: prompts are upserted by id.

  docker compose exec prompt-service python -m app.seed
  # into Atlas from your laptop:
  docker compose run --rm -e MONGODB_URI="<atlas uri>" prompt-service python -m app.seed
"""

import argparse
import asyncio
import json
import pathlib

from punchline_common.mongo import close_client, get_database

from .config import Settings
from .repository import PromptRepository
from .schemas import PromptIn

DEFAULT_FILE = pathlib.Path(__file__).parent / "data" / "prompts.json"


def load_prompts(path: pathlib.Path = DEFAULT_FILE) -> list[PromptIn]:
    return [PromptIn.model_validate(item) for item in json.loads(path.read_text(encoding="utf-8"))]


async def run(path: pathlib.Path) -> None:
    prompts = load_prompts(path)
    repo = PromptRepository(get_database(Settings()))
    await repo.ensure_indexes()
    changed = await repo.seed(prompts)
    await close_client()
    print(f"seeded {len(prompts)} prompts ({changed} inserted or updated)")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.seed")
    parser.add_argument("--file", type=pathlib.Path, default=DEFAULT_FILE)
    asyncio.run(run(parser.parse_args().file))


if __name__ == "__main__":
    main()
