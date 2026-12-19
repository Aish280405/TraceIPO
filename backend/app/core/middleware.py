"""Request-context middleware: request id, access log, security headers."""

import time
import uuid

import structlog
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

log = structlog.get_logger("access")


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if 0 < len(incoming) <= 64 and incoming.isprintable() else uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        request.state.request_id = request_id
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            log.exception("request_failed", method=request.method, path=request.url.path)
            raise
        duration_ms = round((time.perf_counter() - start) * 1000, 1)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = response.headers.get("Cache-Control", "no-store")
        if request.url.path not in ("/health/live", "/health/ready"):
            log.info(
                "request",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                duration_ms=duration_ms,
            )
        return response


class UploadSizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject oversized uploads from the Content-Length header before the body is read."""

    def __init__(self, app, max_bytes: int):
        super().__init__(app)
        self.limit = max_bytes + 1024 * 1024  # allow for multipart framing and form fields

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.method == "POST" and request.url.path.endswith(("/documents", "/versions")):
            length = request.headers.get("content-length")
            if length and length.isdigit() and int(length) > self.limit:
                from fastapi.responses import JSONResponse

                request_id = structlog.contextvars.get_contextvars().get("request_id")
                body = {
                    "error": {
                        "code": "payload_too_large",
                        "message": "Upload exceeds the size limit",
                        "request_id": request_id,
                        "details": None,
                    }
                }
                return JSONResponse(body, status_code=413)
        return await call_next(request)
