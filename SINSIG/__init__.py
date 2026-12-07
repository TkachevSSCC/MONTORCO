"""Клиент интеграции внешнего источника событий с SIGMA."""

from .client import SigmaClient, SigmaError

__all__ = ["SigmaClient", "SigmaError"]
