"""Read-only live provider checks."""

import argparse
import asyncio

from music_links_bot.ops.provider_checks import verify

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--allow-region-unavailable",
        action="store_true",
        help="Report explicit regional provider refusals separately from regressions",
    )
    args = parser.parse_args()
    raise SystemExit(
        bool(
            asyncio.run(verify(allow_region_unavailable=args.allow_region_unavailable))
        )
    )
