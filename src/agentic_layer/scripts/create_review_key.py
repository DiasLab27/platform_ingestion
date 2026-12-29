"""Generate a review API key. The key is printed once and never stored.

Usage:
    agentic-create-key --reviewer-id jane.doe --tenant-id acme --expires-in-days 90
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta

from agentic_layer.api.auth import generate_key, hash_key
from agentic_layer.config import ReviewApiKey


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate a review API key")
    parser.add_argument("--reviewer-id", required=True)
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--expires-in-days", type=int, default=90, help="default: 90")
    args = parser.parse_args()
    if not 1 <= args.expires_in_days <= 3650:
        parser.error("--expires-in-days must be between 1 and 3650")

    key = generate_key()
    entry = ReviewApiKey(
        reviewer_id=args.reviewer_id,
        tenant_id=args.tenant_id,
        key_sha256=hash_key(key),
        expires_at=datetime.now(UTC).replace(microsecond=0)
        + timedelta(days=args.expires_in_days),
    )
    print(f"API key (give it to the reviewer, it is not shown again):\n  {key}\n")
    print("Add this entry to the AGENTIC_REVIEW_API_KEYS JSON list, then restart the API:")
    print(f"  {entry.model_dump_json()}")


if __name__ == "__main__":
    main()
