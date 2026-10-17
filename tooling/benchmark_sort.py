"""Quiet standard-library benchmark of the frozen Mini Git sorting protocol."""

import argparse
import hashlib
import json
import platform
import random
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mini_git.algorithms import insertion_sort, merge_sort

SEED = 20261006
MEASURED_REPEATS = 5
DISTRIBUTIONS = ("random", "ascending", "descending", "duplicate-heavy")


def datasets(sizes=(100, 1000, 5000)):
    """One RNG, ascending size order then the declared distribution order."""
    rng = random.Random(SEED)
    for size in sizes:
        for distribution in DISTRIBUTIONS:
            if distribution == "random":
                values = [rng.randrange(0, 10 * size) for _ in range(size)]
            elif distribution == "ascending":
                values = list(range(size))
            elif distribution == "descending":
                values = list(range(size - 1, -1, -1))
            else:
                values = [rng.randrange(0, 10) for _ in range(size)]
            yield size, distribution, values


def validate_output(original, output, algorithm):
    """Posttiming order, multiplicity and independently explicit tag stability."""
    ordered = all(not output[i] < output[i - 1] for i in range(1, len(output)))
    multiset = Counter(original) == Counter(output)
    tags = [(2, "a"), (1, "b"), (2, "c"), (1, "d"), (0, "e"), (2, "f")]
    stable = algorithm(list(tags), key=lambda item: item[0]) == [
        (0, "e"),
        (1, "b"),
        (1, "d"),
        (2, "a"),
        (2, "c"),
        (2, "f"),
    ]
    return {
        "nondecreasing": ordered,
        "multiset": multiset,
        "stable_tags": stable,
        "pass": ordered and multiset and stable,
    }


def run_benchmark(*, sizes=(100, 1000, 5000), algorithms=None, timer=None):
    """Default complete protocol; small fixtures/timer are test dependencies."""
    algorithms = (
        {"merge": merge_sort, "insertion": insertion_sort}
        if algorithms is None
        else algorithms
    )
    timer = time.perf_counter_ns if timer is None else timer
    results = []
    rounds = [("warmup", -1)] + [
        ("measured", iteration) for iteration in range(MEASURED_REPEATS)
    ]
    for size, distribution, original in datasets(sizes):
        digest = hashlib.sha256(
            json.dumps(original, separators=(",", ":")).encode()
        ).hexdigest()
        entries = {
            name: {
                "raw_ns": [],
                "correctness": [],
                "warmup_correctness": None,
                "median_ns": None,
                "valid": True,
                "errors": [],
            }
            for name in ("merge", "insertion")
        }
        schedule = []
        for kind, iteration in rounds:
            is_warmup = kind == "warmup"
            order = (
                ("merge", "insertion")
                if is_warmup or iteration % 2 == 0
                else ("insertion", "merge")
            )
            schedule.append(
                {
                    "kind": kind,
                    "iteration": iteration,
                    "order": list(order),
                }
            )
            for name in order:
                algorithm = algorithms[name]
                fresh = list(original)
                begin = timer()
                try:
                    output = algorithm(fresh)
                except Exception as error:
                    elapsed = timer() - begin
                    check = {"pass": False, "exception": type(error).__name__}
                else:
                    elapsed = timer() - begin
                    try:
                        check = validate_output(original, output, algorithm)
                    except Exception as error:
                        check = {"pass": False, "exception": type(error).__name__}
                entry = entries[name]
                entry["valid"] = entry["valid"] and check["pass"]
                if not check["pass"]:
                    entry["errors"].append({"iteration": iteration, "check": check})
                if is_warmup:
                    entry["warmup_correctness"] = check
                else:
                    entry["raw_ns"].append(elapsed)
                    entry["correctness"].append(check)
        valid = all(entry["valid"] for entry in entries.values())
        for entry in entries.values():
            entry["dataset_valid"] = valid
            if valid:
                samples = insertion_sort(entry["raw_ns"])
                entry["median_ns"] = samples[len(samples) // 2]
        results.append(
            {
                "size": size,
                "distribution": distribution,
                "input_sha256": digest,
                "input_encoding": "compact JSON integer list UTF-8",
                "valid": valid,
                "schedule": schedule,
                "algorithms": entries,
            }
        )
    return {
        "schema_version": 1,
        "valid": all(row["valid"] for row in results),
        "environment": {
            "python_version": sys.version,
            "executable": sys.executable,
            "OS": platform.system(),
            "platform": platform.platform(),
            "machine": platform.machine(),
            "CPU": platform.processor() or "unavailable",
            "observed_at_utc": datetime.now(timezone.utc).isoformat(),
        },
        "seed": SEED,
        "sizes": list(sizes),
        "distributions": list(DISTRIBUTIONS),
        "generation_rules": {
            "random": "n randrange(0,10*n)",
            "ascending": "range(n)",
            "descending": "range(n-1,-1,-1)",
            "duplicate-heavy": "n randrange(0,10)",
        },
        "warmup": 1,
        "measured_repeats": MEASURED_REPEATS,
        "timer": "perf_counter_ns",
        "unit": "ns",
        "timing_scope": "sorting call only; fresh copy/setup and all validation excluded; internal allocations included",
        "median_method": "direct insertion_sort(raw_ns)[2]",
        "datasets": results,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    report = run_benchmark()
    args.output.write_text(
        json.dumps(report, ensure_ascii=True, indent=2) + "\n", encoding="utf-8"
    )
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
