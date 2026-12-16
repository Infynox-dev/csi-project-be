"""Kalamela admin router - comprehensive administrative endpoints."""

from typing import List, Optional
from datetime import date

from app.common.datetime_utils import today_ist
from fastapi import APIRouter, Depends, HTTPException, status, Response, UploadFile, File, Form, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select, func, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, joinedload, selectinload

from app.common.db import get_async_db
from app.common.security import get_current_user
from app.common.storage import save_upload_file
from app.common.cache import get_cache, set_cache
from app.admin.routers.site import get_public_file_url
from app.auth.models import CustomUser, UnitMembers, UnitName, ClergyDistrict, UserType
from app.units.gender_utils import normalize_member_gender, validate_member_gender
from app.units.registration_cycle_service import (
    get_current_registration_year,
    members_in_current_season,
)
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
    PaymentStatus,
    EventCategory,
    RegistrationFee,
    KalamelaRules,
    PaymentQrCode,
    EventSchedule,
    ScheduleStatus,
    EventType,
)
from app.kalamela.schemas import (
    IndividualEventCreate,
    IndividualEventUpdate,
    IndividualEventResponse,
    GroupEventCreate,
    GroupEventUpdate,
    GroupEventResponse,
    ExcludeMemberCreate,
    ChestNumberUpdate,
    EventFilterSchema,
    IndividualScoreBulkCreate,
    IndividualScoreBulkUpdate,
    GroupScoreBulkCreate,
    GroupScoreBulkUpdate,
    IndividualScoreResponse,
    GroupScoreResponse,
    AppealResponse,
    AppealReply,
    KalamelaPaymentResponse,
    KalamelaPaymentAdminResponse,
    EventCategoryCreate,
    EventCategoryUpdate,
    EventCategoryResponse,
    RegistrationFeeCreate,
    RegistrationFeeUpdate,
    RegistrationFeeResponse,
    KalamelaRuleCreate,
    KalamelaRuleUpdate,
    KalamelaRuleResponse,
    PaymentQrCodeResponse,
    RegistrationFeeQrUpdate,
    EventScheduleCreate,
    EventScheduleUpdate,
    EventScheduleResponse,
    ScheduleStatus as ScheduleStatusSchema,
)
from app.kalamela import service as kalamela_service
from app.kalamela.season import (
    appellant_label,
    bind_staff_season,
    choose_label,
    current_season,
    entry_fields,
    season_cache_key,
)
from app.kalamela.schemas import OpenSeasonRequest, SeasonCopyRequest

router = APIRouter(dependencies=[Depends(bind_staff_season)])


async def get_admin_user(
    current_user: CustomUser = Depends(get_current_user),
) -> CustomUser:
    """Dependency to ensure user is an admin."""
    if current_user.user_type != UserType.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. Admin privileges required."
        )
    return current_user


@router.get("/seasons")
async def list_seasons(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    del current_user
    return await kalamela_service.list_seasons(db)


@router.get("/seasons/{season_id}/catalog")
async def season_catalog(
    season_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    del current_user
    return await kalamela_service.season_catalog(db, season_id)


@router.post("/seasons", status_code=status.HTTP_201_CREATED)
async def open_season(
    data: OpenSeasonRequest,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    del current_user
    return await kalamela_service.open_kalamela_season(db, data)


@router.post("/seasons/copy")
async def copy_season(
    data: SeasonCopyRequest,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    del current_user
    return await kalamela_service.copy_into_active_season(db, data)


# =============================================================================
# Payment QR Code Management
# =============================================================================


@router.post(
    "/payment-qr-codes",
    response_model=PaymentQrCodeResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_payment_qr_code(
    label: str = Form(..., description="Human-readable label for this QR code"),
    file: UploadFile = File(..., description="QR code image file"),
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Upload a reusable payment QR code image that can be linked from multiple entities.
    """
    # Save file to B2 storage
    _, object_key = save_upload_file(file, subdir="payment/qr-codes")

    qr = PaymentQrCode(
        label=label,
        object_key=object_key,
        is_active=True,
    )
    db.add(qr)
    await db.commit()
    await db.refresh(qr)

    return PaymentQrCodeResponse(
        id=qr.id,
        label=qr.label,
        qr_code_url=get_public_file_url(qr.object_key),
        is_active=qr.is_active,
        created_on=qr.created_on,
        updated_on=qr.updated_on,
    )


@router.get("/payment-qr-codes", response_model=List[PaymentQrCodeResponse])
async def list_payment_qr_codes(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List all reusable payment QR codes."""
    stmt = select(PaymentQrCode).order_by(PaymentQrCode.created_on.desc())
    result = await db.execute(stmt)
    qrs = list(result.scalars().all())

    return [
        PaymentQrCodeResponse(
            id=qr.id,
            label=qr.label,
            qr_code_url=get_public_file_url(qr.object_key),
            is_active=qr.is_active,
            created_on=qr.created_on,
            updated_on=qr.updated_on,
        )
        for qr in qrs
    ]


@router.get("/payment-qr-codes/{qr_id}", response_model=PaymentQrCodeResponse)
async def get_payment_qr_code(
    qr_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get a single payment QR code by ID."""
    stmt = select(PaymentQrCode).where(PaymentQrCode.id == qr_id)
    result = await db.execute(stmt)
    qr = result.scalar_one_or_none()

    if not qr:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="QR code not found",
        )

    return PaymentQrCodeResponse(
        id=qr.id,
        label=qr.label,
        qr_code_url=get_public_file_url(qr.object_key),
        is_active=qr.is_active,
        created_on=qr.created_on,
        updated_on=qr.updated_on,
    )


# =============================================================================
# Event Category Management
# =============================================================================

@router.get("/categories", response_model=List[EventCategoryResponse])
async def list_categories(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List all event categories."""
    stmt = select(EventCategory).order_by(EventCategory.name)
    result = await db.execute(stmt)
    return list(result.scalars().all())


@router.post("/categories", response_model=EventCategoryResponse, status_code=status.HTTP_201_CREATED)
async def create_category(
    data: EventCategoryCreate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Create a new event category."""
    # Check if category with same name exists
    stmt = select(EventCategory).where(EventCategory.name == data.name)
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Category with this name already exists"
        )
    
    category = EventCategory(
        name=data.name,
        description=data.description,
    )
    db.add(category)
    await db.commit()
    await db.refresh(category)
    
    return category


@router.get("/categories/{category_id}", response_model=EventCategoryResponse)
async def get_category(
    category_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get a specific event category by ID."""
    stmt = select(EventCategory).where(EventCategory.id == category_id)
    result = await db.execute(stmt)
    category = result.scalar_one_or_none()
    
    if not category:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Category not found"
        )
    
    return category


@router.put("/categories/{category_id}", response_model=EventCategoryResponse)
async def update_category(
    category_id: int,
    data: EventCategoryUpdate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Update an event category."""
    stmt = select(EventCategory).where(EventCategory.id == category_id)
    result = await db.execute(stmt)
    category = result.scalar_one_or_none()
    
    if not category:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Category not found"
        )
    
    if data.name is not None:
        # Check for duplicate name
        stmt = select(EventCategory).where(
            EventCategory.name == data.name,
            EventCategory.id != category_id
        )
        result = await db.execute(stmt)
        if result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Category with this name already exists"
            )
        category.name = data.name
    
    if data.description is not None:
        category.description = data.description
    
    await db.commit()
    await db.refresh(category)
    
    return category


@router.delete("/categories/{category_id}", response_model=dict)
async def delete_category(
    category_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Delete an event category."""
    stmt = select(EventCategory).where(EventCategory.id == category_id)
    result = await db.execute(stmt)
    category = result.scalar_one_or_none()
    
    if not category:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Category not found"
        )
    
    # Check if category is in use
    stmt = select(IndividualEvent).where(IndividualEvent.category_id == category_id)
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete category that is in use by events"
        )
    
    await db.delete(category)
    await db.commit()
    
    return {"message": "Category deleted successfully"}


# =============================================================================
# Registration Fee Management
# =============================================================================

@router.get("/registration-fees", response_model=List[RegistrationFeeResponse])
async def list_registration_fees(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List all registration fees."""
    stmt = (
        select(RegistrationFee)
        .options(selectinload(RegistrationFee.qr_code))
        .order_by(RegistrationFee.name)
    )
    result = await db.execute(stmt)
    fees = list(result.scalars().all())

    responses: List[RegistrationFeeResponse] = []
    for fee in fees:
        qr_url: Optional[str] = None
        if fee.qr_code:
            qr_url = get_public_file_url(fee.qr_code.object_key)

        responses.append(
            RegistrationFeeResponse(
                id=fee.id,
                name=fee.name,
                event_type=fee.event_type,
                amount=fee.amount,
                created_by_id=fee.created_by_id,
                updated_by_id=fee.updated_by_id,
                created_on=fee.created_on,
                updated_on=fee.updated_on,
                qr_code_id=fee.qr_code_id,
                qr_code_url=qr_url,
            )
        )

    return responses


@router.post("/registration-fees", response_model=RegistrationFeeResponse, status_code=status.HTTP_201_CREATED)
async def create_registration_fee(
    data: RegistrationFeeCreate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Create a new registration fee."""
    # Check if fee with same name exists
    stmt = select(RegistrationFee).where(RegistrationFee.name == data.name)
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Registration fee with this name already exists"
        )

    # Validate qr_code_id if provided
    qr_obj: Optional[PaymentQrCode] = None
    if data.qr_code_id is not None:
        qr_stmt = select(PaymentQrCode).where(
            PaymentQrCode.id == data.qr_code_id,
            PaymentQrCode.is_active == True,  # noqa: E712
        )
        qr_result = await db.execute(qr_stmt)
        qr_obj = qr_result.scalar_one_or_none()
        if not qr_obj:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or inactive qr_code_id",
            )

    fee = RegistrationFee(
        name=data.name,
        event_type=data.event_type,
        amount=data.amount,
        created_by_id=current_user.id,
        updated_by_id=current_user.id,
        qr_code_id=data.qr_code_id,
    )
    db.add(fee)
    await db.commit()
    await db.refresh(fee)

    qr_url = get_public_file_url(qr_obj.object_key) if qr_obj else None

    return RegistrationFeeResponse(
        id=fee.id,
        name=fee.name,
        event_type=fee.event_type,
        amount=fee.amount,
        created_by_id=fee.created_by_id,
        updated_by_id=fee.updated_by_id,
        created_on=fee.created_on,
        updated_on=fee.updated_on,
        qr_code_id=fee.qr_code_id,
        qr_code_url=qr_url,
    )


@router.get("/registration-fees/{fee_id}", response_model=RegistrationFeeResponse)
async def get_registration_fee(
    fee_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get a specific registration fee by ID."""
    stmt = (
        select(RegistrationFee)
        .options(selectinload(RegistrationFee.qr_code))
        .where(RegistrationFee.id == fee_id)
    )
    result = await db.execute(stmt)
    fee = result.scalar_one_or_none()
    
    if not fee:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Registration fee not found"
        )

    qr_url: Optional[str] = None
    if fee.qr_code:
        qr_url = get_public_file_url(fee.qr_code.object_key)

    return RegistrationFeeResponse(
        id=fee.id,
        name=fee.name,
        event_type=fee.event_type,
        amount=fee.amount,
        created_by_id=fee.created_by_id,
        updated_by_id=fee.updated_by_id,
        created_on=fee.created_on,
        updated_on=fee.updated_on,
        qr_code_id=fee.qr_code_id,
        qr_code_url=qr_url,
    )


@router.put("/registration-fees/{fee_id}", response_model=RegistrationFeeResponse)
async def update_registration_fee(
    fee_id: int,
    data: RegistrationFeeUpdate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Update a registration fee."""
    stmt = (
        select(RegistrationFee)
        .options(selectinload(RegistrationFee.qr_code))
        .where(RegistrationFee.id == fee_id)
    )
    result = await db.execute(stmt)
    fee = result.scalar_one_or_none()
    
    if not fee:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Registration fee not found"
        )
    
    if data.name is not None:
        # Check for duplicate name
        stmt = select(RegistrationFee).where(
            RegistrationFee.name == data.name,
            RegistrationFee.id != fee_id
        )
        result = await db.execute(stmt)
        if result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Registration fee with this name already exists"
            )
        fee.name = data.name
    
    if data.event_type is not None:
        fee.event_type = data.event_type
    
    if data.amount is not None:
        fee.amount = data.amount

    # Update QR link if provided (None leaves as-is)
    if data.qr_code_id is not None:
        qr_stmt = select(PaymentQrCode).where(
            PaymentQrCode.id == data.qr_code_id,
            PaymentQrCode.is_active == True,  # noqa: E712
        )
        qr_result = await db.execute(qr_stmt)
        qr_obj = qr_result.scalar_one_or_none()
        if not qr_obj:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or inactive qr_code_id",
            )
        fee.qr_code_id = data.qr_code_id

    fee.updated_by_id = current_user.id
    
    await db.commit()
    await db.refresh(fee)

    qr_url: Optional[str] = None
    if fee.qr_code:
        qr_url = get_public_file_url(fee.qr_code.object_key)

    return RegistrationFeeResponse(
        id=fee.id,
        name=fee.name,
        event_type=fee.event_type,
        amount=fee.amount,
        created_by_id=fee.created_by_id,
        updated_by_id=fee.updated_by_id,
        created_on=fee.created_on,
        updated_on=fee.updated_on,
        qr_code_id=fee.qr_code_id,
        qr_code_url=qr_url,
    )


@router.delete("/registration-fees/{fee_id}", response_model=dict)
async def delete_registration_fee(
    fee_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Delete a registration fee."""
    stmt = select(RegistrationFee).where(RegistrationFee.id == fee_id)
    result = await db.execute(stmt)
    fee = result.scalar_one_or_none()
    
    if not fee:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Registration fee not found"
        )
    
    # Check if fee is in use by individual events
    stmt = select(IndividualEvent).where(IndividualEvent.registration_fee_id == fee_id)
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete registration fee that is in use by individual events"
        )
    
    # Check if fee is in use by group events
    stmt = select(GroupEvent).where(GroupEvent.registration_fee_id == fee_id)
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete registration fee that is in use by group events"
        )
    
    await db.delete(fee)
    await db.commit()
    
    return {"message": "Registration fee deleted successfully"}


@router.put("/registration-fees/{fee_id}/qr-code", response_model=RegistrationFeeResponse)
async def set_registration_fee_qr_code(
    fee_id: int,
    payload: RegistrationFeeQrUpdate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Attach or detach a reusable payment QR code to a registration fee."""
    stmt = (
        select(RegistrationFee)
        .options(selectinload(RegistrationFee.qr_code))
        .where(RegistrationFee.id == fee_id)
    )
    result = await db.execute(stmt)
    fee = result.scalar_one_or_none()

    if not fee:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Registration fee not found",
        )

    qr_obj: Optional[PaymentQrCode] = None
    if payload.qr_code_id is not None:
        qr_stmt = select(PaymentQrCode).where(
            PaymentQrCode.id == payload.qr_code_id,
            PaymentQrCode.is_active == True,  # noqa: E712
        )
        qr_result = await db.execute(qr_stmt)
        qr_obj = qr_result.scalar_one_or_none()
        if not qr_obj:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid or inactive qr_code_id",
            )
        fee.qr_code_id = payload.qr_code_id
    else:
        fee.qr_code_id = None

    fee.updated_by_id = current_user.id
    await db.commit()
    await db.refresh(fee)

    qr_url = get_public_file_url(qr_obj.object_key) if qr_obj else None

    return RegistrationFeeResponse(
        id=fee.id,
        name=fee.name,
        event_type=fee.event_type,
        amount=fee.amount,
        created_by_id=fee.created_by_id,
        updated_by_id=fee.updated_by_id,
        created_on=fee.created_on,
        updated_on=fee.updated_on,
        qr_code_id=fee.qr_code_id,
        qr_code_url=qr_url,
    )


# Dashboard
@router.get("/home", response_model=dict)
async def admin_home(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Admin dashboard with all events."""
    stmt_ind = select(IndividualEvent).options(
        joinedload(IndividualEvent.event_category),
        joinedload(IndividualEvent.registration_fee)
    ).order_by(IndividualEvent.name)
    result_ind = await db.execute(stmt_ind)
    individual_events = list(result_ind.unique().scalars().all())
    
    stmt_grp = select(GroupEvent).options(
        joinedload(GroupEvent.registration_fee),
        joinedload(GroupEvent.event_category)
    ).order_by(GroupEvent.name)
    result_grp = await db.execute(stmt_grp)
    group_events = list(result_grp.unique().scalars().all())
    
    # Convert to dicts for serialization
    individual_events_list = [
        {
            "id": e.id,
            "name": e.name,
            "category_id": e.category_id,
            "category_name": e.event_category.name if e.event_category else None,
            "registration_fee_id": e.registration_fee_id,
            "registration_fee_amount": e.registration_fee.amount if e.registration_fee else None,
            "description": e.description,
            "is_mandatory": e.is_mandatory,
            "is_active": e.is_active,
            "gender_restriction": e.gender_restriction.value if e.gender_restriction else None,
            "seniority_restriction": e.seniority_restriction.value if e.seniority_restriction else None,
        }
        for e in individual_events
    ]
    
    group_events_list = [
        {
            "id": e.id,
            "name": e.name,
            "description": e.description,
            "category_id": e.category_id,
            "category_name": e.event_category.name if e.event_category else None,
            "registration_fee_id": e.registration_fee_id,
            "registration_fee_amount": e.registration_fee.amount if e.registration_fee else None,
            "min_allowed_limit": e.min_allowed_limit,
            "max_allowed_limit": e.max_allowed_limit,
            "per_unit_allowed_limit": e.per_unit_allowed_limit,
            "is_mandatory": e.is_mandatory,
            "is_active": e.is_active,
            "gender_restriction": e.gender_restriction.value if e.gender_restriction else None,
            "seniority_restriction": e.seniority_restriction.value if e.seniority_restriction else None,
        }
        for e in group_events
    ]
    
    return {
        "individual_events": individual_events_list,
        "group_events": group_events_list,
    }


# Unit/Member Management
@router.get("/units", response_model=List[dict])
async def list_all_units(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List all units with district information."""
    stmt = select(UnitName).options(
        joinedload(UnitName.district)
    ).order_by(UnitName.clergy_district_id, UnitName.name)
    result = await db.execute(stmt)
    units = list(result.unique().scalars().all())
    
    return [
        {
            "id": unit.id,
            "name": unit.name,
            "district_name": unit.district.name,
            "district_id": unit.clergy_district_id,
        }
        for unit in units
    ]


@router.post("/units/{unit_id}/members", response_model=List[dict])
async def view_unit_members(
    unit_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """View all members of a unit with ages."""
    # Get unit
    stmt = select(UnitName).where(UnitName.id == unit_id)
    result = await db.execute(stmt)
    unit = result.scalar_one_or_none()
    
    if not unit:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unit not found"
        )
    
    # Get members
    from app.units.member_serialization import MEMBER_RESIDENCE_LOAD_OPTIONS, serialize_member

    current_year = await get_current_registration_year(db)
    stmt = (
        select(UnitMembers)
        .join(CustomUser, UnitMembers.registered_user_id == CustomUser.id)
        .where(
            CustomUser.unit_name_id == unit_id,
            members_in_current_season(current_year),
        )
        .options(
            contains_eager(UnitMembers.registered_user),
            *MEMBER_RESIDENCE_LOAD_OPTIONS,
        )
    )
    result = await db.execute(stmt)
    members = list(result.scalars().all())
    
    # Get excluded list
    stmt = select(KalamelaExcludeMembers.members_id)
    result = await db.execute(stmt)
    excluded_ids = [row[0] for row in result.all()]
    
    members_with_age = []
    today = today_ist()
    
    for member in members:
        age = 0
        if member.dob:
            age = today.year - member.dob.year - ((today.month, today.day) < (member.dob.month, member.dob.day))
        
        member_row = serialize_member(member)
        member_row["age"] = age
        member_row["is_excluded"] = member.id in excluded_ids
        members_with_age.append(member_row)
    
    return members_with_age


@router.put("/members/{member_id}", response_model=dict)
async def edit_member(
    member_id: int,
    name: str,
    gender: Optional[str] = None,
    dob: Optional[date] = None,
    number: Optional[str] = None,
    qualification: Optional[str] = None,
    blood_group: Optional[str] = None,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Edit unit member details."""
    stmt = select(UnitMembers).where(UnitMembers.id == member_id)
    result = await db.execute(stmt)
    member = result.scalar_one_or_none()
    
    if not member:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Member not found"
        )
    
    member.name = name
    if gender is not None:
        member.gender = validate_member_gender(gender)
    if dob is not None:
        member.dob = dob
    if number is not None:
        member.number = number
    if qualification is not None:
        member.qualification = qualification
    if blood_group is not None:
        member.blood_group = blood_group
    
    await db.commit()
    
    return {"message": "Member updated successfully"}


@router.post("/members/{member_id}/exclude", response_model=dict)
async def exclude_member_endpoint(
    member_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Exclude a member from all events."""
    await kalamela_service.exclude_member(db, member_id)
    return {"message": "Member excluded from all events"}


@router.get("/excluded-members", response_model=List[dict])
async def list_excluded_members(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List all excluded members."""
    stmt = select(KalamelaExcludeMembers).options(
        selectinload(KalamelaExcludeMembers.member)
    )
    result = await db.execute(stmt)
    excluded = list(result.scalars().all())
    
    return [
        {
            "id": ex.id,
            "member_id": ex.members_id,
            "member_name": ex.member.name,
        }
        for ex in excluded
    ]


@router.delete("/excluded-members/{exclusion_id}", response_model=dict)
async def remove_from_exclusion(
    exclusion_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Remove member from exclusion list."""
    await kalamela_service.remove_exclusion(db, exclusion_id)
    return {"message": "Member removed from exclusion list"}


# Event Management
@router.post("/events/individual", response_model=dict)
async def create_individual_event(
    data: IndividualEventCreate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Create individual event."""
    # Validate category_id if provided
    if data.category_id:
        stmt = select(EventCategory).where(EventCategory.id == data.category_id)
        result = await db.execute(stmt)
        if not result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid category_id. Category does not exist."
            )
    
    # Validate registration_fee_id if provided
    registration_fee_amount = None
    if data.registration_fee_id:
        stmt = select(RegistrationFee).where(RegistrationFee.id == data.registration_fee_id)
        result = await db.execute(stmt)
        fee = result.scalar_one_or_none()
        if not fee:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid registration_fee_id. Registration fee does not exist."
            )
        registration_fee_amount = fee.amount
    
    event = IndividualEvent(
        name=data.name,
        category_id=data.category_id,
        registration_fee_id=data.registration_fee_id,
        description=data.description,
    )
    db.add(event)
    await db.commit()
    await db.refresh(event)
    
    # Load the category relationship
    category_name = None
    if event.category_id:
        stmt = select(EventCategory).where(EventCategory.id == event.category_id)
        result = await db.execute(stmt)
        category = result.scalar_one_or_none()
        category_name = category.name if category else None
    
    return {
        "id": event.id,
        "name": event.name,
        "category_id": event.category_id,
        "category_name": category_name,
        "registration_fee_id": event.registration_fee_id,
        "registration_fee_amount": registration_fee_amount,
        "description": event.description,
        "created_on": event.created_on,
    }


@router.put("/events/individual/{event_id}", response_model=dict)
async def update_individual_event(
    event_id: int,
    data: IndividualEventUpdate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Update individual event."""
    stmt = select(IndividualEvent).where(IndividualEvent.id == event_id)
    result = await db.execute(stmt)
    event = result.scalar_one_or_none()
    
    if not event:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event not found"
        )
    
    if data.name is not None:
        event.name = data.name
    if data.category_id is not None:
        # Validate category_id
        stmt = select(EventCategory).where(EventCategory.id == data.category_id)
        result = await db.execute(stmt)
        if not result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid category_id. Category does not exist."
            )
        event.category_id = data.category_id
    if data.registration_fee_id is not None:
        # Validate registration_fee_id
        stmt = select(RegistrationFee).where(RegistrationFee.id == data.registration_fee_id)
        result = await db.execute(stmt)
        if not result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid registration_fee_id. Registration fee does not exist."
            )
        event.registration_fee_id = data.registration_fee_id
    if data.description is not None:
        event.description = data.description
    if data.is_mandatory is not None:
        event.is_mandatory = data.is_mandatory
    if data.is_active is not None:
        event.is_active = data.is_active
    if data.gender_restriction is not None:
        event.gender_restriction = data.gender_restriction
    if data.seniority_restriction is not None:
        event.seniority_restriction = data.seniority_restriction
    
    await db.commit()
    await db.refresh(event)
    
    # Load the category and registration fee relationships
    category_name = None
    if event.category_id:
        stmt = select(EventCategory).where(EventCategory.id == event.category_id)
        result = await db.execute(stmt)
        category = result.scalar_one_or_none()
        category_name = category.name if category else None
    
    registration_fee_amount = None
    if event.registration_fee_id:
        stmt = select(RegistrationFee).where(RegistrationFee.id == event.registration_fee_id)
        result = await db.execute(stmt)
        fee = result.scalar_one_or_none()
        registration_fee_amount = fee.amount if fee else None
    
    return {
        "id": event.id,
        "name": event.name,
        "category_id": event.category_id,
        "category_name": category_name,
        "registration_fee_id": event.registration_fee_id,
        "registration_fee_amount": registration_fee_amount,
        "description": event.description,
        "is_mandatory": event.is_mandatory,
        "is_active": event.is_active,
        "gender_restriction": event.gender_restriction.value if event.gender_restriction else None,
        "seniority_restriction": event.seniority_restriction.value if event.seniority_restriction else None,
        "created_on": event.created_on,
    }


@router.post("/events/group", response_model=dict)
async def create_group_event(
    data: GroupEventCreate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Create group event."""
    # Validate registration_fee_id if provided
    registration_fee_amount = None
    if data.registration_fee_id:
        stmt = select(RegistrationFee).where(RegistrationFee.id == data.registration_fee_id)
        result = await db.execute(stmt)
        fee = result.scalar_one_or_none()
        if not fee:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid registration_fee_id. Registration fee does not exist."
            )
        registration_fee_amount = fee.amount
    
    event = GroupEvent(
        name=data.name,
        description=data.description,
        registration_fee_id=data.registration_fee_id,
        max_allowed_limit=data.max_allowed_limit,
        min_allowed_limit=data.min_allowed_limit,
        per_unit_allowed_limit=data.per_unit_allowed_limit,
    )
    db.add(event)
    await db.commit()
    await db.refresh(event)
    
    return {
        "id": event.id,
        "name": event.name,
        "description": event.description,
        "registration_fee_id": event.registration_fee_id,
        "registration_fee_amount": registration_fee_amount,
        "max_allowed_limit": event.max_allowed_limit,
        "min_allowed_limit": event.min_allowed_limit,
        "per_unit_allowed_limit": event.per_unit_allowed_limit,
        "created_on": event.created_on,
    }


@router.put("/events/group/{event_id}", response_model=dict)
async def update_group_event(
    event_id: int,
    data: GroupEventUpdate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Update group event."""
    stmt = select(GroupEvent).where(GroupEvent.id == event_id)
    result = await db.execute(stmt)
    event = result.scalar_one_or_none()
    
    if not event:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event not found"
        )
    
    if data.name is not None:
        event.name = data.name
    if data.description is not None:
        event.description = data.description
    if data.category_id is not None:
        # Validate category_id
        stmt = select(EventCategory).where(EventCategory.id == data.category_id)
        result = await db.execute(stmt)
        if not result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid category_id. Category does not exist."
            )
        event.category_id = data.category_id
    if data.registration_fee_id is not None:
        # Validate registration_fee_id
        stmt = select(RegistrationFee).where(RegistrationFee.id == data.registration_fee_id)
        result = await db.execute(stmt)
        if not result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid registration_fee_id. Registration fee does not exist."
            )
        event.registration_fee_id = data.registration_fee_id
    if data.max_allowed_limit is not None:
        event.max_allowed_limit = data.max_allowed_limit
    if data.min_allowed_limit is not None:
        event.min_allowed_limit = data.min_allowed_limit
    if data.per_unit_allowed_limit is not None:
        event.per_unit_allowed_limit = data.per_unit_allowed_limit
    if data.is_mandatory is not None:
        event.is_mandatory = data.is_mandatory
    if data.is_active is not None:
        event.is_active = data.is_active
    if data.gender_restriction is not None:
        event.gender_restriction = data.gender_restriction
    if data.seniority_restriction is not None:
        event.seniority_restriction = data.seniority_restriction
    
    await db.commit()
    await db.refresh(event)
    
    # Load the category and registration fee relationships
    category_name = None
    if event.category_id:
        stmt = select(EventCategory).where(EventCategory.id == event.category_id)
        result = await db.execute(stmt)
        category = result.scalar_one_or_none()
        category_name = category.name if category else None
    
    registration_fee_amount = None
    if event.registration_fee_id:
        stmt = select(RegistrationFee).where(RegistrationFee.id == event.registration_fee_id)
        result = await db.execute(stmt)
        fee = result.scalar_one_or_none()
        registration_fee_amount = fee.amount if fee else None
    
    return {
        "id": event.id,
        "name": event.name,
        "category_id": event.category_id,
        "category_name": category_name,
        "description": event.description,
        "registration_fee_id": event.registration_fee_id,
        "registration_fee_amount": registration_fee_amount,
        "max_allowed_limit": event.max_allowed_limit,
        "min_allowed_limit": event.min_allowed_limit,
        "per_unit_allowed_limit": event.per_unit_allowed_limit,
        "is_mandatory": event.is_mandatory,
        "is_active": event.is_active,
        "gender_restriction": event.gender_restriction.value if event.gender_restriction else None,
        "seniority_restriction": event.seniority_restriction.value if event.seniority_restriction else None,
        "created_on": event.created_on,
    }


@router.delete("/events/individual/{event_id}", response_model=dict)
async def delete_individual_event(
    event_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Delete an individual event."""
    stmt = select(IndividualEvent).where(IndividualEvent.id == event_id)
    result = await db.execute(stmt)
    event = result.scalar_one_or_none()
    
    if not event:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event not found"
        )
    
    # Check if event has participations
    stmt = select(IndividualEventParticipation).where(
        IndividualEventParticipation.individual_event_id == event_id
    )
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete event that has participations. Remove all participations first."
        )
    
    await db.delete(event)
    await db.commit()
    
    return {"message": "Individual event deleted successfully"}


@router.delete("/events/group/{event_id}", response_model=dict)
async def delete_group_event(
    event_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Delete a group event."""
    stmt = select(GroupEvent).where(GroupEvent.id == event_id)
    result = await db.execute(stmt)
    event = result.scalar_one_or_none()
    
    if not event:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event not found"
        )
    
    # Check if event has participations
    stmt = select(GroupEventParticipation).where(
        GroupEventParticipation.group_event_id == event_id
    )
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete event that has participations. Remove all participations first."
        )
    
    await db.delete(event)
    await db.commit()
    
    return {"message": "Group event deleted successfully"}


# Participant Management
@router.get("/participants/individual", response_model=dict)
async def list_individual_participants(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List all individual participants grouped by event."""
    return await kalamela_service.view_all_individual_participants(db)


@router.get("/participants/group", response_model=dict)
async def list_group_participants(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List all group participants grouped by event and team."""
    return await kalamela_service.view_all_group_participants(db)


@router.put("/participants/group/{participation_id}/chest-number", response_model=dict)
async def update_chest_number(
    participation_id: int,
    data: ChestNumberUpdate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Update chest number for group participation."""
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
    
    participation.chest_number = data.chest_number
    await db.commit()
    
    return {"message": "Chest number updated successfully"}


# Event Preview
@router.get("/events/preview", response_model=dict)
async def view_events_preview(
    district_id: Optional[int] = None,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    View events preview with participation counts and payment info.
    Can filter by district.
    """
    # Get all districts
    stmt = select(ClergyDistrict)
    result = await db.execute(stmt)
    districts = list(result.scalars().all())
    
    # Get all events with category and registration fee info
    stmt = select(IndividualEvent).options(
        joinedload(IndividualEvent.event_category),
        joinedload(IndividualEvent.registration_fee)
    )
    result = await db.execute(stmt)
    individual_events = list(result.unique().scalars().all())
    
    stmt = select(GroupEvent).options(
        joinedload(GroupEvent.registration_fee)
    )
    result = await db.execute(stmt)
    group_events = list(result.unique().scalars().all())
    
    # Get participation data
    individual_participations = await kalamela_service.view_all_individual_participants(db, district_id)
    group_participations = await kalamela_service.view_all_group_participants(db, district_id)
    
    # Calculate counts
    individual_count = sum(len(participants) for participants in individual_participations.values())
    
    total_group_teams = []
    for event_teams in group_participations.values():
        for team_code in event_teams.keys():
            total_group_teams.append(team_code)
    group_count = len(total_group_teams)
    
    fees = await kalamela_service.get_fee_config(db)
    individual_fee_amount = fees["individual_event_fee"]
    group_fee_amount = fees["group_event_fee"]
    
    individual_amount = individual_count * individual_fee_amount
    group_amount = group_count * group_fee_amount
    total_amount = individual_amount + group_amount
    
    # Get district name if filtered
    district_name = None
    if district_id:
        stmt = select(ClergyDistrict).where(ClergyDistrict.id == district_id)
        result = await db.execute(stmt)
        district = result.scalar_one_or_none()
        district_name = district.name if district else None
    
    # Get scored events
    stmt = select(func.distinct(IndividualEventScoreCard.event_participation_id)).join(
        IndividualEventParticipation,
        IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id
    ).join(
        IndividualEvent,
        IndividualEventParticipation.individual_event_id == IndividualEvent.id
    )
    result = await db.execute(stmt)
    individual_scored_events = [row[0] for row in result.all()]
    
    stmt = select(func.distinct(GroupEventScoreCard.event_name))
    result = await db.execute(stmt)
    group_scored_events = [row[0] for row in result.all()]
    
    # Convert events to dicts for serialization
    individual_events_list = [
        {
            "id": e.id,
            "name": e.name,
            "category_id": e.category_id,
            "category_name": e.event_category.name if e.event_category else None,
            "registration_fee_id": e.registration_fee_id,
            "registration_fee_amount": e.registration_fee.amount if e.registration_fee else individual_fee_amount,
            "description": e.description,
        }
        for e in individual_events
    ]
    
    group_events_list = [
        {
            "id": e.id,
            "name": e.name,
            "description": e.description,
            "registration_fee_id": e.registration_fee_id,
            "registration_fee_amount": e.registration_fee.amount if e.registration_fee else group_fee_amount,
            "min_allowed_limit": e.min_allowed_limit,
            "max_allowed_limit": e.max_allowed_limit,
            "per_unit_allowed_limit": e.per_unit_allowed_limit,
        }
        for e in group_events
    ]
    
    return {
        "clergy_districts": [{"id": d.id, "name": d.name} for d in districts],
        "individual_events": individual_events_list,
        "group_events": group_events_list,
        "district": district_name,
        "individual_event_participations": individual_participations,
        "group_event_participations": group_participations,
        "individual_events_count": individual_count,
        "group_events_count": group_count,
        "individual_event_amount": individual_amount,
        "group_event_amount": group_amount,
        "total_amount_to_pay": total_amount,
        "individual_events_scores": individual_scored_events,
        "group_events_scores": group_scored_events,
    }


# Payments
@router.get("/payments", response_model=List[KalamelaPaymentAdminResponse])
async def list_all_payments(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List all payments with district info."""
    stmt = select(KalamelaPayments).options(
        joinedload(KalamelaPayments.paid_by).joinedload(CustomUser.clergy_district)
    ).order_by(KalamelaPayments.created_on.desc())
    result = await db.execute(stmt)
    payments = list(result.unique().scalars().all())
    
    return [
        KalamelaPaymentAdminResponse(
            id=p.id,
            paid_by_id=p.paid_by_id,
            paid_by_name=p.paid_by.username if p.paid_by else None,
            district_id=p.paid_by.clergy_district_id if p.paid_by else None,
            district_name=p.paid_by.clergy_district.name if p.paid_by and p.paid_by.clergy_district else None,
            individual_events_count=p.individual_events_count,
            group_events_count=p.group_events_count,
            total_amount_to_pay=p.total_amount_to_pay,
            payment_proof_path=p.payment_proof_path,
            payment_status=p.payment_status,
            created_on=p.created_on,
        )
        for p in payments
    ]


@router.put("/payments/{payment_id}/approve", response_model=dict)
async def approve_payment(
    payment_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Approve payment."""
    await kalamela_service.update_payment_status(db, payment_id, PaymentStatus.PAID)
    return {"message": "Payment approved successfully"}


@router.put("/payments/{payment_id}/decline", response_model=dict)
async def decline_payment(
    payment_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Decline payment and clear proof."""
    stmt = select(KalamelaPayments).where(KalamelaPayments.id == payment_id)
    result = await db.execute(stmt)
    payment = result.scalar_one_or_none()
    
    if not payment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Payment not found"
        )
    
    payment.payment_status = PaymentStatus.DECLINED
    payment.payment_proof_path = None
    
    await db.commit()
    
    return {"message": "Payment declined successfully"}


# Scoring
@router.get("/scores/individual/event/{event_id}/candidates", response_model=List[dict])
async def get_individual_candidates_by_id(
    event_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get candidates for scoring by event ID."""
    stmt = select(IndividualEventParticipation).where(
        IndividualEventParticipation.individual_event_id == event_id
    ).options(
        joinedload(IndividualEventParticipation.individual_event),
        joinedload(IndividualEventParticipation.participant)
        .joinedload(UnitMembers.registered_user)
        .joinedload(CustomUser.unit_name)
        .joinedload(UnitName.district),
    ).order_by(IndividualEventParticipation.chest_number)
    result = await db.execute(stmt)
    participations = list(result.unique().scalars().all())
    
    return [
        {
            "event_participation_id": p.id,
            "chest_number": p.chest_number,
            "participant_name": entry_fields(p)["participant_name"],
            "event_name": p.individual_event.name if p.individual_event else None,
            "event_id": p.individual_event_id,
        }
        for p in participations
    ]


@router.post("/events/individual/candidates", response_model=List[dict])
async def get_individual_candidates(
    event_name: str,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get candidates for scoring by event name."""
    stmt = select(IndividualEventParticipation).join(
        IndividualEvent,
        IndividualEventParticipation.individual_event_id == IndividualEvent.id
    ).where(IndividualEvent.name == event_name).options(
        contains_eager(IndividualEventParticipation.individual_event),
        joinedload(IndividualEventParticipation.participant)
        .joinedload(UnitMembers.registered_user)
        .joinedload(CustomUser.unit_name)
        .joinedload(UnitName.district),
    ).order_by(IndividualEventParticipation.chest_number)
    result = await db.execute(stmt)
    participations = list(result.unique().scalars().all())
    
    return [
        {
            "event_participation_id": p.id,
            "chest_number": p.chest_number,
            "participant_name": entry_fields(p)["participant_name"],
            "event_name": p.individual_event.name,
        }
        for p in participations
    ]


@router.post("/scores/individual", response_model=dict)
async def add_individual_scores(
    data: IndividualScoreBulkCreate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Bulk add individual scores."""
    scores = await kalamela_service.add_individual_scores_bulk(db, data)
    return {"message": f"Added {len(scores)} scores successfully"}


@router.get("/scores/group/event/{event_id}/candidates", response_model=List[dict])
async def get_group_candidates_by_id(
    event_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get team candidates for scoring by event ID."""
    stmt = select(
        GroupEventParticipation.chest_number,
        GroupEvent.name,
        GroupEvent.id
    ).join(
        GroupEvent,
        GroupEventParticipation.group_event_id == GroupEvent.id
    ).where(GroupEvent.id == event_id).distinct()
    result = await db.execute(stmt)
    teams = result.all()
    
    return [
        {
            "chest_number": team[0],
            "event_name": team[1],
            "event_id": team[2],
        }
        for team in teams
    ]


@router.post("/events/group/candidates", response_model=List[dict])
async def get_group_candidates(
    event_name: str,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get team candidates for scoring by event name."""
    stmt = select(
        GroupEventParticipation.chest_number,
        GroupEvent.name
    ).join(
        GroupEvent,
        GroupEventParticipation.group_event_id == GroupEvent.id
    ).where(GroupEvent.name == event_name).distinct()
    result = await db.execute(stmt)
    teams = result.all()
    
    return [
        {
            "chest_number": team[0],
            "event_name": team[1],
        }
        for team in teams
    ]


@router.post("/scores/group", response_model=dict)
async def add_group_scores(
    data: GroupScoreBulkCreate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Bulk add group scores."""
    scores = await kalamela_service.add_group_scores_bulk(db, data)
    return {"message": f"Added {len(scores)} scores successfully"}


@router.get("/scores/individual", response_model=dict)
async def view_individual_scores(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
    refresh: bool = Query(False, description="Force refresh cache"),
):
    """View all individual scores grouped by event (optimized single query with caching)."""
    
    # Check cache first
    cache_key = season_cache_key("individual_scores_all")
    if not refresh:
        cached_data = get_cache(cache_key)
        if cached_data is not None:
            return cached_data
    
    # Single query with all necessary joins - fetch everything at once
    stmt = (
        select(
            IndividualEvent.name.label("event_name"),
            IndividualEventScoreCard.id,
            IndividualEventScoreCard.event_participation_id,
            IndividualEventScoreCard.participant_id,
            IndividualEventScoreCard.awarded_mark,
            IndividualEventScoreCard.grade,
            IndividualEventScoreCard.grade_points,
            IndividualEventScoreCard.rank,
            IndividualEventScoreCard.rank_points,
            IndividualEventScoreCard.total_points,
            IndividualEventScoreCard.added_on,
            IndividualEventParticipation.chest_number,
            IndividualEventParticipation.participant_name.label("snap_name"),
            IndividualEventParticipation.unit_name.label("snap_unit"),
            IndividualEventParticipation.district_name.label("snap_district"),
            UnitMembers.name.label("participant_name"),
            UnitName.name.label("unit_name"),
            ClergyDistrict.name.label("district_name"),
        )
        .select_from(IndividualEventScoreCard)
        .join(
            IndividualEventParticipation,
            IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id
        )
        .join(
            IndividualEvent,
            IndividualEventParticipation.individual_event_id == IndividualEvent.id
        )
        .outerjoin(
            UnitMembers,
            IndividualEventScoreCard.participant_id == UnitMembers.id
        )
        .outerjoin(
            CustomUser,
            UnitMembers.registered_user_id == CustomUser.id
        )
        .outerjoin(
            UnitName,
            CustomUser.unit_name_id == UnitName.id
        )
        .outerjoin(
            ClergyDistrict,
            UnitName.clergy_district_id == ClergyDistrict.id
        )
        .order_by(IndividualEvent.name, IndividualEventScoreCard.total_points.desc())
    )
    
    result = await db.execute(stmt)
    rows = result.all()
    
    # Group results by event name
    results_dict = {}
    for row in rows:
        event_name = row.event_name
        if event_name not in results_dict:
            results_dict[event_name] = []
        
        results_dict[event_name].append({
            "id": row.id,
            "event_name": event_name,
            "event_participation_id": row.event_participation_id,
            "participant_id": row.participant_id,
            "participant_name": choose_label(row.participant_name, row.snap_name),
            "chest_number": row.chest_number,
            "unit_name": choose_label(row.unit_name, row.snap_unit),
            "district_name": choose_label(row.district_name, row.snap_district),
            "awarded_mark": row.awarded_mark,
            "grade": row.grade,
            "grade_points": row.grade_points or 0,
            "rank": row.rank,
            "rank_points": row.rank_points or 0,
            "total_points": row.total_points,
            "added_on": row.added_on.isoformat() if row.added_on else None,
        })
    
    response = {"results_dict": results_dict}
    
    # Cache for 5 minutes
    set_cache(cache_key, response, ttl_seconds=300)
    
    return response


@router.get("/scores/group", response_model=dict)
async def view_group_scores(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
    refresh: bool = Query(False, description="Force refresh cache"),
):
    """View all group scores grouped by event (optimized with caching)."""
    
    # Check cache first
    cache_key = season_cache_key("group_scores_all")
    if not refresh:
        cached_data = get_cache(cache_key)
        if cached_data is not None:
            return cached_data
    
    # Step 1: Get all group scores in one query
    scores_stmt = (
        select(GroupEventScoreCard)
        .order_by(GroupEventScoreCard.event_name, GroupEventScoreCard.total_points.desc())
    )
    scores_result = await db.execute(scores_stmt)
    all_scores = list(scores_result.scalars().all())
    
    if not all_scores:
        response = {"results_dict": {}}
        set_cache(cache_key, response, ttl_seconds=300)
        return response
    
    # Step 2: Get all unique chest numbers from scores
    chest_numbers = list(set(s.chest_number for s in all_scores if s.chest_number))
    
    # Step 3: Single query to get unit/district info for all chest numbers
    if chest_numbers:
        chest_info_stmt = (
            select(
                GroupEventParticipation.chest_number,
                UnitName.name.label("unit_name"),
                ClergyDistrict.name.label("district_name"),
            )
            .select_from(GroupEventParticipation)
            .join(UnitMembers, GroupEventParticipation.participant_id == UnitMembers.id)
            .join(CustomUser, UnitMembers.registered_user_id == CustomUser.id)
            .outerjoin(UnitName, CustomUser.unit_name_id == UnitName.id)
            .outerjoin(ClergyDistrict, UnitName.clergy_district_id == ClergyDistrict.id)
            .where(GroupEventParticipation.chest_number.in_(chest_numbers))
            .distinct(GroupEventParticipation.chest_number)
        )
        chest_result = await db.execute(chest_info_stmt)
        
        # Build lookup dictionary: chest_number -> {unit_name, district_name}
        chest_info_map = {}
        for row in chest_result.all():
            chest_info_map[row.chest_number] = {
                "unit_name": row.unit_name,
                "district_name": row.district_name,
            }
    else:
        chest_info_map = {}
    
    # Step 4: Build results grouped by event name
    results_dict = {}
    for s in all_scores:
        event_name = s.event_name
        if event_name not in results_dict:
            results_dict[event_name] = []
        
        # Get unit/district from lookup (O(1) instead of query)
        info = chest_info_map.get(s.chest_number, {})
        
        results_dict[event_name].append({
            "id": s.id,
            "event_name": s.event_name,
            "chest_number": s.chest_number,
            "unit_name": info.get("unit_name"),
            "district_name": info.get("district_name"),
            "awarded_mark": s.awarded_mark,
            "grade": s.grade,
            "grade_points": getattr(s, 'grade_points', 0),
            "rank": getattr(s, 'rank', None),
            "rank_points": getattr(s, 'rank_points', 0),
            "total_points": s.total_points,
            "added_on": s.added_on.isoformat() if s.added_on else None,
        })
    
    response = {"results_dict": results_dict}
    
    # Cache for 5 minutes
    set_cache(cache_key, response, ttl_seconds=300)
    
    return response


@router.post("/scores/individual/event/{event_id}", response_model=dict)
async def add_individual_scores_for_event(
    event_id: int,
    scores: List[dict],
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Add scores for an individual event with auto-calculation.
    
    Grades and ranks are automatically calculated based on marks.
    - Grade: A (60+) = 5pts, B (50-59) = 3pts, C (40-49) = 1pt
    - Rank: 1st = 5pts, 2nd = 3pts, 3rd = 1pt
    - Total = grade_points + rank_points
    
    Request body:
    [
        {"event_participation_id": 1, "awarded_mark": 85},
        {"event_participation_id": 2, "awarded_mark": 72}
    ]
    """
    score_cards = await kalamela_service.add_individual_scores_for_event(
        db, event_id, scores
    )
    return {
        "message": f"Added {len(score_cards)} scores with auto-calculated grades and ranks",
        "scores": [
            {
                "id": s.id,
                "event_participation_id": s.event_participation_id,
                "awarded_mark": s.awarded_mark,
                "grade": s.grade,
                "grade_points": s.grade_points,
                "rank": s.rank,
                "rank_points": s.rank_points,
                "total_points": s.total_points,
            }
            for s in score_cards
        ]
    }


@router.post("/scores/group/event/{event_name}", response_model=dict)
async def add_group_scores_for_event(
    event_name: str,
    scores: List[dict],
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Add scores for a group event with auto-calculation.
    
    Grades are calculated for display, but only rank points count for championship.
    - Grade: A (60+), B (50-59), C (40-49) - for display
    - Rank: 1st = 5pts, 2nd = 3pts, 3rd = 1pt
    - Total = rank_points only (for group events)
    
    Request body:
    [
        {"chest_number": "G001", "awarded_mark": 85},
        {"chest_number": "G002", "awarded_mark": 72}
    ]
    """
    score_cards = await kalamela_service.add_group_scores_for_event(
        db, event_name, scores
    )
    return {
        "message": f"Added {len(score_cards)} scores with auto-calculated grades and ranks",
        "scores": [
            {
                "id": s.id,
                "event_name": s.event_name,
                "chest_number": s.chest_number,
                "awarded_mark": s.awarded_mark,
                "grade": s.grade,
                "grade_points": s.grade_points,
                "rank": s.rank,
                "rank_points": s.rank_points,
                "total_points": s.total_points,
            }
            for s in score_cards
        ]
    }


@router.post("/scores/recalculate/individual/{event_id}", response_model=dict)
async def recalculate_individual_event_ranks(
    event_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Recalculate ranks and points for an individual event after score updates."""
    count = await kalamela_service.recalculate_event_ranks(db, event_id=event_id, is_group=False)
    return {"message": f"Recalculated ranks for {count} scores"}


@router.post("/scores/recalculate/group/{event_name}", response_model=dict)
async def recalculate_group_event_ranks(
    event_name: str,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Recalculate ranks and points for a group event after score updates."""
    count = await kalamela_service.recalculate_event_ranks(db, event_name=event_name, is_group=True)
    return {"message": f"Recalculated ranks for {count} scores"}


@router.post("/scores/individual/update", response_model=dict)
async def update_individual_scores(
    data: IndividualScoreBulkUpdate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Bulk update individual scores."""
    scores = await kalamela_service.update_individual_scores_bulk(db, data)
    return {"message": f"Updated {len(scores)} scores successfully"}


@router.post("/scores/group/update", response_model=dict)
async def update_group_scores(
    data: GroupScoreBulkUpdate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Bulk update group scores."""
    scores = await kalamela_service.update_group_scores_bulk(db, data)
    return {"message": f"Updated {len(scores)} scores successfully"}


@router.post("/scores/individual/event", response_model=dict)
async def get_scores_for_event(
    event_name: str,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get all scores for a specific individual event for editing."""
    stmt = select(IndividualEventScoreCard).join(
        IndividualEventParticipation,
        IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id
    ).join(
        IndividualEvent,
        IndividualEventParticipation.individual_event_id == IndividualEvent.id
    ).where(IndividualEvent.name == event_name).options(
        joinedload(IndividualEventScoreCard.participation),
        joinedload(IndividualEventScoreCard.participant).joinedload(
            UnitMembers.registered_user
        ).joinedload(CustomUser.unit_name).joinedload(UnitName.district)
    ).order_by(IndividualEventScoreCard.total_points.desc())
    result = await db.execute(stmt)
    scores = list(result.unique().scalars().all())
    
    return {
        "event_name": event_name,
        "event_scores": [
            {
                "id": s.id,
                "event_participation_id": s.event_participation_id,
                "participant_id": s.participant_id,
                "participant_name": choose_label(
                    s.participant.name if s.participant else None,
                    s.participation.participant_name if s.participation else None,
                ),
                "chest_number": s.participation.chest_number if s.participation else None,
                "unit_name": s.participant.registered_user.unit_name.name if s.participant and s.participant.registered_user and s.participant.registered_user.unit_name else None,
                "district_name": s.participant.registered_user.unit_name.district.name if s.participant and s.participant.registered_user and s.participant.registered_user.unit_name and s.participant.registered_user.unit_name.district else None,
                "awarded_mark": s.awarded_mark,
                "grade": s.grade,
                "total_points": s.total_points,
                "added_on": s.added_on.isoformat() if s.added_on else None,
            }
            for s in scores
        ],
    }


@router.post("/scores/group/event", response_model=dict)
async def get_group_scores_for_event(
    event_name: str,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get all scores for a specific group event for editing."""
    stmt = select(GroupEventScoreCard).where(
        GroupEventScoreCard.event_name == event_name
    ).order_by(GroupEventScoreCard.total_points.desc())
    result = await db.execute(stmt)
    scores = list(result.scalars().all())
    
    # Get unit and district info for each score
    event_scores = []
    for s in scores:
        # Query for participation to get unit/district info
        part_stmt = select(GroupEventParticipation).where(
            GroupEventParticipation.chest_number == s.chest_number
        ).options(
            selectinload(GroupEventParticipation.participant).selectinload(
                UnitMembers.registered_user
            ).selectinload(CustomUser.unit_name).selectinload(UnitName.district)
        ).limit(1)
        part_result = await db.execute(part_stmt)
        participation = part_result.scalar_one_or_none()
        
        unit_name = None
        district_name = None
        if participation and participation.participant:
            if participation.participant.registered_user and participation.participant.registered_user.unit_name:
                unit_name = participation.participant.registered_user.unit_name.name
                if participation.participant.registered_user.unit_name.district:
                    district_name = participation.participant.registered_user.unit_name.district.name
        
        event_scores.append({
            "id": s.id,
            "event_name": s.event_name,
            "chest_number": s.chest_number,
            "unit_name": unit_name,
            "district_name": district_name,
            "awarded_mark": s.awarded_mark,
            "grade": s.grade,
            "total_points": s.total_points,
            "added_on": s.added_on.isoformat() if s.added_on else None,
        })
    
    return {
        "event_name": event_name,
        "event_scores": event_scores,
    }


# Appeals
@router.get("/appeals", response_model=List[dict])
async def list_all_appeals(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """List all appeals with payment status."""
    stmt = select(AppealPayments).options(
        selectinload(AppealPayments.appeal).selectinload(Appeal.added_by)
    ).order_by(AppealPayments.created_on)
    result = await db.execute(stmt)
    appeal_payments = list(result.scalars().all())
    
    return [
        {
            "id": ap.id,
            "appeal_id": ap.appeal_id,
            "participant_name": appellant_label(ap.appeal) if ap.appeal else None,
            "event_name": ap.appeal.event_name if ap.appeal else None,
            "chest_number": ap.appeal.chest_number if ap.appeal else None,
            "statement": ap.appeal.statement if ap.appeal else None,
            "reply": ap.appeal.reply if ap.appeal else None,
            "appeal_status": ap.appeal.status.value if ap.appeal else None,
            "total_amount": ap.total_amount_to_pay,
            "payment_status": ap.payment_status,
            "created_on": ap.created_on,
        }
        for ap in appeal_payments
    ]


@router.post("/appeals/{appeal_id}/reply", response_model=dict)
async def reply_to_appeal(
    appeal_id: int,
    data: AppealReply,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Reply to appeal and approve it."""
    appeal = await kalamela_service.reply_to_appeal(db, appeal_id, data.reply)
    return {"message": "Appeal replied and approved successfully"}


# Results
@router.get("/results/unit-wise", response_model=dict)
async def get_unit_wise_results(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
    refresh: bool = Query(False, description="Force refresh cache"),
):
    """Get all results grouped by unit (optimized single query with caching)."""
    
    # Check cache first
    cache_key = season_cache_key("unit_wise_results")
    if not refresh:
        cached_data = get_cache(cache_key)
        if cached_data is not None:
            return cached_data
    
    # Single query with all joins - fetch everything at once
    stmt = (
        select(
            UnitName.name.label("unit_name"),
            IndividualEventParticipation.unit_name.label("snap_unit"),
            IndividualEventScoreCard.id,
            IndividualEventScoreCard.participant_id,
            IndividualEventScoreCard.awarded_mark,
            IndividualEventScoreCard.grade,
            IndividualEventScoreCard.total_points,
        )
        .select_from(IndividualEventScoreCard)
        .join(
            IndividualEventParticipation,
            IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id,
        )
        .outerjoin(UnitMembers, IndividualEventScoreCard.participant_id == UnitMembers.id)
        .outerjoin(CustomUser, UnitMembers.registered_user_id == CustomUser.id)
        .outerjoin(UnitName, CustomUser.unit_name_id == UnitName.id)
        .order_by(IndividualEventScoreCard.total_points.desc())
    )
    
    result = await db.execute(stmt)
    rows = result.all()
    
    # Group results by unit name
    results_dict = {}
    for row in rows:
        unit_name = choose_label(row.unit_name, row.snap_unit) or "Unknown"
        if unit_name not in results_dict:
            results_dict[unit_name] = [{"unit_results": []}]
        
        results_dict[unit_name][0]["unit_results"].append({
            "id": row.id,
            "participant_id": row.participant_id,
            "awarded_mark": row.awarded_mark,
            "grade": row.grade,
            "total_points": row.total_points,
        })
    
    response = {"results_dict": results_dict}
    
    # Cache for 5 minutes
    set_cache(cache_key, response, ttl_seconds=300)
    
    return response


@router.get("/results/district-wise", response_model=dict)
async def get_district_wise_results(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
    refresh: bool = Query(False, description="Force refresh cache"),
):
    """Get results per district with aggregated points — single query."""
    from app.common.cache import get_cache, set_cache
    cache_key = season_cache_key("district_wise_results")
    if not refresh:
        cached = get_cache(cache_key)
        if cached is not None:
            return cached

    stmt = (
        select(
            ClergyDistrict.name.label("district_name"),
            IndividualEventParticipation.district_name.label("snap_district"),
            IndividualEventScoreCard.id.label("score_id"),
            IndividualEventScoreCard.participant_id,
            IndividualEventScoreCard.awarded_mark,
            IndividualEventScoreCard.grade,
            IndividualEventScoreCard.total_points,
        )
        .select_from(IndividualEventScoreCard)
        .join(
            IndividualEventParticipation,
            IndividualEventScoreCard.event_participation_id == IndividualEventParticipation.id,
        )
        .outerjoin(UnitMembers, IndividualEventScoreCard.participant_id == UnitMembers.id)
        .outerjoin(CustomUser, UnitMembers.registered_user_id == CustomUser.id)
        .outerjoin(UnitName, CustomUser.unit_name_id == UnitName.id)
        .outerjoin(ClergyDistrict, UnitName.clergy_district_id == ClergyDistrict.id)
        .order_by(IndividualEventScoreCard.total_points.desc())
    )
    rows = (await db.execute(stmt)).all()

    results_dict: dict = {}
    district_scores: dict = {}
    district_totals: dict[str, int] = {}

    for row in rows:
        d = choose_label(row.district_name, row.snap_district) or "Unknown"
        if d not in district_scores:
            district_scores[d] = []
            district_totals[d] = 0
        district_scores[d].append({
            "id": row.score_id,
            "participant_id": row.participant_id,
            "awarded_mark": row.awarded_mark,
            "grade": row.grade,
            "total_points": row.total_points,
        })
        district_totals[d] = (district_totals[d] or 0) + (row.total_points or 0)

    for d, scores in district_scores.items():
        results_dict[d] = [{
            "district_results": scores,
            "total_points": district_totals[d],
        }]

    response = {"results_dict": results_dict}
    set_cache(cache_key, response, ttl_seconds=300)
    return response


# Excel Exports
@router.post("/export/events")
async def export_events_data(
    filters: EventFilterSchema,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Export call sheet with full formatting."""
    from app.common.exporter import export_kalamela_call_sheet
    
    individual_participations = await kalamela_service.view_all_individual_participants(
        db, filters.district_id
    )
    group_participations = await kalamela_service.view_all_group_participants(
        db, filters.district_id
    )
    
    # Get district name
    district_name = "All Districts"
    if filters.district_id:
        stmt = select(ClergyDistrict).where(ClergyDistrict.id == filters.district_id)
        result = await db.execute(stmt)
        district = result.scalar_one_or_none()
        if district:
            district_name = district.name
    
    excel_file = export_kalamela_call_sheet(
        individual_participations,
        group_participations,
        district_name,
    )
    
    return StreamingResponse(
        excel_file,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=kalamela_call_sheet_{district_name}_{current_season().year - 1}-{current_season().year}.xlsx"}
    )


@router.post("/export/chest-numbers")
async def export_chest_numbers(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Export all individual chest numbers."""
    from app.common.exporter import export_kalamela_chest_numbers
    
    individual_participations = await kalamela_service.view_all_individual_participants(db)
    
    excel_file = export_kalamela_chest_numbers(
        individual_participations,
        "All Districts",
    )
    
    return StreamingResponse(
        excel_file,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=kalamela_chest_numbers_{current_season().year - 1}-{current_season().year}.xlsx"}
    )


@router.post("/export/results")
async def export_results(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Export all results for all events."""
    from app.common.exporter import export_kalamela_results
    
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
            .joinedload(CustomUser.unit_name),
        )
        .order_by(IndividualEventScoreCard.total_points.desc())
    )
    scores_by_event = {}
    for score in (await db.execute(score_stmt)).unique().scalars().all():
        scores_by_event.setdefault(score.participation.individual_event_id, []).append(score)

    individual_results = {}
    for event in individual_events:
        all_scores = scores_by_event.get(event.id, [])
        
        if all_scores:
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
                    "total_points": score.total_points,
                }
                for idx, score in enumerate(all_scores)
            ]
    
    # Get ALL group scores directly (not filtered by GroupEvent table)
    stmt = select(GroupEventScoreCard).order_by(
        GroupEventScoreCard.event_name,
        GroupEventScoreCard.total_points.desc()
    )
    result = await db.execute(stmt)
    all_group_scores = list(result.scalars().all())
    
    # Group by event_name from the score card itself
    group_results = {}
    for score in all_group_scores:
        event_name = score.event_name
        if event_name not in group_results:
            group_results[event_name] = []
        
        group_results[event_name].append({
            "position": len(group_results[event_name]) + 1,
            "chest_number": score.chest_number,
            "total_points": score.total_points,
        })
    
    excel_file = export_kalamela_results(individual_results, group_results)
    
    return StreamingResponse(
        excel_file,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=kalamela_results_{current_season().year - 1}-{current_season().year}.xlsx"}
    )


# =============================================================================
# Event Schedule Management
# =============================================================================

@router.post("/schedules", response_model=EventScheduleResponse, status_code=status.HTTP_201_CREATED)
async def create_schedule(
    data: EventScheduleCreate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Create a new event schedule."""
    # Validate event exists
    event_exists = await kalamela_service.validate_event_exists(db, data.event_id, data.event_type)
    if not event_exists:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{data.event_type.value.capitalize()} event with ID {data.event_id} not found"
        )
    
    # Check for schedule conflicts
    has_conflict = await kalamela_service.check_schedule_conflict(
        db, data.stage_name, data.start_time, data.end_time
    )
    if has_conflict:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Schedule conflict: Another event is already scheduled at {data.stage_name} during this time"
        )
    
    # Get event name for response
    event_name = await kalamela_service.get_event_name(db, data.event_id, data.event_type)
    
    # Create schedule
    schedule = EventSchedule(
        event_id=data.event_id,
        event_type=data.event_type,
        stage_name=data.stage_name,
        start_time=data.start_time,
        end_time=data.end_time,
        status=data.status,
        created_by_id=current_user.id,
    )
    db.add(schedule)
    await db.commit()
    await db.refresh(schedule)
    
    return EventScheduleResponse(
        id=schedule.id,
        event_id=schedule.event_id,
        event_type=schedule.event_type,
        stage_name=schedule.stage_name,
        start_time=schedule.start_time,
        end_time=schedule.end_time,
        status=schedule.status,
        created_on=schedule.created_on,
        updated_on=schedule.updated_on,
        created_by_id=schedule.created_by_id,
        event_name=event_name,
    )


@router.get("/schedules", response_model=List[EventScheduleResponse])
async def list_schedules(
    event_id: Optional[int] = None,
    event_type: Optional[EventType] = None,
    stage_name: Optional[str] = None,
    status: Optional[ScheduleStatus] = None,
    filter_date: Optional[date] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    List all event schedules with optional filters.
    
    Query Parameters:
    - event_id: Filter by event ID
    - event_type: Filter by event type (individual/group)
    - stage_name: Filter by stage name
    - status: Filter by schedule status
    - filter_date: Filter by specific date (YYYY-MM-DD)
    - start_date: Filter schedules starting from this date
    - end_date: Filter schedules ending before this date
    """
    stmt = select(EventSchedule)
    
    if event_id is not None:
        stmt = stmt.where(EventSchedule.event_id == event_id)
    
    if event_type is not None:
        stmt = stmt.where(EventSchedule.event_type == event_type)
    
    if stage_name is not None:
        stmt = stmt.where(EventSchedule.stage_name.ilike(f"%{stage_name}%"))
    
    if status is not None:
        stmt = stmt.where(EventSchedule.status == status)
    
    if filter_date is not None:
        # Filter schedules that occur on this date
        stmt = stmt.where(
            and_(
                func.date(EventSchedule.start_time) <= filter_date,
                func.date(EventSchedule.end_time) >= filter_date
            )
        )
    
    if start_date is not None:
        stmt = stmt.where(func.date(EventSchedule.start_time) >= start_date)
    
    if end_date is not None:
        stmt = stmt.where(func.date(EventSchedule.end_time) <= end_date)
    
    stmt = stmt.order_by(EventSchedule.start_time)
    result = await db.execute(stmt)
    schedules = list(result.scalars().all())

    ind_ids = {s.event_id for s in schedules if s.event_type == EventType.INDIVIDUAL}
    grp_ids = {s.event_id for s in schedules if s.event_type != EventType.INDIVIDUAL}
    ind_names = dict(
        (await db.execute(
            select(IndividualEvent.id, IndividualEvent.name).where(IndividualEvent.id.in_(ind_ids))
        )).all()
    ) if ind_ids else {}
    grp_names = dict(
        (await db.execute(
            select(GroupEvent.id, GroupEvent.name).where(GroupEvent.id.in_(grp_ids))
        )).all()
    ) if grp_ids else {}
    
    # Enrich with event names
    responses = []
    for schedule in schedules:
        event_name = (
            ind_names.get(schedule.event_id)
            if schedule.event_type == EventType.INDIVIDUAL
            else grp_names.get(schedule.event_id)
        )
        responses.append(
            EventScheduleResponse(
                id=schedule.id,
                event_id=schedule.event_id,
                event_type=schedule.event_type,
                stage_name=schedule.stage_name,
                start_time=schedule.start_time,
                end_time=schedule.end_time,
                status=schedule.status,
                created_on=schedule.created_on,
                updated_on=schedule.updated_on,
                created_by_id=schedule.created_by_id,
                event_name=event_name,
            )
        )
    
    return responses


@router.get("/schedules/{schedule_id}", response_model=EventScheduleResponse)
async def get_schedule(
    schedule_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get a specific schedule by ID."""
    stmt = select(EventSchedule).where(EventSchedule.id == schedule_id)
    result = await db.execute(stmt)
    schedule = result.scalar_one_or_none()
    
    if not schedule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Schedule not found"
        )
    
    event_name = await kalamela_service.get_event_name(db, schedule.event_id, schedule.event_type)
    
    return EventScheduleResponse(
        id=schedule.id,
        event_id=schedule.event_id,
        event_type=schedule.event_type,
        stage_name=schedule.stage_name,
        start_time=schedule.start_time,
        end_time=schedule.end_time,
        status=schedule.status,
        created_on=schedule.created_on,
        updated_on=schedule.updated_on,
        created_by_id=schedule.created_by_id,
        event_name=event_name,
    )


@router.put("/schedules/{schedule_id}", response_model=EventScheduleResponse)
async def update_schedule(
    schedule_id: int,
    data: EventScheduleUpdate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Update an event schedule."""
    stmt = select(EventSchedule).where(EventSchedule.id == schedule_id)
    result = await db.execute(stmt)
    schedule = result.scalar_one_or_none()
    
    if not schedule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Schedule not found"
        )
    
    # Validate event exists if event_id or event_type is being updated
    if data.event_id is not None or data.event_type is not None:
        event_id = data.event_id if data.event_id is not None else schedule.event_id
        event_type = data.event_type if data.event_type is not None else schedule.event_type
        
        event_exists = await kalamela_service.validate_event_exists(db, event_id, event_type)
        if not event_exists:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{event_type.value.capitalize()} event with ID {event_id} not found"
            )
    
    # Check for conflicts if stage/time is being updated
    stage_name = data.stage_name if data.stage_name is not None else schedule.stage_name
    start_time = data.start_time if data.start_time is not None else schedule.start_time
    end_time = data.end_time if data.end_time is not None else schedule.end_time
    
    if data.stage_name is not None or data.start_time is not None or data.end_time is not None:
        has_conflict = await kalamela_service.check_schedule_conflict(
            db, stage_name, start_time, end_time, exclude_schedule_id=schedule_id
        )
        if has_conflict:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Schedule conflict: Another event is already scheduled at {stage_name} during this time"
            )
    
    # Update fields
    if data.event_id is not None:
        schedule.event_id = data.event_id
    if data.event_type is not None:
        schedule.event_type = data.event_type
    if data.stage_name is not None:
        schedule.stage_name = data.stage_name
    if data.start_time is not None:
        schedule.start_time = data.start_time
    if data.end_time is not None:
        schedule.end_time = data.end_time
    if data.status is not None:
        schedule.status = data.status
    
    await db.commit()
    await db.refresh(schedule)
    
    event_name = await kalamela_service.get_event_name(db, schedule.event_id, schedule.event_type)
    
    return EventScheduleResponse(
        id=schedule.id,
        event_id=schedule.event_id,
        event_type=schedule.event_type,
        stage_name=schedule.stage_name,
        start_time=schedule.start_time,
        end_time=schedule.end_time,
        status=schedule.status,
        created_on=schedule.created_on,
        updated_on=schedule.updated_on,
        created_by_id=schedule.created_by_id,
        event_name=event_name,
    )


@router.delete("/schedules/{schedule_id}", response_model=dict)
async def delete_schedule(
    schedule_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Delete an event schedule."""
    stmt = select(EventSchedule).where(EventSchedule.id == schedule_id)
    result = await db.execute(stmt)
    schedule = result.scalar_one_or_none()
    
    if not schedule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Schedule not found"
        )
    
    await db.delete(schedule)
    await db.commit()
    
    return {"message": "Schedule deleted successfully"}


@router.get("/events/{event_type}/{event_id}/schedules", response_model=List[EventScheduleResponse])
async def get_event_schedules(
    event_type: EventType,
    event_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get all schedules for a specific event."""
    # Validate event exists
    event_exists = await kalamela_service.validate_event_exists(db, event_id, event_type)
    if not event_exists:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{event_type.value.capitalize()} event with ID {event_id} not found"
        )
    
    stmt = select(EventSchedule).where(
        and_(
            EventSchedule.event_id == event_id,
            EventSchedule.event_type == event_type
        )
    ).order_by(EventSchedule.start_time)
    
    result = await db.execute(stmt)
    schedules = list(result.scalars().all())
    
    event_name = await kalamela_service.get_event_name(db, event_id, event_type)
    
    return [
        EventScheduleResponse(
            id=s.id,
            event_id=s.event_id,
            event_type=s.event_type,
            stage_name=s.stage_name,
            start_time=s.start_time,
            end_time=s.end_time,
            status=s.status,
            created_on=s.created_on,
            updated_on=s.updated_on,
            created_by_id=s.created_by_id,
            event_name=event_name,
        )
        for s in schedules
    ]


@router.get("/events/with-schedules", response_model=dict)
async def get_events_with_schedules(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get all events (individual and group) with their schedules."""
    # Get all individual events
    stmt_ind = select(IndividualEvent).options(
        joinedload(IndividualEvent.event_category),
        joinedload(IndividualEvent.registration_fee)
    ).order_by(IndividualEvent.name)
    result_ind = await db.execute(stmt_ind)
    individual_events = list(result_ind.unique().scalars().all())
    
    # Get all group events
    stmt_grp = select(GroupEvent).options(
        joinedload(GroupEvent.registration_fee),
        joinedload(GroupEvent.event_category)
    ).order_by(GroupEvent.name)
    result_grp = await db.execute(stmt_grp)
    group_events = list(result_grp.unique().scalars().all())
    
    # Get all schedules
    stmt_schedules = select(EventSchedule).order_by(EventSchedule.start_time)
    result_schedules = await db.execute(stmt_schedules)
    all_schedules = list(result_schedules.scalars().all())
    
    # Group schedules by event
    ind_names = {event.id: event.name for event in individual_events}
    grp_names = {event.id: event.name for event in group_events}
    schedules_by_event = {}
    for schedule in all_schedules:
        key = (schedule.event_id, schedule.event_type)
        if key not in schedules_by_event:
            schedules_by_event[key] = []
        event_name = (
            ind_names.get(schedule.event_id)
            if schedule.event_type == EventType.INDIVIDUAL
            else grp_names.get(schedule.event_id)
        )
        schedules_by_event[key].append(
            EventScheduleResponse(
                id=schedule.id,
                event_id=schedule.event_id,
                event_type=schedule.event_type,
                stage_name=schedule.stage_name,
                start_time=schedule.start_time,
                end_time=schedule.end_time,
                status=schedule.status,
                created_on=schedule.created_on,
                updated_on=schedule.updated_on,
                created_by_id=schedule.created_by_id,
                event_name=event_name,
            )
        )
    
    # Build response with events and their schedules
    individual_events_list = []
    for event in individual_events:
        schedules = schedules_by_event.get((event.id, EventType.INDIVIDUAL), [])
        individual_events_list.append({
            "id": event.id,
            "name": event.name,
            "category_id": event.category_id,
            "category_name": event.event_category.name if event.event_category else None,
            "registration_fee_id": event.registration_fee_id,
            "registration_fee_amount": event.registration_fee.amount if event.registration_fee else None,
            "description": event.description,
            "is_mandatory": event.is_mandatory,
            "is_active": event.is_active,
            "gender_restriction": event.gender_restriction.value if event.gender_restriction else None,
            "seniority_restriction": event.seniority_restriction.value if event.seniority_restriction else None,
            "schedules": [s.model_dump() for s in schedules],
        })
    
    group_events_list = []
    for event in group_events:
        schedules = schedules_by_event.get((event.id, EventType.GROUP), [])
        group_events_list.append({
            "id": event.id,
            "name": event.name,
            "description": event.description,
            "category_id": event.category_id,
            "category_name": event.event_category.name if event.event_category else None,
            "registration_fee_id": event.registration_fee_id,
            "registration_fee_amount": event.registration_fee.amount if event.registration_fee else None,
            "min_allowed_limit": event.min_allowed_limit,
            "max_allowed_limit": event.max_allowed_limit,
            "per_unit_allowed_limit": event.per_unit_allowed_limit,
            "is_mandatory": event.is_mandatory,
            "is_active": event.is_active,
            "gender_restriction": event.gender_restriction.value if event.gender_restriction else None,
            "seniority_restriction": event.seniority_restriction.value if event.seniority_restriction else None,
            "schedules": [s.model_dump() for s in schedules],
        })
    
    return {
        "individual_events": individual_events_list,
        "group_events": group_events_list,
    }


# =============================================================================
# Kalamela Rules Management
# =============================================================================

@router.get("/rules", response_model=List[KalamelaRuleResponse])
async def list_rules(
    category: Optional[str] = None,
    active_only: bool = True,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    List all Kalamela rules.
    
    Query Parameters:
    - category: Filter by rule category (age_restriction, participation_limit, fee)
    - active_only: If True, only return active rules (default: True)
    """
    stmt = select(KalamelaRules)
    
    if active_only:
        stmt = stmt.where(KalamelaRules.is_active == True)
    
    if category:
        from app.kalamela.models import RuleCategory
        try:
            rule_cat = RuleCategory(category)
            stmt = stmt.where(KalamelaRules.rule_category == rule_cat)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid category. Must be one of: age_restriction, participation_limit, fee"
            )
    
    stmt = stmt.order_by(KalamelaRules.rule_category, KalamelaRules.rule_key)
    result = await db.execute(stmt)
    return list(result.scalars().all())


@router.get("/rules/grouped", response_model=dict)
async def get_rules_grouped(
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Get all active rules grouped by category for easier frontend consumption.
    
    Returns:
    {
        "age_restrictions": {
            "senior_dob_start": "1991-01-11",
            "senior_dob_end": "2005-01-10",
            ...
        },
        "participation_limits": {
            "max_individual_events_per_person": "5",
            ...
        },
        "fees": {
            "individual_event_fee": "50",
            ...
        }
    }
    """
    stmt = select(KalamelaRules).where(KalamelaRules.is_active == True)
    result = await db.execute(stmt)
    rules = list(result.scalars().all())
    
    grouped = {
        "age_restrictions": {},
        "participation_limits": {},
        "fees": {},
    }
    
    for rule in rules:
        if rule.rule_category.value == "age_restriction":
            grouped["age_restrictions"][rule.rule_key] = rule.rule_value
        elif rule.rule_category.value == "participation_limit":
            grouped["participation_limits"][rule.rule_key] = rule.rule_value
        elif rule.rule_category.value == "fee":
            grouped["fees"][rule.rule_key] = rule.rule_value
    
    return grouped


@router.get("/rules/{rule_id}", response_model=KalamelaRuleResponse)
async def get_rule(
    rule_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Get a single rule by ID."""
    stmt = select(KalamelaRules).where(KalamelaRules.id == rule_id)
    result = await db.execute(stmt)
    rule = result.scalar_one_or_none()
    
    if not rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Rule not found"
        )
    
    return rule


@router.put("/rules/{rule_id}", response_model=KalamelaRuleResponse)
async def update_rule(
    rule_id: int,
    data: KalamelaRuleUpdate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Update a Kalamela rule.
    
    Note: rule_key and rule_category cannot be changed to maintain data integrity.
    Only rule_value, display_name, description, and is_active can be updated.
    """
    stmt = select(KalamelaRules).where(KalamelaRules.id == rule_id)
    result = await db.execute(stmt)
    rule = result.scalar_one_or_none()
    
    if not rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Rule not found"
        )
    
    # Update fields
    if data.rule_value is not None:
        rule.rule_value = data.rule_value
    if data.display_name is not None:
        rule.display_name = data.display_name
    if data.description is not None:
        rule.description = data.description
    if data.is_active is not None:
        rule.is_active = data.is_active
    
    rule.updated_by_id = current_user.id
    
    await db.commit()
    kalamela_service.invalidate_rules_cache()
    await db.refresh(rule)
    
    return rule


@router.post("/rules", response_model=KalamelaRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_rule(
    data: KalamelaRuleCreate,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Create a new Kalamela rule.
    
    Note: This is typically not needed as rules are seeded during migration.
    Use this only if you need to add new rules dynamically.
    """
    from app.kalamela.models import RuleCategory
    
    # Check if rule_key already exists
    stmt = select(KalamelaRules).where(KalamelaRules.rule_key == data.rule_key)
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Rule with this key already exists"
        )
    
    rule = KalamelaRules(
        rule_key=data.rule_key,
        rule_category=RuleCategory(data.rule_category.value),
        rule_value=data.rule_value,
        display_name=data.display_name,
        description=data.description,
        is_active=data.is_active,
        updated_by_id=current_user.id,
    )
    
    db.add(rule)
    await db.commit()
    kalamela_service.invalidate_rules_cache()
    await db.refresh(rule)
    
    return rule


@router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule(
    rule_id: int,
    current_user: CustomUser = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Delete a Kalamela rule.
    
    Warning: This permanently removes the rule. Consider deactivating instead.
    """
    stmt = select(KalamelaRules).where(KalamelaRules.id == rule_id)
    result = await db.execute(stmt)
    rule = result.scalar_one_or_none()
    
    if not rule:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Rule not found"
        )
    
    await db.delete(rule)
    await db.commit()
    kalamela_service.invalidate_rules_cache()
    
    return Response(status_code=status.HTTP_204_NO_CONTENT)
