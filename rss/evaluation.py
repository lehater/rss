from datetime import datetime
from fractions import Fraction
from sqlite3 import Connection
from statistics import median

from .catalog_corrections import position_group, position_ti, require_active_position
from .event_links import event_ids as event_link_ids, read_event_links
from . import models as m
from .catalog_i2 import position_state, trade_item_status
from .eligibility import condition_satisfaction
from .identity import bounds, identity_issues, inside, resolve_identity, scope_membership, scope_type
from .identity_models import VariantInterval
from .observation_resolutions import effective_reports, resolution_refs
from .offer_relations import OfferGroup, offer_groups
from .records import CommandError, event_read, product_read, require_row, select_rows, trade_item_read
from .search import applicable_evidence
from .selection import Selection, fact_ids, scope_problem, select_latest
from .storage import now


MESSAGES = {
    "age_limit_unknown": "A nonnegative maximum age is required.",
    "aggregate_unknown": "The aggregation rule is unknown.",
    "availability_unknown": "Availability lacks verified evidence.",
    "context_conflict": "The requested maximum quantity is below the requested minimum.",
    "context_incomplete": "The request requires a supported measure, known currency and price mode, a positive quantity range and proven scope.",
    "context_unknown": "The recorded acquisition scope is not established for the request.",
    "currency_mismatch": "The observed currency differs from the requested currency.",
    "currency_unknown": "The observation needs a known currency.",
    "delivery_unknown": "Mandatory delivery for the whole purchase lacks usable evidence.",
    "discount_condition_unknown": "Eligibility for the observed discount condition was not established.",
    "discount_not_applicable": "Evidence shows the observed discount condition is not satisfied.",
    "different_context": "The recorded acquisition scope differs from the request.",
    "event_conflict": "Conflicting reports could change the selected observation.",
    "event_link_unresolved": "The linked events no longer have proven equivalent subjects.",
    "found_in_reported_scope": "A recorded search found an offer in at least part of the requested scope.",
    "future_observation": "The observation occurs after the evaluation moment.",
    "identifier_assignment_conflict": "The reported identifier conflicts with established identity evidence.",
    "identifier_scheme_unsupported": "The identifier scheme is unsupported.",
    "identity_conflict": "The observed product differs from the confirmed product.",
    "identity_unconfirmed": "The event lacks applicable confirmation for the requested product and form.",
    "incompatible_unit": "The supported comparison requires matching quantities measured in pieces.",
    "invalid_gtin": "The reported GTIN does not have the required format or check digit.",
    "linearity_unproven": "The trade item price is not established for the whole purchase.",
    "no_collected_evidence": "There are no recorded price facts for this offer in the assessment.",
    "not_found_in_reported_scope": "A recorded search found no offer within its reported scope.",
    "no_eligible_offers": "There is no usable external offer for this assessment.",
    "non_retail": "The observation describes a non-retail acquisition.",
    "observation_time_unknown": "The observation time is unknown.",
    "offer_relation_conflict": "The recorded relations leave the offer group disputed.",
    "own_identity_unresolved": "The recorded evidence leaves the own position identity unresolved.",
    "own_basis_nonpositive": "A percentage deviation requires a positive own unit cost.",
    "own_price_missing": "There is no recorded price fact for this own position.",
    "possible_duplicate": "A possible duplicate leaves the offer's independence unresolved.",
    "price_basis_unknown": "The selected price needs a verified acquisition or trade item basis.",
    "price_missing": "The price in the selected mode is unknown.",
    "price_not_interpretable": "A nonpositive price needs evidence that it is the full retail price for this purchase.",
    "quantity_conflict": "The reported total does not equal the proven item count times the number of items.",
    "quantity_invalid": "The quantities must be positive and the number of items must be a whole number.",
    "quantity_outside_context": "The acquisition quantity is outside the requested range.",
    "quantity_unknown": "The total acquisition quantity cannot be established for the verified trade item.",
    "retail_kind_unknown": "Retail purpose lacks verified evidence.",
    "stale_observation": "The observation exceeds the maximum age.",
    "superseded_observation": "A later potentially relevant observation takes precedence.",
    "threshold_invalid_or_unknown": "Significance requires a known positive threshold.",
    "trade_item_form_conflict": "The report contradicts the verified trade item form.",
    "unavailable": "The acquisition was reported unavailable.",
}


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


def acquisition_quantity(facts: m.PriceFacts, ti: m.TradeItemRead) -> tuple[Fraction | None, Fraction | None, str | None]:
    content = rational(ti.content_quantity)
    if content is None or content.denominator != 1:
        return None, None, "trade_item_form_conflict"
    form = m.value_of(ti.package_form)
    if not ((form == "single" and content == 1) or (form == "pack" and content > 1)):
        return None, None, "trade_item_form_conflict"
    q, n, quantity = rational(facts.q), rational(facts.n), rational(facts.Q)
    if any(value is not None and value <= 0 for value in (q, n, quantity)):
        return None, None, "quantity_invalid"
    if n is not None and n.denominator != 1:
        return None, None, "quantity_invalid"
    if q is not None and q != content:
        return None, None, "trade_item_form_conflict"
    if n is not None:
        total = content * n
        if quantity is not None and quantity != total:
            return None, None, "quantity_conflict"
        return total, n, None
    if quantity is None:
        return None, None, "quantity_unknown"
    count = quantity / content
    if count.denominator != 1:
        return None, None, "quantity_conflict"
    if not facts.quantity_evidence:
        return None, None, "quantity_unknown"
    return quantity, count, None


def cost_inputs(
    context: m.PositionContext,
    report: m.ObservationReport,
    ti: m.TradeItemRead,
    evaluation_at: datetime,
) -> tuple[m.AcquisitionBasis | None, Fraction | None, str | None]:
    acquisition = report.context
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
    quantity, count, problem = acquisition_quantity(facts, ti)
    if problem is not None:
        return None, None, problem
    if not rational(context.quantity_min) <= quantity <= rational(context.quantity_max):
        return None, None, "quantity_outside_context"

    mode = m.value_of(context.price_mode)
    condition = None
    selected_price = facts.ordinary
    if mode == "conditional":
        condition = m.value_of(facts.discount_condition)
        satisfied = condition_satisfaction(context, condition, evaluation_at) if condition is not None else None
        if satisfied is None:
            return None, None, "discount_condition_unknown"
        if satisfied is False:
            return None, None, "discount_not_applicable"
        selected_price = facts.conditional

    price = rational(selected_price.amount)
    if price is None:
        return None, None, "price_missing"
    if price <= 0 and not facts.economic_basis:
        return None, None, "price_not_interpretable"
    price_basis = m.value_of(selected_price.basis)
    if price_basis is None or not selected_price.evidence:
        return None, None, "price_basis_unknown"
    if price_basis == "per_trade_item":
        if count > 1 and m.value_of(selected_price.linear_for_n) is not True:
            return None, None, "linearity_unproven"
        price *= count
    delivery = rational(facts.mandatory_delivery)
    if delivery is None and facts.mandatory_delivery.state == "not_applicable":
        delivery = Fraction(0)
    if delivery is None or delivery < 0 or not facts.delivery_evidence:
        return None, None, "delivery_unknown"

    basis = m.AcquisitionBasis(
        quantity=result_number(quantity), price=result_number(price), mandatory_delivery=result_number(delivery),
        unit=unit, currency=currency, price_basis=price_basis, price_mode=mode, discount_condition=condition,
    )
    return basis, (price + delivery) / quantity, None


def request_context_problem(context: m.PositionContext) -> str | None:
    minimum = rational(context.quantity_min)
    maximum = rational(context.quantity_max)
    if minimum is not None and maximum is not None and minimum > maximum:
        return "context_conflict"
    if not (
        m.value_of(context.common_unit) == "шт."
        and m.value_of(context.currency) is not None
        and m.value_of(context.price_mode) is not None
        and minimum is not None
        and maximum is not None
        and 0 < minimum <= maximum
        and scope_problem(context.scope, context.scope) is None
    ):
        return "context_incomplete"
    return None


def observation_basis(db: Connection, selection: Selection, group: OfferGroup | None = None) -> m.CostBasis:
    return m.CostBasis(
        catalog_change_ids=sorted({link.change_id for event in selection.events
                                   for link in read_event_links(db, event.event_id)}),
        offer_id=group.offer_ids[0] if group is not None else None,
        offer_ids=list(group.offer_ids) if group is not None else [],
        offer_relation_ids=list(group.relation_ids) if group is not None else [],
        related_event_ids=[event.event_id for event in selection.events],
        report_ids=[report.report_id for event in selection.events for report in event.reports],
        observation_resolution_ids=[
            resolution_id for event in selection.events for resolution_id in resolution_refs(db, event.event_id)
        ],
        result="excluded",
        reasons=[reason(code, "event", *ids) for code, ids in selection.exclusions],
    )


def set_catalog_basis(db: Connection, basis: m.CostBasis, ti: m.TradeItemRead) -> None:
    basis.ti_id = ti.ti_id
    basis.trade_item = ti
    basis.product_id = ti.product_id
    basis.product = product_read(db, require_row(db, "product", ti.product_id))
    basis.catalog_change_ids += [
        row["id"] for row in db.execute(
            "SELECT id FROM catalog_change WHERE ti_id = ? OR (product_id = ? AND action = 'new_product_and_ti')"
            " ORDER BY recorded_at, id", (ti.ti_id, ti.product_id),
        )
    ]
    basis.catalog_change_ids += [
        row["correction_id"] for row in db.execute(
            "SELECT correction_id FROM product_correction WHERE product_id = ? OR surviving_product_id = ?"
            " UNION SELECT correction_id FROM trade_item_correction WHERE ti_id = ? OR surviving_ti_id = ?"
            " ORDER BY correction_id", (ti.product_id, ti.product_id, ti.ti_id, ti.ti_id),
        )
    ]


def check_selection(
    selection: Selection,
    basis: m.CostBasis,
    *,
    context: m.PositionContext,
    evaluation_at: datetime,
    age_limit: int | None,
) -> bool:
    offer_id = basis.offer_id
    scope = "offer" if offer_id is not None else "position"
    subject_id = offer_id if offer_id is not None else context.position_id
    if selection.blocker is not None:
        code, ids = selection.blocker
        basis.reasons.append(reason(code, "event", *ids))
    elif not selection.events:
        code = "no_collected_evidence" if offer_id is not None else "own_price_missing"
        basis.reasons.append(reason(code, scope, subject_id))
    if selection.latest:
        basis.event_id = selection.latest[0].row["id"]
    problem = request_context_problem(context)
    if problem is not None:
        basis.reasons.append(reason(problem, "position", context.position_id))
        return False
    if not selection.latest:
        return False

    fact = selection.latest[0]
    problem = None
    if age_limit is None or age_limit < 0:
        problem = "age_limit_unknown"
    else:
        elapsed = evaluation_at - fact.moment
        elapsed_microseconds = (elapsed.days * 86_400 + elapsed.seconds) * 1_000_000 + elapsed.microseconds
        if elapsed_microseconds > age_limit * 1_000_000:
            problem = "stale_observation"
    if problem is None:
        problem = fact.context_problem
    if problem is not None:
        basis.reasons.append(reason(problem, "event", *fact_ids(selection.latest)))
        return False
    return True


def set_cost(
    basis: m.CostBasis, selection: Selection, context: m.PositionContext, ti: m.TradeItemRead,
    evaluation_at: datetime,
) -> Fraction | None:
    # Agreeing reports may document different aspects. Use one report that proves
    # the selected price for this purchase without borrowing proof from another.
    failures = []
    for fact in selection.latest:
        acquisition, cost, problem = cost_inputs(context, fact.report.report, ti, evaluation_at)
        if problem is not None:
            failures.append(reason(problem, "event", *fact.ids))
            continue
        basis.event_id, basis.selected_report_id = fact.ids
        basis.result = "used"
        basis.acquisition = acquisition
        basis.cost = result_number(cost)
        return cost
    basis.reasons.extend(failures)
    return None


def assess_own(
    db: Connection,
    selection: Selection,
    context: m.PositionContext,
    evaluation_at: datetime,
    age_limit: int | None,
    ti: m.TradeItemRead,
    identity_state: str,
) -> tuple[m.CostBasis, Fraction | None, bool]:
    basis = observation_basis(db, selection)
    set_catalog_basis(db, basis, ti)
    basis.catalog_change_ids = list(dict.fromkeys([
        *basis.catalog_change_ids,
        *(row["correction_id"] for row in select_rows(db, "SELECT correction_id FROM position_correction",
                                                      position_id=context.position_id)),
    ]))
    usable = check_selection(selection, basis, context=context, evaluation_at=evaluation_at, age_limit=age_limit)
    # Cost and identity are independent: an uncertain price alone may leave a valid external comparison.
    identity_reasons = []
    for fact in selection.influential:
        report = fact.report.report
        problems = identity_issues(db, (basis.product, ti), report)
        identity_reasons.extend(reason(code, "event", *fact.ids) for code in problems)
    basis.reasons.extend(identity_reasons)
    position_decision_ids = [
        row["id"] for row in select_rows(db, "SELECT id FROM assortment_decision", position_id=context.position_id)
    ]
    identity_unresolved = (
        identity_state != "confirmed" or bool(identity_reasons) or trade_item_status(db, ti.ti_id) != "active"
    )
    if identity_unresolved:
        basis.reasons.append(reason("own_identity_unresolved", "position", context.position_id, *position_decision_ids, *basis.catalog_change_ids))
    cost = set_cost(basis, selection, context, ti, evaluation_at) if usable and not identity_unresolved else None
    return basis, cost, identity_unresolved


def assess_offer(
    db: Connection,
    selection: Selection,
    context: m.PositionContext,
    evaluation_at: datetime,
    age_limit: int | None,
    group: OfferGroup,
    own_ti: m.TradeItemRead,
    own_identity_unresolved: bool,
) -> tuple[m.CostBasis, Fraction | None]:
    basis = observation_basis(db, selection, group)
    usable = check_selection(selection, basis, context=context, evaluation_at=evaluation_at, age_limit=age_limit)
    for code in group.issues:
        issue_ids = (*group.offer_ids, *group.relation_ids)
        if code == "possible_duplicate":
            issue_ids += group.possible_offer_ids
        basis.reasons.append(reason(code, "offer", *dict.fromkeys(issue_ids)))
    if own_identity_unresolved:
        basis.reasons.append(reason("own_identity_unresolved", "position", context.position_id))
    if not usable or group.issues or own_identity_unresolved:
        return basis, None

    ti_ids = set()
    has_identity_issue = False
    for fact in selection.latest:
        identity = resolve_identity(db, fact.row, fact.report, evaluation_at, offer_ids=group.offer_ids)
        basis.identity_decision_ids.extend(identity.decision_ids)
        basis.external_identity_report_ids.extend(identity.report_ids)
        basis.external_identity_resolution_ids.extend(identity.resolution_ids)
        basis.variant_change_ids.extend(identity.variant_change_ids)
        basis.reasons.extend(identity.reasons)
        has_identity_issue = has_identity_issue or bool(identity.reasons)
        if identity.ti_id is not None:
            ti_ids.add(identity.ti_id)
    for field in ("identity_decision_ids", "external_identity_report_ids", "external_identity_resolution_ids", "variant_change_ids"):
        setattr(basis, field, list(dict.fromkeys(getattr(basis, field))))
    if len(ti_ids) > 1:
        basis.reasons.append(reason("identity_conflict", "event", *fact_ids(selection.latest), *sorted(ti_ids)))
        return basis, None
    if has_identity_issue:
        return basis, None
    if not ti_ids:
        basis.reasons.append(reason("identity_unconfirmed", "offer", *group.offer_ids))
        return basis, None
    [ti_id] = ti_ids
    ti = trade_item_read(db, require_row(db, "trade_item", ti_id))
    set_catalog_basis(db, basis, ti)
    if ti.product_id != own_ti.product_id:
        basis.reasons.append(reason("identity_conflict", "offer", *group.offer_ids, ti_id, own_ti.product_id))
        return basis, None
    return basis, set_cost(basis, selection, context, ti, evaluation_at)


def candidate_event_applies(db, row, scope, context, evaluation_at) -> bool:
    event = event_read(db, row)
    for entry in effective_reports(db, event) or event.reports:
        report = entry.report
        at = m.value_of(report.observed_at)
        if (
            (at is None or datetime.fromisoformat(at) <= evaluation_at)
            and scope_problem(report.context.scope, context.scope) != "different_context"
            and scope_membership(scope, event_link_ids(db, event.event_id), report) != "no"
        ):
            return True
    return False


def applicable_candidates(
    db: Connection, position_ids: tuple[str, ...], context: m.PositionContext, evaluation_at: datetime,
) -> dict[str, list[str]]:
    candidates = {}
    rows = (
        row for position_id in position_ids for row in db.execute(
            "SELECT * FROM candidate_link AS link WHERE position_id = ? AND NOT EXISTS"
            " (SELECT 1 FROM candidate_link_dismissal WHERE candidate_id = link.id) ORDER BY link.id",
            (position_id,),
        )
    )
    for candidate in rows:
        scope = scope_type.validate_json(candidate["scope"])
        offer_id = candidate["offer_id"]
        if isinstance(scope, VariantInterval):
            requested_variant = m.value_of(context.scope.variant_scope)
            compatible = not isinstance(requested_variant, m.ScopeExact) or requested_variant.key == scope.variant_signature.key
            if not compatible:
                continue
            if inside(evaluation_at, bounds(scope)):
                candidates.setdefault(offer_id, []).append(candidate["id"])
                continue
        rows = select_rows(db, "SELECT * FROM observation_event", offer_id=offer_id)
        if any(candidate_event_applies(db, row, scope, context, evaluation_at) for row in rows):
            candidates.setdefault(offer_id, []).append(candidate["id"])
    return candidates


def evaluate(db: Connection, body: m.ComparisonRequest) -> m.Evaluation:
    moment = body.evaluation_at if body.evaluation_at is not None else now()
    evaluation_at = datetime.fromisoformat(moment)
    return m.Evaluation(
        evaluation_at=moment,
        aggregate=body.aggregate,
        threshold=body.threshold_pct,
        max_age=m.AgeLimits(own_seconds=body.own_max_age_seconds, external_seconds=body.external_max_age_seconds),
        source_scope=body.external_sources,
        positions=[evaluate_position(db, body, context, evaluation_at) for context in body.positions],
    )


def evaluate_position(
    db: Connection, body: m.ComparisonRequest, context: m.PositionContext, evaluation_at: datetime,
) -> m.PositionEvaluation:
    position = require_active_position(db, context.position_id)
    _, identity_state = position_state(db, context.position_id)
    own_ti = trade_item_read(db, require_row(db, "trade_item", position_ti(db, position)))
    position_ids = position_group(db, position["id"])
    own_events = [
        row for position_id in position_ids
        for row in select_rows(db, "SELECT * FROM observation_event", position_id=position_id)
    ]
    own_basis, own_cost, own_identity_unresolved = assess_own(
        db, select_latest(db, own_events, context, evaluation_at), context,
        evaluation_at, m.value_of(body.own_max_age_seconds), own_ti, identity_state,
    )

    decision_offers = db.execute(
        "WITH decisions AS ("
        " SELECT offer_id, NULL AS external_item_id, ti_id FROM identity_decision"
        " UNION ALL SELECT offer_id, external_item_id, ti_id FROM scoped_identity_decision"
        ") SELECT DISTINCT offer.id FROM decisions"
        " JOIN offer ON decisions.offer_id = offer.id OR decisions.external_item_id = offer.external_item_id"
        " JOIN trade_item ON trade_item.id = decisions.ti_id WHERE trade_item.product_id = ?",
        (own_ti.product_id,),
    )
    candidate_links = {} if own_identity_unresolved else applicable_candidates(db, position_ids, context, evaluation_at)
    candidates = {row["id"] for row in decision_offers} | candidate_links.keys()
    sources = dict(db.execute(
        "SELECT offer.id, external_item.source FROM offer JOIN external_item ON external_item.id = offer.external_item_id"
    ))
    assessments = []
    eligible_costs = []
    for group in offer_groups(db, sorted(candidates)):
        if body.external_sources is not None and not any(
            sources[offer_id] in body.external_sources for offer_id in group.offer_ids
        ):
            continue
        events = [
            row for offer_id in group.offer_ids
            for row in select_rows(db, "SELECT * FROM observation_event", offer_id=offer_id)
        ]
        basis, cost = assess_offer(
            db, select_latest(db, events, context, evaluation_at), context, evaluation_at,
            m.value_of(body.external_max_age_seconds), group, own_ti, own_identity_unresolved,
        )
        basis.candidate_ids = [record_id for offer_id in group.offer_ids for record_id in candidate_links.get(offer_id, [])]
        if basis.candidate_ids and all(
            item.code in {"no_collected_evidence", "future_observation", "different_context"}
            for item in basis.reasons
        ) and basis.event_id is None:
            basis.reasons = [item for item in basis.reasons if item.code != "no_collected_evidence"]
            basis.reasons.append(reason("identity_unconfirmed", "offer", *group.offer_ids, *basis.candidate_ids))
        assessments.append(basis)
        if cost is not None:
            eligible_costs.append(cost)

    reference = None
    delta = None
    significant = None
    reasons = list(own_basis.reasons) if own_cost is None else []
    search_evidence = []
    if not own_identity_unresolved and request_context_problem(context) is None:
        search_evidence = applicable_evidence(db, position_ids, context, evaluation_at, body.external_sources, assessments)
    reasons.extend(
        reason(f"{row.outcome}_in_reported_scope", "position", row.position_id, row.evidence_id)
        for row in search_evidence
    )
    aggregate = m.value_of(body.aggregate)
    if not eligible_costs:
        reasons.append(reason("no_eligible_offers", "position", context.position_id))
        if not search_evidence and not assessments:
            reasons.append(reason("no_collected_evidence", "position", context.position_id))
    elif aggregate is None:
        reasons.append(reason("aggregate_unknown", "field", context.position_id))
    elif aggregate == "mean":
        reference = sum(eligible_costs, Fraction(0)) / len(eligible_costs)
    elif aggregate == "min":
        reference = min(eligible_costs)
    elif aggregate == "max":
        reference = max(eligible_costs)
    else:
        reference = median(eligible_costs)
    if own_cost is not None and own_cost <= 0:
        reasons.append(reason("own_basis_nonpositive", "position", context.position_id, own_basis.event_id))
    elif reference is not None and own_cost is not None:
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
    return m.PositionEvaluation(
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
        search_evidence_ids=[row.evidence_id for row in search_evidence],
        reasons=reasons,
        reference_note="One eligible offer." if reference is not None and len(eligible_costs) == 1 else None,
    )
