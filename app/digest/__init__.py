"""Digest generation, scoring, and trend detection."""

from app.digest.generator import DigestGenerator, DigestResult
from app.digest.scoring import compute_importance

__all__ = ["DigestGenerator", "DigestResult", "compute_importance"]
