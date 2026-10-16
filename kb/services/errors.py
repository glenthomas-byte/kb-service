"""Errors raised by services (plan 2.3). The API turns them into {code, message, hint} with an HTTP status;
MCP turns them into tool errors with the same text."""

STATUS = {"not_found": 404, "validation": 422, "conflict": 409, "locked": 423, "rate_limited": 429,
          "not_ready": 501, "forbidden": 403, "unauthorized": 401, "internal": 500}


class KbError(Exception):
    def __init__(self, code: str, message: str, hint: str | None = None):
        assert code in STATUS, code
        super().__init__(message)
        self.code, self.message, self.hint = code, message, hint

    @property
    def status(self) -> int:
        return STATUS[self.code]

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, **({"hint": self.hint} if self.hint else {})}


def not_found(what: str, hint: str | None = None) -> KbError:
    return KbError("not_found", f"{what} not found", hint)
