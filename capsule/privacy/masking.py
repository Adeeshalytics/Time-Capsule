"""Keeping personal data out of logs."""

import logging
import re
from collections.abc import Collection

HIDDEN = "[hidden]"
# Phone numbers with a country code, and long runs of digits such as account numbers.
_PATTERNS = re.compile(r"\+\d{9,15}\b|(?<![\w.-])\d{10,19}(?![\w.-])")


class MaskingFormatter(logging.Formatter):
    """Masks the finished text, so tracebacks and database error details are covered too."""

    def __init__(self, inner: logging.Formatter, fields: Collection[str]) -> None:
        super().__init__()
        self._inner = inner
        names = "|".join(map(re.escape, sorted(fields)))
        self._fields = (
            re.compile(
                rf"""(["']?\b(?:{names})\b["']?\s*[:=]\s*)("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[^\s,}})]+)"""
            )
            if fields
            else None
        )

    def format(self, record: logging.LogRecord) -> str:
        return self.mask(self._inner.format(record))

    def mask(self, text: str) -> str:
        if self._fields is not None:
            text = self._fields.sub(rf"\g<1>{HIDDEN}", text)
        return _PATTERNS.sub(HIDDEN, text)


def mask_logs(fields: Collection[str]) -> None:
    """Mask everything this process logs, including through Uvicorn's own handlers."""
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
        )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    loggers = [root, *(logging.getLogger(name) for name in logging.root.manager.loggerDict)]
    for logger in loggers:
        for handler in logger.handlers:
            if not isinstance(handler.formatter, MaskingFormatter):
                inner = handler.formatter or logging.Formatter()
                handler.setFormatter(MaskingFormatter(inner, fields))
