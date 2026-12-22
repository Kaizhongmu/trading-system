"""Offline Part 1 arithmetic. Callers supply the verified inputs and method."""
from __future__ import annotations

from fractions import Fraction

from .baseline import _number, sample_budget
from .core import check


def _as_float(value):
    try:
        result = _number(float(value))
    except OverflowError:
        raise ValueError("COEFFICIENT_RANGE") from None
    check(result or not value, "COEFFICIENT_RANGE")
    return result


def cohort_betas(stats, *, method, daily_free_parameters):
    """Solve two joint slopes from cohort.sufficient_statistics for one segment.

    No model is selected here. The declared total includes both slopes plus any
    other free parameters estimated in the same daily window, e.g. an intercept.
    The caller independently verifies benchmark mapping and method approval.
    """
    check(method == "joint_centered_moments", "BETA_METHOD")
    check(type(daily_free_parameters) is int and daily_free_parameters >= 2, "BETA_PARAMETERS")
    dates = tuple(stats["included_dates"])
    check(type(stats["observed_sessions"]) is int and len(dates) == stats["observed_sessions"],
          "BETA_SESSIONS")
    sample_budget(dates, dates, observed_bars=0, effective_bars=0,
                  daily_free_parameters=daily_free_parameters, intraday_free_parameters=0)
    gram = stats["centered_bps2"]
    check(isinstance(gram, (tuple, list)) and len(gram) == 3
          and all(isinstance(row, (tuple, list)) and len(row) == 3 for row in gram),
          "MOMENT_SHAPE")
    # Keep all products exact for the supplied numbers. This avoids cancellation
    # and overflow in the determinant without imposing a regularisation policy.
    gram = tuple(tuple(Fraction(_number(x)) for x in row) for row in gram)
    check(gram == tuple(zip(*gram)), "ASYMMETRIC_MOMENTS")
    yy, ym, ys = gram[0]
    mm, ms = gram[1][1:]
    ss = gram[2][2]
    det = mm * ss - ms * ms
    check(mm > 0 and ss > 0 and det > 0, "SINGULAR_OR_INVALID_FACTORS")
    market = (ym * ss - ys * ms) / det
    sector = (ys * mm - ym * ms) / det
    check(yy >= ym * market + ys * sector, "INVALID_RESPONSE_MOMENTS")
    return dict(method=method, observed_sessions=len(dates),
                daily_free_parameters=daily_free_parameters,
                beta_market=_as_float(market), beta_sector=_as_float(sector))


def coefficient_review(prior, estimate, *, source, single_value_ref=None):
    """S13. Apply one retention rate. A forced single rate needs a documented reason.

    Compare magnitudes exactly in decimal units. Equality does not trigger review.
    """
    check(source in ("published", "unpublished", "local"), "COEFFICIENT_SOURCE")
    rate = 42 if source == "published" else 74
    if single_value_ref is not None:
        check(isinstance(single_value_ref, str) and single_value_ref.strip(), "SINGLE_VALUE_REF")
        rate = 45
    retained = Fraction(str(_number(prior))) * Fraction(rate, 100)
    boundary = 2 * abs(retained)
    local = Fraction(str(_number(estimate)))
    return dict(source=source, single_value_ref=single_value_ref, retention=rate / 100,
                retained=_as_float(retained), review_threshold=_as_float(boundary),
                review_required=abs(local) > boundary)
