import argparse
import asyncio
import getpass
import sys

from pwdlib import PasswordHash

from app.db import make_engine
from app.seed import seed
from app.settings import get_settings


async def _seed() -> None:
    engine = make_engine(get_settings().database_url)
    try:
        await seed(engine)
    finally:
        await engine.dispose()
    print("seeded tenants and prices")


def _hash_password() -> None:
    password = getpass.getpass("Admin password: ")
    if not password:
        sys.exit("password must not be empty")
    print(PasswordHash.recommended().hash(password))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="upsert starter tenants and model prices")
    sub.add_parser("hash-password", help="print an argon2 hash for ADMIN_PASSWORD_HASH")
    args = parser.parse_args(argv)
    if args.command == "seed":
        asyncio.run(_seed())
    else:
        _hash_password()


if __name__ == "__main__":
    main()
