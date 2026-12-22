"""Run an existing experiment config using an external Harness (default Claude Code)."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from optharness.experiments import load_config, run_experiment


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, help='Existing experiment YAML or JSON')
    parser.add_argument('--harness', default='claude_code')
    parser.add_argument('--algorithm', default=None)
    parser.add_argument('--benchmark', default=None)
    parser.add_argument('--run-id', default=None, help='Use an existing ID to resume matching checkpoints')
    args = parser.parse_args(argv)
    overrides = {'out_harness': args.harness}
    overrides.update({key: value for key, value in vars(args).items()
                      if key in ('algorithm', 'benchmark') and value is not None})
    config = load_config(args.config, overrides)
    result = run_experiment(config, run_id=args.run_id)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
