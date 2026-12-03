from datetime import datetime
from fractions import Fraction
from sqlite3 import Connection

from . import models as m
from .records import event_read, form_problems, product_read, require_row, select_rows, trade_item_read
from .storage import now


MESSAGES = {
    "additional_events_unsupported": "I1 cannot select among multiple events for this subject.",
    "additional_offers_unsupported": "I1 cannot assess multiple offers in the selected sources.",
    "age_limit_unknown": "A nonnegative maximum age is required.",
    "aggregate_unknown": "The aggregation rule is unknown.",
    "availability_unknown": "Availability lacks verified evidence.",
    "context_incomplete": "The request requires a known measure, currency, ordinary price and proven scope.",
    "context_unknown": "The recorded acquisition scope is not established for the request.",
    "currency_mismatch": "The observed currency differs from the requested currency.",
    "currency_unknown": "The observation needs a known currency.",
    "delivery_unknown": "Mandatory delivery for the whole purchase lacks usable evidence.",
    "different_context": "The recorded acquisition scope differs from the request.",
    "event_conflict": "Multiple reports for this event require review.",
    "future_observation": "The observation occurs after the evaluation moment.",
    "identifiers_unsupported": "I1 cannot evaluate claims about trade item identifiers.",
    "identity_conflict": "The observed product differs from the confirmed product.",
    "identity_unconfirmed": "The event lacks applicable confirmation for the requested product and form.",
    "incompatible_unit": "I1 requires matching quantities measured in pieces.",
    "no_collected_evidence": "There are no recorded price facts for this offer in the assessment.",
    "no_eligible_offers": "There is no usable external offer for this assessment.",
    "non_retail": "The observation describes a non-retail acquisition.",
    "observation_time_unknown": "The observation time is unknown.",
    "own_identity_unresolved": "The recorded evidence leaves the own position identity unresolved.",
    "own_price_missing": "There is no recorded price fact for this own position.",
    "price_basis_unknown": "I1 requires evidence for a price covering the whole acquisition.",
    "price_missing": "The ordinary price is unknown.",
    "price_not_interpretable": "I1 requires a positive ordinary price.",
    "quantity_conflict": "The reported total does not equal the proven item count times the number of items.",
    "quantity_invalid": "The quantities must be positive and the number of items must be a whole number.",
    "quantity_outside_context": "The acquisition quantity is outside the requested range.",
    "quantity_unknown": "I1 requires the quantity per item, the item count and the reported total.",
    "retail_kind_unknown": "Retail purpose lacks verified evidence.",
    "stale_observation": "The observation exceeds the maximum age.",
    "threshold_invalid_or_unknown": "Significance requires a known positive threshold.",
    "trade_item_form_conflict": "The report contradicts the verified trade item form.",
    "unavailable": "The acquisition was reported unavailable.",
}

DIMENSIONS = ("buyer_scope", "location_scope", "fulfillment_scope", "variant_scope")


def result_number(value: Fraction) -> m.ResultNumber:
    scale = 10_000
    magnitude, remainder = divmod(abs(value.numerator) * scale, value.denominator)
    doubled_remainder = remainder * 2
    if doubled_remainder > value.denominator or (doubled_remainder == value.denominator and magnitude % 2):
        magnitude += 1
    whole, fractional = divmod(magnitude, scale)
    sign = "-" if value < 0 and magnitude else ""
    return m.ResultNumber(
        numerator=str(value.numerator),
        denominator=str(value.denominator),
        display=f"{sign}{whole}.{fractional:04d}",
    )


def reason(code: str, scope: str, *related_ids: str) -> m.Reason:
    return m.Reason(code=code, scope=scope, related_ids=list(related_ids), message=MESSAGES[code])


def rational(value: m.Value[m.DecimalText]) -> Fraction | None:
    text = m.value_of(value)
    return Fraction(text) if text is not None else None


def scope_problem(actual: m.AcquisitionScope, target: m.AcquisitionScope) -> str | None:
    if not actual.evidence or not target.evidence:
        return "context_unknown"
    unknown = False
    for name in DIMENSIONS:
        recorded = getattr(actual, name)
        requested = getattr(target, name)
        if recorded.state == requested.state == "not_applicable":
            continue
        actual_value = m.value_of(recorded)
        requested_value = m.value_of(requested)
        if isinstance(actual_value, m.ScopeExact) and isinstance(requested_value, m.ScopeExact):
            if actual_value.key != requested_value.key:
                return "different_context"
        elif not (isinstance(actual_value, m.ScopeAny) and requested_value is not None):
            unknown = True
    return "context_unknown" if unknown else None


def cost_inputs(
    context: m.PositionContext,
    report: m.ObservationReport,
    ti: m.TradeItemRead,
    evaluation_at: datetime,
    age_limit: int | None,
) -> tuple[m.AcquisitionBasis | None, Fraction | None, str | None]:
    moment = m.value_of(report.observed_at)
    if moment is None:
        return None, None, "observation_time_unknown"
    elapsed = evaluation_at - datetime.fromisoformat(moment)
    if elapsed.days < 0:
        return None, None, "future_observation"
    if age_limit is None or age_limit < 0:
        return None, None, "age_limit_unknown"
    elapsed_microseconds = (elapsed.days * 86_400 + elapsed.seconds) * 1_000_000 + elapsed.microseconds
    if elapsed_microseconds > age_limit * 1_000_000:
        return None, None, "stale_observation"

    acquisition = report.context
    problem = scope_problem(acquisition.scope, context.scope)
    if problem:
        return None, None, problem
    if m.value_of(acquisition.retail_kind) == "non_retail":
        return None, None, "non_retail"
    if m.value_of(acquisition.retail_kind) != "retail" or not acquisition.evidence:
        return None, None, "retail_kind_unknown"
    if m.value_of(acquisition.availability) == "unavailable":
        return None, None, "unavailable"
    if m.value_of(acquisition.availability) != "available" or not acquisition.evidence:
        return None, None, "availability_unknown"

    facts = report.price_facts
    currency = m.value_of(facts.currency)
    unit = m.value_of(facts.unit)
    if currency is None:
        return None, None, "currency_unknown"
    if currency != m.value_of(context.currency):
        return None, None, "currency_mismatch"
    if unit != m.value_of(context.common_unit) or unit != m.value_of(ti.unit):
        return None, None, "incompatible_unit"
    q, n, quantity = rational(facts.q), rational(facts.n), rational(facts.Q)
    if q is None or n is None or quantity is None:
        return None, None, "quantity_unknown"
    if min(q, n, quantity) <= 0 or n.denominator != 1:
        return None, None, "quantity_invalid"
    if q != rational(ti.content_quantity):
        return None, None, "trade_item_form_conflict"
    if q * n != quantity:
        return None, None, "quantity_conflict"
    if not rational(context.quantity_min) <= quantity <= rational(context.quantity_max):
        return None, None, "quantity_outside_context"

    price = rational(facts.ordinary.amount)
    if price is None:
        return None, None, "price_missing"
    if price <= 0:
        return None, None, "price_not_interpretable"
    if m.value_of(facts.ordinary.basis) != "whole_acquisition" or not facts.ordinary.evidence:
        return None, None, "price_basis_unknown"
    delivery = rational(facts.mandatory_delivery)
    if delivery is None and facts.mandatory_delivery.state == "not_applicable":
        delivery = Fraction(0)
    if delivery is None or delivery < 0 or not facts.delivery_evidence:
        return None, None, "delivery_unknown"

    basis = m.AcquisitionBasis(
        quantity=result_number(quantity), price=result_number(price), mandatory_delivery=result_number(delivery),
        unit=unit, currency=currency, price_basis="whole_acquisition",
    )
    return basis, (price + delivery) / quantity, None


def valid_context(context: m.PositionContext) -> bool:
    minimum = rational(context.quantity_min)
    maximum = rational(context.quantity_max)
    return (
        m.value_of(context.common_unit) == "шт."
        and m.value_of(context.currency) == "RUB"
        and m.value_of(context.price_mode) == "ordinary"
        and minimum is not None
        and maximum is not None
        and 0 < minimum <= maximum
        and scope_problem(context.scope, context.scope) is None
        and all(m.value_of(getattr(context.scope, name)) is not None for name in DIMENSIONS[:3])
    )


def assess(
    db: Connection,
    *,
    events: list[m.EventRead],
    context: m.PositionContext,
    evaluation_at: datetime,
    age_limit: int | None,
    ti: m.TradeItemRead | None,
    offer_id: str | None = None,
    decision_ids: list[str] | None = None,
    additional_offers: bool = False,
    own_identity_unresolved: bool = False,
) -> tuple[m.CostBasis, Fraction | None]:
    product = product_read(require_row(db, "product", ti.product_id)) if ti is not None else None
    catalog_changes = (
        db.execute(
            "SELECT id FROM catalog_change WHERE ti_id = ? OR (product_id = ? AND action = 'new_product_and_ti')"
            " ORDER BY recorded_at, id",
            (ti.ti_id, ti.product_id),
        ).fetchall()
        if ti is not None else []
    )
    lone_event = events[0] if len(events) == 1 else None
    basis = m.CostBasis(
        offer_id=offer_id,
        event_id=lone_event.event_id if lone_event is not None else None,
        related_event_ids=[event.event_id for event in events],
        report_ids=[report.report_id for event in events for report in event.reports],
        identity_decision_ids=decision_ids or [],
        catalog_change_ids=[row["id"] for row in catalog_changes],
        ti_id=ti.ti_id if ti is not None else None,
        product_id=ti.product_id if ti is not None else None,
        product=product,
        trade_item=ti,
        result="excluded",
    )
    scope = "offer" if offer_id is not None else "position"
    relation_id = offer_id if offer_id is not None else context.position_id
    if not events:
        basis.reasons = [reason("no_collected_evidence" if offer_id else "own_price_missing", scope, relation_id)]
    elif additional_offers:
        basis.reasons = [reason("additional_offers_unsupported", scope, relation_id)]
    elif own_identity_unresolved:
        basis.reasons = [reason("own_identity_unresolved", "position", context.position_id)]
    elif lone_event is None:
        basis.reasons = [reason("additional_events_unsupported", scope, relation_id, *basis.related_event_ids)]
    elif len(lone_event.reports) != 1:
        basis.reasons = [reason("event_conflict", "event", lone_event.event_id, *basis.report_ids)]
    elif ti is None:
        basis.reasons = [reason("identity_unconfirmed", scope, relation_id)]
    elif not valid_context(context):
        basis.reasons = [reason("context_incomplete", "position", context.position_id)]
    else:
        report = lone_event.reports[0].report
        problems = form_problems(product, ti, report)
        if problems:
            basis.reasons = [reason(problem, "event", lone_event.event_id) for problem in problems]
        else:
            acquisition, cost, problem = cost_inputs(context, report, ti, evaluation_at, age_limit)
            if problem is None:
                basis.result = "used"
                basis.acquisition = acquisition
                basis.cost = result_number(cost)
                return basis, cost
            basis.reasons = [reason(problem, "event", lone_event.event_id)]
    return basis, None


def evaluate(db: Connection, body: m.ComparisonRequest) -> m.Evaluation:
    moment = body.evaluation_at if body.evaluation_at is not None else now()
    evaluation_at = datetime.fromisoformat(moment)
    [context] = body.positions
    position = require_row(db, "assortment_position", context.position_id)
    own_ti = trade_item_read(db, require_row(db, "trade_item", position["ti_id"]))
    own_events = select_rows(db, "SELECT * FROM observation_event", position_id=position["id"])
    own_basis, own_cost = assess(
        db,
        events=[event_read(db, row) for row in own_events],
        context=context,
        evaluation_at=evaluation_at,
        age_limit=m.value_of(body.own_max_age_seconds),
        ti=own_ti,
    )
    own_identity_unresolved = any(
        issue.code in {
            "additional_events_unsupported", "event_conflict", "identifiers_unsupported",
            "identity_conflict", "identity_unconfirmed", "trade_item_form_conflict",
        }
        for issue in own_basis.reasons
    )

    offers = db.execute(
        "SELECT offer.id, external_item.source FROM offer"
        " JOIN external_item ON external_item.id = offer.external_item_id ORDER BY offer.id",
    ).fetchall()
    offers = [offer for offer in offers if body.external_sources is None or offer["source"] in body.external_sources]
    assessments = []
    eligible_costs = []
    for offer in offers:
        events = select_rows(db, "SELECT * FROM observation_event", offer_id=offer["id"])
        decisions = db.execute(
            "SELECT identity_decision.id, decision_event.event_id, trade_item.id AS ti_id, trade_item.product_id"
            " FROM identity_decision JOIN decision_event ON decision_event.decision_id = identity_decision.id"
            " JOIN trade_item ON trade_item.id = identity_decision.ti_id WHERE identity_decision.offer_id = ?",
            (offer["id"],),
        ).fetchall()
        ti = None
        if (
            len(events) == len(decisions) == 1
            and decisions[0]["event_id"] == events[0]["id"]
            and decisions[0]["product_id"] == own_ti.product_id
        ):
            ti = trade_item_read(db, require_row(db, "trade_item", decisions[0]["ti_id"]))
        basis, cost = assess(
            db, events=[event_read(db, row) for row in events], context=context, evaluation_at=evaluation_at,
            age_limit=m.value_of(body.external_max_age_seconds), ti=ti,
            offer_id=offer["id"], decision_ids=[row["id"] for row in decisions], additional_offers=len(offers) > 1,
            own_identity_unresolved=own_identity_unresolved,
        )
        assessments.append(basis)
        if cost is not None:
            eligible_costs.append(cost)

    reference = None
    delta = None
    significant = None
    reasons = list(own_basis.reasons)
    if own_identity_unresolved:
        reasons.append(reason("own_identity_unresolved", "position", context.position_id))
    if not eligible_costs:
        reasons.append(reason("no_eligible_offers", "position", context.position_id))
    elif m.value_of(body.aggregate) is None:
        reasons.append(reason("aggregate_unknown", "field", context.position_id))
    else:
        # All supported aggregation rules return the sole eligible cost in I1.
        [reference] = eligible_costs
    if reference is not None and own_cost is not None:
        delta = 100 * (reference - own_cost) / own_cost
        threshold = rational(body.threshold_pct)
        if threshold is None or threshold <= 0:
            reasons.append(reason("threshold_invalid_or_unknown", "field", context.position_id))
        else:
            significant = abs(delta) >= threshold

    status = "undefined"
    if significant is not None:
        status = "full"
    elif own_cost is not None or reference is not None:
        status = "partial"
    return m.Evaluation(
        evaluation_at=moment,
        aggregate=body.aggregate,
        threshold=body.threshold_pct,
        max_age=m.AgeLimits(own_seconds=body.own_max_age_seconds, external_seconds=body.external_max_age_seconds),
        source_scope=body.external_sources,
        positions=[
            m.PositionEvaluation(
                position_id=context.position_id,
                context=context,
                status=status,
                own_cost=own_basis.cost,
                reference=result_number(reference) if reference is not None else None,
                delta_pct=result_number(delta) if delta is not None else None,
                significant=significant,
                eligible_offer_count=len(eligible_costs),
                own_basis=own_basis,
                offer_assessments=assessments,
                reasons=reasons,
                reference_note="One eligible offer." if reference is not None else None,
            )
        ],
    )
