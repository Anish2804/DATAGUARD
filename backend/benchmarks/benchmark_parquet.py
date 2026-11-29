"""Benchmark the PARQUET format only. See benchmarks/benchmark_validation.py for definitions.

Usage: uv run python -m benchmarks.benchmark_parquet [--reps 10] [--warmups 2] [--no-db]
"""

import sys

from benchmarks import benchmark_validation

if __name__ == "__main__":
    sys.argv[1:1] = ["--format", "parquet"]
    benchmark_validation.main()
