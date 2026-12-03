from contextlib import asynccontextmanager
from pathlib import Path
import sqlite3

from fastapi import APIRouter, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from . import models as m
from . import records as r
from .evaluation import evaluate
from .storage import advance_revision, connection, revision, schema_version, transaction, verify_schema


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
        version="0.1.0-i1",
        docs_url=None,
        redoc_url=None,
        redirect_slashes=False,
        debug=False,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def sanitize_internal_errors(request: Request, call_next):
        try:
            return await call_next(request)
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            if code is not None and code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return error_response(503, "database_busy", "Database is busy. Retry after reading the current state.")
        except Exception:
            pass
        return error_response(500, "internal_error", "The operation could not be completed.")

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
        prefix="/api/v1",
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
    def post_item(body: m.ExternalItemSpec, response: Response):
        return write(r.register_item, body, response)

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
    def post_offer(body: m.OfferSpec, response: Response):
        return write(r.register_offer, body, response)

    @router.get("/external/offers", response_model=m.Response[list[m.OfferRead]])
    def get_offers(
        id: m.ID | None = Query(None),
        item_id: m.ID | None = Query(None),
        source: m.Text | None = Query(None),
    ):
        query = "SELECT offer.*, external_item.source FROM offer JOIN external_item ON offer.external_item_id = external_item.id"
        return read(lambda db: [
            r.offer_read(row)
            for row in r.select_rows(db, query, **{"offer.id": id, "external_item_id": item_id, "source": source})
        ], offer=id, external_item=item_id)

    @router.post(
        "/observations", status_code=201, response_model=m.Response[m.ObservationWrite],
        responses={200: {"model": m.Response[m.ObservationWrite]}},
    )
    def post_observation(body: m.ObservationInput, response: Response):
        return write(r.register_observation, body, response)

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
                products=[r.product_read(row) for row in products],
                trade_items=[r.trade_item_read(db, row) for row in trade_items],
            )

        return read(catalog)

    @router.post("/assortment/decisions", status_code=201, response_model=m.Response[m.AssortmentWrite])
    def post_position(body: m.AssortmentInput, response: Response):
        return write(r.include_position, body, response)

    @router.get("/assortment", response_model=m.Response[list[m.PositionRead]])
    def get_assortment(id: m.ID | None = Query(None)):
        return read(lambda db: [
            r.position_read(row)
            for row in r.select_rows(db, "SELECT * FROM assortment_position", id=id)
        ], assortment_position=id)

    @router.post("/identity/decisions", status_code=201, response_model=m.Response[m.IdentityWrite])
    def post_decision(body: m.IdentityInput, response: Response):
        return write(r.confirm_identity, body, response)

    @router.get("/identity/decisions", response_model=m.Response[list[m.IdentityRead]])
    def get_decisions(
        id: m.ID | None = Query(None),
        ti_id: m.ID | None = Query(None),
        subject_id: m.ID | None = Query(None),
    ):
        return read(lambda db: [
            r.identity_read(db, row)
            for row in r.select_rows(db, "SELECT * FROM identity_decision", id=id, ti_id=ti_id, offer_id=subject_id)
        ], identity_decision=id, trade_item=ti_id, offer=subject_id)

    @router.post("/price-evaluations", response_model=m.Response[m.Evaluation])
    def post_evaluation(body: m.ComparisonRequest):
        return read(lambda db: evaluate(db, body))

    app.include_router(router)
    return app
