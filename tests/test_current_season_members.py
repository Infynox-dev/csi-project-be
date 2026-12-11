"""Current-season member predicate: year + cycle status in, bool out."""

from app.units.registration_cycle_service import (
    REGISTRATION_COMPLETED,
    cycle_completed_for_year,
)


def test_previous_year_completed_cycle_is_not_current_season():
    current_year = 2026
    assert cycle_completed_for_year(
        current_year - 1, REGISTRATION_COMPLETED, current_year
    ) is False
    assert cycle_completed_for_year(
        current_year, REGISTRATION_COMPLETED, current_year
    ) is True
    assert cycle_completed_for_year(
        current_year, "Declaration Submitted", current_year
    ) is False
    assert cycle_completed_for_year(None, None, current_year) is False
