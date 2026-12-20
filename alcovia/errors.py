"""Typed tool errors aligned with the assignment's HTTP response contract."""

ERROR_STATUS_CODES = {
    "forbidden": 403,
    "not_found": 404,
    "invalid_request": 400,
    "needs_clarification": 400,
}


class ToolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        if code not in ERROR_STATUS_CODES:
            raise ValueError(f"Unsupported error code: {code}")
        self.code = code
        self.message = message
        super().__init__(message)

    @property
    def status_code(self) -> int:
        return ERROR_STATUS_CODES[self.code]

    def to_response(self) -> dict:
        return {
            "ok": False,
            "error": {"code": self.code, "message": self.message},
        }
