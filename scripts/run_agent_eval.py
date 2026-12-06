"""Run the gold agent evaluation with python -m scripts.run_agent_eval."""

import argparse

from evals.runner import build_comparison, run_phase


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", default="baseline")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--compare", action="store_true")
    parser.add_argument("--against", default="optimized")
    args = parser.parse_args()
    if args.compare:
        build_comparison(args.phase, args.against)
    else:
        run_phase(args.phase, args.case, args.jobs)


if __name__ == "__main__":
    main()
