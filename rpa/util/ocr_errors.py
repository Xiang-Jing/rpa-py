from __future__ import annotations


class OcrProviderError(RuntimeError):
    pass


class OcrTransportError(OcrProviderError):
    pass


class OcrAuthenticationError(OcrProviderError):
    pass


class OcrServiceError(OcrProviderError):
    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
