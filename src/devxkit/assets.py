"""Paths to versioned assets shipped with the standalone DevXKit package."""

from pathlib import Path


def assets_root() -> Path:
    """Return the installed package asset directory."""
    return Path(__file__).resolve().parent / "assets"


def mcp_manifest_path() -> Path:
    """Return the standalone MCP capability manifest."""
    return assets_root() / "mcps" / "MANIFEST.yaml"


def skills_root() -> Path:
    """Return the core DevXKit skills bundled with the package."""
    return assets_root() / "skills"


def gitnexus_scripts_root() -> Path:
    """Return the bundled GitNexus operational helpers."""
    return assets_root() / "gitnexus"


def herdr_cockpit_root() -> Path:
    """Return the installed DevXKit-owned Herdr cockpit source."""
    return assets_root() / "herdr" / "jesuserro-cockpit"
