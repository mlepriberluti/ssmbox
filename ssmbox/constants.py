"""Shared constants and Rich console instance for ssmbox."""

from __future__ import annotations

from rich.console import Console

MAX_RECENT = 10
MAX_SEARCH_HISTORY = 20
MAX_GRID_HISTORY = 5
MAX_TABLE_PREVIEW_ROWS = 30
GO_BACK = "__GO_BACK__"
PROD_ENVIRONMENTS = frozenset({"prod", "production"})

DEFAULT_SSM_PLUGIN_URL = (
    "https://docs.aws.amazon.com/systems-manager/latest/userguide/"
    "session-manager-working-with-install-plugin.html"
)

STATE_STYLES: dict[str, str] = {
    "running": "green",
    "stopped": "red",
    "stopping": "yellow",
    "terminated": "red dim",
    "shutting-down": "yellow",
    "pending": "yellow",
}

console = Console()

# Well-known AWS regions for the region picker.
AWS_REGIONS: tuple[str, ...] = (
    "af-south-1",
    "ap-east-1",
    "ap-northeast-1",
    "ap-northeast-2",
    "ap-northeast-3",
    "ap-south-1",
    "ap-south-2",
    "ap-southeast-1",
    "ap-southeast-2",
    "ap-southeast-3",
    "ap-southeast-4",
    "ca-central-1",
    "eu-central-1",
    "eu-central-2",
    "eu-north-1",
    "eu-south-1",
    "eu-south-2",
    "eu-west-1",
    "eu-west-2",
    "eu-west-3",
    "il-central-1",
    "me-central-1",
    "me-south-1",
    "sa-east-1",
    "us-east-1",
    "us-east-2",
    "us-west-1",
    "us-west-2",
)

CACHE_EXPIRY_OPTIONS: tuple[int, ...] = (7, 14, 30, 60, 90)

GRID_TERMINALS: tuple[str, ...] = (
    "auto",
    "iterm",
    "tmux",
    "terminal_app",
    "wt",
    "windows_console",
)
