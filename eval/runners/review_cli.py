"""Interactive CLI review tool for human validation of evaluation labels and judge calibration.

Usage:
    backend/.venv/bin/python eval/runners/review_cli.py --file eval/datasets/questions.json --limit 20
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Human review CLI for Evidence OS evaluation datasets.")
    parser.add_argument("--file", default="eval/datasets/questions.json", help="Path to JSON dataset file")
    parser.add_argument("--limit", type=int, default=20, help="Max items to review in this session")
    args = parser.parse_args()

    path = Path(args.file)
    items = json.loads(path.read_text(encoding="utf-8"))
    unreviewed = [i for i in items if i.get("review_status") != "reviewed"]
    print(f"Loaded {len(items)} items ({len(unreviewed)} unreviewed).")

    reviewed_now = 0
    for item in unreviewed[: args.limit]:
        print("\n" + "=" * 72)
        print(f"ID: {item.get('id')} | Split: {item.get('split')} | Category: {item.get('category')} | Answerable: {item.get('answerable')}")
        print(f"Question: {item.get('question')}")
        print(f"Gold docs: {item.get('gold_doc_slugs')} | Ref: {item.get('reference_fact')}")
        ans = input("[a]pprove / [r]eject / [s]kip / [q]uit > ").strip().lower()
        if ans == "q":
            break
        if ans == "a":
            item["review_status"] = "reviewed"
            reviewed_now += 1
        elif ans == "r":
            item["review_status"] = "rejected"
            reviewed_now += 1

    path.write_text(json.dumps(items, indent=2), encoding="utf-8")
    print(f"\nSaved {reviewed_now} review decision(s) to {path}.")


if __name__ == "__main__":
    main()

