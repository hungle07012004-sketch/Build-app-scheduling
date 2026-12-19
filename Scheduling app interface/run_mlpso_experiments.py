#!/usr/bin/env python3
"""Master CLI. Never launches full-budget experiments without an explicit mode."""
import sys
from experiments.mlpso_framework.runner import main

if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, FileNotFoundError, RuntimeError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr)
        raise SystemExit(2)
