"""Kalamela public router - public access endpoints."""

from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy import select, func, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, joinedload

from app.common.db import get_async_db
from app.auth.models import UnitMembers, UnitName, ClergyDistrict, CustomUser
from app.kalamela.models import (
    IndividualEvent,
    GroupEvent,
    IndividualEventParticipation,
    GroupEventParticipation,
    IndividualEventScoreCard,
    GroupEventScoreCard,
    Appeal,
)
from app.kalamela.schemas import (
    AppealCreate,
    AppealResponse,
    KalaprathibhaResult,
)
from app.kalamela import service as kalamela_service
from app.kalamela.season import bind_public_season, choose_label, entry_fields

router = APIRouter(dependencies=[Depends(bind_public_season)])


# Public Access
@router.get("/home", response_model=dict)
async def public_home(db: AsyncSession = Depends(get_async_db)):
    """
    Landing page data:
    - Total events
    - Total participants
    - Featured information
    """
    individual_event_count, group_event_count, individual_participant_count, group_team_count = (
        await db.execute(
            select(
                select(func.count()).select_from(IndividualEvent).scalar_subquery(),
                select(func.count()).select_from(GroupEvent).scalar_subquery(),
                select(func.count()).select_from(IndividualEventParticipation).scalar_subquery(),
                select(func.count(func.distinct(GroupEventParticipation.chest_number)))
                .select_from(GroupEventParticipation)
                .scalar_subquery(),
            )
        )
    ).one()
    individual_event_count = individual_event_count or 0
    group_event_count = group_event_count or 0
    individual_participant_count = individual_participant_count or 0
    group_team_count = group_team_count or 0
    
    return {
        "total_individual_events": individual_event_count,
        "total_group_events": group_event_count,
        "total_individual_participants": individual_participant_count,
        "total_group_teams": group_team_count,
        "message": "Welcome to CSI Madhya Kerala Diocese Youth Movement Kalamela",
    }


@router.post("/find-participant", response_model=dict)
async def find_participant_by_chest_number(
    chest_number: str = Query(..., description="Chest number to search for"),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Search participant by chest number.
    Returns individual and/or group participations with scores.
    """
    # Search in individual participations
    stmt = select(IndividualEventParticipation).where(
        IndividualEventParticipation.chest_number.like(f"%{chest_number}%")
    ).options(
        joinedload(IndividualEventParticipation.individual_event),
        joinedload(IndividualEventParticipation.participant).joinedload(
            UnitMembers.registered_user
        ).joinedload(CustomUser.unit_name).joinedload(UnitName.district),
    )
    result = await db.execute(stmt)
    individual_participations = list(result.unique().scalars().all())
    
    # Search in group participations
    stmt = select(GroupEventParticipation).where(
        GroupEventParticipation.chest_number == chest_number
    ).options(
        joinedload(GroupEventParticipation.group_event),
        joinedload(GroupEventParticipation.participant).joinedload(
            UnitMembers.registered_user
        ).joinedload(CustomUser.unit_name).joinedload(UnitName.district),
    )
    result = await db.execute(stmt)
    group_participations = list(result.unique().scalars().all())
    
    if not individual_participations and not group_participations:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No participant found with this chest number"
        )
    
    # One lookup for every matched row. scalar_one_or_none still runs if a
    # participation somehow has two score cards, which is the old failure.
    score_by_participation = {}
    if individual_participations:
        score_rows = (
            await db.execute(
                select(IndividualEventScoreCard).where(
                    IndividualEventScoreCard.event_participation_id.in_(
                        [p.id for p in individual_participations]
                    )
                )
            )
        ).scalars().all()
        for score in score_rows:
            if score.event_participation_id in score_by_participation:
                (
                    await db.execute(
                        select(IndividualEventScoreCard).where(
                            IndividualEventScoreCard.event_participation_id == score.event_participation_id
                        )
                    )
                ).scalar_one_or_none()
            score_by_participation[score.event_participation_id] = score

    individual_scores = []
    for p in individual_participations:
        score = score_by_participation.get(p.id)
        
        fields = entry_fields(p)
        individual_scores.append({
            "event_name": p.individual_event.name,
            "participant_name": fields["participant_name"],
            "unit_name": fields["unit_name"],
            "district_name": fields["district_name"],
            "chest_number": p.chest_number,
            "score": score.total_points if score else None,
            "grade": score.grade if score else None,
            "awarded_mark": score.awarded_mark if score else None,
        })
    
    group_score = None
    if group_participations:
        group_score = (
            await db.execute(
                select(GroupEventScoreCard).where(GroupEventScoreCard.chest_number == chest_number)
            )
        ).scalar_one_or_none()

    group_scores = []
    for p in group_participations:
        score = group_score
        
        fields = entry_fields(p)
        group_scores.append({
            "event_name": p.group_event.name,
            "participant_name": fields["participant_name"],
            "unit_name": fields["unit_name"],
            "district_name": fields["district_name"],
            "chest_number": p.chest_number,
            "score": score.total_points if score else None,
            "grade": score.grade if score else None,
            "awarded_mark": score.awarded_mark if score else None,
        })
    
    return {
        "chest_number": chest_number,
        "individual_participations": individual_scores,
        "group_participations": group_scores,
    }


@router.get("/results", response_model=dict)
async def get_top_results(db: AsyncSession = Depends(get_async_db)):
    """
    Get top 3 results for each event (individual and group).
    """
    # Get all individual events
    stmt = select(IndividualEvent)
    result = await db.execute(stmt)
    individual_events = list(result.scalars().all())
    
    score_stmt = (
        select(IndividualEventScoreCard)
        .join(
            IndividualEventParticipation,
            IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id,
        )
        .options(
            contains_eager(IndividualEventScoreCard.participation),
            joinedload(IndividualEventScoreCard.participant)
            .joinedload(UnitMembers.registered_user)
            .joinedload(CustomUser.unit_name)
            .joinedload(UnitName.district),
        )
        .order_by(IndividualEventScoreCard.total_points.desc())
    )
    scores_by_event = {}
    for score in (await db.execute(score_stmt)).unique().scalars().all():
        bucket = scores_by_event.setdefault(score.participation.individual_event_id, [])
        if len(bucket) < 3:
            bucket.append(score)

    individual_results = {}
    
    for event in individual_events:
        top_scores = scores_by_event.get(event.id, [])
        
        if top_scores:
            individual_results[event.name] = [
                {
                    "position": idx + 1,
                    "participant_name": choose_label(
                        score.participant.name if score.participant else None,
                        score.participation.participant_name if score.participation else None,
                    ),
                    "unit_name": choose_label(
                        score.participant.registered_user.unit_name.name
                        if score.participant and score.participant.registered_user and score.participant.registered_user.unit_name
                        else None,
                        score.participation.unit_name if score.participation else None,
                    ),
                    "district_name": choose_label(
                        score.participant.registered_user.unit_name.district.name
                        if score.participant and score.participant.registered_user and score.participant.registered_user.unit_name and score.participant.registered_user.unit_name.district
                        else None,
                        score.participation.district_name if score.participation else None,
                    ),
                    "chest_number": score.participation.chest_number,
                    "awarded_mark": score.awarded_mark,
                    "total_points": score.total_points,
                    "grade": score.grade,
                }
                for idx, score in enumerate(top_scores)
            ]
    
    # Get all group events
    stmt = select(GroupEvent)
    result = await db.execute(stmt)
    group_events = list(result.scalars().all())
    
    group_scores_by_name = {}
    for score in (
        await db.execute(
            select(GroupEventScoreCard).order_by(GroupEventScoreCard.total_points.desc())
        )
    ).scalars().all():
        bucket = group_scores_by_name.setdefault(score.event_name, [])
        if len(bucket) < 3:
            bucket.append(score)

    group_results = {}
    
    for event in group_events:
        top_scores = group_scores_by_name.get(event.name, [])
        
        if top_scores:
            group_results[event.name] = [
                {
                    "position": idx + 1,
                    "chest_number": score.chest_number,
                    "awarded_mark": score.awarded_mark,
                    "total_points": score.total_points,
                    "grade": score.grade,
                }
                for idx, score in enumerate(top_scores)
            ]
    
    return {
        "individual_results": individual_results,
        "group_results": group_results,
    }


@router.get("/kalaprathibha", response_model=dict)
async def get_kalaprathibha_kalathilakam(db: AsyncSession = Depends(get_async_db)):
    """
    Calculate and return:
    - Kalaprathibha (Male): Finished in top 3 in at least 2 events from 2+ unique event categories, sum points
    - Kalathilakam (Female): Finished in top 3 in at least 2 events from 2+ unique event categories, sum points
    """
    result = await kalamela_service.calculate_kalaprathibha(db)
    
    return result


# Appeals
@router.post("/appeal/check", response_model=dict)
async def check_appeal_eligibility(
    chest_number: str = Query(..., description="Chest number"),
    event_name: str = Query(..., description="Event name"),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Check if appeal can be submitted:
    - Verify chest number and event
    - Check 30-minute window from score publication
    - Check if appeal already exists
    """
    # Find score
    from datetime import timedelta

    from app.common.datetime_utils import now_ist
    
    score_time = None
    
    # Check individual scores
    stmt = select(IndividualEventScoreCard).join(
        IndividualEventParticipation,
        IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id
    ).join(
        IndividualEvent,
        IndividualEventParticipation.individual_event_id == IndividualEvent.id
    ).where(
        and_(
            IndividualEventParticipation.chest_number == chest_number,
            IndividualEvent.name == event_name
        )
    )
    result = await db.execute(stmt)
    ind_score = result.scalar_one_or_none()
    
    if ind_score:
        score_time = ind_score.added_on
    
    # Check group scores
    if not score_time:
        stmt = select(GroupEventScoreCard).where(
            and_(
                GroupEventScoreCard.chest_number == chest_number,
                GroupEventScoreCard.event_name == event_name
            )
        )
        result = await db.execute(stmt)
        grp_score = result.scalar_one_or_none()
        
        if grp_score:
            score_time = grp_score.added_on
    
    if not score_time:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No score found for this chest number and event"
        )
    
    # Check 30-minute window
    now = now_ist()
    time_elapsed = now - score_time
    is_within_window = time_elapsed <= timedelta(minutes=30)
    
    # Check if appeal already exists
    stmt = select(Appeal).where(
        and_(
            Appeal.chest_number == chest_number,
            Appeal.event_name == event_name
        )
    )
    result = await db.execute(stmt)
    existing_appeal = result.scalar_one_or_none()
    
    if existing_appeal:
        return {
            "eligible": False,
            "reason": "Appeal already submitted for this event",
            "appeal_id": existing_appeal.id,
        }
    
    if not is_within_window:
        return {
            "eligible": False,
            "reason": "Appeal window expired (30 minutes from score publication)",
            "score_time": score_time,
            "time_elapsed_minutes": int(time_elapsed.total_seconds() / 60),
        }
    
    return {
        "eligible": True,
        "score_time": score_time,
        "time_remaining_minutes": int((timedelta(minutes=30) - time_elapsed).total_seconds() / 60),
        "appeal_fee": await kalamela_service.get_appeal_fee(db),
    }


@router.post("/appeal/submit", response_model=AppealResponse)
async def submit_appeal(
    data: AppealCreate,
    db: AsyncSession = Depends(get_async_db),
):
    """
    Submit appeal with ₹1000 payment.
    Creates appeal and associated payment record.
    """
    appeal = await kalamela_service.create_appeal(db, data)
    
    return appeal


@router.get("/appeals/status", response_model=List[dict])
async def view_appeal_status(
    participant_id: Optional[int] = None,
    chest_number: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
):
    """
    View appeal status with replies.
    Can filter by participant_id or chest_number.
    """
    stmt = select(Appeal)
    
    if participant_id:
        stmt = stmt.where(Appeal.added_by_id == participant_id)
    elif chest_number:
        stmt = stmt.where(Appeal.chest_number == chest_number)
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please provide participant_id or chest_number"
        )
    
    stmt = stmt.order_by(Appeal.created_on.desc())
    result = await db.execute(stmt)
    appeals = list(result.scalars().all())
    
    return [
        {
            "id": appeal.id,
            "chest_number": appeal.chest_number,
            "event_name": appeal.event_name,
            "statement": appeal.statement,
            "reply": appeal.reply,
            "status": appeal.status.value,
            "created_on": appeal.created_on,
        }
        for appeal in appeals
    ]
