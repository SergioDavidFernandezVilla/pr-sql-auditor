"""Verify the approved corpus and run the cold and warm evaluation benchmark."""

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Literal, cast

type Profile = Literal["baseline", "cheap_tools", "hybrid_cached"]
PROFILES = ("baseline", "cheap_tools", "hybrid_cached")


def parse_profiles(value: str) -> tuple[Profile, ...]:
    names = tuple(name.strip() for name in value.split(","))
    if any(name not in PROFILES for name in names) or len(set(names)) != len(names):
        raise argparse.ArgumentTypeError(
            "Profiles must be unique and selected from " + ", ".join(PROFILES)
        )
    return cast(tuple[Profile, ...], names)


def main(arguments: list[str] | None = None) -> int:
    if __package__ in (None, ""):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

    from evals.frozen import frozen_dataset

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profiles", type=parse_profiles, default=PROFILES)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--warm-cache-sample", type=int, default=0)
    parser.add_argument(
        "--resume-completed",
        type=Path,
        help="Reuse verified cold profile JSON from an interrupted benchmark directory.",
    )
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(arguments)
    if not 1 <= args.limit <= 50:
        parser.error("--limit must be between 1 and 50")
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")
    if not 0 <= args.warm_cache_sample <= args.limit:
        parser.error("--warm-cache-sample must be between zero and the cold case count")
    if args.warm_cache_sample and "hybrid_cached" not in args.profiles:
        parser.error("--warm-cache-sample requires the hybrid_cached profile")
    if args.resume_completed is not None and (
        not args.resume_completed.is_dir() or not any(args.resume_completed.glob("*_cold.json"))
    ):
        parser.error("--resume-completed must point to a directory with cold result files")
    try:
        _, digest = frozen_dataset()
        if args.worker:
            from evals.benchmark import benchmark

            return asyncio.run(
                benchmark(args.profiles, args.limit, args.concurrency, args.warm_cache_sample)
            )
        print(f"Verified frozen dataset SHA-256: {digest}", flush=True)
        from evals.runtime import docker_benchmark

        return docker_benchmark(
            [
                "--profiles",
                ",".join(args.profiles),
                "--limit",
                str(args.limit),
                "--concurrency",
                str(args.concurrency),
                "--warm-cache-sample",
                str(args.warm_cache_sample),
            ],
            resume=args.resume_completed,
        )
    except (OSError, ValueError, RuntimeError) as error:
        if args.worker and not isinstance(error, ValueError):
            print(f"Evaluation failed: {type(error).__name__}", file=sys.stderr)
        else:
            print(f"Evaluation failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
