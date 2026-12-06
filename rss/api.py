from contextlib import asynccontextmanager
from pathlib import Path
import sqlite3
from typing import Literal

from fastapi import APIRouter, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import TypeAdapter
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import models as m
from . import records as r
from . import catalog_i2 as c
from . import catalog_corrections as cc
from . import event_links as e
from . import history
from . import identity
from . import identity_models as i
from . import observation_resolutions as o
from . import offer_relations as f
from . import search
from .evaluation import evaluate
from .storage import advance_revision, connection, revision, schema_version, transaction, verify_schema


API_PREFIX = "/api/v1"
UI_PREFIX = "/ui"
UI_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


class ExternalItemInput(m.ExternalItemSpec):
    identity_report: i.ExternalIdentityReport | None = None


class OfferInput(m.OfferSpec):
    identity_report: i.ExternalIdentityReport | None = None


class CandidateInput(m.Model):
    position_id: m.ID
    offer_id: m.ID
    scope: i.DecisionScope
    evidence: m.Evidence


class CandidateWrite(m.Model):
    candidate_id: m.ID


class CandidateRead(CandidateInput, CandidateWrite):
    pass


candidate_scope_type = TypeAdapter(i.DecisionScope)


def register_candidate(db, body: CandidateInput) -> CandidateWrite:
    cc.require_active_position(db, body.position_id)
    subject = i.Subject(kind="offer", id=body.offer_id)
    identity.require_subject(db, subject)
    identity.verify_scope(db, subject, body.scope)
    candidate_id = r.new_id()
    db.execute(
        "INSERT INTO candidate_link VALUES (?, ?, ?, ?, ?)",
        (candidate_id, body.position_id, body.offer_id, body.scope.model_dump_json(), r.encode_evidence(body.evidence)),
    )
    return CandidateWrite(candidate_id=candidate_id)


def with_identity_report(db, row, kind, subject_id, report):
    if report is None:
        return row
    saved = identity.register_external_identity(db, i.Subject(kind=kind, id=subject_id), report)
    outcome = saved.outcome
    if outcome == "new" and row.outcome != "new":
        outcome = "updated"
    return row.model_copy(update={
        "outcome": outcome, "identity_report_id": saved.report_id, "issues": saved.issues,
    })


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    error = m.ErrorResponse(error=m.ErrorInfo(code=code, message=message))
    return JSONResponse(status_code=status_code, content=error.model_dump())


def create_app(db_path: Path) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with connection(db_path) as db, transaction(db):
            verify_schema(db)
        yield

    app = FastAPI(
        title="RSS",
        version="0.1.0-i4",
        docs_url=None,
        redoc_url=None,
        redirect_slashes=False,
        debug=False,
        lifespan=lifespan,
    )

    app.mount("/swagger-ui", StaticFiles(directory=Path(__file__).with_name("swagger_ui")), name="swagger-ui")

    ui_dist = Path(__file__).with_name("ui_dist")
    ui_installed = (ui_dist / "index.html").is_file() and (ui_dist / "assets").is_dir()

    if ui_installed:
        @app.get(UI_PREFIX, include_in_schema=False)
        async def ui_entry():
            return RedirectResponse(f"{UI_PREFIX}/")

        app.mount(UI_PREFIX, StaticFiles(directory=ui_dist, html=True), name="ui")
    else:
        @app.get(UI_PREFIX, include_in_schema=False)
        @app.get(f"{UI_PREFIX}/", include_in_schema=False)
        async def missing_ui():
            return error_response(404, "ui_not_built", "Build the frontend to enable the RSS UI.")

    @app.get("/docs", include_in_schema=False)
    async def swagger_ui():
        response = get_swagger_ui_html(
            openapi_url="/openapi.json",
            title="RSS - Swagger UI",
            swagger_js_url="/swagger-ui/swagger-ui-bundle.js",
            swagger_css_url="/swagger-ui/swagger-ui.css",
            swagger_favicon_url="/swagger-ui/favicon-32x32.png",
            swagger_ui_parameters={"validatorUrl": None},
        )
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @app.middleware("http")
    async def sanitize_internal_errors(request: Request, call_next):
        try:
            api_request = request.scope["path"].startswith(f"{API_PREFIX}/")
            if api_request and request.method not in ("GET", "HEAD", "OPTIONS"):
                origins = request.headers.getlist("origin")
                if origins and origins != [f"{request.url.scheme}://{request.url.netloc}"]:
                    return error_response(403, "cross_origin_write", "Write requests must come from the RSS origin.")
            return await call_next(request)
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            if code is not None and code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return error_response(503, "database_busy", "Database is busy. Retry after reading the current state.")
        except Exception:
            pass
        return error_response(500, "internal_error", "The operation could not be completed.")

    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"], www_redirect=False,
    )

    @app.middleware("http")
    async def browser_headers(request: Request, call_next):
        response = await call_next(request)
        path = request.scope["path"]
        if path == API_PREFIX or path.startswith(f"{API_PREFIX}/"):
            response.headers["Cache-Control"] = "no-store"
        if path == UI_PREFIX or path.startswith(f"{UI_PREFIX}/"):
            response.headers["Content-Security-Policy"] = UI_CSP
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        return error_response(422, "invalid_request", "The request does not match the API schema.")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return error_response(exc.status_code, "http_error", "The requested HTTP operation is unavailable.")

    @app.exception_handler(r.CommandError)
    async def command_error(request: Request, exc: r.CommandError):
        return JSONResponse(
            status_code=exc.status_code,
            content=m.ErrorResponse(error=exc.error).model_dump(),
        )

    router = APIRouter(
        prefix=API_PREFIX,
        responses={code: {"model": m.ErrorResponse} for code in (404, 409, 422, 500, 503)},
    )

    def read(operation, **references):
        with connection(db_path) as db, transaction(db):
            current = revision(db)
            for table, record_id in references.items():
                if record_id is not None:
                    r.require_row(db, table, record_id)
            result = operation(db)
        return {"data": result, "revision": current}

    def write(operation, body, response: Response):
        with connection(db_path) as db, transaction(db, write=True):
            result = operation(db, body)
            outcome = getattr(result, "outcome", "new")
            current = revision(db) if outcome == "repeated" else advance_revision(db)
        response.status_code = 201 if outcome == "new" else 200
        return {"data": result, "revision": current}

    @router.get("/health", response_model=m.Response[m.Health])
    def health():
        def check(db):
            verify_schema(db)
            return m.Health(status="ready", schema_version=schema_version(db))

        return read(check)

    @router.post(
        "/external/items", status_code=201, response_model=m.Response[m.ItemWrite],
        responses={200: {"model": m.Response[m.ItemWrite]}},
    )
    def post_item(body: ExternalItemInput, response: Response):
        def register(db, payload):
            report = payload.identity_report
            row = r.register_item(db, payload, has_identity_report=report is not None)
            return with_identity_report(db, row, "item", row.external_item_id, report)

        return write(register, body, response)

    @router.get("/external/items", response_model=m.Response[list[m.ItemRead]])
    def get_items(id: m.ID | None = Query(None), source: m.Text | None = Query(None)):
        return read(lambda db: [
            r.item_read(row)
            for row in r.select_rows(db, "SELECT * FROM external_item", id=id, source=source)
        ], external_item=id)

    @router.post(
        "/external/offers", status_code=201, response_model=m.Response[m.OfferWrite],
        responses={200: {"model": m.Response[m.OfferWrite]}},
    )
    def post_offer(body: OfferInput, response: Response):
        def register(db, payload):
            report = payload.identity_report
            row = r.register_offer(db, payload, has_identity_report=report is not None)
            row = with_identity_report(db, row, "offer", row.offer_id, report)
            return row.model_copy(update={"possible_duplicate_offer_ids": f.possible_offer_duplicates(db, row.offer_id)})

        return write(register, body, response)

    @router.get("/external/offers", response_model=m.Response[list[m.OfferRead]])
    def get_offers(
        id: m.ID | None = Query(None),
        item_id: m.ID | None = Query(None),
        source: m.Text | None = Query(None),
    ):
        query = "SELECT offer.*, external_item.source FROM offer JOIN external_item ON offer.external_item_id = external_item.id"
        return read(lambda db: [
            r.offer_read(row).model_copy(update={"possible_duplicate_offer_ids": f.possible_offer_duplicates(db, row["id"])})
            for row in r.select_rows(db, query, **{"offer.id": id, "external_item_id": item_id, "source": source})
        ], offer=id, external_item=item_id)

    @router.post(
        "/observations", status_code=201, response_model=m.Response[m.ObservationWrite],
        responses={200: {"model": m.Response[m.ObservationWrite]}},
    )
    def post_observation(body: m.ObservationInput, response: Response):
        return write(r.register_observation, body, response)

    @router.post("/corrections/observations", status_code=201, response_model=m.Response[o.CorrectionWrite])
    def post_observation_correction(body: o.CorrectionInput, response: Response):
        return write(o.correct_observation, body, response)

    @router.get("/observations", response_model=m.Response[list[m.EventRead]])
    def get_observations(
        event_id: m.ID | None = Query(None),
        subject_kind: m.ObservationSubject.__annotations__["kind"] | None = Query(None),
        subject_id: m.ID | None = Query(None),
    ):
        if (subject_kind is None) != (subject_id is None):
            raise r.CommandError(422, "invalid_subject_filter", "Provide both subject kind and subject ID.")
        offer_id = subject_id if subject_kind == "offer" else None
        position_id = subject_id if subject_kind == "position" else None
        return read(lambda db: [
            r.event_read(db, row)
            for row in r.select_rows(
                db, "SELECT * FROM observation_event", id=event_id,
                offer_id=offer_id, position_id=position_id,
            )
        ], observation_event=event_id, offer=offer_id, assortment_position=position_id)

    @router.post(
        "/catalog/admissions", status_code=201, response_model=m.Response[m.AdmissionWrite],
        responses={200: {"model": m.Response[m.AdmissionWrite]}},
    )
    def post_admission(body: m.AdmissionInput, response: Response):
        return write(r.admit, body, response)

    @router.post("/catalog/candidates", response_model=m.Response[c.CatalogCandidatesRead])
    def post_catalog_candidates(body: c.CatalogCandidatesInput):
        return read(lambda db: c.catalog_candidates(db, body))

    @router.post("/corrections/catalog", status_code=201,
                 response_model=m.Response[c.IdentifierCorrectionWrite | cc.CorrectionWrite | e.EventLinkWrite])
    def post_catalog_correction(
        body: c.IdentifierCorrectionInput | cc.CorrectPropertiesInput | cc.RetireDuplicateInput
        | cc.PositionDuplicateInput | cc.RelinkPositionInput | cc.ResolvePositionInput | e.LinkSameEventInput,
        response: Response,
    ):
        if isinstance(body, c.IdentifierCorrectionInput):
            operation = c.correct_identifier
        elif isinstance(body, e.LinkSameEventInput):
            operation = e.link_same_event
        else:
            operation = cc.correct_catalog
        return write(operation, body, response)

    @router.get("/history", response_model=m.Response[history.HistoryRead])
    def get_history(entity_type: history.EntityType, id: m.ID):
        return read(lambda db: history.read_history(db, entity_type, id))

    @router.post("/catalog/trade-items/{ti_id}/retirement", status_code=201,
                 response_model=m.Response[c.TradeItemRetirementWrite])
    def post_trade_item_retirement(ti_id: m.ID, body: c.TradeItemRetirementInput, response: Response):
        return write(lambda db, payload: c.retire_trade_item(db, ti_id, payload), body, response)

    @router.get("/catalog", response_model=m.Response[m.CatalogRead])
    def get_catalog(id: m.ID | None = Query(None)):
        def catalog(db):
            if id is None:
                products = r.select_rows(db, "SELECT * FROM product")
                trade_items = r.select_rows(db, "SELECT * FROM trade_item")
            else:
                trade_items = db.execute(
                    "SELECT * FROM trade_item WHERE id = ? OR product_id = ? ORDER BY id", (id, id),
                ).fetchall()
                product_id = trade_items[0]["product_id"] if trade_items else id
                products = r.select_rows(db, "SELECT * FROM product", id=product_id)
                if not products:
                    raise r.CommandError(404, "record_not_found", "The requested record does not exist.")
            return m.CatalogRead(
                products=[r.product_read(db, row) for row in products],
                trade_items=[r.trade_item_read(db, row) for row in trade_items],
            )

        return read(catalog)

    @router.post("/assortment/decisions", status_code=201,
                 response_model=m.Response[m.AssortmentWrite | c.PositionChangeWrite])
    def post_position(body: m.AssortmentInput | c.AssortmentChangeInput, response: Response):
        operation = r.include_position if isinstance(body, m.AssortmentInput) else c.change_position
        return write(operation, body, response)

    @router.get("/assortment", response_model=m.Response[list[m.PositionRead]])
    def get_assortment(id: m.ID | None = Query(None), state: Literal["active", "retired"] | None = Query(None)):
        def assortment(db):
            positions = [
                r.position_read(db, row)
                for row in r.select_rows(db, "SELECT * FROM assortment_position", id=id)
            ]
            return [position for position in positions if state is None or position.state == state]

        return read(assortment, assortment_position=id)

    @router.post("/identity/decisions", status_code=201, response_model=m.Response[i.IdentityWrite])
    def post_decision(body: i.IdentityInput, response: Response):
        return write(identity.confirm_identity, body, response)

    @router.get("/identity/decisions", response_model=m.Response[list[i.IdentityRead]])
    def get_decisions(
        id: m.ID | None = Query(None),
        ti_id: m.ID | None = Query(None),
        subject_id: m.ID | None = Query(None),
        subject_kind: Literal["item", "offer"] = Query("offer"),
    ):
        def read_decisions(db):
            subject = i.Subject(kind=subject_kind, id=subject_id) if subject_id is not None else None
            if subject is not None:
                identity.require_subject(db, subject)
            if id is not None and not identity.list_identity_decisions(db, decision_id=id):
                raise r.CommandError(404, "record_not_found", "The requested record does not exist.")
            return identity.list_identity_decisions(db, subject=subject, ti_id=ti_id, decision_id=id)

        return read(read_decisions, trade_item=ti_id)

    @router.post("/identity/candidates", status_code=201, response_model=m.Response[CandidateWrite])
    def post_candidate(body: CandidateInput, response: Response):
        return write(register_candidate, body, response)

    @router.get("/identity/candidates", response_model=m.Response[list[CandidateRead]])
    def get_candidates(
        id: m.ID | None = Query(None), position_id: m.ID | None = Query(None), offer_id: m.ID | None = Query(None),
    ):
        return read(lambda db: [
            CandidateRead(candidate_id=row["id"], position_id=row["position_id"], offer_id=row["offer_id"],
                          scope=candidate_scope_type.validate_json(row["scope"]),
                          evidence=r.decode_evidence(row["evidence"]))
            for row in r.select_rows(db, "SELECT * FROM candidate_link", id=id, position_id=position_id, offer_id=offer_id)
        ], candidate_link=id, assortment_position=position_id, offer=offer_id)

    @router.post("/external/identity-reports", status_code=201, response_model=m.Response[i.ExternalIdentityWrite])
    def post_external_identity(body: i.ExternalIdentityInput, response: Response):
        return write(lambda db, payload: identity.register_external_identity(db, payload.subject, payload.report),
                     body, response)

    @router.get("/external/identity-reports", response_model=m.Response[i.ExternalIdentityRead])
    def get_external_identity(
        id: m.ID | None = Query(None), subject_id: m.ID | None = Query(None),
        subject_kind: Literal["item", "offer"] = Query("offer"),
    ):
        def read_external(db):
            subject = i.Subject(kind=subject_kind, id=subject_id) if subject_id is not None else None
            if subject is not None:
                identity.require_subject(db, subject)
            return identity.list_external_identity(db, subject=subject, report_id=id)

        return read(read_external, external_identity_report=id)

    @router.post("/corrections/external-identity", status_code=201,
                 response_model=m.Response[i.ExternalIdentityCorrectionWrite])
    def post_external_identity_correction(body: i.ExternalIdentityCorrectionInput, response: Response):
        return write(identity.correct_external_identity, body, response)

    @router.post("/offer-relations", status_code=201, response_model=m.Response[f.OfferRelationWrite])
    def post_offer_relation(body: f.OfferRelationInput, response: Response):
        return write(f.add_offer_relation, body, response)

    @router.get("/offer-relations", response_model=m.Response[list[f.OfferRelationRead]])
    def get_offer_relations(offer_id: m.ID | None = Query(None)):
        return read(lambda db: f.list_offer_relations(db, offer_id), offer=offer_id)

    @router.post("/search-evidence", status_code=201, response_model=m.Response[search.SearchWrite])
    def post_search_evidence(body: search.SearchInput, response: Response):
        return write(search.record_search, body, response)

    @router.get("/search-evidence", response_model=m.Response[list[search.SearchRead]])
    def get_search_evidence(position_id: m.ID | None = Query(None), source: m.Text | None = Query(None)):
        return read(lambda db: search.read_search(db, position_id, source), assortment_position=position_id)

    @router.post("/price-evaluations", response_model=m.Response[m.Evaluation])
    def post_evaluation(body: m.ComparisonRequest):
        return read(lambda db: evaluate(db, body))

    app.include_router(router)
    return app
