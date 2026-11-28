"""Human- and AI-facing searchable catalog generation."""

from .discovery import build_catalog
from .models import Catalog

__all__ = ["Catalog", "build_catalog"]
