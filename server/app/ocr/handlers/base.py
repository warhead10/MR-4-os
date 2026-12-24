from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class OCRResult:
    parsed: dict[str, Any]
    raw_response: str
    model_used: str
    checksum_ok: bool | None = None
    warnings: list[str] = field(default_factory=list)


class BaseOCRHandler(ABC):
    """Plugin interface for every document type in Mr4 Mart OS.

    Phase 2+ simply drops a new subclass into app/ocr/handlers/ and registers it:
      - lottery_sheet      (Phase 2)
      - terminal_summary   (Phase 2)
      - activated_packs    (Phase 2)
      - gas_report         (Phase 2)
      - pos_report         (Phase 2)
      - cigarette_fill     (Phase 3)
      - vendor_invoice     (Phase 3 & 4)
      - office_carton_scan (Phase 3)
    """

    doc_type: str
    description: str
    supports_multi_photo: bool = False

    @abstractmethod
    async def process(
        self,
        *,
        job_id: int,
        photo_paths: list[str],
        business_date: str | None,
    ) -> OCRResult:
        raise NotImplementedError
