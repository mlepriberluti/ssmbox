"""Allow running ssmbox via ``python -m ssmbox``."""

from __future__ import annotations

import sys

from ssmbox.cli import main
from ssmbox.constants import console

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        console.print("\n[dim]Exiting…[/]")
        sys.exit(130)
