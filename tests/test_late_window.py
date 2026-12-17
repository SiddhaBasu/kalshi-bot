"""Settlement-aware probability: exact limits and monotonicity."""
from backend.core.btc_late_window import settlement_yes_probability as p

SIG = 1e-4  # 1 bp / second relative vol
BASIS = 3.0


def test_at_the_money_with_lots_of_time_is_a_coin_flip():
    assert abs(p(45000, 45000, None, 600, SIG, BASIS) - 0.5) < 0.01


def test_locked_in_average_far_above_strike_is_near_certain():
    # 5 s left, 55 of 60 seconds already averaged $200 above the strike
    assert p(45000, 45200, 45200, 5, SIG, BASIS) > 0.98
    assert p(45000, 44800, 44800, 5, SIG, BASIS) < 0.02


def test_known_part_of_the_average_matters():
    # same spot and strike, but a high-vs-low locked-in average changes the odds
    hi = p(45000, 45000, 45060, 20, SIG, BASIS)
    lo = p(45000, 45000, 44940, 20, SIG, BASIS)
    assert hi > 0.5 > lo


def test_basis_term_stops_overconfidence_near_the_strike():
    tight = p(45000, 45005, 45005, 5, SIG, 0.0)
    loose = p(45000, 45005, 45005, 5, SIG, 10.0)
    assert tight > loose > 0.5


def test_probability_is_clipped_and_monotone_in_spot():
    vals = [p(45000, s, s, 10, SIG, BASIS) for s in range(44900, 45101, 25)]
    assert vals == sorted(vals) and 0.01 <= vals[0] and vals[-1] <= 0.99


def test_staleness_widens_uncertainty():
    fresh = p(45000, 45010, 45010, 10, SIG, BASIS, 0.0)
    stale = p(45000, 45010, 45010, 10, SIG, BASIS, 5.0)
    assert fresh > stale > 0.5
