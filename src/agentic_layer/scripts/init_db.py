"""Create or upgrade the agentic-layer tables by applying database migrations.

Usage:
    python -m agentic_layer.scripts.init_db
    python -m agentic_layer.scripts.init_db --drop   # recreate from scratch
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from agentic_layer.config import get_settings
from agentic_layer.persistence.database import Database
from agentic_layer.persistence.migrate import SchemaError
from agentic_layer.persistence.models import Base

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")


SETUP_HINT = """
Could not reach PostgreSQL at {dsn}.

Create the role and databases once (as a PostgreSQL superuser; needs pgvector 0.8+):

  sudo -u postgres psql -c "CREATE ROLE agentic LOGIN PASSWORD 'agentic';" \\
                       -c "CREATE DATABASE agentic OWNER agentic;" \\
                       -c "CREATE DATABASE agentic_test OWNER agentic;"
  sudo -u postgres psql -d agentic -c "CREATE EXTENSION vector;"
  sudo -u postgres psql -d agentic_test -c "CREATE EXTENSION vector;"

Then re-run this command. Original error: {error}
"""


async def _run(drop: bool) -> None:
    settings = get_settings()
    database = Database(settings.database_url)
    try:
        if drop:
            await database.drop_all()
            print("Dropped existing tables")
        await database.upgrade()
    except SchemaError as exc:
        raise SystemExit(str(exc)) from exc
    except OSError as exc:
        raise SystemExit(
            SETUP_HINT.format(dsn=_mask(settings.psycopg_dsn), error=exc)
        ) from exc
    finally:
        await database.dispose()
    print(f"Database ready: {_mask(settings.database_url)}")
    for table in Base.metadata.sorted_tables:
        print(f"  - {table.name}")


def _mask(url: str) -> str:
    if "://" not in url or "@" not in url:
        return url
    scheme, rest = url.split("://", 1)
    credentials, host = rest.rsplit("@", 1)
    return f"{scheme}://{credentials.split(':', 1)[0]}:***@{host}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Create or upgrade the database schema")
    parser.add_argument("--drop", action="store_true", help="drop tables before creating")
    args = parser.parse_args()
    asyncio.run(_run(args.drop))


if __name__ == "__main__":
    main()
