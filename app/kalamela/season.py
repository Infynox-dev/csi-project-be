"""Kalamela season resolution, write guard, and copy planning.

Pure helpers in this module are what the tests call. The request dependency
sets the season used to scope ORM selects.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from datetime import date
from typing import Any, Iterable, Optional, Sequence, Union

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, with_loader_criteria

from app.auth.models import CustomUser
from app.common.db import get_async_db
from app.common.security import get_current_user
from app.kalamela.models import (
    Appeal,
    AppealPayments,
    EventSchedule,
    GroupEvent,
    GroupEventParticipation,
    GroupEventScoreCard,
    IndividualEvent,
    IndividualEventParticipation,
    IndividualEventScoreCard,
    KalamelaExcludeMembers,
    KalamelaPayments,
    KalamelaRules,
    KalamelaSeason,
    RegistrationFee,
)

SEASON_HEADER = "X-Kalamela-Season"
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
AGE_RULE_KEYS = (
    "senior_dob_start",
    "senior_dob_end",
    "junior_dob_start",
    "junior_dob_end",
)
FEE_RULE_KEYS = ("individual_event_fee", "group_event_fee")

_season_ctx: ContextVar[Optional[KalamelaSeason]] = ContextVar(
    "kalamela_season", default=None
)
_installed = False


class MissingSeasonRules(Exception):
    def __init__(self, missing: list[str]):
        self.missing = missing
        super().__init__(", ".join(missing))


def missing_rules_http(exc: MissingSeasonRules) -> HTTPException:
    keys = ", ".join(exc.missing)
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"This season is missing required rules ({keys}). Add them before continuing.",
    )


def is_readonly_post(path: str) -> bool:
    path = path.split("?", 1)[0].rstrip("/")
    if "/export/" in f"{path}/":
        return True
    return path.endswith("/events/individual/candidates") or path.endswith(
        "/events/group/candidates"
    )


def season_write_allowed(method: str, path: str, season_status: str) -> bool:
    """Closed seasons reject writes. Reads, and the listed POSTs, stay allowed."""
    if method.upper() not in WRITE_METHODS:
        return True
    if season_status == "active":
        return True
    return method.upper() == "POST" and is_readonly_post(path)


def row_in_season(row_season_id: Optional[int], season_id: int) -> bool:
    """An id from another season is not found in the season being viewed."""
    return row_season_id is not None and row_season_id == season_id


def require_season_rules(rules: dict, keys: Sequence[str]) -> dict:
    missing = [key for key in keys if rules.get(key) in (None, "")]
    if missing:
        raise MissingSeasonRules(missing)
    return rules


def age_restrictions_from_rules(rules: dict) -> dict[str, date]:
    require_season_rules(rules, AGE_RULE_KEYS)
    return {key: date.fromisoformat(rules[key]) for key in AGE_RULE_KEYS}


def fee_amounts_from_rules(rules: dict) -> dict[str, int]:
    require_season_rules(rules, FEE_RULE_KEYS)
    return {key: int(rules[key]) for key in FEE_RULE_KEYS}


def open_season_block_reason(
    active_year: int,
    new_year: int,
    pending_payments: int,
    pending_appeals: int,
) -> Optional[str]:
    if new_year != active_year + 1:
        return f"The next season must be {active_year}–{active_year + 1}."
    if pending_payments or pending_appeals:
        return (
            "Cannot open a new season while the active season still has "
            f"{pending_payments} pending payment(s) and {pending_appeals} pending appeal(s)."
        )
    return None


def _clone(row: dict, drop: Iterable[str] = ("id",)) -> dict:
    skipped = set(drop)
    return {key: value for key, value in row.items() if key not in skipped}


def _selected_by_id(rows: Sequence[dict], selection: Union[str, Sequence[int]]) -> list[dict]:
    if selection == "all":
        return list(rows)
    wanted = set(selection)
    return [row for row in rows if row["id"] in wanted]


def _selected_events(
    rows: Sequence[dict],
    selection: Union[str, Sequence[dict]],
    event_type: str,
) -> list[dict]:
    if selection == "all":
        return list(rows)
    wanted = {
        item["id"]
        for item in selection
        if item.get("event_type") == event_type
    }
    return [row for row in rows if row["id"] in wanted]


def plan_copy(
    *,
    source_rules: Sequence[dict],
    source_fees: Sequence[dict],
    source_individual_events: Sequence[dict],
    source_group_events: Sequence[dict],
    source_schedules: Sequence[dict],
    active_rule_keys: Iterable[str],
    active_fee_names: Iterable[str],
    active_fees_by_name: dict[str, int],
    active_individual_names: Iterable[str],
    active_group_names: Iterable[str],
    rules_sel: Union[str, Sequence[int]],
    fees_sel: Union[str, Sequence[int]],
    events_sel: Union[str, Sequence[dict]],
    include_schedules: bool,
    active_season_id: int,
    source_individual_entries: Sequence[dict] = (),
    source_group_entries: Sequence[dict] = (),
    source_individual_scores: Sequence[dict] = (),
    source_group_scores: Sequence[dict] = (),
    include_entries: bool = False,
    include_scores: bool = False,
) -> dict[str, Any]:
    """Plan new rows for the active season. Does not mutate the source rows."""
    active_keys = set(active_rule_keys)
    active_fees = set(active_fee_names)
    fees_by_id = {fee["id"]: fee for fee in source_fees}
    copied_fee_names: set[str] = set()
    fees_out: list[dict] = []
    skipped_fees: list[str] = []

    def queue_fee(fee: dict) -> None:
        if fee["name"] in copied_fee_names:
            return
        new_fee = _clone(fee)
        new_fee["season_id"] = active_season_id
        fees_out.append(new_fee)
        copied_fee_names.add(fee["name"])

    for fee in _selected_by_id(source_fees, fees_sel):
        if fee["name"] in active_fees or fee["name"] in copied_fee_names:
            skipped_fees.append(fee["name"])
            continue
        queue_fee(fee)

    def copy_events(rows: Sequence[dict], event_type: str, taken_names: Iterable[str]) -> tuple[list[dict], list[str]]:
        taken = set(taken_names)
        copied: list[dict] = []
        skipped: list[str] = []
        for event in _selected_events(rows, events_sel, event_type):
            if event["name"] in taken:
                skipped.append(event["name"])
                continue
            fee_link = None
            fee_id = event.get("registration_fee_id")
            fee = fees_by_id.get(fee_id) if fee_id is not None else None
            if fee is not None:
                if fee["name"] in active_fees_by_name:
                    fee_link = {"kind": "existing", "id": active_fees_by_name[fee["name"]]}
                else:
                    queue_fee(fee)
                    fee_link = {"kind": "copied", "name": fee["name"]}
                    if fee_link.get("id") == fee["id"]:
                        raise AssertionError("copied fee must not keep the source fee id")
            new_event = _clone(event, drop=("id", "registration_fee_id"))
            new_event["season_id"] = active_season_id
            new_event["event_type"] = event_type
            new_event["source_id"] = event["id"]
            new_event["fee_link"] = fee_link
            copied.append(new_event)
            taken.add(event["name"])
        return copied, skipped

    individual, skipped_individual = copy_events(
        source_individual_events, "individual", active_individual_names
    )
    group, skipped_group = copy_events(
        source_group_events, "group", active_group_names
    )

    skipped_rules: list[str] = []
    rules_out: list[dict] = []
    seen_keys = set(active_keys)
    for rule in _selected_by_id(source_rules, rules_sel):
        if rule["rule_key"] in seen_keys:
            skipped_rules.append(rule["rule_key"])
            continue
        new_rule = _clone(rule)
        new_rule["season_id"] = active_season_id
        rules_out.append(new_rule)
        seen_keys.add(rule["rule_key"])

    copied_event_ids = {
        (event["event_type"], event["source_id"]) for event in (*individual, *group)
    }
    schedules_out: list[dict] = []
    if include_schedules:
        for schedule in source_schedules:
            key = (schedule["event_type"], schedule["event_id"])
            if key not in copied_event_ids:
                continue
            new_schedule = _clone(schedule, drop=("id", "event_id"))
            new_schedule["season_id"] = active_season_id
            new_schedule["source_event_id"] = schedule["event_id"]
            new_schedule["event_type"] = schedule["event_type"]
            schedules_out.append(new_schedule)

    carry_entries = include_entries or include_scores
    individual_entries: list[dict] = []
    group_entries: list[dict] = []
    if carry_entries:
        for row in source_individual_entries:
            if ("individual", row["individual_event_id"]) not in copied_event_ids:
                continue
            new_row = _clone(row)
            new_row["source_id"] = row["id"]
            new_row["source_event_id"] = row["individual_event_id"]
            individual_entries.append(new_row)
        for row in source_group_entries:
            if ("group", row["group_event_id"]) not in copied_event_ids:
                continue
            new_row = _clone(row)
            new_row["source_id"] = row["id"]
            new_row["source_event_id"] = row["group_event_id"]
            group_entries.append(new_row)

    copied_entry_ids = {row["source_id"] for row in individual_entries}
    group_name_by_source = {event["source_id"]: event["name"] for event in group}
    group_chests = {
        (group_name_by_source[row["source_event_id"]], row.get("chest_number"))
        for row in group_entries
        if row.get("chest_number") and row["source_event_id"] in group_name_by_source
    }
    individual_scores: list[dict] = []
    group_scores: list[dict] = []
    if include_scores:
        for row in source_individual_scores:
            if row["event_participation_id"] not in copied_entry_ids:
                continue
            new_row = _clone(row, drop=("id", "event_participation_id"))
            new_row["source_entry_id"] = row["event_participation_id"]
            individual_scores.append(new_row)
        copied_group_names = {event["name"] for event in group}
        for row in source_group_scores:
            if row["event_name"] not in copied_group_names:
                continue
            if (row["event_name"], row["chest_number"]) not in group_chests:
                continue
            new_row = _clone(row)
            new_row["season_id"] = active_season_id
            group_scores.append(new_row)

    return {
        "rules": rules_out,
        "fees": fees_out,
        "individual_events": individual,
        "group_events": group,
        "schedules": schedules_out,
        "individual_entries": individual_entries,
        "group_entries": group_entries,
        "individual_scores": individual_scores,
        "group_scores": group_scores,
        "skipped": {
            "rules": skipped_rules,
            "fees": skipped_fees,
            "individual_events": skipped_individual,
            "group_events": skipped_group,
        },
    }


def peek_season() -> Optional[KalamelaSeason]:
    return _season_ctx.get()


def current_season() -> KalamelaSeason:
    season = _season_ctx.get()
    if season is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No active Kalamela season",
        )
    return season


def push_season(season: KalamelaSeason) -> Token:
    return _season_ctx.set(season)


def pop_season(token: Token) -> None:
    _season_ctx.reset(token)


def use_live_names() -> bool:
    season = peek_season()
    if season is None:
        return True
    return season.status == "active"


def choose_label(live: Optional[str], snapshot: Optional[str]) -> Optional[str]:
    """Active season shows the live member. A closed season shows the snapshot."""
    if use_live_names() and live:
        return live
    return snapshot if snapshot else live


def entry_fields(participation) -> dict:
    member = getattr(participation, "participant", None)
    if use_live_names() and member is not None:
        user = getattr(member, "registered_user", None)
        unit = getattr(user, "unit_name", None) if user else None
        district = getattr(unit, "district", None) if unit else None
        return {
            "participant_id": member.id,
            "participant_name": member.name,
            "unit_name": unit.name if unit else None,
            "district_name": district.name if district else None,
            "phone": getattr(member, "number", None),
        }
    return {
        "participant_id": getattr(participation, "participant_id", None),
        "participant_name": getattr(participation, "participant_name", None),
        "unit_name": getattr(participation, "unit_name", None),
        "district_name": getattr(participation, "district_name", None),
        "phone": getattr(member, "number", None) if member is not None else None,
    }


def appellant_label(appeal) -> Optional[str]:
    if use_live_names() and appeal.added_by is not None:
        return appeal.added_by.name
    return appeal.appellant_name or (appeal.added_by.name if appeal.added_by else None)


def season_cache_key(name: str) -> str:
    return f"{name}:{current_season().id}"


async def load_active_season(db: AsyncSession) -> KalamelaSeason:
    stmt = (
        select(KalamelaSeason)
        .where(KalamelaSeason.status == "active")
        .execution_options(skip_kalamela_season_filter=True)
    )
    season = (await db.execute(stmt)).scalar_one_or_none()
    if season is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No active Kalamela season",
        )
    return season


async def resolve_requested_season(db: AsyncSession, header_value: Optional[str]) -> KalamelaSeason:
    if header_value in (None, ""):
        return await load_active_season(db)
    try:
        season_id = int(header_value)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Kalamela season",
        )
    season = await db.get(KalamelaSeason, season_id)
    if season is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Kalamela season not found",
        )
    return season


async def bind_staff_season(
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    _user: CustomUser = Depends(get_current_user),
):
    """Resolve X-Kalamela-Season for admin and official routes and block closed writes."""
    season = await resolve_requested_season(db, request.headers.get(SEASON_HEADER))
    if not season_write_allowed(request.method, request.url.path, season.status):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This season is closed.",
        )
    token = push_season(season)
    try:
        yield season
    finally:
        pop_season(token)


async def bind_public_season(
    request: Request,
    db: AsyncSession = Depends(get_async_db),
):
    """Public routes ignore the season header and always use the active season."""
    del request
    season = await load_active_season(db)
    token = push_season(season)
    try:
        yield season
    finally:
        pop_season(token)


def _assign_season_id(_mapper, _connection, target) -> None:
    if getattr(target, "season_id", None) is None:
        season = _season_ctx.get()
        if season is not None:
            target.season_id = season.id


def install_kalamela_season_scope() -> None:
    global _installed
    if _installed:
        return

    seasonal = (
        IndividualEvent,
        GroupEvent,
        RegistrationFee,
        KalamelaRules,
        KalamelaPayments,
        Appeal,
        GroupEventScoreCard,
        EventSchedule,
        KalamelaExcludeMembers,
    )
    for model in seasonal:
        event.listen(model, "before_insert", _assign_season_id)

    @event.listens_for(Session, "do_orm_execute")
    def _scope_selects(execute_state):
        if execute_state.execution_options.get("skip_kalamela_season_filter"):
            return
        season = _season_ctx.get()
        if season is None or not execute_state.is_select:
            return
        if execute_state.is_column_load or execute_state.is_relationship_load:
            return
        season_id = season.id
        execute_state.statement = execute_state.statement.options(
            with_loader_criteria(
                IndividualEvent,
                lambda cls: cls.season_id == season_id,
                include_aliases=True,
            ),
            with_loader_criteria(
                GroupEvent,
                lambda cls: cls.season_id == season_id,
                include_aliases=True,
            ),
            with_loader_criteria(
                RegistrationFee,
                lambda cls: cls.season_id == season_id,
                include_aliases=True,
            ),
            with_loader_criteria(
                KalamelaRules,
                lambda cls: cls.season_id == season_id,
                include_aliases=True,
            ),
            with_loader_criteria(
                KalamelaPayments,
                lambda cls: cls.season_id == season_id,
                include_aliases=True,
            ),
            with_loader_criteria(
                Appeal,
                lambda cls: cls.season_id == season_id,
                include_aliases=True,
            ),
            with_loader_criteria(
                GroupEventScoreCard,
                lambda cls: cls.season_id == season_id,
                include_aliases=True,
            ),
            with_loader_criteria(
                EventSchedule,
                lambda cls: cls.season_id == season_id,
                include_aliases=True,
            ),
            with_loader_criteria(
                KalamelaExcludeMembers,
                lambda cls: cls.season_id == season_id,
                include_aliases=True,
            ),
            with_loader_criteria(
                IndividualEventParticipation,
                lambda cls: cls.individual_event_id.in_(
                    select(IndividualEvent.id).where(IndividualEvent.season_id == season_id)
                ),
                include_aliases=True,
            ),
            with_loader_criteria(
                GroupEventParticipation,
                lambda cls: cls.group_event_id.in_(
                    select(GroupEvent.id).where(GroupEvent.season_id == season_id)
                ),
                include_aliases=True,
            ),
            with_loader_criteria(
                IndividualEventScoreCard,
                lambda cls: cls.event_participation_id.in_(
                    select(IndividualEventParticipation.id).where(
                        IndividualEventParticipation.individual_event_id.in_(
                            select(IndividualEvent.id).where(
                                IndividualEvent.season_id == season_id
                            )
                        )
                    )
                ),
                include_aliases=True,
            ),
            with_loader_criteria(
                AppealPayments,
                lambda cls: cls.appeal_id.in_(
                    select(Appeal.id).where(Appeal.season_id == season_id)
                ),
                include_aliases=True,
            ),
        )

    _installed = True


install_kalamela_season_scope()
