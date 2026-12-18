"""One error type and one way to render it."""
from fastapi.responses import JSONResponse

from refapp.config import SETTINGS


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


def not_found(what: str) -> ApiError:
    return ApiError(404, "not_found", f"{what} not found")


def invalid(message: str) -> ApiError:
    return ApiError(422, "invalid_request", message)


def render(err: ApiError) -> JSONResponse:
    if SETTINGS.has("CR4"):
        body = {"type": f"https://frontier-gap.dev/errors/{err.code}", "title": err.code.replace("_", " ").capitalize(),
                "status": err.status, "detail": err.message, "code": err.code, **err.extra}
        return JSONResponse(body, status_code=err.status, media_type="application/problem+json")
    return JSONResponse({"error": err.code, "message": err.message, **err.extra}, status_code=err.status)
