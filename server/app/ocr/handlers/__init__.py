from __future__ import annotations

from app.ocr.handlers.base import BaseOCRHandler

PLANNED_DOC_TYPES: dict[str, str] = {
    "lottery_sheet": "Handwritten daily scratch-off sheet (slots 1-80)",
    "terminal_summary": "Texas Lottery daily terminal summary thermal tape",
    "activated_packs": "Texas Lottery weekly scratch ticket activated pack report",
    "lottery_inventory": "Texas Lottery scratch ticket inventory summary",
    "gas_report": "Gas close day report (supports overlapping multi-photo tapes)",
    "pos_report": "Store POS terminal report (1 full or 2 overlapping photos)",
    "cigarette_fill": "Daily cigarette carton fill sheet (+ lotto/paid-out notes)",
    "vendor_invoice": "Multi-page vendor delivery invoice (Phase 3/4)",
    "office_carton_scan": "Office-room sealed cigarette carton count assist (Phase 3)",
}

HANDLERS: dict[str, BaseOCRHandler] = {}


def register_handler(handler: BaseOCRHandler) -> None:
    HANDLERS[handler.doc_type] = handler


def get_handler(doc_type: str) -> BaseOCRHandler | None:
    return HANDLERS.get(doc_type)


def register_default_handlers() -> None:
    """Auto-register all ready OCR plugin handlers once at startup."""
    from app.ocr.handlers.activated_packs import ActivatedPacksHandler
    from app.ocr.handlers.cigarette_fill import CigaretteFillHandler
    from app.ocr.handlers.gas_report import GasReportHandler
    from app.ocr.handlers.lottery_inventory import LotteryInventoryHandler
    from app.ocr.handlers.lottery_sheet import LotterySheetHandler
    from app.ocr.handlers.pos_report import POSReportHandler
    from app.ocr.handlers.terminal_summary import TerminalSummaryHandler

    for cls in (
        LotterySheetHandler,
        TerminalSummaryHandler,
        ActivatedPacksHandler,
        LotteryInventoryHandler,
        GasReportHandler,
        POSReportHandler,
        CigaretteFillHandler,
    ):
        register_handler(cls())


def list_supported_doc_types() -> list[dict[str, object]]:
    all_keys = list(dict.fromkeys([*PLANNED_DOC_TYPES.keys(), *HANDLERS.keys()]))
    return [
        {
            "doc_type": key,
            "description": HANDLERS[key].description if key in HANDLERS else PLANNED_DOC_TYPES[key],
            "ready": key in HANDLERS,
            "supports_multi_photo": HANDLERS[key].supports_multi_photo
            if key in HANDLERS
            else key in {"gas_report", "pos_report", "vendor_invoice", "office_carton_scan"},
        }
        for key in all_keys
    ]
