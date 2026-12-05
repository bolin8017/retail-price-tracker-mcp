from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .adapters import ADAPTERS, choose_adapter, get_adapter
from .db import TrackerDB
from .models import Product, is_in_stock
from .ocr import OCRProvider, default_ocr_provider, parse_price_hint, query_from_ocr

# Failures the caller can act on (unknown product id or URL, missing image, OCR
# extra not installed). Front ends report these as a message to whoever made
# the call; anything else is a bug and keeps its traceback.
EXPECTED_ERRORS: tuple[type[Exception], ...] = (ValueError, FileNotFoundError, RuntimeError)


class TrackerService:
    def __init__(self, db: TrackerDB, ocr_provider: OCRProvider | None = None):
        self.db = db
        self.ocr_provider = ocr_provider

    def add_product(
        self,
        url: str,
        target_price: int | None = None,
        notify_on_sale: bool | None = None,
        sizes: list[str] | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        adapter = choose_adapter(url)
        # Re-adding a tracked URL is an idempotent re-track: fields the caller
        # did not provide must keep their stored values, not reset to defaults.
        existing = self.db.get_product_by_url(url)
        if existing is not None:
            name = name if name is not None else existing.name
            target_price = target_price if target_price is not None else existing.target_price
            notify_on_sale = (
                notify_on_sale if notify_on_sale is not None else existing.notify_on_sale
            )
            sizes = sizes if sizes is not None else existing.sizes
        product = Product(
            id=None,
            url=url,
            adapter=adapter.name,
            name=name,
            target_price=target_price,
            notify_on_sale=True if notify_on_sale is None else notify_on_sale,
            sizes=sizes or [],
        )
        saved = self.db.add_product(product)
        return self._product_to_dict(saved)

    def list_products(self, active_only: bool = True) -> dict[str, Any]:
        return {"products": [self._product_to_dict(p) for p in self.db.list_products(active_only)]}

    def check_product(self, product_id: int) -> dict[str, Any]:
        product = self.db.get_product(product_id)
        if product is None:
            raise ValueError(f"Product not found: {product_id}")
        adapter = get_adapter(product.adapter)
        # Read the last recorded stock observation before this one is
        # persisted, so we can detect transitions such as a restock. Checks
        # that learned nothing (stock_status NULL) are skipped.
        previous_stock = self.db.last_stock_status(product_id)
        previous_sale_label = self.db.last_sale_label(product_id)
        result = adapter.check(product)
        events = list(result.events)
        if (
            product.current_price is not None
            and result.current_price is not None
            and result.current_price < product.current_price
        ):
            events.append({"event_type": "price_drop"})
        # Events are edge-triggered: they fire when a state is entered, not on
        # every check while it persists, so a cron summary stays silent when
        # nothing changed.
        if (
            product.target_price is not None
            and result.current_price is not None
            and result.current_price <= product.target_price
            and (product.current_price is None or product.current_price > product.target_price)
        ):
            events.append({"event_type": "below_target"})
        if (
            previous_stock is not None
            and not is_in_stock(previous_stock)
            and is_in_stock(result.stock_status)
        ):
            events.append({"event_type": "restock"})
        if (
            previous_stock is not None
            and is_in_stock(previous_stock)
            and result.stock_status is not None
            and not is_in_stock(result.stock_status)
        ):
            events.append({"event_type": "stock_status", "stock_status": result.stock_status})
        # The adapter reports a sale label on every check while it is shown;
        # keep the event only when the label appears or changes.
        if not product.notify_on_sale or result.sale_label == previous_sale_label:
            events = [event for event in events if event.get("event_type") != "sale_label"]
        result = type(result)(**{**asdict(result), "events": events})
        self.db.record_check(result)
        return asdict(result)

    def check_all(self) -> dict[str, Any]:
        checked = 0
        results = []
        errors = []
        for product in self.db.list_products(active_only=True):
            checked += 1
            try:
                results.append(self.check_product(product.id or 0))
            except Exception as exc:  # noqa: BLE001 - surface per-product errors to MCP caller
                errors.append({"product_id": product.id, "error": str(exc)})
        events = [event for result in results for event in result.get("events", [])]
        return {"checked": checked, "results": results, "events": events, "errors": errors}

    def price_history(self, product_id: int, days: int = 90) -> dict[str, Any]:
        cutoff = (datetime.now(UTC) - timedelta(days=days)).replace(microsecond=0).isoformat()
        history = self.db.history(product_id, limit=None, since=cutoff)
        return {"product_id": product_id, "days": days, "history": history}

    def remove_product(self, product_id: int) -> dict[str, Any]:
        removed = self.db.deactivate_product(product_id)
        return {"product_id": product_id, "removed": removed}

    def resolve_product(self, query: str, limit: int = 5) -> dict[str, Any]:
        candidates: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for adapter in ADAPTERS:
            try:
                candidates.extend(adapter.resolve(query, limit=limit))
            except Exception as exc:  # noqa: BLE001 - expose adapter lookup failures to callers
                errors.append({"adapter": adapter.name, "error": str(exc)})
        return {"query": query, "candidates": candidates[:limit], "errors": errors}

    def resolve_product_from_image(self, image_path: str, limit: int = 5) -> dict[str, Any]:
        path = Path(image_path).expanduser()
        if not path.exists():
            raise FileNotFoundError(str(path))

        provider = self.ocr_provider or default_ocr_provider()
        ocr_result = provider.extract_text(path)
        query = query_from_ocr(ocr_result.text_lines)
        if query:
            resolved = self.resolve_product(query, limit=limit)
        else:
            resolved = {
                "query": query,
                "candidates": [],
                "errors": [{"adapter": "ocr", "error": "OCR produced no searchable text."}],
            }
        return {
            "ocr": {
                "provider": ocr_result.provider,
                "text_lines": ocr_result.text_lines,
                "price_hint": parse_price_hint(ocr_result.text_lines),
                "query": query,
            },
            **resolved,
        }

    @staticmethod
    def _product_to_dict(product: Product) -> dict[str, Any]:
        return asdict(product)
