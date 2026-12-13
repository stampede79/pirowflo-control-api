from pprint import pprint

from review_recheck import recover_missing_reviews


def main():
    print("PiRowFlo Review Recovery")
    print("=" * 60)

    result = recover_missing_reviews(
        dry_run=False
    )

    pprint(result)

    if result["errors"]:
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())