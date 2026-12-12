"""Pure checks for Kalamela season writes, missing rules, and copy planning."""

from copy import deepcopy
from datetime import date

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.kalamela.season import (  # noqa: E402
    AGE_RULE_KEYS,
    FEE_RULE_KEYS,
    MissingSeasonRules,
    age_restrictions_from_rules,
    fee_amounts_from_rules,
    plan_copy,
    row_in_season,
    season_write_allowed,
)


def test_closed_season_rejects_writes_and_allows_readonly_posts():
    assert season_write_allowed("POST", "/api/kalamela/admin/events/individual", "closed") is False
    assert season_write_allowed("PUT", "/api/kalamela/admin/rules/3", "closed") is False
    assert season_write_allowed("PATCH", "/api/kalamela/official/payment/1", "closed") is False
    assert season_write_allowed("DELETE", "/api/kalamela/admin/events/group/4", "closed") is False
    assert season_write_allowed("POST", "/api/kalamela/admin/events/individual", "active") is True
    assert season_write_allowed("DELETE", "/api/kalamela/official/participants/individual/9", "active") is True
    assert season_write_allowed("GET", "/api/kalamela/admin/events", "closed") is True
    assert season_write_allowed("POST", "/api/kalamela/admin/events/individual/candidates", "closed") is True
    assert season_write_allowed("POST", "/api/kalamela/admin/events/group/candidates", "closed") is True
    assert season_write_allowed("POST", "/api/kalamela/admin/export/events", "closed") is True
    assert season_write_allowed("POST", "/api/kalamela/admin/export/chest-numbers", "closed") is True
    assert season_write_allowed("POST", "/api/kalamela/admin/export/results", "closed") is True
    assert season_write_allowed("POST", "/api/kalamela/admin/scores/individual", "closed") is False


def test_id_from_another_season_is_not_found():
    assert row_in_season(1, 2) is False
    assert row_in_season(None, 2) is False
    assert row_in_season(2, 2) is True


def test_missing_rules_raise_instead_of_defaults():
    try:
        age_restrictions_from_rules({})
        raise AssertionError("empty rules should fail")
    except MissingSeasonRules as exc:
        assert list(exc.missing) == list(AGE_RULE_KEYS)

    try:
        fee_amounts_from_rules({"individual_event_fee": "50"})
        raise AssertionError("missing group fee should fail")
    except MissingSeasonRules as exc:
        assert exc.missing == ["group_event_fee"]

    ages = age_restrictions_from_rules({
        "senior_dob_start": "1992-02-02",
        "senior_dob_end": "2006-03-03",
        "junior_dob_start": "2006-03-04",
        "junior_dob_end": "2012-04-04",
    })
    assert ages["senior_dob_start"] == date(1992, 2, 2)
    assert ages["junior_dob_end"] == date(2012, 4, 4)
    assert fee_amounts_from_rules({
        "individual_event_fee": "50",
        "group_event_fee": "100",
    }) == {"individual_event_fee": 50, "group_event_fee": 100}
    assert FEE_RULE_KEYS == ("individual_event_fee", "group_event_fee")


def _plan(**overrides):
    base = dict(
        source_rules=[{"id": 1, "season_id": 1, "rule_key": "individual_event_fee", "rule_value": "50"}],
        source_fees=[{"id": 5, "season_id": 1, "name": "Group Event Fee", "amount": 100, "event_type": "group", "qr_code_id": None}],
        source_individual_events=[],
        source_group_events=[{
            "id": 9,
            "season_id": 1,
            "name": "Choir",
            "registration_fee_id": 5,
            "is_mandatory": False,
            "is_active": True,
        }],
        source_schedules=[{"id": 3, "season_id": 1, "event_id": 9, "event_type": "group", "stage_name": "Final"}],
        active_rule_keys=[],
        active_fee_names=[],
        active_fees_by_name={},
        active_individual_names=[],
        active_group_names=[],
        rules_sel=[],
        fees_sel=[],
        events_sel="all",
        include_schedules=True,
        active_season_id=2,
    )
    base.update(overrides)
    return plan_copy(**base)


def test_copy_creates_new_rows_skips_existing_names_and_leaves_source():
    source_fees = [{"id": 5, "season_id": 1, "name": "Group Event Fee", "amount": 100, "event_type": "group", "qr_code_id": None}]
    source_events = [{
        "id": 9,
        "season_id": 1,
        "name": "Choir",
        "registration_fee_id": 5,
        "is_mandatory": False,
        "is_active": True,
    }]
    before_fees = deepcopy(source_fees)
    before_events = deepcopy(source_events)
    plan = _plan(source_fees=source_fees, source_group_events=source_events)

    assert source_fees == before_fees
    assert source_events == before_events
    assert plan["fees"][0]["season_id"] == 2
    assert "id" not in plan["fees"][0]
    assert plan["fees"][0]["name"] == "Group Event Fee"
    copied = plan["group_events"][0]
    assert copied["season_id"] == 2
    assert copied["source_id"] == 9
    assert copied["fee_link"] == {"kind": "copied", "name": "Group Event Fee"}
    assert "id" not in copied["fee_link"]
    assert plan["schedules"][0]["season_id"] == 2
    assert plan["schedules"][0]["source_event_id"] == 9
    assert "event_id" not in plan["schedules"][0]

    skipped = _plan(
        source_fees=source_fees,
        source_group_events=source_events,
        active_group_names=["Choir"],
        active_fee_names=["Group Event Fee"],
        active_fees_by_name={"Group Event Fee": 8},
        fees_sel="all",
        include_schedules=True,
    )
    assert skipped["group_events"] == []
    assert skipped["fees"] == []
    assert skipped["schedules"] == []
    assert skipped["skipped"]["group_events"] == ["Choir"]
    assert skipped["skipped"]["fees"] == ["Group Event Fee"]
    assert source_fees == before_fees
    assert source_events[0]["season_id"] == 1
    assert source_events[0]["registration_fee_id"] == 5

    reused = _plan(
        active_fee_names=["Group Event Fee"],
        active_fees_by_name={"Group Event Fee": 8},
    )
    assert reused["fees"] == []
    assert reused["group_events"][0]["fee_link"] == {"kind": "existing", "id": 8}
    assert reused["group_events"][0]["fee_link"]["id"] != 5


def test_carry_entries_and_scores_follow_selected_events():
    plan = _plan(
        include_entries=True,
        include_scores=True,
        source_individual_entries=[{
            "id": 4,
            "individual_event_id": 9,
            "participant_id": 7,
            "participant_name": "Ada",
            "chest_number": "101",
            "added_by_id": 3,
        }],
        source_individual_scores=[{
            "id": 6,
            "event_participation_id": 4,
            "participant_id": 7,
            "awarded_mark": 80,
            "grade": "A",
            "grade_points": 5,
            "rank": 1,
            "rank_points": 5,
            "total_points": 10,
        }],
        source_group_scores=[{
            "id": 8,
            "event_name": "Choir",
            "chest_number": "CD-1",
            "awarded_mark": 70,
        }],
    )
    assert plan["individual_entries"] == []
    assert plan["individual_scores"] == []
    assert plan["group_scores"] == []

    carried = _plan(
        include_scores=True,
        events_sel=[{"id": 9, "event_type": "group"}],
        source_group_entries=[{
            "id": 11,
            "group_event_id": 9,
            "participant_id": 7,
            "participant_name": "Ada",
            "chest_number": "CD-1",
            "added_by_id": 3,
        }],
        source_group_scores=[{
            "id": 8,
            "event_name": "Choir",
            "chest_number": "CD-1",
            "awarded_mark": 70,
            "grade": "B",
            "grade_points": 3,
            "rank": 1,
            "rank_points": 5,
            "total_points": 5,
        }],
    )
    assert carried["group_entries"][0]["source_id"] == 11
    assert carried["group_entries"][0]["source_event_id"] == 9
    assert "id" not in carried["group_entries"][0]
    assert carried["group_scores"][0]["season_id"] == 2
    assert carried["group_scores"][0]["event_name"] == "Choir"
