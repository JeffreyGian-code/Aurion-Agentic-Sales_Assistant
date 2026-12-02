"""Backend configuration, resolved once per process after loading .env."""

import os

from dotenv import load_dotenv

load_dotenv()


def parse_mode(value: str) -> str:
    if value not in {"dev", "prod"}:
        raise ValueError("AURION_MODE must be 'dev' or 'prod'.")
    return value


AURION_MODE = parse_mode(os.getenv("AURION_MODE", "prod"))
IS_DEV = AURION_MODE == "dev"
