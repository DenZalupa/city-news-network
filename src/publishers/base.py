"""Base publisher interface and result model."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional

from src.models import CityConfig, DraftRecord


@dataclass
class PublishResult:
    """Outcome from publishing a draft to a target backend."""

    publisher: str
    success: bool
    destination: str
    external_id: Optional[str] = None
    details: str = ""


class BasePublisher(ABC):
    """Abstract publisher interface for approved city news drafts."""

    name: str = "base"

    @abstractmethod
    def publish(self, draft: DraftRecord, city: CityConfig) -> PublishResult:
        """Deliver an approved draft to the configured destination."""
