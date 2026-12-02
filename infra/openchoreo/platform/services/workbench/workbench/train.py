"""Reproducible training entry point shared by workflow and workbench jobs."""
import argparse
from contextlib import redirect_stdout
import json
import sys

from .ml import train_model
from .settings import get_ml_settings


def bounded_int(low, high):
    def parse(value):
        value = int(value)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f'Must be between {low} and {high}')
        return value
    return parse


def main():
    parser = argparse.ArgumentParser(description='Train and register the bundled iris classifier')
    parser.add_argument('--seed', type=bounded_int(0, 2**32 - 1), default=42)
    parser.add_argument('--n-estimators', type=bounded_int(1, 200), default=50)
    args = parser.parse_args()
    try:
        with redirect_stdout(sys.stderr):
            result = train_model(get_ml_settings(), args.seed, args.n_estimators)
    except Exception:
        # Avoid exception details: upstream errors can contain endpoints or credentials.
        print('Training failed; check authenticated MLflow connectivity and service logs.', file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
