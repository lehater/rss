from datetime import datetime
import re
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Text = Annotated[str, Field(min_length=1, max_length=1024, pattern=r"\S")]
ID = Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")]
DecimalText = Annotated[
    str,
    Field(min_length=1, max_length=64, pattern=r"^-?[0-9]+(?:\.[0-9]+)?\z"),
]
Revision = Annotated[int, Field(ge=0, le=2**63 - 1)]
Seconds = Annotated[int, Field(ge=-(2**63), le=2**63 - 1)]


def validate_timestamp(value: str) -> str:
    if not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}"
        r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
        value,
    ):
        raise ValueError("ISO 8601 timestamp with an explicit offset required")
    datetime.fromisoformat(value)
    return value


Timestamp = Annotated[str, AfterValidator(validate_timestamp)]
T = TypeVar("T")


class Known(Model, Generic[T]):
    state: Literal["known"]
    value: T


class Unspecified(Model):
    state: Literal["unknown", "absent", "not_applicable"] = "unknown"


type Value[T] = Annotated[Known[T] | Unspecified, Field(discriminator="state")]


def value_of(value: Known[T] | Unspecified) -> T | None:
    return value.value if isinstance(value, Known) else None


class EvidenceReference(Model):
    source: Text
    reference: Text
    observed_at: Timestamp | None = None


Evidence = Annotated[list[EvidenceReference], Field(min_length=1, max_length=64)]


class FastenerProperties(Model):
    manufacturer: Value[Text] = Field(default_factory=Unspecified)
    mpn: Value[Text] = Field(default_factory=Unspecified)
    length_mm: Value[DecimalText] = Field(default_factory=Unspecified)
    diameter_mm: Value[DecimalText] = Field(default_factory=Unspecified)
    thread_type: Value[Text] = Field(default_factory=Unspecified)
    material: Value[Text] = Field(default_factory=Unspecified)
    coating: Value[Text] = Field(default_factory=Unspecified)


class VariantProperties(FastenerProperties):
    content_quantity: Value[DecimalText] = Field(default_factory=Unspecified)
    unit: Value[Text] = Field(default_factory=Unspecified)
    package_form: Value[Text] = Field(default_factory=Unspecified)


class Identifier(Model):
    scheme: Text
    raw_code: Text
    evidence: Evidence


class ProductSpec(Model):
    profile_id: Literal["synthetic_fastener"]
    profile_version: Annotated[int, Field(ge=1, le=1)]
    properties: FastenerProperties
    evidence: Evidence


class TradeItemSpec(Model):
    content_quantity: Value[DecimalText] = Field(default_factory=Unspecified)
    unit: Value[Text] = Field(default_factory=Unspecified)
    package_form: Value[Text] = Field(default_factory=Unspecified)
    identifiers: list[Identifier] = Field(default_factory=list, max_length=32)
    evidence: Evidence


class ExternalItemSpec(Model):
    source: Text
    key_scope: ID | None = None
    external_key: ID | None = None
    identity_evidence: Evidence

    @model_validator(mode="after")
    def key_requires_scope(self):
        if self.external_key is not None and self.key_scope is None:
            raise ValueError("external_key requires key_scope")
        return self


class OfferSpec(Model):
    external_item_id: ID
    seller_scope: ID
    offer_key_scope: ID | None = None
    external_offer_key: ID | None = None
    variant_evidence: Evidence

    @model_validator(mode="after")
    def key_requires_scope(self):
        if self.external_offer_key is not None and self.offer_key_scope is None:
            raise ValueError("external_offer_key requires offer_key_scope")
        return self


class ScopeExact(Model):
    kind: Literal["exact"]
    key: ID


class ScopeAny(Model):
    kind: Literal["any"]


ScopeValue = Annotated[ScopeExact | ScopeAny, Field(discriminator="kind")]


class AcquisitionScope(Model):
    buyer_scope: Value[ScopeValue] = Field(default_factory=Unspecified)
    location_scope: Value[ScopeValue] = Field(default_factory=Unspecified)
    fulfillment_scope: Value[ScopeValue] = Field(default_factory=Unspecified)
    variant_scope: Value[ScopeValue] = Field(default_factory=Unspecified)
    evidence: Evidence | None = None


class AcquisitionFacts(Model):
    retail_kind: Value[Literal["retail", "non_retail"]] = Field(default_factory=Unspecified)
    availability: Value[Literal["available", "unavailable"]] = Field(default_factory=Unspecified)
    scope: AcquisitionScope
    evidence: Evidence | None = None


class PriceValue(Model):
    amount: Value[DecimalText] = Field(default_factory=Unspecified)
    basis: Value[Literal["whole_acquisition", "per_trade_item"]] = Field(default_factory=Unspecified)
    linear_for_n: Value[bool] = Field(default_factory=Unspecified)
    evidence: Evidence | None = None


class DiscountCondition(Model):
    kind: Literal["card", "member", "coupon"]
    key: ID


class EconomicBasis(Model):
    description: Text
    evidence: Evidence


class PriceFacts(Model):
    currency: Value[Text] = Field(default_factory=Unspecified)
    q: Value[DecimalText] = Field(default_factory=Unspecified)
    unit: Value[Text] = Field(default_factory=Unspecified)
    n: Value[DecimalText] = Field(default_factory=Unspecified)
    Q: Value[DecimalText] = Field(default_factory=Unspecified)
    quantity_evidence: Evidence | None = None
    ordinary: PriceValue = Field(default_factory=PriceValue)
    conditional: PriceValue = Field(default_factory=PriceValue)
    discount_condition: Value[DiscountCondition] = Field(default_factory=Unspecified)
    mandatory_delivery: Value[DecimalText] = Field(default_factory=Unspecified)
    delivery_evidence: Evidence | None = None
    economic_basis: EconomicBasis | None = None


class ObservationReport(Model):
    observed_at: Value[Timestamp] = Field(default_factory=Unspecified)
    raw_evidence: Evidence
    variant_properties: VariantProperties = Field(default_factory=VariantProperties)
    claimed_identifiers: list[Identifier] = Field(default_factory=list, max_length=32)
    context: AcquisitionFacts
    price_facts: PriceFacts


class ObservationSubject(Model):
    kind: Literal["offer", "position"]
    id: ID


class ObservationInput(Model):
    subject: ObservationSubject
    event_id: ID | None = None
    event_key: ID | None = None
    new_event: bool | None = None
    report: ObservationReport

    @model_validator(mode="after")
    def requires_event_selection(self):
        if self.new_event is False or sum(
            option is not None for option in (self.event_id, self.event_key, self.new_event)
        ) != 1:
            raise ValueError("Exactly one of event_id, event_key or new_event is required")
        return self


class AdmissionInput(Model):
    expected_revision: Revision
    choice: Literal["new_product_and_ti", "new_ti", "existing_ti"]
    product_id: ID | None = None
    ti_id: ID | None = None
    product: ProductSpec | None = None
    trade_item: TradeItemSpec | None = None
    evidence: Evidence


class AssortmentInput(Model):
    expected_revision: Revision
    action: Literal["include"]
    ti_id: ID
    sku: ID | None = None
    evidence: Evidence
    reason: Text


class Unbounded(Model):
    state: Literal["unbounded"]
    evidence: Evidence


class EligibilityEvidence(Model):
    condition: DiscountCondition
    satisfied: Value[bool]
    scope: AcquisitionScope
    effective_from: Timestamp | Unbounded
    effective_to: Timestamp | Unbounded
    evidence: Evidence


class SearchContext(Model):
    common_unit: Value[Text] = Field(default_factory=Unspecified)
    quantity_min: Value[DecimalText] = Field(default_factory=Unspecified)
    quantity_max: Value[DecimalText] = Field(default_factory=Unspecified)
    currency: Value[Text] = Field(default_factory=Unspecified)
    price_mode: Value[Literal["ordinary", "conditional"]] = Field(default_factory=Unspecified)
    scope: AcquisitionScope
    discount_eligibility: list[EligibilityEvidence] = Field(default_factory=list, max_length=64)


class PositionContext(SearchContext):
    position_id: ID


Aggregate = Literal["min", "max", "mean", "median"]


class ComparisonRequest(Model):
    positions: Annotated[list[PositionContext], Field(min_length=1)]
    evaluation_at: Timestamp | None = None
    external_sources: Annotated[list[Text], Field(min_length=1, max_length=64)] | None = None
    aggregate: Value[Aggregate] = Field(default_factory=Unspecified)
    threshold_pct: Value[DecimalText] = Field(default_factory=Unspecified)
    own_max_age_seconds: Value[Seconds] = Field(default_factory=Unspecified)
    external_max_age_seconds: Value[Seconds] = Field(default_factory=Unspecified)

    @model_validator(mode="after")
    def unique_positions(self):
        if len({context.position_id for context in self.positions}) != len(self.positions):
            raise ValueError("Select each assortment position once.")
        return self


class Response(Model, Generic[T]):
    data: T
    revision: Revision


class ErrorInfo(Model):
    code: str
    message: str
    details: dict[str, object] = Field(default_factory=dict)


class ErrorResponse(Model):
    error: ErrorInfo


class ItemRead(ExternalItemSpec):
    external_item_id: ID


class ItemWrite(Model):
    external_item_id: ID
    outcome: Literal["new", "repeated", "updated", "conflict"]
    identity_report_id: ID | None = None
    issues: list[str] = Field(default_factory=list)


class OfferRead(OfferSpec):
    offer_id: ID
    possible_duplicate_offer_ids: list[ID] = Field(default_factory=list)


class OfferWrite(Model):
    offer_id: ID
    outcome: Literal["new", "repeated", "updated", "conflict"]
    identity_report_id: ID | None = None
    issues: list[str] = Field(default_factory=list)
    possible_duplicate_offer_ids: list[ID] = Field(default_factory=list)


class ObservationWrite(Model):
    event_id: ID
    report_id: ID
    outcome: Literal["new", "repeated", "updated", "conflict"]
    issues: list[str] = Field(default_factory=list)


class ReportRead(Model):
    report_id: ID
    reported_at: Timestamp
    report: ObservationReport


class ObservationResolutionRead(Model):
    resolution_id: ID
    event_id: ID
    selected_report_id: ID | None
    covered_report_ids: list[ID]
    evidence: Evidence
    reason: Text
    actor: Literal["S2"]
    decided_at: Timestamp
    replaces_id: ID | None


class EventRead(Model):
    event_id: ID
    subject: ObservationSubject
    event_key: ID | None
    reports: list[ReportRead]
    resolutions: list[ObservationResolutionRead] = Field(default_factory=list)


class AdmissionWrite(Model):
    product_id: ID
    ti_id: ID
    outcome: Literal["new", "repeated"]


class ProductRead(ProductSpec):
    product_id: ID
    status: Literal["active", "retired"]
    duplicate_of: ID | None = None
    created_at: Timestamp


class CatalogAdmission(Model):
    change_id: ID
    product_id: ID
    ti_id: ID
    action: Literal["new_product_and_ti", "new_ti"]
    evidence: Evidence
    actor: Literal["S2"]
    recorded_at: Timestamp


class TradeItemRead(TradeItemSpec):
    ti_id: ID
    product_id: ID
    status: Literal["active", "retired"]
    duplicate_of: ID | None = None
    admission: CatalogAdmission


class CatalogRead(Model):
    products: list[ProductRead]
    trade_items: list[TradeItemRead]


class PositionRead(Model):
    position_id: ID
    duplicate_of: ID | None = None
    ti_id: ID
    sku: ID | None
    state: Literal["active", "retired"]
    identity_state: Literal["confirmed", "disputed"]
    evidence: Evidence
    reason: Text
    actor: Literal["S2"]
    decided_at: Timestamp


class AssortmentWrite(Model):
    position_id: ID
    state: Literal["active"]


class Health(Model):
    status: Literal["ready"]
    schema_version: int


class ResultNumber(Model):
    numerator: str
    denominator: str
    display: str


class Reason(Model):
    code: str
    scope: Literal["position", "offer", "event", "field"]
    related_ids: list[ID]
    message: str


class AcquisitionBasis(Model):
    quantity: ResultNumber
    price: ResultNumber
    mandatory_delivery: ResultNumber
    unit: Text
    currency: Text
    price_basis: Literal["whole_acquisition", "per_trade_item"]
    price_mode: Literal["ordinary", "conditional"]
    discount_condition: DiscountCondition | None = None


class CostBasis(Model):
    offer_id: ID | None = None
    offer_ids: list[ID] = Field(default_factory=list)
    offer_relation_ids: list[ID] = Field(default_factory=list)
    candidate_ids: list[ID] = Field(default_factory=list)
    event_id: ID | None = None
    selected_report_id: ID | None = None
    related_event_ids: list[ID] = Field(default_factory=list)
    report_ids: list[ID] = Field(default_factory=list)
    identity_decision_ids: list[ID] = Field(default_factory=list)
    observation_resolution_ids: list[ID] = Field(default_factory=list)
    external_identity_report_ids: list[ID] = Field(default_factory=list)
    external_identity_resolution_ids: list[ID] = Field(default_factory=list)
    variant_change_ids: list[ID] = Field(default_factory=list)
    catalog_change_ids: list[ID] = Field(default_factory=list)
    ti_id: ID | None = None
    product_id: ID | None = None
    product: ProductRead | None = None
    trade_item: TradeItemRead | None = None
    result: Literal["used", "excluded"]
    acquisition: AcquisitionBasis | None = None
    cost: ResultNumber | None = None
    reasons: list[Reason] = Field(default_factory=list)


class PositionEvaluation(Model):
    position_id: ID
    context: PositionContext
    status: Literal["full", "partial", "undefined"]
    own_cost: ResultNumber | None = None
    reference: ResultNumber | None = None
    delta_pct: ResultNumber | None = None
    significant: bool | None = None
    eligible_offer_count: int
    own_basis: CostBasis
    offer_assessments: list[CostBasis]
    search_evidence_ids: list[ID] = Field(default_factory=list)
    reasons: list[Reason] = Field(default_factory=list)
    reference_note: str | None = None


class AgeLimits(Model):
    own_seconds: Value[Seconds]
    external_seconds: Value[Seconds]


class Evaluation(Model):
    evaluation_at: Timestamp
    aggregate: Value[Aggregate]
    threshold: Value[DecimalText]
    max_age: AgeLimits
    source_scope: list[Text] | None
    positions: list[PositionEvaluation]
