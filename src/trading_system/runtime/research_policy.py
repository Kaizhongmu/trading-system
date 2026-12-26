"""Reversible defaults for isolated research. Never production authorization."""
from dataclasses import dataclass

from ..core import check


@dataclass(frozen=True)
class ResearchPolicy:
    # T04–06 and Q16. All unapproved defaults are displayed in the handoff.
    sigma_days: int = 20
    match_days: int = 252
    match_tolerance: float = 0.5
    beta_days: int = 60
    # Beta(1,1) evidence frequency for directional demand measures.
    trend_prior: float = 1
    # Shape of a descriptive two-session observation. Not a money-flow label.
    close_tail: float = 0.25
    confidence_strength: float = 10

    def __post_init__(self):
        for value, lo, hi in (
            (self.sigma_days, 10, 60),
            (self.match_days, 20, 504),
            (self.beta_days, 20, 120),
        ):
            check(type(value) is int and lo <= value <= hi, "RESEARCH_DAYS")
        for value, lo, hi in (
            (self.match_tolerance, 0.1, 1),
            (self.trend_prior, 0.5, 3),
            (self.close_tail, 0.1, 0.4),
            (self.confidence_strength, 3, 30),
        ):
            check(type(value) in (float, int) and lo <= value <= hi, "RESEARCH_OPTIONS")
