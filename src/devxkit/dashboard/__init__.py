"""Read-only operational dashboard over the typed ecosystem snapshot."""

from .render import DASHBOARD_GENERATOR, render_dashboard
from .writer import OutputError, default_output_path, write_owner_only

__all__ = [
    "DASHBOARD_GENERATOR",
    "OutputError",
    "default_output_path",
    "render_dashboard",
    "write_owner_only",
]
