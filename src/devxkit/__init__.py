"""Portable DevXKit package version, read from its authoritative distribution metadata."""

from importlib.metadata import version

__version__ = version("devxkit")

__all__ = ["__version__"]
