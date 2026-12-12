"""Pydantic schemas for Kalamela module."""

from datetime import date, datetime
from enum import Enum
from typing import List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class SeniorityCategory(str, Enum):
    """Seniority category for events."""
    NA = "NA"
    JUNIOR = "Junior"
    SENIOR = "Senior"


class PaymentStatus(str, Enum):
    """Payment status enum."""
    PENDING = "Pending"
    PAID = "Paid"
    DECLINED = "Declined"


class AppealStatus(str, Enum):
    """Appeal status enum."""
    PENDING = "Pending"
    APPROVED = "Approved"
    REJECTED = "Rejected"


class EventType(str, Enum):
    """Event type enum for registration fees."""
    INDIVIDUAL = "individual"
    GROUP = "group"


class GenderRestriction(str, Enum):
    """Gender restriction for events."""
    MALE = "Male"
    FEMALE = "Female"


class PaymentQrCodeResponse(BaseModel):
    """Response schema for reusable payment QR codes."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    label: str
    qr_code_url: str
    is_active: bool
    created_on: datetime
    updated_on: datetime


# Registration Fee Schemas
class RegistrationFeeCreate(BaseModel):
    """Create schema for registration fee."""
    name: str = Field(..., min_length=1, max_length=255)
    event_type: EventType = Field(..., description="Type of event: 'individual' or 'group'")
    amount: int = Field(..., ge=0, description="Registration fee amount")
    qr_code_id: Optional[int] = Field(
        None,
        gt=0,
        description="Foreign key to payment_qr_code table",
    )


class RegistrationFeeUpdate(BaseModel):
    """Update schema for registration fee."""
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    event_type: Optional[EventType] = Field(None, description="Type of event: 'individual' or 'group'")
    amount: Optional[int] = Field(None, ge=0, description="Registration fee amount")
    qr_code_id: Optional[int] = Field(
        None,
        gt=0,
        description="Foreign key to payment_qr_code table",
    )


class RegistrationFeeResponse(BaseModel):
    """Response schema for registration fee."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    name: str
    event_type: EventType
    amount: int
    created_by_id: Optional[int]
    updated_by_id: Optional[int]
    created_on: datetime
    updated_on: datetime
    qr_code_id: Optional[int] = None
    qr_code_url: Optional[str] = None


# Event Category Schemas
class EventCategoryCreate(BaseModel):
    """Create schema for event category."""
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = Field(None, max_length=1000)


class EventCategoryUpdate(BaseModel):
    """Update schema for event category."""
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = Field(None, max_length=1000)


class EventCategoryResponse(BaseModel):
    """Response schema for event category."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    name: str
    description: Optional[str]
    created_on: datetime
    updated_on: datetime


# Event Schemas
class IndividualEventCreate(BaseModel):
    """Create schema for individual events."""
    name: str = Field(..., min_length=1, max_length=255)
    category_id: Optional[int] = Field(None, gt=0, description="Foreign key to event_category table")
    registration_fee_id: Optional[int] = Field(None, gt=0, description="Foreign key to registration_fee table")
    description: Optional[str] = Field(None, max_length=1000)
    is_mandatory: bool = Field(default=False, description="Whether this event is mandatory")
    is_active: bool = Field(default=True, description="Whether this event is active and visible to officials")
    gender_restriction: Optional[GenderRestriction] = Field(None, description="Gender restriction: Male, Female, or null for any")
    seniority_restriction: Optional[SeniorityCategory] = Field(None, description="Seniority restriction: Junior, Senior, or null for any")


class IndividualEventUpdate(BaseModel):
    """Update schema for individual events."""
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    category_id: Optional[int] = Field(None, gt=0, description="Foreign key to event_category table")
    registration_fee_id: Optional[int] = Field(None, gt=0, description="Foreign key to registration_fee table")
    description: Optional[str] = Field(None, max_length=1000)
    is_mandatory: Optional[bool] = Field(None, description="Whether this event is mandatory")
    is_active: Optional[bool] = Field(None, description="Whether this event is active and visible to officials")
    gender_restriction: Optional[GenderRestriction] = Field(None, description="Gender restriction: Male, Female, or null for any")
    seniority_restriction: Optional[SeniorityCategory] = Field(None, description="Seniority restriction: Junior, Senior, or null for any")


class IndividualEventResponse(BaseModel):
    """Response schema for individual events."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    name: str
    category_id: Optional[int]
    category_name: Optional[str] = None
    registration_fee_id: Optional[int]
    registration_fee_amount: Optional[int] = None
    description: Optional[str]
    is_mandatory: bool
    is_active: bool
    gender_restriction: Optional[GenderRestriction] = None
    seniority_restriction: Optional[str] = None
    created_on: datetime


class GroupEventCreate(BaseModel):
    """Create schema for group events."""
    name: str = Field(..., min_length=1, max_length=255)
    category_id: Optional[int] = Field(None, gt=0, description="Foreign key to event_category table")
    description: Optional[str] = Field(None, max_length=1000)
    registration_fee_id: Optional[int] = Field(None, gt=0, description="Foreign key to registration_fee table")
    is_mandatory: bool = Field(default=False, description="Whether this event is mandatory")
    is_active: bool = Field(default=True, description="Whether this event is active and visible to officials")
    gender_restriction: Optional[GenderRestriction] = Field(None, description="Gender restriction: Male, Female, or null for any")
    seniority_restriction: Optional[SeniorityCategory] = Field(None, description="Seniority restriction: Junior, Senior, or null for any")
    max_allowed_limit: int = Field(default=2, ge=1)
    min_allowed_limit: int = Field(default=1, ge=1)
    per_unit_allowed_limit: int = Field(default=1, ge=1)


class GroupEventUpdate(BaseModel):
    """Update schema for group events."""
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    category_id: Optional[int] = Field(None, gt=0, description="Foreign key to event_category table")
    description: Optional[str] = Field(None, max_length=1000)
    registration_fee_id: Optional[int] = Field(None, gt=0, description="Foreign key to registration_fee table")
    is_mandatory: Optional[bool] = Field(None, description="Whether this event is mandatory")
    is_active: Optional[bool] = Field(None, description="Whether this event is active and visible to officials")
    gender_restriction: Optional[GenderRestriction] = Field(None, description="Gender restriction: Male, Female, or null for any")
    seniority_restriction: Optional[SeniorityCategory] = Field(None, description="Seniority restriction: Junior, Senior, or null for any")
    max_allowed_limit: Optional[int] = Field(None, ge=1)
    min_allowed_limit: Optional[int] = Field(None, ge=1)
    per_unit_allowed_limit: Optional[int] = Field(None, ge=1)


class GroupEventResponse(BaseModel):
    """Response schema for group events."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    name: str
    category_id: Optional[int] = None
    category_name: Optional[str] = None
    description: Optional[str]
    registration_fee_id: Optional[int]
    registration_fee_amount: Optional[int] = None
    is_mandatory: bool
    is_active: bool
    gender_restriction: Optional[GenderRestriction] = None
    seniority_restriction: Optional[str] = None
    max_allowed_limit: int
    min_allowed_limit: int
    per_unit_allowed_limit: int
    created_on: datetime


class RegistrationFeeQrUpdate(BaseModel):
    """Payload to attach or detach a payment QR code from a registration fee."""

    qr_code_id: Optional[int] = Field(
        None,
        gt=0,
        description="QR code ID to attach, or null to detach",
    )


# Participation Schemas
class IndividualParticipationCreate(BaseModel):
    """Create schema for individual participation."""
    individual_event_id: int = Field(..., gt=0)
    participant_id: int = Field(..., gt=0)
    seniority_category: SeniorityCategory = Field(default=SeniorityCategory.NA)


class IndividualParticipationResponse(BaseModel):
    """Response schema for individual participation."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    individual_event_id: int
    participant_id: int
    added_by_id: int
    chest_number: Optional[str]
    seniority_category: Optional[SeniorityCategory]
    created_on: datetime


class GroupParticipationCreate(BaseModel):
    """Create schema for group participation."""
    group_event_id: int = Field(..., gt=0)
    participant_ids: List[int] = Field(..., min_items=1, description="List of participant IDs for the team")


class GroupParticipationResponse(BaseModel):
    """Response schema for group participation."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    group_event_id: int
    participant_id: int
    chest_number: Optional[str]
    added_by_id: int


# Score Card Schemas
class IndividualScoreCreate(BaseModel):
    """Create schema for individual score. Only marks needed - grade/points auto-calculated."""
    event_participation_id: int = Field(..., gt=0)
    awarded_mark: float = Field(..., ge=0, le=100, description="Marks out of 100 (supports up to 2 decimal places)")
    
    @field_validator('awarded_mark')
    @classmethod
    def validate_decimal_places(cls, v: float) -> float:
        """Round awarded_mark to 2 decimal places (database stores Numeric(5,2))."""
        if v is None:
            return v
        # Round to 2 decimal places to match database precision
        return round(v, 2)


class IndividualScoreBulkCreate(BaseModel):
    """Bulk create schema for individual scores."""
    participants: List[IndividualScoreCreate]


class IndividualScoreUpdate(BaseModel):
    """Update schema for individual score. Only marks needed - grade/points auto-calculated."""
    event_participation_id: int = Field(..., gt=0)
    awarded_mark: float = Field(..., ge=0, le=100, description="Marks out of 100 (supports up to 2 decimal places)")
    
    @field_validator('awarded_mark')
    @classmethod
    def validate_decimal_places(cls, v: float) -> float:
        """Round awarded_mark to 2 decimal places (database stores Numeric(5,2))."""
        if v is None:
            return v
        # Round to 2 decimal places to match database precision
        return round(v, 2)


class IndividualScoreBulkUpdate(BaseModel):
    """Bulk update schema for individual scores."""
    participants: List[IndividualScoreUpdate]


class IndividualScoreResponse(BaseModel):
    """Response schema for individual score with all calculated fields."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    event_participation_id: int
    participant_id: int
    awarded_mark: float
    grade: Optional[str]
    grade_points: int
    rank: Optional[int]
    rank_points: int
    total_points: int
    added_on: datetime


class GroupScoreCreate(BaseModel):
    """Create schema for group score. Only marks needed - grade/points auto-calculated."""
    event_name: str = Field(..., min_length=1, max_length=255)
    chest_number: str = Field(..., min_length=1, max_length=50)
    awarded_mark: float = Field(..., ge=0, le=100, description="Marks out of 100 (supports up to 2 decimal places)")
    
    @field_validator('awarded_mark')
    @classmethod
    def validate_decimal_places(cls, v: float) -> float:
        """Round awarded_mark to 2 decimal places (database stores Numeric(5,2))."""
        if v is None:
            return v
        # Round to 2 decimal places to match database precision
        return round(v, 2)


class GroupScoreBulkCreate(BaseModel):
    """Bulk create schema for group scores."""
    participants: List[GroupScoreCreate]


class GroupScoreUpdate(BaseModel):
    """Update schema for group score. Only marks needed - grade/points auto-calculated."""
    chest_number: str = Field(..., min_length=1, max_length=50)
    awarded_mark: float = Field(..., ge=0, le=100, description="Marks out of 100 (supports up to 2 decimal places)")
    
    @field_validator('awarded_mark')
    @classmethod
    def validate_decimal_places(cls, v: float) -> float:
        """Round awarded_mark to 2 decimal places (database stores Numeric(5,2))."""
        if v is None:
            return v
        # Round to 2 decimal places to match database precision
        return round(v, 2)


class GroupScoreBulkUpdate(BaseModel):
    """Bulk update schema for group scores."""
    participants: List[GroupScoreUpdate]


class GroupScoreResponse(BaseModel):
    """Response schema for group score with all calculated fields."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    event_name: str
    chest_number: str
    awarded_mark: float
    grade: Optional[str]
    grade_points: int
    rank: Optional[int]
    rank_points: int
    total_points: int
    added_on: datetime


# Payment Schemas
class KalamelaPaymentCreate(BaseModel):
    """Create schema for Kalamela payment."""
    individual_events_count: int = Field(default=0, ge=0)
    group_events_count: int = Field(default=0, ge=0)


class KalamelaPaymentResponse(BaseModel):
    """Response schema for Kalamela payment."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    paid_by_id: int
    individual_events_count: int
    group_events_count: int
    total_amount_to_pay: int
    payment_proof_path: Optional[str]
    payment_status: PaymentStatus
    created_on: datetime


class KalamelaPaymentAdminResponse(BaseModel):
    """Response schema for Kalamela payment with district info (admin view)."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    paid_by_id: int
    paid_by_name: Optional[str]
    district_id: Optional[int]
    district_name: Optional[str]
    individual_events_count: int
    group_events_count: int
    total_amount_to_pay: int
    payment_proof_path: Optional[str]
    payment_status: PaymentStatus
    created_on: datetime


# Appeal Schemas
class AppealCreate(BaseModel):
    """Create schema for appeal."""
    participant_id: int = Field(..., gt=0)
    chest_number: str = Field(..., min_length=1, max_length=50)
    event_name: str = Field(..., min_length=1, max_length=255)
    statement: str = Field(..., min_length=10, max_length=1000)
    payment_type: str = Field(default="Appeal Fee", max_length=100)


class AppealReply(BaseModel):
    """Schema for appeal reply."""
    reply: str = Field(..., min_length=1, max_length=1000)


class AppealResponse(BaseModel):
    """Response schema for appeal."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    added_by_id: int
    chest_number: str
    event_name: str
    statement: str
    reply: Optional[str]
    status: AppealStatus
    created_on: datetime


class AppealPaymentResponse(BaseModel):
    """Response schema for appeal payment."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    appeal_id: int
    total_amount_to_pay: int
    payment_type: str
    payment_status: str
    created_on: datetime


# Exclude Members Schema
class ExcludeMemberCreate(BaseModel):
    """Schema for excluding a member."""
    members_id: int = Field(..., gt=0)


# Filter Schemas
class EventFilterSchema(BaseModel):
    """Schema for filtering events."""
    district_id: Optional[int] = None
    individual_event_id: Optional[int] = None
    group_event_id: Optional[int] = None


class SelectEventSchema(BaseModel):
    """Schema for selecting an event."""
    event_id: int = Field(..., gt=0)
    unit_id: Optional[int] = Field(None, gt=0)


class ChestNumberUpdate(BaseModel):
    """Schema for updating chest number."""
    chest_number: str = Field(..., min_length=1, max_length=50)


# Aggregated Response Schemas
class ParticipantDetail(BaseModel):
    """Participant detail for responses."""
    individual_event_participation_id: Optional[int] = None
    group_event_participation_id: Optional[int] = None
    individual_event_id: Optional[int] = None
    group_event_id: Optional[int] = None
    participant_id: int
    participant_name: str
    participant_unit: str
    participant_district: str
    participant_phone: Optional[str]
    participant_chest_number: Optional[str]
    participant_gender: Optional[str] = None


class TeamParticipants(BaseModel):
    """Team participants grouped together."""
    team_code: str
    participants: List[ParticipantDetail]
    total_count: int
    max_allowed_limit: Optional[int] = None


class EventParticipants(BaseModel):
    """Event with its participants."""
    event_name: str
    participants: List[ParticipantDetail]


class EventTeams(BaseModel):
    """Event with teams."""
    event_name: str
    teams: List[TeamParticipants]


class DistrictStatistics(BaseModel):
    """District statistics for events."""
    individual_events_count: int
    group_events_count: int
    individual_event_amount: int
    group_event_amount: int
    total_amount_to_pay: int
    payment_status: Optional[str]


class KalaprathibhaResult(BaseModel):
    """Kalaprathibha result schema."""
    participant_name: str
    participant_unit: str
    participant_district: str
    combined_score: int
    event_count: int


class UnitMemberWithAge(BaseModel):
    """Unit member with calculated age."""
    id: int
    name: str
    gender: Optional[str]
    dob: Optional[date]
    number: Optional[str]
    qualification: Optional[str]
    blood_group: Optional[str]
    age: Optional[int]
    unit_name: str
    is_excluded: bool = False


# Kalamela Rules Schemas
class RuleCategory(str, Enum):
    """Categories for Kalamela rules."""
    AGE_RESTRICTION = "age_restriction"
    PARTICIPATION_LIMIT = "participation_limit"
    FEE = "fee"


class KalamelaRuleCreate(BaseModel):
    """Create schema for Kalamela rule."""
    rule_key: str = Field(..., min_length=1, max_length=100)
    rule_category: RuleCategory
    rule_value: str = Field(..., min_length=1, max_length=255)
    display_name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = Field(None, max_length=500)
    is_active: bool = True


class KalamelaRuleUpdate(BaseModel):
    """Update schema for Kalamela rule."""
    rule_value: Optional[str] = Field(None, min_length=1, max_length=255)
    display_name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = Field(None, max_length=500)
    is_active: Optional[bool] = None


class KalamelaRuleResponse(BaseModel):
    """Response schema for Kalamela rule."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    rule_key: str
    rule_category: RuleCategory
    rule_value: str
    display_name: str
    description: Optional[str]
    is_active: bool
    created_on: datetime
    updated_on: datetime
    updated_by_id: Optional[int]


class KalamelaRulesGrouped(BaseModel):
    """Grouped rules by category for easier frontend consumption."""
    age_restrictions: dict
    participation_limits: dict
    fees: dict


class ScheduleStatus(str, Enum):
    """Status enum for event schedules."""
    SCHEDULED = "Scheduled"
    ONGOING = "Ongoing"
    COMPLETED = "Completed"
    CANCELLED = "Cancelled"
    POSTPONED = "Postponed"


class EventScheduleCreate(BaseModel):
    """Create schema for event schedule."""
    event_id: int = Field(..., gt=0, description="Event ID (individual or group)")
    event_type: EventType = Field(..., description="Type of event: 'individual' or 'group'")
    stage_name: str = Field(..., min_length=1, max_length=255, description="Stage name/location")
    start_time: datetime = Field(..., description="Event start time")
    end_time: datetime = Field(..., description="Event end time")
    status: ScheduleStatus = Field(default=ScheduleStatus.SCHEDULED, description="Schedule status")

    @model_validator(mode='after')
    def validate_end_time(self):
        if self.end_time <= self.start_time:
            raise ValueError('end_time must be after start_time')
        return self


class EventScheduleUpdate(BaseModel):
    """Update schema for event schedule."""
    event_id: Optional[int] = Field(None, gt=0)
    event_type: Optional[EventType] = None
    stage_name: Optional[str] = Field(None, min_length=1, max_length=255)
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    status: Optional[ScheduleStatus] = None


class EventScheduleResponse(BaseModel):
    """Response schema for event schedule."""
    model_config = ConfigDict(from_attributes=True)
    
    id: int
    event_id: int
    event_type: EventType
    stage_name: str
    start_time: datetime
    end_time: datetime
    status: ScheduleStatus
    created_on: datetime
    updated_on: datetime
    created_by_id: Optional[int] = None
    # Optional: Include event name for convenience
    event_name: Optional[str] = None


class SeasonEventRef(BaseModel):
    id: int = Field(..., gt=0)
    event_type: Literal["individual", "group"]


class OpenSeasonRequest(BaseModel):
    year: int = Field(..., ge=2000, le=3000)
    rules: Union[Literal["all"], List[int]] = []
    fees: Union[Literal["all"], List[int]] = []
    events: Union[Literal["all"], List[SeasonEventRef]] = []
    include_schedules: bool = False
    include_entries: bool = False
    include_scores: bool = False


class SeasonCopyRequest(BaseModel):
    source_season_id: int = Field(..., gt=0)
    rules: Union[Literal["all"], List[int]]
    fees: Union[Literal["all"], List[int]]
    events: Union[Literal["all"], List[SeasonEventRef]]
    include_schedules: bool = False
    include_entries: bool = False
    include_scores: bool = False

    @field_validator("rules", "fees")
    @classmethod
    def all_or_ids(cls, value):
        if value == "all":
            return value
        if isinstance(value, list) and all(isinstance(item, int) for item in value):
            return value
        raise ValueError("must be 'all' or a list of ids")
