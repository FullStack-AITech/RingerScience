"""HTTP layer: routing, validation errors and request logging. No business logic."""

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.config import dataset_path
from app.dataset import load_records
from app.llm import MockLLMClient
from app.retrieval import BM25Retriever
from app.schemas import DraftRequest, DraftResponse, ErrorResponse, Reference
from app.service import DraftService, GenerationFailedError, NoRelevantContentError

logger = logging.getLogger("app.api")


def build_default_service() -> DraftService:
    return DraftService(BM25Retriever(load_records(dataset_path())), MockLLMClient())


def create_app(service: DraftService | None = None) -> FastAPI:
    """Build the app. Tests pass their own service; otherwise the dataset is loaded at startup."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.service = service or build_default_service()
        yield

    app = FastAPI(title="Brand voice draft API", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request.state.request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["x-request-id"] = request.state.request_id
        logger.info(
            "request_id=%s method=%s path=%s status=%d duration_ms=%.1f",
            request.state.request_id,
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - started) * 1000,
        )
        return response

    def error(request: Request, status: int, code: str, message: str, details=()) -> JSONResponse:
        body = {
            "error": {
                "code": code,
                "message": message,
                "request_id": request.state.request_id,
                "details": list(details),
            }
        }
        return JSONResponse(status_code=status, content=body)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        details = [
            {"field": "body", "message": "The request body is not valid JSON."}
            if item["type"] == "json_invalid"
            else {
                "field": ".".join(str(part) for part in item["loc"] if part != "body") or "body",
                "message": item["msg"],
            }
            for item in exc.errors()
        ]
        return error(request, 422, "validation_error", "The request is invalid.", details)

    @app.exception_handler(NoRelevantContentError)
    async def no_relevant_content(request: Request, exc: NoRelevantContentError):
        message = f"{exc} Try a prompt that names a topic the client has published about."
        return error(request, 422, "no_relevant_content", message)

    @app.exception_handler(GenerationFailedError)
    async def generation_failed(request: Request, exc: GenerationFailedError):
        logger.error("request_id=%s generation failed: %r", request.state.request_id, exc.__cause__ or exc)
        return error(request, 502, "generation_failed", f"{exc} Please retry.")

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        logger.exception("request_id=%s unhandled error", request.state.request_id)
        return error(request, 500, "internal_error", "An unexpected error occurred.")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post(
        "/v1/drafts",
        response_model=DraftResponse,
        responses={422: {"model": ErrorResponse}, 502: {"model": ErrorResponse}},
    )
    def create_draft(body: DraftRequest, request: Request) -> DraftResponse:
        result = request.app.state.service.generate_draft(
            prompt=body.prompt,
            content_type=body.content_type,
            max_references=body.max_references,
        )
        logger.info(
            "request_id=%s content_type=%s prompt_chars=%d references=%s model=%s",
            request.state.request_id,
            result.content_type.value,
            len(body.prompt),  # the prompt itself may be confidential, so only its size is logged
            [item.record.record_id for item in result.references],
            result.model,
        )
        return DraftResponse(
            request_id=request.state.request_id,
            content_type=result.content_type,
            draft=result.draft,
            references=[Reference.from_scored(item) for item in result.references],
            model=result.model,
        )

    return app


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
app = create_app()
