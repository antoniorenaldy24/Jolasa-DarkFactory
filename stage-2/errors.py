"""HTTP errors used by the Exposure service."""


class ApiError(Exception):
    """An error that has a documented HTTP status and machine-readable code."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def body(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


def validation(message: str = "invalid request") -> ApiError:
    return ApiError(422, "validation_failed", message)


def not_found(message: str = "resource not found") -> ApiError:
    return ApiError(404, "not_found", message)


def conflict(code: str, message: str) -> ApiError:
    return ApiError(409, code, message)
