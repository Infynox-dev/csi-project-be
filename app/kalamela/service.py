"""Kalamela service layer - complete business logic implementation."""

from datetime import date, datetime, timedelta
from typing import List, Optional, Dict, Any
from collections import defaultdict
import re

from app.common.datetime_utils import now_ist

from sqlalchemy import delete, select, func, update, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload
from fastapi import HTTPException, status, UploadFile

from app.auth.models import CustomUser, UnitMembers, UnitName, ClergyDistrict, UserType
from app.kalamela.models import (
    IndividualEvent,
    GroupEvent,
    IndividualEventParticipation,
    GroupEventParticipation,
    KalamelaExcludeMembers,
    KalamelaPayments,
    IndividualEventScoreCard,
    GroupEventScoreCard,
    Appeal,
    AppealPayments,
    SeniorityCategory,
    GenderRestriction,
    PaymentStatus,
    AppealStatus,
    KalamelaRules,
    KalamelaSeason,
    EventSchedule,
    ScheduleStatus,
    EventType,
    RegistrationFee,
)
from app.kalamela import schemas as kala_schema
from app.kalamela.season import (
    MissingSeasonRules,
    age_restrictions_from_rules,
    current_season,
    entry_fields,
    fee_amounts_from_rules,
    open_season_block_reason,
    plan_copy,
    use_live_names,
    missing_rules_http,
)
from app.common.storage import save_upload_file
from app.units.registration_cycle_service import (
    get_current_registration_year,
    members_in_current_season,
    require_unit_in_current_season,
)


# =============================================================================
# Rules Management - Database-driven configuration
# =============================================================================

# Cache for rules, keyed by season id, to avoid repeated DB queries
_rules_cache: Dict[int, Dict[str, str]] = {}
_rules_cache_timestamp: Dict[int, datetime] = {}
RULES_CACHE_TTL = timedelta(minutes=5)  # Cache TTL of 5 minutes


async def get_kalamela_rules(db: AsyncSession, force_refresh: bool = False) -> Dict[str, str]:
    """
    Fetch active rules for the resolved season.

    Uses caching to avoid repeated DB queries. Cache expires after 5 minutes.
    """
    season = current_season()
    cached = _rules_cache.get(season.id)
    cached_at = _rules_cache_timestamp.get(season.id)
    if (
        not force_refresh
        and cached is not None
        and cached_at
        and now_ist() - cached_at < RULES_CACHE_TTL
    ):
        return cached

    stmt = select(KalamelaRules).where(
        KalamelaRules.is_active == True,
        KalamelaRules.season_id == season.id,
    )
    result = await db.execute(stmt)
    rules = result.scalars().all()
    data = {rule.rule_key: rule.rule_value for rule in rules}
    _rules_cache[season.id] = data
    _rules_cache_timestamp[season.id] = now_ist()
    return data


async def get_rule_value(db: AsyncSession, rule_key: str, default: Any = None) -> Any:
    """
    Get a specific rule value by key.
    
    Args:
        db: Database session
        rule_key: The key of the rule to fetch
        default: Default value if rule not found
    
    Returns:
        The rule value or default
    """
    rules = await get_kalamela_rules(db)
    return rules.get(rule_key, default)


async def get_age_restrictions(db: AsyncSession) -> Dict[str, date]:
    """
    Get age restriction rules as date objects.
    
    Returns:
        Dict with keys: senior_dob_start, senior_dob_end, junior_dob_start, junior_dob_end
    """
    rules = await get_kalamela_rules(db)
    try:
        return age_restrictions_from_rules(rules)
    except MissingSeasonRules as exc:
        raise missing_rules_http(exc) from exc


async def get_participation_limits(db: AsyncSession) -> Dict[str, int]:
    """
    Get participation limit rules as integers.
    
    Returns:
        Dict with keys: max_individual_events_per_person, max_participants_per_unit_per_event, 
                       max_groups_per_unit_per_group_event
    """
    rules = await get_kalamela_rules(db)
    
    return {
        "max_individual_events_per_person": int(rules.get("max_individual_events_per_person", "5")),
        "max_participants_per_unit_per_event": int(rules.get("max_participants_per_unit_per_event", "2")),
        "max_groups_per_unit_per_group_event": int(rules.get("max_groups_per_unit_per_group_event", "1")),
        "max_groups_per_district_per_group_event": 2,  # Fixed rule: max 2 teams per district
    }


async def get_fee_config(db: AsyncSession) -> Dict[str, int]:
    """
    Get fee configuration rules as integers.
    
    Returns:
        Dict with keys: individual_event_fee, group_event_fee, appeal_fee
    """
    rules = await get_kalamela_rules(db)
    try:
        return fee_amounts_from_rules(rules)
    except MissingSeasonRules as exc:
        raise missing_rules_http(exc) from exc


async def get_appeal_fee(db: AsyncSession) -> int:
    """Appeal fee from the season rules. Missing rules are an error."""
    rules = await get_kalamela_rules(db)
    if rules.get("appeal_fee") in (None, ""):
        raise missing_rules_http(MissingSeasonRules(["appeal_fee"]))
    return int(rules["appeal_fee"])


def get_participation_category_from_dob(
    dob: Optional[date],
    age_restrictions: Dict[str, date]
) -> str:
    """
    Determine participation category (Junior/Senior/Ineligible) based on DOB.
    
    Args:
        dob: Date of birth
        age_restrictions: Dict with senior_dob_start, senior_dob_end, junior_dob_start, junior_dob_end
    
    Returns:
        "Junior", "Senior", "Ineligible", or "Unknown"
    """
    if not dob:
        return "Unknown"
    
    if age_restrictions["junior_dob_start"] <= dob <= age_restrictions["junior_dob_end"]:
        return "Junior"
    elif age_restrictions["senior_dob_start"] <= dob <= age_restrictions["senior_dob_end"]:
        return "Senior"
    else:
        return "Ineligible"


def invalidate_rules_cache():
    """Invalidate the rules cache to force a refresh on next access."""
    _rules_cache.clear()
    _rules_cache_timestamp.clear()


def member_snapshot(member: UnitMembers) -> Dict[str, Optional[str]]:
    user = member.registered_user
    unit = user.unit_name if user else None
    district = unit.district if unit else None
    return {
        "participant_name": member.name,
        "unit_name": unit.name if unit else None,
        "district_name": district.name if district else None,
    }


# =============================================================================
# Scoring System - Auto-calculation helpers
# =============================================================================

def calculate_grade(awarded_mark: float) -> tuple:
    """
    Calculate grade and grade points from marks (out of 100).
    
    Grade Thresholds:
    - A Grade: 60% and above → 5 points
    - B Grade: 50% to 59% → 3 points
    - C Grade: 40% to 49% → 1 point
    - Below 40%: No grade → 0 points
    
    Args:
        awarded_mark: Marks out of 100 (supports decimal values)
    
    Returns: (grade: str|None, grade_points: int)
    """
    if awarded_mark >= 60:
        return ("A", 5)
    elif awarded_mark >= 50:
        return ("B", 3)
    elif awarded_mark >= 40:
        return ("C", 1)
    else:
        return (None, 0)


def calculate_rank_points(rank: Optional[int]) -> int:
    """
    Calculate rank points from position.
    
    Rank Points:
    - 1st Rank: 5 points
    - 2nd Rank: 3 points
    - 3rd Rank: 1 point
    - 4th and below: 0 points
    
    Returns: rank_points (int)
    """
    if rank == 1:
        return 5
    elif rank == 2:
        return 3
    elif rank == 3:
        return 1
    else:
        return 0


def assign_ranks(scores: List[Dict], mark_key: str = "awarded_mark") -> List[Dict]:
    """
    Assign ranks to scores based on marks (descending order).
    Handles ties by giving same rank to equal marks.
    
    Args:
        scores: List of score dictionaries
        mark_key: Key for marks in dictionary
    
    Returns: List with rank and rank_points added
    """
    if not scores:
        return scores
    
    # Sort by marks descending
    sorted_scores = sorted(scores, key=lambda x: x.get(mark_key, 0), reverse=True)
    
    current_rank = 1
    previous_mark = None
    
    for idx, score in enumerate(sorted_scores):
        current_mark = score.get(mark_key, 0)
        
        # Handle ties: same marks = same rank
        if previous_mark is not None and current_mark < previous_mark:
            current_rank = idx + 1
        
        # Only top 3 get rank points
        if current_rank <= 3:
            score["rank"] = current_rank
            score["rank_points"] = calculate_rank_points(current_rank)
        else:
            score["rank"] = None
            score["rank_points"] = 0
        
        previous_mark = current_mark
    
    return sorted_scores


# Event Management Functions
async def list_all_individual_events(
    db: AsyncSession,
    district_id: int,
    include_inactive: bool = False,
) -> Dict[str, List[Dict]]:
    """
    List all individual events with participation counts and remaining slots.
    
    Args:
        db: Database session
        district_id: District ID for counting participations
        include_inactive: If True, include inactive events (for admin). Default False.
    
    Returns dict grouped by category.
    """
    stmt = select(IndividualEvent).options(
        joinedload(IndividualEvent.event_category)
    )
    
    # Filter by is_active unless include_inactive is True
    if not include_inactive:
        stmt = stmt.where(IndividualEvent.is_active == True)
    
    stmt = stmt.order_by(IndividualEvent.category_id, IndividualEvent.name)
    result = await db.execute(stmt)
    events = list(result.unique().scalars().all())

    count_rows = await db.execute(
        select(
            IndividualEventParticipation.individual_event_id,
            func.count(),
        )
        .join(CustomUser, IndividualEventParticipation.added_by_id == CustomUser.id)
        .where(CustomUser.clergy_district_id == district_id)
        .group_by(IndividualEventParticipation.individual_event_id)
    )
    counts = {event_id: count for event_id, count in count_rows.all()}
    
    event_dict = {}
    
    for event in events:
        count = counts.get(event.id, 0)
        
        remaining_slots = max(0, 2 - count)
        
        category = event.event_category.name if event.event_category else "Uncategorized"
        if category not in event_dict:
            event_dict[category] = []
        
        event_dict[category].append({
            "event": {
                "id": event.id,
                "name": event.name,
                "description": event.description,
                "category_id": event.category_id,
                "category_name": event.event_category.name if event.event_category else None,
                "registration_fee_id": event.registration_fee_id,
                "is_mandatory": event.is_mandatory,
                "is_active": event.is_active,
                "gender_restriction": event.gender_restriction.value if event.gender_restriction else None,
                "seniority_restriction": event.seniority_restriction.value if event.seniority_restriction else None,
            },
            "participation_count": count,
            "remaining_slots": remaining_slots,
        })
    
    return event_dict


async def list_all_group_events(
    db: AsyncSession,
    user: CustomUser,
    include_inactive: bool = False,
) -> Dict[str, Dict]:
    """
    List all group events with team counts per district/unit.
    
    Args:
        db: Database session
        user: Current user for counting participations
        include_inactive: If True, include inactive events (for admin). Default False.
    """
    stmt = select(GroupEvent).options(
        joinedload(GroupEvent.registration_fee),
        joinedload(GroupEvent.event_category)
    )
    
    # Filter by is_active unless include_inactive is True
    if not include_inactive:
        stmt = stmt.where(GroupEvent.is_active == True)
    
    stmt = stmt.order_by(GroupEvent.name)
    result = await db.execute(stmt)
    events = list(result.unique().scalars().all())

    count_rows = await db.execute(
        select(
            GroupEventParticipation.group_event_id,
            func.count(func.distinct(GroupEventParticipation.chest_number)),
        )
        .select_from(GroupEventParticipation)
        .join(UnitMembers, GroupEventParticipation.participant_id == UnitMembers.id)
        .join(CustomUser, UnitMembers.registered_user_id == CustomUser.id)
        .join(UnitName, CustomUser.unit_name_id == UnitName.id)
        .where(UnitName.clergy_district_id == user.clergy_district_id)
        .group_by(GroupEventParticipation.group_event_id)
    )
    counts = {event_id: count for event_id, count in count_rows.all()}
    
    group_events_dict = {}
    
    for event in events:
        district_team_count = counts.get(event.id, 0)
        
        # Calculate remaining slots (max 2 teams per district)
        max_teams_per_district = 2  # Fixed rule: max 2 teams per district per event
        remaining_slots = max(0, max_teams_per_district - district_team_count)
        is_registration_complete = remaining_slots == 0
        
        # Use event name as key and serialize event data
        group_events_dict[event.name] = {
            "id": event.id,
            "name": event.name,
            "description": event.description,
            "category_id": event.category_id,
            "category_name": event.event_category.name if event.event_category else None,
            "max_allowed_limit": event.max_allowed_limit,
            "min_allowed_limit": event.min_allowed_limit,
            "per_unit_allowed_limit": event.per_unit_allowed_limit,
            "registration_fee_id": event.registration_fee_id,
            "is_mandatory": event.is_mandatory,
            "is_active": event.is_active,
            "gender_restriction": event.gender_restriction.value if event.gender_restriction else None,
            "seniority_restriction": event.seniority_restriction.value if event.seniority_restriction else None,
            "participation_count": district_team_count,  # Teams registered by this district
            "remaining_slots": remaining_slots,          # Teams remaining for this district
            "is_registration_complete": is_registration_complete,  # Easy boolean check
        }
    
    return group_events_dict


async def individual_event_members_data(
    db: AsyncSession,
    event: IndividualEvent,
    district_id: int,
    unit_id: Optional[int] = None,
) -> List[UnitMembers]:
    """
    Get eligible members for an individual event.
    
    Filters by:
    - District
    - Unit (optional)
    - Gender (from event.gender_restriction column)
    - Age/DOB (from event.seniority_restriction column) - using DB rules
    - Not excluded
    - Not already registered for this event
    - Unit completed the current youth registration season
    """
    # Get age restrictions from database
    age_restrictions = await get_age_restrictions(db)
    current_year = await get_current_registration_year(db)
    
    # Get excluded members
    stmt_excluded = select(KalamelaExcludeMembers.members_id)
    result_excluded = await db.execute(stmt_excluded)
    excluded_ids = [row[0] for row in result_excluded.all()]
    
    # Get already registered members for this event from this district
    stmt_registered = select(IndividualEventParticipation.participant_id).join(
        CustomUser, IndividualEventParticipation.added_by_id == CustomUser.id
    ).where(
        and_(
            IndividualEventParticipation.individual_event_id == event.id,
            CustomUser.clergy_district_id == district_id
        )
    )
    result_registered = await db.execute(stmt_registered)
    registered_ids = [row[0] for row in result_registered.all()]
    
    # Base query
    stmt = select(UnitMembers).join(
        CustomUser, UnitMembers.registered_user_id == CustomUser.id
    ).join(
        UnitName, CustomUser.unit_name_id == UnitName.id
    ).where(
        UnitName.clergy_district_id == district_id,
        members_in_current_season(current_year),
    )
    
    # Filter by unit if provided
    if unit_id:
        stmt = stmt.where(CustomUser.unit_name_id == unit_id)
    
    # Exclude already registered and excluded members
    if registered_ids:
        stmt = stmt.where(UnitMembers.id.notin_(registered_ids))
    if excluded_ids:
        stmt = stmt.where(UnitMembers.id.notin_(excluded_ids))
    
    # Gender filtering using database column
    if event.gender_restriction:
        if event.gender_restriction == GenderRestriction.MALE:
            stmt = stmt.where(UnitMembers.gender == "M")
        elif event.gender_restriction == GenderRestriction.FEMALE:
            stmt = stmt.where(UnitMembers.gender == "F")
    
    # Age/Seniority filtering using database column
    if event.seniority_restriction:
        if event.seniority_restriction == SeniorityCategory.JUNIOR:
            stmt = stmt.where(
                and_(
                    UnitMembers.dob >= age_restrictions["junior_dob_start"],
                    UnitMembers.dob <= age_restrictions["junior_dob_end"]
                )
            )
        elif event.seniority_restriction == SeniorityCategory.SENIOR:
            stmt = stmt.where(
                and_(
                    UnitMembers.dob >= age_restrictions["senior_dob_start"],
                    UnitMembers.dob <= age_restrictions["senior_dob_end"]
                )
            )
    
    stmt = stmt.order_by(UnitMembers.name)
    
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def group_event_members_data(
    db: AsyncSession,
    event: GroupEvent,
    district_id: int,
    unit_id: Optional[int] = None,
) -> List[UnitMembers]:
    """
    Get eligible members for a group event.
    
    Filters by:
    - District
    - Unit (optional)
    - Gender (from event.gender_restriction column)
    - Age/DOB (from event.seniority_restriction column) - using DB rules
    - Not excluded
    - Not already registered for this event
    - Unit completed the current youth registration season
    """
    # Get age restrictions from database
    age_restrictions = await get_age_restrictions(db)
    current_year = await get_current_registration_year(db)
    
    # Get excluded members
    stmt_excluded = select(KalamelaExcludeMembers.members_id)
    result_excluded = await db.execute(stmt_excluded)
    excluded_ids = [row[0] for row in result_excluded.all()]
    
    # Get already registered members
    stmt_registered = select(GroupEventParticipation.participant_id).join(
        CustomUser, GroupEventParticipation.added_by_id == CustomUser.id
    ).where(
        and_(
            GroupEventParticipation.group_event_id == event.id,
            CustomUser.clergy_district_id == district_id
        )
    )
    result_registered = await db.execute(stmt_registered)
    registered_ids = [row[0] for row in result_registered.all()]
    
    # Base query
    stmt = select(UnitMembers).join(
        CustomUser, UnitMembers.registered_user_id == CustomUser.id
    ).join(
        UnitName, CustomUser.unit_name_id == UnitName.id
    ).where(
        UnitName.clergy_district_id == district_id,
        members_in_current_season(current_year),
    )
    
    if unit_id:
        stmt = stmt.where(CustomUser.unit_name_id == unit_id)
    
    if registered_ids:
        stmt = stmt.where(UnitMembers.id.notin_(registered_ids))
    if excluded_ids:
        stmt = stmt.where(UnitMembers.id.notin_(excluded_ids))
    
    # Gender filtering using database column
    if event.gender_restriction:
        if event.gender_restriction == GenderRestriction.MALE:
            stmt = stmt.where(UnitMembers.gender == "M")
        elif event.gender_restriction == GenderRestriction.FEMALE:
            stmt = stmt.where(UnitMembers.gender == "F")
    
    # Age/Seniority filtering using database column
    if event.seniority_restriction:
        if event.seniority_restriction == SeniorityCategory.JUNIOR:
            stmt = stmt.where(
                and_(
                    UnitMembers.dob >= age_restrictions["junior_dob_start"],
                    UnitMembers.dob <= age_restrictions["junior_dob_end"]
                )
            )
        elif event.seniority_restriction == SeniorityCategory.SENIOR:
            stmt = stmt.where(
                and_(
                    UnitMembers.dob >= age_restrictions["senior_dob_start"],
                    UnitMembers.dob <= age_restrictions["senior_dob_end"]
                )
            )
    
    stmt = stmt.order_by(UnitMembers.name)
    
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def generate_individual_chest_number(
    db: AsyncSession,
    event_id: int,
    participant: UnitMembers,
    seniority_category: SeniorityCategory,
) -> str:
    """
    Generate chest number for individual event participant.
    
    Logic:
    - Check if participant already has a chest number (from another event)
    - If not, generate based on seniority: 100-199 for junior, 200-299 for senior
    - Increment from last chest number
    """
    season_id = current_season().id
    # Reuse this member's chest number only within the same season.
    stmt = (
        select(IndividualEventParticipation.chest_number)
        .join(IndividualEvent, IndividualEventParticipation.individual_event_id == IndividualEvent.id)
        .where(
            IndividualEvent.season_id == season_id,
            IndividualEventParticipation.participant_id == participant.id,
            IndividualEventParticipation.chest_number.isnot(None),
        )
        .order_by(IndividualEventParticipation.created_on)
        .limit(1)
    )
    result = await db.execute(stmt)
    existing_chest = result.scalar_one_or_none()
    
    if existing_chest:
        return existing_chest
    
    # Generate new chest number
    if seniority_category == SeniorityCategory.JUNIOR:
        base_number = 100
    elif seniority_category == SeniorityCategory.SENIOR:
        base_number = 200
    else:
        base_number = 100
    
    # Continue from the highest chest number in this season.
    stmt = (
        select(IndividualEventParticipation.chest_number)
        .join(IndividualEvent, IndividualEventParticipation.individual_event_id == IndividualEvent.id)
        .where(
            IndividualEvent.season_id == season_id,
            IndividualEventParticipation.chest_number.isnot(None),
        )
        .order_by(IndividualEventParticipation.chest_number.desc())
        .limit(1)
    )
    result = await db.execute(stmt)
    last_chest = result.scalar_one_or_none()
    
    if last_chest:
        try:
            last_number = int(last_chest)
            return str(last_number + 1)
        except ValueError:
            return str(base_number)
    
    return str(base_number)


async def generate_group_chest_number(
    db: AsyncSession,
    event: GroupEvent,
    unit_id: int,
) -> str:
    """
    Generate chest number for group event.
    
    Format: EventAbbrev-TeamNumber (e.g., "CDAS-1", "CDAS-2")
    """
    # Create event abbreviation (first letter of each word)
    event_name = re.sub(r"[()]", "", event.name)
    abbreviation = "".join([word[0].upper() for word in event_name.split()[:2]])
    
    # Check if team from this unit already exists
    stmt = select(GroupEventParticipation.chest_number).join(
        UnitMembers, GroupEventParticipation.participant_id == UnitMembers.id
    ).where(
        and_(
            GroupEventParticipation.group_event_id == event.id,
            GroupEventParticipation.chest_number.isnot(None),
            UnitMembers.registered_user_id.in_(
                select(CustomUser.id).where(CustomUser.unit_name_id == unit_id)
            )
        )
    ).order_by(GroupEventParticipation.created_on.desc()).limit(1)
    result = await db.execute(stmt)
    existing_chest = result.scalar_one_or_none()
    
    if existing_chest:
        return existing_chest
    
    # Get last team number for this event
    stmt = select(GroupEventParticipation.chest_number).where(
        and_(
            GroupEventParticipation.group_event_id == event.id,
            GroupEventParticipation.chest_number.isnot(None)
        )
    ).order_by(GroupEventParticipation.created_on.desc()).limit(1)
    result = await db.execute(stmt)
    last_chest = result.scalar_one_or_none()
    
    team_number = 1
    if last_chest and "-" in last_chest:
        try:
            team_number = int(last_chest.split("-")[1]) + 1
        except (ValueError, IndexError):
            team_number = 1
    
    return f"{abbreviation}-{team_number}"


# Participation Management
async def add_individual_participant(
    db: AsyncSession,
    user: CustomUser,
    data: kala_schema.IndividualParticipationCreate,
) -> IndividualEventParticipation:
    """
    Add individual participant with validation.
    
    Validates:
    - Max events per person (from DB rules)
    - Max participants per unit per event (from DB rules)
    - Not excluded
    - Not already registered
    """
    # Get participation limits from database
    limits = await get_participation_limits(db)
    max_events_per_person = limits["max_individual_events_per_person"]
    max_per_unit_per_event = limits["max_participants_per_unit_per_event"]
    
    # Get member
    stmt = select(UnitMembers).where(UnitMembers.id == data.participant_id).options(
        joinedload(UnitMembers.registered_user)
        .joinedload(CustomUser.unit_name)
        .joinedload(UnitName.district)
    )
    result = await db.execute(stmt)
    member = result.unique().scalar_one_or_none()
    
    if not member:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Participant not found"
        )
    await require_unit_in_current_season(db, member.registered_user_id)
    
    # Check if excluded
    stmt = select(KalamelaExcludeMembers).where(
        KalamelaExcludeMembers.members_id == member.id
    )
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Participant is excluded from events"
        )
    
    # Check participant event count (max from DB rules)
    stmt = select(func.count()).select_from(IndividualEventParticipation).where(
        IndividualEventParticipation.participant_id == member.id
    )
    result = await db.execute(stmt)
    event_count = result.scalar() or 0
    
    if event_count >= max_events_per_person:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Participant already registered for {max_events_per_person} individual events (maximum allowed)"
        )
    
    # Check unit quota (max participants per unit per event from DB rules)
    member_unit_id = member.registered_user.unit_name_id if member.registered_user else None
    if member_unit_id:
        stmt = select(func.count()).select_from(IndividualEventParticipation).join(
            UnitMembers, IndividualEventParticipation.participant_id == UnitMembers.id
        ).join(
            CustomUser, UnitMembers.registered_user_id == CustomUser.id
        ).where(
            and_(
                IndividualEventParticipation.individual_event_id == data.individual_event_id,
                CustomUser.unit_name_id == member_unit_id
            )
        )
        result = await db.execute(stmt)
        unit_count = result.scalar() or 0
        
        if unit_count >= max_per_unit_per_event:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unit quota reached for this event (max {max_per_unit_per_event} participants per unit)"
            )
    
    # Check district quota (max 2 per event per seniority - keeping this as is)
    stmt = select(func.count()).select_from(IndividualEventParticipation).join(
        CustomUser, IndividualEventParticipation.added_by_id == CustomUser.id
    ).where(
        and_(
            IndividualEventParticipation.individual_event_id == data.individual_event_id,
            IndividualEventParticipation.seniority_category == data.seniority_category,
            CustomUser.clergy_district_id == user.clergy_district_id
        )
    )
    result = await db.execute(stmt)
    district_count = result.scalar() or 0
    
    if district_count >= 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="District quota reached for this event and seniority"
        )
    
    # Check if already registered
    stmt = select(IndividualEventParticipation).where(
        and_(
            IndividualEventParticipation.individual_event_id == data.individual_event_id,
            IndividualEventParticipation.participant_id == member.id
        )
    )
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Participant already registered for this event"
        )
    
    # Get event
    stmt = select(IndividualEvent).where(IndividualEvent.id == data.individual_event_id)
    result = await db.execute(stmt)
    event = result.scalar_one()
    
    # Generate chest number
    chest_number = await generate_individual_chest_number(
        db, event.id, member, data.seniority_category
    )
    
    # Create participation
    snap = member_snapshot(member)
    participation = IndividualEventParticipation(
        individual_event_id=data.individual_event_id,
        participant_id=member.id,
        participant_name=snap["participant_name"],
        unit_name=snap["unit_name"],
        district_name=snap["district_name"],
        added_by_id=user.id,
        chest_number=chest_number,
        seniority_category=data.seniority_category,
    )
    
    db.add(participation)
    await db.commit()
    await db.refresh(participation)
    
    return participation


async def add_group_participants(
    db: AsyncSession,
    user: CustomUser,
    data: kala_schema.GroupParticipationCreate,
) -> List[GroupEventParticipation]:
    """
    Add multiple group participants with validation.
    
    Validates:
    - Team limits
    - Max groups per unit per event (from DB rules)
    - Max groups per district per event (max 2 teams per district)
    - Per-unit limits
    - Same-unit team detection
    """
    # Get participation limits from database
    limits = await get_participation_limits(db)
    max_groups_per_unit = limits["max_groups_per_unit_per_group_event"]
    
    # Get event
    stmt = select(GroupEvent).where(GroupEvent.id == data.group_event_id)
    result = await db.execute(stmt)
    event = result.scalar_one_or_none()
    
    if not event:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event not found"
        )
    
    # Check all members exist and are from same unit
    stmt = select(UnitMembers).where(UnitMembers.id.in_(data.participant_ids)).options(
        joinedload(UnitMembers.registered_user)
        .joinedload(CustomUser.unit_name)
        .joinedload(UnitName.district)
    )
    result = await db.execute(stmt)
    members = list(result.unique().scalars().all())
    
    if len(members) != len(data.participant_ids):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Some participants not found"
        )
    
    # Check if all from same unit
    unit_ids = set(m.registered_user.unit_name_id for m in members)
    if len(unit_ids) != 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="All participants must be from the same unit"
        )
    
    unit_id = unit_ids.pop()
    await require_unit_in_current_season(db, members[0].registered_user_id)
    
    # Check if any excluded
    stmt = select(KalamelaExcludeMembers.members_id).where(
        KalamelaExcludeMembers.members_id.in_(data.participant_ids)
    )
    result = await db.execute(stmt)
    excluded_ids = [row[0] for row in result.all()]
    
    if excluded_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Some participants are excluded from events"
        )
    
    # Check unit group count for this event (max groups per unit from DB rules)
    stmt = select(func.count(func.distinct(GroupEventParticipation.chest_number))).select_from(
        GroupEventParticipation
    ).join(
        UnitMembers, GroupEventParticipation.participant_id == UnitMembers.id
    ).join(
        CustomUser, UnitMembers.registered_user_id == CustomUser.id
    ).where(
        and_(
            GroupEventParticipation.group_event_id == event.id,
            CustomUser.unit_name_id == unit_id
        )
    )
    result = await db.execute(stmt)
    unit_group_count = result.scalar() or 0
    
    # Check if adding to existing team or new team
    stmt = select(func.distinct(GroupEventParticipation.chest_number)).join(
        UnitMembers, GroupEventParticipation.participant_id == UnitMembers.id
    ).where(
        and_(
            GroupEventParticipation.group_event_id == event.id,
            UnitMembers.registered_user_id.in_(
                select(CustomUser.id).where(CustomUser.unit_name_id == unit_id)
            )
        )
    )
    result = await db.execute(stmt)
    _all_chest_rows = result.all()
    existing_chest = _all_chest_rows[0][0] if len(_all_chest_rows) >= 1 else None
    
    # Check district quota (max 2 teams per district per event) - only when creating new team
    if not existing_chest:
        # Count distinct teams (chest numbers) from this district for this event
        stmt = select(func.count(func.distinct(GroupEventParticipation.chest_number))).select_from(
            GroupEventParticipation
        ).join(
            UnitMembers, GroupEventParticipation.participant_id == UnitMembers.id
        ).join(
            CustomUser, UnitMembers.registered_user_id == CustomUser.id
        ).join(
            UnitName, CustomUser.unit_name_id == UnitName.id
        ).where(
            and_(
                GroupEventParticipation.group_event_id == event.id,
                UnitName.clergy_district_id == user.clergy_district_id
            )
        )
        result = await db.execute(stmt)
        district_team_count = result.scalar() or 0
        
        if district_team_count >= 2:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="District quota reached (max 2 teams per district per event)"
            )
    
    if not existing_chest and unit_group_count >= max_groups_per_unit:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unit quota reached (max {max_groups_per_unit} group(s) per unit per event)"
        )
    
    # Check if any already registered
    stmt = select(GroupEventParticipation.participant_id).where(
        and_(
            GroupEventParticipation.group_event_id == event.id,
            GroupEventParticipation.participant_id.in_(data.participant_ids)
        )
    )
    result = await db.execute(stmt)
    already_registered = [row[0] for row in result.all()]
    
    if already_registered:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Some participants already registered for this event"
        )
    
    # Generate or use existing chest number
    if existing_chest:
        chest_number = existing_chest
        
        # Check team size limit
        stmt = select(func.count()).select_from(GroupEventParticipation).where(
            and_(
                GroupEventParticipation.group_event_id == event.id,
                GroupEventParticipation.chest_number == chest_number
            )
        )
        result = await db.execute(stmt)
        current_team_size = result.scalar() or 0
        
        if current_team_size + len(data.participant_ids) > event.max_allowed_limit:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Team size limit exceeded (max {event.max_allowed_limit})"
            )
    else:
        chest_number = await generate_group_chest_number(db, event, unit_id)
        
        if len(data.participant_ids) > event.max_allowed_limit:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Team size exceeds limit (max {event.max_allowed_limit})"
            )
    
    # Create participations
    members_by_id = {member.id: member for member in members}
    participations = []
    for participant_id in data.participant_ids:
        snap = member_snapshot(members_by_id[participant_id])
        participation = GroupEventParticipation(
            group_event_id=event.id,
            participant_id=participant_id,
            participant_name=snap["participant_name"],
            unit_name=snap["unit_name"],
            district_name=snap["district_name"],
            chest_number=chest_number,
            added_by_id=user.id,
        )
        db.add(participation)
        participations.append(participation)
    
    await db.commit()
    
    return participations


async def remove_individual_participant(
    db: AsyncSession,
    participation_id: int,
) -> bool:
    """Remove individual participant."""
    stmt = select(IndividualEventParticipation).where(
        IndividualEventParticipation.id == participation_id
    )
    result = await db.execute(stmt)
    participation = result.scalar_one_or_none()
    
    if not participation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Participation not found"
        )
    
    await db.delete(participation)
    await db.commit()
    
    return True


async def remove_group_participant(
    db: AsyncSession,
    participation_id: int,
) -> bool:
    """Remove group participant."""
    stmt = select(GroupEventParticipation).where(
        GroupEventParticipation.id == participation_id
    )
    result = await db.execute(stmt)
    participation = result.scalar_one_or_none()
    
    if not participation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Participation not found"
        )
    
    await db.delete(participation)
    await db.commit()
    
    return True


# Scoring Functions
async def add_individual_scores_for_event(
    db: AsyncSession,
    event_id: int,
    scores_data: List[Dict],  # [{event_participation_id, awarded_mark}]
) -> List[IndividualEventScoreCard]:
    """
    Add scores for an individual event with auto-calculation of grades, ranks, and points.
    
    Individual events: total_points = grade_points + rank_points
    
    Args:
        db: Database session
        event_id: Event ID to score
        scores_data: List of {event_participation_id, awarded_mark}
    
    Returns: List of created score cards
    """
    if not scores_data:
        return []
    
    # Step 1: Validate participations and calculate grades
    processed_scores = []
    for score_input in scores_data:
        participation_id = score_input.get("event_participation_id")
        awarded_mark = score_input.get("awarded_mark", 0)
        
        # Validate marks
        if awarded_mark < 0 or awarded_mark > 100:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Marks must be between 0 and 100. Got {awarded_mark}"
            )
        
        # Verify participation exists and belongs to this event
        stmt = select(IndividualEventParticipation).where(
            and_(
                IndividualEventParticipation.id == participation_id,
                IndividualEventParticipation.individual_event_id == event_id
            )
        )
        result = await db.execute(stmt)
        participation = result.scalar_one_or_none()
        
        if not participation:
            continue
        
        # Calculate grade
        grade, grade_points = calculate_grade(awarded_mark)
        
        processed_scores.append({
            "event_participation_id": participation_id,
            "participant_id": participation.participant_id,
            "awarded_mark": awarded_mark,
            "grade": grade,
            "grade_points": grade_points,
        })
    
    # Step 2: Assign ranks based on marks
    processed_scores = assign_ranks(processed_scores, mark_key="awarded_mark")
    
    # Step 3: Calculate total points and create score cards
    score_cards = []
    for score in processed_scores:
        # Individual events: total = grade_points + rank_points
        total_points = score["grade_points"] + score["rank_points"]
        
        score_card = IndividualEventScoreCard(
            event_participation_id=score["event_participation_id"],
            participant_id=score["participant_id"],
            awarded_mark=score["awarded_mark"],
            grade=score["grade"],
            grade_points=score["grade_points"],
            rank=score["rank"],
            rank_points=score["rank_points"],
            total_points=total_points,
        )
        db.add(score_card)
        score_cards.append(score_card)
    
    await db.commit()
    
    # Refresh to get IDs
    for card in score_cards:
        await db.refresh(card)
    
    return score_cards


async def add_group_scores_for_event(
    db: AsyncSession,
    event_name: str,
    scores_data: List[Dict],  # [{chest_number, awarded_mark}]
) -> List[GroupEventScoreCard]:
    """
    Add scores for a group event with auto-calculation of grades, ranks, and points.
    
    Group events: total_points = rank_points only (for championship)
    Grade is calculated for display but not added to total.
    
    Args:
        db: Database session
        event_name: Event name
        scores_data: List of {chest_number, awarded_mark}
    
    Returns: List of created score cards
    """
    if not scores_data:
        return []
    
    # Step 1: Validate and calculate grades
    processed_scores = []
    for score_input in scores_data:
        chest_number = score_input.get("chest_number")
        awarded_mark = score_input.get("awarded_mark", 0)
        
        if not chest_number:
            continue
        
        # Validate marks
        if awarded_mark < 0 or awarded_mark > 100:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Marks must be between 0 and 100. Got {awarded_mark}"
            )
        
        # Calculate grade (for display)
        grade, grade_points = calculate_grade(awarded_mark)
        
        processed_scores.append({
            "chest_number": chest_number,
            "awarded_mark": awarded_mark,
            "grade": grade,
            "grade_points": grade_points,  # For display only
        })
    
    # Step 2: Assign ranks based on marks
    processed_scores = assign_ranks(processed_scores, mark_key="awarded_mark")
    
    # Step 3: Calculate total points and create score cards
    score_cards = []
    for score in processed_scores:
        # Group events: total = rank_points only (5, 3, 1 scale)
        total_points = score["rank_points"]
        
        score_card = GroupEventScoreCard(
            event_name=event_name,
            chest_number=score["chest_number"],
            awarded_mark=score["awarded_mark"],
            grade=score["grade"],
            grade_points=score["grade_points"],
            rank=score["rank"],
            rank_points=score["rank_points"],
            total_points=total_points,
        )
        db.add(score_card)
        score_cards.append(score_card)
    
    await db.commit()
    
    # Refresh to get IDs
    for card in score_cards:
        await db.refresh(card)
    
    return score_cards


async def recalculate_event_ranks(
    db: AsyncSession,
    event_id: Optional[int] = None,
    event_name: Optional[str] = None,
    is_group: bool = False,
) -> int:
    """
    Recalculate ranks for an event after score updates.
    
    Args:
        db: Database session
        event_id: Individual event ID (for individual events)
        event_name: Event name (for group events)
        is_group: True for group events, False for individual
    
    Returns: Number of scores updated
    """
    if is_group:
        if not event_name:
            raise ValueError("event_name required for group events")
        
        # Get all scores for this group event
        stmt = select(GroupEventScoreCard).where(
            GroupEventScoreCard.event_name == event_name
        ).order_by(GroupEventScoreCard.awarded_mark.desc())
        result = await db.execute(stmt)
        scores = list(result.scalars().all())
        
        if not scores:
            return 0
        
        # Recalculate ranks
        current_rank = 1
        previous_mark = None
        
        for idx, score in enumerate(scores):
            # Recalculate grade
            grade, grade_points = calculate_grade(score.awarded_mark)
            score.grade = grade
            score.grade_points = grade_points
            
            # Handle ties
            if previous_mark is not None and score.awarded_mark < previous_mark:
                current_rank = idx + 1
            
            if current_rank <= 3:
                score.rank = current_rank
                score.rank_points = calculate_rank_points(current_rank)
            else:
                score.rank = None
                score.rank_points = 0
            
            # Group events: total = rank_points only
            score.total_points = score.rank_points
            
            previous_mark = score.awarded_mark
        
        await db.commit()
        return len(scores)
    
    else:
        if not event_id:
            raise ValueError("event_id required for individual events")
        
        # Get all scores for this individual event
        stmt = select(IndividualEventScoreCard).join(
            IndividualEventParticipation,
            IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id
        ).where(
            IndividualEventParticipation.individual_event_id == event_id
        ).order_by(IndividualEventScoreCard.awarded_mark.desc())
        result = await db.execute(stmt)
        scores = list(result.scalars().all())
        
        if not scores:
            return 0
        
        # Recalculate ranks
        current_rank = 1
        previous_mark = None
        
        for idx, score in enumerate(scores):
            # Recalculate grade
            grade, grade_points = calculate_grade(score.awarded_mark)
            score.grade = grade
            score.grade_points = grade_points
            
            # Handle ties
            if previous_mark is not None and score.awarded_mark < previous_mark:
                current_rank = idx + 1
            
            if current_rank <= 3:
                score.rank = current_rank
                score.rank_points = calculate_rank_points(current_rank)
            else:
                score.rank = None
                score.rank_points = 0
            
            # Individual events: total = grade_points + rank_points
            score.total_points = score.grade_points + score.rank_points
            
            previous_mark = score.awarded_mark
        
        await db.commit()
        return len(scores)


# Legacy scoring functions - kept for backward compatibility
async def add_individual_scores_bulk(
    db: AsyncSession,
    data: kala_schema.IndividualScoreBulkCreate,
) -> List[IndividualEventScoreCard]:
    """Bulk add individual scores (legacy - use add_individual_scores_for_event instead)."""
    scores = []
    
    for score_data in data.participants:
        # Verify participation exists
        stmt = select(IndividualEventParticipation).where(
            IndividualEventParticipation.id == score_data.event_participation_id
        )
        result = await db.execute(stmt)
        participation = result.scalar_one_or_none()
        
        if not participation:
            continue
        
        # Auto-calculate grade
        grade, grade_points = calculate_grade(score_data.awarded_mark)
        
        score = IndividualEventScoreCard(
            event_participation_id=score_data.event_participation_id,
            participant_id=participation.participant_id,
            awarded_mark=score_data.awarded_mark,
            grade=grade,
            grade_points=grade_points,
            rank=None,  # Will be set by recalculate_event_ranks
            rank_points=0,
            total_points=grade_points,  # Initial, will be updated
        )
        db.add(score)
        scores.append(score)
    
    await db.commit()
    return scores


async def add_group_scores_bulk(
    db: AsyncSession,
    data: kala_schema.GroupScoreBulkCreate,
) -> List[GroupEventScoreCard]:
    """Bulk add group scores (legacy - use add_group_scores_for_event instead)."""
    scores = []
    
    for score_data in data.participants:
        # Auto-calculate grade
        grade, grade_points = calculate_grade(score_data.awarded_mark)
        
        score = GroupEventScoreCard(
            event_name=score_data.event_name,
            chest_number=score_data.chest_number,
            awarded_mark=score_data.awarded_mark,
            grade=grade,
            grade_points=grade_points,
            rank=None,  # Will be set by recalculate_event_ranks
            rank_points=0,
            total_points=0,  # Will be updated
        )
        db.add(score)
        scores.append(score)
    
    await db.commit()
    return scores


async def update_individual_scores_bulk(
    db: AsyncSession,
    data: kala_schema.IndividualScoreBulkUpdate,
) -> List[IndividualEventScoreCard]:
    """Bulk update individual scores (for appeals). Auto-recalculates grades."""
    scores = []
    event_ids_to_recalculate = set()
    
    for score_data in data.participants:
        stmt = select(IndividualEventScoreCard).where(
            IndividualEventScoreCard.event_participation_id == score_data.event_participation_id
        ).options(selectinload(IndividualEventScoreCard.participation))
        result = await db.execute(stmt)
        score = result.scalar_one_or_none()
        
        if score:
            # Update marks and auto-calculate grade
            score.awarded_mark = score_data.awarded_mark
            grade, grade_points = calculate_grade(score_data.awarded_mark)
            score.grade = grade
            score.grade_points = grade_points
            scores.append(score)
            
            # Track event for rank recalculation
            if score.participation:
                event_ids_to_recalculate.add(score.participation.individual_event_id)
    
    await db.commit()
    
    # Recalculate ranks for affected events
    for event_id in event_ids_to_recalculate:
        await recalculate_event_ranks(db, event_id=event_id, is_group=False)
    
    return scores


async def update_group_scores_bulk(
    db: AsyncSession,
    data: kala_schema.GroupScoreBulkUpdate,
) -> List[GroupEventScoreCard]:
    """Bulk update group scores. Auto-recalculates grades and ranks."""
    scores = []
    event_names_to_recalculate = set()
    
    for score_data in data.participants:
        stmt = select(GroupEventScoreCard).where(
            GroupEventScoreCard.chest_number == score_data.chest_number
        )
        result = await db.execute(stmt)
        score = result.scalar_one_or_none()
        
        if score:
            # Update marks and auto-calculate grade
            score.awarded_mark = score_data.awarded_mark
            grade, grade_points = calculate_grade(score_data.awarded_mark)
            score.grade = grade
            score.grade_points = grade_points
            scores.append(score)
            
            # Track event for rank recalculation
            event_names_to_recalculate.add(score.event_name)
    
    await db.commit()
    
    # Recalculate ranks for affected events
    for event_name in event_names_to_recalculate:
        await recalculate_event_ranks(db, event_name=event_name, is_group=True)
    
    return scores


# Payment Functions
async def create_kalamela_payment(
    db: AsyncSession,
    user: CustomUser,
    individual_events_count: int,
    group_events_count: int,
    file: UploadFile,
) -> KalamelaPayments:
    """
    Create payment record with proof file.
    
    Allows multiple records for audit trail, but only one active payment
    (PENDING) per district at a time.
    """
    # Check for existing active payment from this district
    stmt = select(KalamelaPayments).join(
        CustomUser, KalamelaPayments.paid_by_id == CustomUser.id
    ).where(
        and_(
            CustomUser.clergy_district_id == user.clergy_district_id,
            KalamelaPayments.payment_status == PaymentStatus.PENDING
        )
    )
    result = await db.execute(stmt)
    existing_active = result.scalars().first()
    
    if existing_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An active payment already exists. Wait for admin review."
        )
    
    # Check if already paid
    stmt = select(KalamelaPayments).join(
        CustomUser, KalamelaPayments.paid_by_id == CustomUser.id
    ).where(
        and_(
            CustomUser.clergy_district_id == user.clergy_district_id,
            KalamelaPayments.payment_status == PaymentStatus.PAID
        )
    )
    result = await db.execute(stmt)
    already_paid = result.scalars().first()
    
    if already_paid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payment has already been approved for this district."
        )
    
    # Upload proof file
    _, file_path = save_upload_file(file, subdir="kalamela/payments")

    fees = await get_fee_config(db)
    total_amount = (
        individual_events_count * fees["individual_event_fee"]
        + group_events_count * fees["group_event_fee"]
    )
    
    payment = KalamelaPayments(
        paid_by_id=user.id,
        individual_events_count=individual_events_count,
        group_events_count=group_events_count,
        total_amount_to_pay=total_amount,
        payment_proof_path=str(file_path),
        payment_status=PaymentStatus.PENDING,
    )
    
    db.add(payment)
    await db.commit()
    await db.refresh(payment)
    
    return payment


async def upload_payment_proof(
    db: AsyncSession,
    payment_id: int,
    file: UploadFile,
) -> KalamelaPayments:
    """
    Re-upload payment proof for a declined payment.
    Sets status back to PENDING for admin review.
    """
    stmt = select(KalamelaPayments).where(KalamelaPayments.id == payment_id)
    result = await db.execute(stmt)
    payment = result.scalar_one_or_none()
    
    if not payment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Payment not found"
        )
    
    # Save file
    _, file_path = save_upload_file(file, subdir="kalamela/payments")
    
    payment.payment_proof_path = str(file_path)
    payment.payment_status = PaymentStatus.PENDING  # Back to pending for review
    
    await db.commit()
    await db.refresh(payment)
    
    return payment


async def update_payment_status(
    db: AsyncSession,
    payment_id: int,
    new_status: PaymentStatus,
) -> KalamelaPayments:
    """Update payment status (approve/decline)."""
    stmt = select(KalamelaPayments).where(KalamelaPayments.id == payment_id)
    result = await db.execute(stmt)
    payment = result.scalar_one_or_none()
    
    if not payment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Payment not found"
        )
    
    payment.payment_status = new_status
    
    await db.commit()
    await db.refresh(payment)
    
    return payment


# Appeal Functions
async def create_appeal(
    db: AsyncSession,
    data: kala_schema.AppealCreate,
) -> Appeal:
    """
    Create appeal with 30-minute window validation.
    """
    # Get participant
    stmt = select(UnitMembers).where(UnitMembers.id == data.participant_id)
    result = await db.execute(stmt)
    member = result.scalar_one_or_none()
    
    if not member:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Participant not found"
        )
    
    # Find score and check 30-minute window
    now = now_ist()
    score_time = None
    
    # Check individual scores
    stmt = select(IndividualEventScoreCard).join(
        IndividualEventParticipation,
        IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id
    ).where(
        IndividualEventParticipation.chest_number == data.chest_number
    ).order_by(IndividualEventScoreCard.added_on.desc())
    result = await db.execute(stmt)
    ind_score = result.scalar_one_or_none()
    
    if ind_score:
        score_time = ind_score.added_on
    
    # Check group scores
    if not score_time:
        stmt = select(GroupEventScoreCard).where(
            GroupEventScoreCard.chest_number == data.chest_number
        ).order_by(GroupEventScoreCard.added_on.desc())
        result = await db.execute(stmt)
        grp_score = result.scalar_one_or_none()
        
        if grp_score:
            score_time = grp_score.added_on
    
    if not score_time:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No score found for this chest number"
        )
    
    # Check 30-minute window
    if now - score_time > timedelta(minutes=30):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Appeal window expired (30 minutes from score publication)"
        )
    
    # Check if appeal already exists
    stmt = select(Appeal).where(
        and_(
            Appeal.chest_number == data.chest_number,
            Appeal.event_name == data.event_name
        )
    )
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Appeal already exists for this event"
        )
    
    # Create appeal
    appeal = Appeal(
        added_by_id=member.id,
        appellant_name=member.name,
        chest_number=data.chest_number,
        event_name=data.event_name,
        statement=data.statement,
        status=AppealStatus.PENDING,
    )
    db.add(appeal)
    await db.flush()
    
    appeal_fee = await get_appeal_fee(db)
    # Create appeal payment
    appeal_payment = AppealPayments(
        appeal_id=appeal.id,
        total_amount_to_pay=appeal_fee,
        payment_type=data.payment_type,
        payment_status="Confirmation Pending",
    )
    db.add(appeal_payment)
    
    await db.commit()
    await db.refresh(appeal)
    
    return appeal


async def reply_to_appeal(
    db: AsyncSession,
    appeal_id: int,
    reply: str,
) -> Appeal:
    """Reply to appeal and approve it."""
    stmt = select(Appeal).where(Appeal.id == appeal_id)
    result = await db.execute(stmt)
    appeal = result.scalar_one_or_none()
    
    if not appeal:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Appeal not found"
        )
    
    appeal.reply = reply
    appeal.status = AppealStatus.APPROVED
    
    # Update appeal payment
    stmt = select(AppealPayments).where(AppealPayments.appeal_id == appeal_id)
    result = await db.execute(stmt)
    appeal_payment = result.scalar_one_or_none()
    
    if appeal_payment:
        appeal_payment.payment_status = "PAID"
    
    await db.commit()
    await db.refresh(appeal)
    
    return appeal


# Aggregation Functions
async def view_all_individual_participants(
    db: AsyncSession,
    district_id: Optional[int] = None,
) -> Dict[str, List[Dict]]:
    """View all individual participants grouped by event."""
    # One JOIN instead of a selectinload per hop. The DB is remote (~200ms/round trip)
    # and these are all many-to-one, so the row count stays 1:1 with participations.
    stmt = select(IndividualEventParticipation).options(
        joinedload(IndividualEventParticipation.individual_event),
        joinedload(IndividualEventParticipation.participant).joinedload(UnitMembers.registered_user).joinedload(CustomUser.unit_name).joinedload(UnitName.district),
    ).order_by(IndividualEventParticipation.individual_event_id)
    
    if district_id:
        stmt = stmt.join(
            CustomUser, IndividualEventParticipation.added_by_id == CustomUser.id
        ).where(CustomUser.clergy_district_id == district_id)
    
    result = await db.execute(stmt)
    participations = list(result.unique().scalars().all())
    
    participation_dict = {}
    
    for p in participations:
        event_name = p.individual_event.name
        
        if event_name not in participation_dict:
            participation_dict[event_name] = []
        
        fields = entry_fields(p)
        participation_dict[event_name].append({
            "individual_event_participation_id": p.id,
            "individual_event_id": p.individual_event_id,
            "participant_id": fields["participant_id"],
            "participant_name": (fields["participant_name"] or "").title(),
            "participant_unit": (fields["unit_name"] or "").title(),
            "participant_district": (fields["district_name"] or "").title(),
            "participant_phone": fields["phone"],
            "participant_chest_number": p.chest_number,
        })
    
    return participation_dict


async def view_all_group_participants(
    db: AsyncSession,
    district_id: Optional[int] = None,
) -> Dict[str, Dict[str, List[Dict]]]:
    """View all group participants grouped by event then by team."""
    stmt = select(GroupEventParticipation).options(
        joinedload(GroupEventParticipation.group_event),
        joinedload(GroupEventParticipation.participant).joinedload(UnitMembers.registered_user).joinedload(CustomUser.unit_name).joinedload(UnitName.district),
    ).order_by(GroupEventParticipation.group_event_id, GroupEventParticipation.chest_number)
    
    if district_id:
        stmt = stmt.join(
            CustomUser, GroupEventParticipation.added_by_id == CustomUser.id
        ).where(CustomUser.clergy_district_id == district_id)
    
    result = await db.execute(stmt)
    participations = list(result.unique().scalars().all())
    
    participation_dict = {}
    
    for p in participations:
        event_name = p.group_event.name
        fields = entry_fields(p)
        team_code = (fields["unit_name"] or "").title()
        
        if event_name not in participation_dict:
            participation_dict[event_name] = {}
        
        if team_code not in participation_dict[event_name]:
            participation_dict[event_name][team_code] = []
        
        participation_dict[event_name][team_code].append({
            "group_event_participation_id": p.id,
            "group_event_id": p.group_event_id,
            "group_event_max_allowed_limit": p.group_event.max_allowed_limit,
            "participant_id": fields["participant_id"],
            "participant_name": (fields["participant_name"] or "").title(),
            "participant_unit": (fields["unit_name"] or "").title(),
            "participant_district": (fields["district_name"] or "").title(),
            "participant_phone": fields["phone"],
            "participant_chest_number": p.chest_number,
            "total_count": len(participation_dict[event_name][team_code]) + 1,
        })
    
    return participation_dict


async def calculate_kalaprathibha(
    db: AsyncSession,
) -> Dict[str, Optional[Dict]]:
    """
    Calculate Kalaprathibha (male) and Kalathilakam (female).
    
    Criteria: Finished in top 3 in at least 2 events from 2+ unique event categories, sum points.
    """
    # Kalaprathibha (Male)
    stmt = select(
        UnitMembers.name,
        UnitMembers.id,
        func.count(func.distinct(IndividualEvent.category_id)).label('category_count'),
        func.sum(IndividualEventScoreCard.total_points).label('combined_score')
    ).join(
        IndividualEventScoreCard, UnitMembers.id == IndividualEventScoreCard.participant_id
    ).join(
        IndividualEventParticipation, 
        IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id
    ).join(
        IndividualEvent,
        IndividualEventParticipation.individual_event_id == IndividualEvent.id
    ).where(
        and_(
            UnitMembers.gender == 'M',
            IndividualEventScoreCard.rank.isnot(None),
            IndividualEventScoreCard.rank <= 3,
            IndividualEvent.category_id.isnot(None)
        )
    ).group_by(UnitMembers.id, UnitMembers.name).having(
        and_(
            func.count(IndividualEventScoreCard.id) >= 2,  # At least 2 events with top 3
            func.count(func.distinct(IndividualEvent.category_id)) >= 2  # At least 2 unique categories
        )
    ).order_by(func.sum(IndividualEventScoreCard.total_points).desc())
    
    result = await db.execute(stmt)
    kalaprathibha_data = result.first()
    
    kalaprathibha = None
    if kalaprathibha_data:
        stmt = select(UnitMembers).where(UnitMembers.name == kalaprathibha_data[0]).options(
            joinedload(UnitMembers.registered_user).joinedload(CustomUser.unit_name).joinedload(UnitName.district)
        )
        result = await db.execute(stmt)
        member = result.unique().scalar_one()
        
        kalaprathibha = {
            "participant_name": member.name,
            "participant_unit": member.registered_user.unit_name.name,
            "participant_district": member.registered_user.unit_name.district.name,
            "combined_score": kalaprathibha_data[3],
            "event_count": kalaprathibha_data[2],
        }
        if not use_live_names():
            # ponytail: gender still comes from the live member, so a deleted member drops out of this ranking
            snap = (
                await db.execute(
                    select(IndividualEventParticipation)
                    .where(IndividualEventParticipation.participant_id == member.id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if snap:
                kalaprathibha["participant_name"] = snap.participant_name or kalaprathibha["participant_name"]
                kalaprathibha["participant_unit"] = snap.unit_name or kalaprathibha["participant_unit"]
                kalaprathibha["participant_district"] = snap.district_name or kalaprathibha["participant_district"]
    
    # Kalathilakam (Female)
    stmt = select(
        UnitMembers.name,
        UnitMembers.id,
        func.count(func.distinct(IndividualEvent.category_id)).label('category_count'),
        func.sum(IndividualEventScoreCard.total_points).label('combined_score')
    ).join(
        IndividualEventScoreCard, UnitMembers.id == IndividualEventScoreCard.participant_id
    ).join(
        IndividualEventParticipation, 
        IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id
    ).join(
        IndividualEvent,
        IndividualEventParticipation.individual_event_id == IndividualEvent.id
    ).where(
        and_(
            UnitMembers.gender == 'F',
            IndividualEventScoreCard.rank.isnot(None),
            IndividualEventScoreCard.rank <= 3,
            IndividualEvent.category_id.isnot(None)
        )
    ).group_by(UnitMembers.id, UnitMembers.name).having(
        and_(
            func.count(IndividualEventScoreCard.id) >= 2,  # At least 2 events with top 3
            func.count(func.distinct(IndividualEvent.category_id)) >= 2  # At least 2 unique categories
        )
    ).order_by(func.sum(IndividualEventScoreCard.total_points).desc())
    
    result = await db.execute(stmt)
    kalathilakam_data = result.first()
    
    kalathilakam = None
    if kalathilakam_data:
        stmt = select(UnitMembers).where(UnitMembers.name == kalathilakam_data[0]).options(
            joinedload(UnitMembers.registered_user).joinedload(CustomUser.unit_name).joinedload(UnitName.district)
        )
        result = await db.execute(stmt)
        member = result.unique().scalar_one()
        
        kalathilakam = {
            "participant_name": member.name,
            "participant_unit": member.registered_user.unit_name.name,
            "participant_district": member.registered_user.unit_name.district.name,
            "combined_score": kalathilakam_data[3],
            "event_count": kalathilakam_data[2],
        }
        if not use_live_names():
            snap = (
                await db.execute(
                    select(IndividualEventParticipation)
                    .where(IndividualEventParticipation.participant_id == member.id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if snap:
                kalathilakam["participant_name"] = snap.participant_name or kalathilakam["participant_name"]
                kalathilakam["participant_unit"] = snap.unit_name or kalathilakam["participant_unit"]
                kalathilakam["participant_district"] = snap.district_name or kalathilakam["participant_district"]
    
    return {
        "kalaprathibha": kalaprathibha,
        "kalathilakam": kalathilakam,
    }


async def get_district_statistics(
    db: AsyncSession,
    district_id: int,
) -> Dict[str, Any]:
    """Get event statistics for a district."""
    # Both counts are independent. One round trip; the remote DB is ~200ms away.
    individual_count_sq = (
        select(func.count())
        .select_from(IndividualEventParticipation)
        .join(CustomUser, IndividualEventParticipation.added_by_id == CustomUser.id)
        .where(CustomUser.clergy_district_id == district_id)
        .scalar_subquery()
    )
    group_count_sq = (
        select(func.count(func.distinct(GroupEventParticipation.chest_number)))
        .select_from(GroupEventParticipation)
        .join(CustomUser, GroupEventParticipation.added_by_id == CustomUser.id)
        .where(CustomUser.clergy_district_id == district_id)
        .scalar_subquery()
    )
    individual_count, group_count = (await db.execute(
        select(individual_count_sq, group_count_sq)
    )).one()
    individual_count = individual_count or 0
    group_count = group_count or 0
    
    fees = await get_fee_config(db)
    individual_amount = individual_count * fees["individual_event_fee"]
    group_amount = group_count * fees["group_event_fee"]
    total_amount = individual_amount + group_amount
    
    # Get payment
    stmt = select(KalamelaPayments).join(
        CustomUser, KalamelaPayments.paid_by_id == CustomUser.id
    ).where(CustomUser.clergy_district_id == district_id).order_by(
        KalamelaPayments.created_on.desc()
    )
    result = await db.execute(stmt)
    payment = result.scalars().first()
    
    return {
        "individual_events_count": individual_count,
        "group_events_count": group_count,
        "individual_event_amount": individual_amount,
        "group_event_amount": group_amount,
        "total_amount_to_pay": total_amount,
        "payment_status": payment.payment_status.value if payment else None,
        "payment": {
            "id": payment.id,
            "paid_by_id": payment.paid_by_id,
            "individual_events_count": payment.individual_events_count,
            "group_events_count": payment.group_events_count,
            "total_amount_to_pay": payment.total_amount_to_pay,
            "payment_proof_path": payment.payment_proof_path,
            "payment_status": payment.payment_status.value if payment.payment_status else None,
            "created_on": payment.created_on.isoformat() if payment.created_on else None,
        } if payment else None,
    }


# Excluded Members
async def exclude_member(
    db: AsyncSession,
    member_id: int,
) -> KalamelaExcludeMembers:
    """Exclude a member from all events."""
    # Check if already excluded
    stmt = select(KalamelaExcludeMembers).where(
        KalamelaExcludeMembers.members_id == member_id
    )
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Member is already excluded"
        )

    member = (
        await db.execute(select(UnitMembers).where(UnitMembers.id == member_id))
    ).scalar_one_or_none()
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Member not found",
        )
    await require_unit_in_current_season(db, member.registered_user_id)

    excluded = KalamelaExcludeMembers(members_id=member_id)
    db.add(excluded)
    await db.commit()
    await db.refresh(excluded)
    
    return excluded


async def remove_exclusion(
    db: AsyncSession,
    exclusion_id: int,
) -> bool:
    """Remove member from exclusion list."""
    stmt = select(KalamelaExcludeMembers).where(KalamelaExcludeMembers.id == exclusion_id)
    result = await db.execute(stmt)
    excluded = result.scalar_one_or_none()
    
    if not excluded:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Exclusion not found"
        )
    
    await db.delete(excluded)
    await db.commit()
    
    return True


async def validate_event_exists(
    db: AsyncSession,
    event_id: int,
    event_type: EventType
) -> bool:
    """Validate that event_id exists in the appropriate table."""
    if event_type == EventType.INDIVIDUAL:
        stmt = select(IndividualEvent).where(IndividualEvent.id == event_id)
    else:
        stmt = select(GroupEvent).where(GroupEvent.id == event_id)
    
    result = await db.execute(stmt)
    return result.scalar_one_or_none() is not None


async def get_event_name(
    db: AsyncSession,
    event_id: int,
    event_type: EventType
) -> Optional[str]:
    """Get event name by ID and type."""
    if event_type == EventType.INDIVIDUAL:
        stmt = select(IndividualEvent.name).where(IndividualEvent.id == event_id)
    else:
        stmt = select(GroupEvent.name).where(GroupEvent.id == event_id)
    
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def check_schedule_conflict(
    db: AsyncSession,
    stage_name: str,
    start_time: datetime,
    end_time: datetime,
    exclude_schedule_id: Optional[int] = None
) -> bool:
    """Check if there's a schedule conflict for the same stage."""
    stmt = select(EventSchedule).where(
        and_(
            EventSchedule.stage_name == stage_name,
            EventSchedule.status != ScheduleStatus.CANCELLED,
            or_(
                and_(
                    EventSchedule.start_time <= start_time,
                    EventSchedule.end_time > start_time
                ),
                and_(
                    EventSchedule.start_time < end_time,
                    EventSchedule.end_time >= end_time
                ),
                and_(
                    EventSchedule.start_time >= start_time,
                    EventSchedule.end_time <= end_time
                )
            )
        )
    )
    
    if exclude_schedule_id:
        stmt = stmt.where(EventSchedule.id != exclude_schedule_id)
    
    result = await db.execute(stmt)
    return result.scalar_one_or_none() is not None


def _skip_season(stmt):
    return stmt.execution_options(skip_kalamela_season_filter=True)


def season_payload(season: KalamelaSeason) -> Dict[str, Any]:
    return {
        "id": season.id,
        "year": season.year,
        "status": season.status,
        "is_active": season.status == "active",
        "opened_at": season.opened_at,
        "closed_at": season.closed_at,
    }


async def list_seasons(db: AsyncSession) -> List[Dict[str, Any]]:
    stmt = _skip_season(select(KalamelaSeason).order_by(KalamelaSeason.year.desc()))
    seasons = (await db.execute(stmt)).scalars().all()
    return [season_payload(season) for season in seasons]


async def season_catalog(db: AsyncSession, season_id: int) -> Dict[str, Any]:
    season = (
        await db.execute(_skip_season(select(KalamelaSeason).where(KalamelaSeason.id == season_id)))
    ).scalar_one_or_none()
    if season is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Kalamela season not found")

    rules = (await db.execute(_skip_season(
        select(KalamelaRules).where(KalamelaRules.season_id == season_id).order_by(KalamelaRules.rule_key)
    ))).scalars().all()
    fees = (await db.execute(_skip_season(
        select(RegistrationFee).where(RegistrationFee.season_id == season_id).order_by(RegistrationFee.name)
    ))).scalars().all()
    individual = (await db.execute(_skip_season(
        select(IndividualEvent).where(IndividualEvent.season_id == season_id).order_by(IndividualEvent.name)
    ))).scalars().all()
    group = (await db.execute(_skip_season(
        select(GroupEvent).where(GroupEvent.season_id == season_id).order_by(GroupEvent.name)
    ))).scalars().all()

    async def counts(stmt):
        return {row[0]: row[1] for row in (await db.execute(_skip_season(stmt))).all()}

    individual_entries = await counts(
        select(IndividualEventParticipation.individual_event_id, func.count())
        .join(IndividualEvent, IndividualEventParticipation.individual_event_id == IndividualEvent.id)
        .where(IndividualEvent.season_id == season_id)
        .group_by(IndividualEventParticipation.individual_event_id)
    )
    group_entries = await counts(
        select(GroupEventParticipation.group_event_id, func.count())
        .join(GroupEvent, GroupEventParticipation.group_event_id == GroupEvent.id)
        .where(GroupEvent.season_id == season_id)
        .group_by(GroupEventParticipation.group_event_id)
    )
    individual_scores = await counts(
        select(IndividualEvent.id, func.count())
        .join(IndividualEventParticipation, IndividualEventParticipation.individual_event_id == IndividualEvent.id)
        .join(IndividualEventScoreCard, IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id)
        .where(IndividualEvent.season_id == season_id)
        .group_by(IndividualEvent.id)
    )
    group_scores = await counts(
        select(GroupEventScoreCard.event_name, func.count())
        .where(GroupEventScoreCard.season_id == season_id)
        .group_by(GroupEventScoreCard.event_name)
    )
    schedule_rows = (await db.execute(_skip_season(
        select(EventSchedule.event_id, EventSchedule.event_type, func.count())
        .where(EventSchedule.season_id == season_id)
        .group_by(EventSchedule.event_id, EventSchedule.event_type)
    ))).all()
    schedules = {}
    for event_id, event_type, count in schedule_rows:
        kind = event_type.value if hasattr(event_type, "value") else event_type
        schedules[(kind, event_id)] = count

    return {
        "season_id": season.id,
        "year": season.year,
        "rules": [
            {"id": rule.id, "rule_key": rule.rule_key, "display_name": rule.display_name, "rule_value": rule.rule_value}
            for rule in rules
        ],
        "fees": [
            {
                "id": fee.id,
                "name": fee.name,
                "event_type": fee.event_type.value if hasattr(fee.event_type, "value") else fee.event_type,
                "amount": fee.amount,
            }
            for fee in fees
        ],
        "individual_events": [
            {
                "id": event.id,
                "name": event.name,
                "entries": individual_entries.get(event.id, 0),
                "scores": individual_scores.get(event.id, 0),
                "schedules": schedules.get(("individual", event.id), 0),
            }
            for event in individual
        ],
        "group_events": [
            {
                "id": event.id,
                "name": event.name,
                "entries": group_entries.get(event.id, 0),
                "scores": group_scores.get(event.name, 0),
                "schedules": schedules.get(("group", event.id), 0),
            }
            for event in group
        ],
    }


async def open_kalamela_season(db: AsyncSession, data: kala_schema.OpenSeasonRequest) -> Dict[str, Any]:
    """Close the active season and open the next one, carrying the admin's selection."""
    active = (
        await db.execute(
            _skip_season(select(KalamelaSeason).where(KalamelaSeason.status == "active").with_for_update())
        )
    ).scalar_one_or_none()
    if active is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No active Kalamela season")

    pending_payments = await db.scalar(
        _skip_season(
            select(func.count()).select_from(KalamelaPayments).where(
                KalamelaPayments.season_id == active.id,
                KalamelaPayments.payment_status == PaymentStatus.PENDING,
            )
        )
    ) or 0
    pending_appeals = await db.scalar(
        _skip_season(
            select(func.count()).select_from(Appeal).where(
                Appeal.season_id == active.id,
                Appeal.status == AppealStatus.PENDING,
            )
        )
    ) or 0
    reason = open_season_block_reason(active.year, data.year, pending_payments, pending_appeals)
    if reason:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=reason)

    active.status = "closed"
    active.closed_at = now_ist()
    await db.flush()
    opened = KalamelaSeason(year=data.year, status="active", opened_at=now_ist())
    db.add(opened)
    await db.flush()
    carry = await copy_into_active_season(
        db,
        kala_schema.SeasonCopyRequest(
            source_season_id=active.id,
            rules=data.rules,
            fees=data.fees,
            events=data.events,
            include_schedules=data.include_schedules,
            include_entries=data.include_entries,
            include_scores=data.include_scores,
        ),
        commit=False,
    )
    await db.commit()
    await db.refresh(opened)
    payload = season_payload(opened)
    payload["copied"] = carry["copied"]
    return payload


def _rule_dict(rule: KalamelaRules) -> Dict[str, Any]:
    return {
        "id": rule.id,
        "season_id": rule.season_id,
        "rule_key": rule.rule_key,
        "rule_category": rule.rule_category,
        "rule_value": rule.rule_value,
        "display_name": rule.display_name,
        "description": rule.description,
        "is_active": rule.is_active,
    }


def _fee_dict(fee: RegistrationFee) -> Dict[str, Any]:
    return {
        "id": fee.id,
        "season_id": fee.season_id,
        "name": fee.name,
        "event_type": fee.event_type,
        "amount": fee.amount,
        "qr_code_id": fee.qr_code_id,
    }


def _individual_dict(event: IndividualEvent) -> Dict[str, Any]:
    return {
        "id": event.id,
        "season_id": event.season_id,
        "name": event.name,
        "category_id": event.category_id,
        "registration_fee_id": event.registration_fee_id,
        "description": event.description,
        "is_mandatory": event.is_mandatory,
        "is_active": event.is_active,
        "gender_restriction": event.gender_restriction,
        "seniority_restriction": event.seniority_restriction,
    }


def _group_dict(event: GroupEvent) -> Dict[str, Any]:
    return {
        "id": event.id,
        "season_id": event.season_id,
        "name": event.name,
        "category_id": event.category_id,
        "description": event.description,
        "registration_fee_id": event.registration_fee_id,
        "is_mandatory": event.is_mandatory,
        "is_active": event.is_active,
        "gender_restriction": event.gender_restriction,
        "seniority_restriction": event.seniority_restriction,
        "max_allowed_limit": event.max_allowed_limit,
        "min_allowed_limit": event.min_allowed_limit,
        "per_unit_allowed_limit": event.per_unit_allowed_limit,
    }


def _schedule_dict(schedule: EventSchedule) -> Dict[str, Any]:
    event_type = schedule.event_type.value if hasattr(schedule.event_type, "value") else schedule.event_type
    return {
        "id": schedule.id,
        "season_id": schedule.season_id,
        "event_id": schedule.event_id,
        "event_type": event_type,
        "stage_name": schedule.stage_name,
        "start_time": schedule.start_time,
        "end_time": schedule.end_time,
        "status": schedule.status,
        "created_by_id": schedule.created_by_id,
    }


def _individual_entry_dict(row: IndividualEventParticipation) -> Dict[str, Any]:
    return {
        "id": row.id,
        "individual_event_id": row.individual_event_id,
        "participant_id": row.participant_id,
        "participant_name": row.participant_name,
        "unit_name": row.unit_name,
        "district_name": row.district_name,
        "added_by_id": row.added_by_id,
        "chest_number": row.chest_number,
        "seniority_category": row.seniority_category,
    }


def _group_entry_dict(row: GroupEventParticipation) -> Dict[str, Any]:
    return {
        "id": row.id,
        "group_event_id": row.group_event_id,
        "participant_id": row.participant_id,
        "participant_name": row.participant_name,
        "unit_name": row.unit_name,
        "district_name": row.district_name,
        "added_by_id": row.added_by_id,
        "chest_number": row.chest_number,
    }


def _individual_score_dict(row: IndividualEventScoreCard) -> Dict[str, Any]:
    return {
        "id": row.id,
        "event_participation_id": row.event_participation_id,
        "participant_id": row.participant_id,
        "awarded_mark": row.awarded_mark,
        "grade": row.grade,
        "grade_points": row.grade_points,
        "rank": row.rank,
        "rank_points": row.rank_points,
        "total_points": row.total_points,
    }


def _group_score_dict(row: GroupEventScoreCard) -> Dict[str, Any]:
    return {
        "id": row.id,
        "event_name": row.event_name,
        "chest_number": row.chest_number,
        "awarded_mark": row.awarded_mark,
        "grade": row.grade,
        "grade_points": row.grade_points,
        "rank": row.rank,
        "rank_points": row.rank_points,
        "total_points": row.total_points,
    }


def _fee_id_for_link(link: Optional[dict], fees_by_name: Dict[str, RegistrationFee]) -> Optional[int]:
    if not link:
        return None
    if link["kind"] == "existing":
        return link["id"]
    return fees_by_name[link["name"]].id


async def copy_into_active_season(
    db: AsyncSession,
    data: kala_schema.SeasonCopyRequest,
    *,
    commit: bool = True,
) -> Dict[str, Any]:
    """Copy rules, fees, events, and those events' schedules into the active season."""
    active = (
        await db.execute(
            _skip_season(select(KalamelaSeason).where(KalamelaSeason.status == "active").with_for_update())
        )
    ).scalar_one_or_none()
    if active is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No active Kalamela season")
    if data.source_season_id == active.id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Choose an older season to copy from.")
    source = await db.get(KalamelaSeason, data.source_season_id)
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Kalamela season not found")

    async def load(model, season_id):
        return (
            await db.execute(_skip_season(select(model).where(model.season_id == season_id)))
        ).scalars().all()

    source_rules = await load(KalamelaRules, source.id)
    source_fees = await load(RegistrationFee, source.id)
    source_individual = await load(IndividualEvent, source.id)
    source_group = await load(GroupEvent, source.id)
    source_schedules = await load(EventSchedule, source.id)
    active_rules = await load(KalamelaRules, active.id)
    active_fees = await load(RegistrationFee, active.id)
    active_individual = await load(IndividualEvent, active.id)
    active_group = await load(GroupEvent, active.id)

    events_sel = data.events if data.events == "all" else [item.model_dump() for item in data.events]
    if (data.include_entries or data.include_scores) and events_sel == []:
        events_sel = "all"
    source_individual_entries = (
        await db.execute(
            _skip_season(
                select(IndividualEventParticipation)
                .join(IndividualEvent, IndividualEventParticipation.individual_event_id == IndividualEvent.id)
                .where(IndividualEvent.season_id == source.id)
            )
        )
    ).scalars().all()
    source_group_entries = (
        await db.execute(
            _skip_season(
                select(GroupEventParticipation)
                .join(GroupEvent, GroupEventParticipation.group_event_id == GroupEvent.id)
                .where(GroupEvent.season_id == source.id)
            )
        )
    ).scalars().all()
    source_individual_scores = (
        await db.execute(
            _skip_season(
                select(IndividualEventScoreCard)
                .join(IndividualEventParticipation, IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id)
                .join(IndividualEvent, IndividualEventParticipation.individual_event_id == IndividualEvent.id)
                .where(IndividualEvent.season_id == source.id)
            )
        )
    ).scalars().all()
    source_group_scores = (
        await db.execute(
            _skip_season(select(GroupEventScoreCard).where(GroupEventScoreCard.season_id == source.id))
        )
    ).scalars().all()
    plan = plan_copy(
        source_rules=[_rule_dict(rule) for rule in source_rules],
        source_fees=[_fee_dict(fee) for fee in source_fees],
        source_individual_events=[_individual_dict(event) for event in source_individual],
        source_group_events=[_group_dict(event) for event in source_group],
        source_schedules=[_schedule_dict(schedule) for schedule in source_schedules],
        active_rule_keys=[rule.rule_key for rule in active_rules],
        active_fee_names=[fee.name for fee in active_fees],
        active_fees_by_name={fee.name: fee.id for fee in active_fees},
        active_individual_names=[event.name for event in active_individual],
        active_group_names=[event.name for event in active_group],
        rules_sel=data.rules,
        fees_sel=data.fees,
        events_sel=events_sel,
        include_schedules=data.include_schedules,
        include_entries=data.include_entries,
        include_scores=data.include_scores,
        source_individual_entries=[_individual_entry_dict(row) for row in source_individual_entries],
        source_group_entries=[_group_entry_dict(row) for row in source_group_entries],
        source_individual_scores=[_individual_score_dict(row) for row in source_individual_scores],
        source_group_scores=[_group_score_dict(row) for row in source_group_scores],
        active_season_id=active.id,
    )

    fees_by_name: Dict[str, RegistrationFee] = {}
    for fee_row in plan["fees"]:
        fee = RegistrationFee(
            name=fee_row["name"],
            event_type=fee_row["event_type"],
            amount=fee_row["amount"],
            qr_code_id=fee_row.get("qr_code_id"),
            season_id=active.id,
        )
        db.add(fee)
        fees_by_name[fee.name] = fee
    await db.flush()

    new_event_ids: Dict[tuple, int] = {}
    for event_row in plan["individual_events"]:
        event = IndividualEvent(
            name=event_row["name"],
            category_id=event_row.get("category_id"),
            registration_fee_id=_fee_id_for_link(event_row.get("fee_link"), fees_by_name),
            description=event_row.get("description"),
            is_mandatory=event_row["is_mandatory"],
            is_active=event_row["is_active"],
            gender_restriction=event_row.get("gender_restriction"),
            seniority_restriction=event_row.get("seniority_restriction"),
            season_id=active.id,
        )
        db.add(event)
        await db.flush()
        new_event_ids[("individual", event_row["source_id"])] = event.id
    for event_row in plan["group_events"]:
        event = GroupEvent(
            name=event_row["name"],
            category_id=event_row.get("category_id"),
            description=event_row.get("description"),
            registration_fee_id=_fee_id_for_link(event_row.get("fee_link"), fees_by_name),
            is_mandatory=event_row["is_mandatory"],
            is_active=event_row["is_active"],
            gender_restriction=event_row.get("gender_restriction"),
            seniority_restriction=event_row.get("seniority_restriction"),
            max_allowed_limit=event_row["max_allowed_limit"],
            min_allowed_limit=event_row["min_allowed_limit"],
            per_unit_allowed_limit=event_row["per_unit_allowed_limit"],
            season_id=active.id,
        )
        db.add(event)
        await db.flush()
        new_event_ids[("group", event_row["source_id"])] = event.id

    for rule_row in plan["rules"]:
        db.add(KalamelaRules(
            rule_key=rule_row["rule_key"],
            rule_category=rule_row["rule_category"],
            rule_value=rule_row["rule_value"],
            display_name=rule_row["display_name"],
            description=rule_row.get("description"),
            is_active=rule_row["is_active"],
            season_id=active.id,
        ))

    for schedule_row in plan["schedules"]:
        event_type = schedule_row["event_type"]
        event_type_value = event_type.value if hasattr(event_type, "value") else event_type
        db.add(EventSchedule(
            event_id=new_event_ids[(event_type_value, schedule_row["source_event_id"])],
            event_type=event_type if not isinstance(event_type, str) else EventType(event_type),
            stage_name=schedule_row["stage_name"],
            start_time=schedule_row["start_time"],
            end_time=schedule_row["end_time"],
            status=schedule_row["status"],
            created_by_id=schedule_row.get("created_by_id"),
            season_id=active.id,
        ))

    new_entry_ids: Dict[int, int] = {}
    for row in plan["individual_entries"]:
        entry = IndividualEventParticipation(
            individual_event_id=new_event_ids[("individual", row["source_event_id"])],
            participant_id=row.get("participant_id"),
            participant_name=row.get("participant_name"),
            unit_name=row.get("unit_name"),
            district_name=row.get("district_name"),
            added_by_id=row["added_by_id"],
            chest_number=row.get("chest_number"),
            seniority_category=row.get("seniority_category"),
        )
        db.add(entry)
        await db.flush()
        new_entry_ids[row["source_id"]] = entry.id
    for row in plan["group_entries"]:
        db.add(GroupEventParticipation(
            group_event_id=new_event_ids[("group", row["source_event_id"])],
            participant_id=row.get("participant_id"),
            participant_name=row.get("participant_name"),
            unit_name=row.get("unit_name"),
            district_name=row.get("district_name"),
            added_by_id=row["added_by_id"],
            chest_number=row.get("chest_number"),
        ))
    for row in plan["individual_scores"]:
        db.add(IndividualEventScoreCard(
            event_participation_id=new_entry_ids[row["source_entry_id"]],
            participant_id=row.get("participant_id"),
            awarded_mark=row["awarded_mark"],
            grade=row.get("grade"),
            grade_points=row["grade_points"],
            rank=row.get("rank"),
            rank_points=row["rank_points"],
            total_points=row["total_points"],
        ))
    for row in plan["group_scores"]:
        db.add(GroupEventScoreCard(
            season_id=active.id,
            event_name=row["event_name"],
            chest_number=row["chest_number"],
            awarded_mark=row["awarded_mark"],
            grade=row.get("grade"),
            grade_points=row["grade_points"],
            rank=row.get("rank"),
            rank_points=row["rank_points"],
            total_points=row["total_points"],
        ))

    if commit:
        await db.commit()
    invalidate_rules_cache()
    return {
        "copied": {
            "rules": len(plan["rules"]),
            "fees": len(plan["fees"]),
            "individual_events": len(plan["individual_events"]),
            "group_events": len(plan["group_events"]),
            "schedules": len(plan["schedules"]),
            "individual_entries": len(plan["individual_entries"]),
            "group_entries": len(plan["group_entries"]),
            "individual_scores": len(plan["individual_scores"]),
            "group_scores": len(plan["group_scores"]),
        },
        "skipped": plan["skipped"],
    }


async def detach_members_from_kalamela(db: AsyncSession, member_ids: List[int]) -> None:
    """Active season deletes the member's kalamela rows. Closed seasons keep them and null the member."""
    if not member_ids:
        return
    active_id = (
        await db.execute(_skip_season(select(KalamelaSeason.id).where(KalamelaSeason.status == "active")))
    ).scalar_one_or_none()

    if active_id is not None:
        active_appeals = select(Appeal.id).where(
            Appeal.added_by_id.in_(member_ids), Appeal.season_id == active_id
        )
        active_individual = (
            select(IndividualEventParticipation.id)
            .join(IndividualEvent, IndividualEventParticipation.individual_event_id == IndividualEvent.id)
            .where(
                IndividualEventParticipation.participant_id.in_(member_ids),
                IndividualEvent.season_id == active_id,
            )
        )
        active_group = (
            select(GroupEventParticipation.id)
            .join(GroupEvent, GroupEventParticipation.group_event_id == GroupEvent.id)
            .where(
                GroupEventParticipation.participant_id.in_(member_ids),
                GroupEvent.season_id == active_id,
            )
        )
        await db.execute(delete(AppealPayments).where(AppealPayments.appeal_id.in_(active_appeals)).execution_options(skip_kalamela_season_filter=True))
        await db.execute(delete(Appeal).where(Appeal.id.in_(active_appeals)).execution_options(skip_kalamela_season_filter=True))
        await db.execute(delete(IndividualEventScoreCard).where(IndividualEventScoreCard.event_participation_id.in_(active_individual)).execution_options(skip_kalamela_season_filter=True))
        await db.execute(delete(IndividualEventParticipation).where(IndividualEventParticipation.id.in_(active_individual)).execution_options(skip_kalamela_season_filter=True))
        await db.execute(delete(GroupEventParticipation).where(GroupEventParticipation.id.in_(active_group)).execution_options(skip_kalamela_season_filter=True))
        await db.execute(delete(KalamelaExcludeMembers).where(
            KalamelaExcludeMembers.members_id.in_(member_ids),
            KalamelaExcludeMembers.season_id == active_id,
        ).execution_options(skip_kalamela_season_filter=True))

    closed_individual_events = select(IndividualEvent.id)
    closed_group_events = select(GroupEvent.id)
    appeal_where = Appeal.added_by_id.in_(member_ids)
    exclude_where = KalamelaExcludeMembers.members_id.in_(member_ids)
    if active_id is not None:
        closed_individual_events = closed_individual_events.where(IndividualEvent.season_id != active_id)
        closed_group_events = closed_group_events.where(GroupEvent.season_id != active_id)
        appeal_where = and_(appeal_where, Appeal.season_id != active_id)
        exclude_where = and_(exclude_where, KalamelaExcludeMembers.season_id != active_id)

    closed_individual = select(IndividualEventParticipation.id).where(
        IndividualEventParticipation.participant_id.in_(member_ids),
        IndividualEventParticipation.individual_event_id.in_(closed_individual_events),
    )
    await db.execute(update(IndividualEventScoreCard).where(
        IndividualEventScoreCard.event_participation_id.in_(closed_individual)
    ).values(participant_id=None).execution_options(skip_kalamela_season_filter=True))
    await db.execute(update(IndividualEventParticipation).where(
        IndividualEventParticipation.id.in_(closed_individual)
    ).values(participant_id=None).execution_options(skip_kalamela_season_filter=True))
    await db.execute(update(GroupEventParticipation).where(
        GroupEventParticipation.participant_id.in_(member_ids),
        GroupEventParticipation.group_event_id.in_(closed_group_events),
    ).values(participant_id=None).execution_options(skip_kalamela_season_filter=True))
    await db.execute(update(Appeal).where(appeal_where).values(added_by_id=None).execution_options(skip_kalamela_season_filter=True))
    await db.execute(update(KalamelaExcludeMembers).where(exclude_where).values(members_id=None).execution_options(skip_kalamela_season_filter=True))
    await db.flush()