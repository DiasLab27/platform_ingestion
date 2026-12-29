"""Generate a review API key. The key is printed once and never stored.

Usage:
    agentic-create-key --reviewer-id jane.doe --tenant-id acme
"""

from __future__ import annotations

import argparse
import json

from agentic_layer.api.auth import generate_key, hash_key
from agentic_layer.config import ReviewApiKey


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate a review API key")
    parser.add_argument("--reviewer-id", required=True)
    parser.add_argument("--tenant-id", required=True)
    args = parser.parse_args()

    key = generate_key()
    entry = ReviewApiKey(
        reviewer_id=args.reviewer_id, tenant_id=args.tenant_id, key_sha256=hash_key(key)
    )
    print(f"API key (give it to the reviewer, it is not shown again):\n  {key}\n")
    print("Add this entry to the AGENTIC_REVIEW_API_KEYS JSON list, then restart the API:")
    print(f"  {json.dumps(entry.model_dump())}")


if __name__ == "__main__":
    main()
