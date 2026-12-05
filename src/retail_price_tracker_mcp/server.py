from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import __version__
from .config import default_db_path
from .db import TrackerDB
from .service import EXPECTED_ERRORS, TrackerService

mcp = MCPServer("retail-price-tracker", version=__version__)
_service: TrackerService | None = None


def _get_service() -> TrackerService:
    # Created lazily so importing this module (inspectors, tests, docs tools)
    # does not open or create a database as a side effect.
    global _service
    if _service is None:
        _service = TrackerService(TrackerDB(default_db_path()))
    return _service


@contextmanager
def _report_expected_errors() -> Iterator[None]:
    # The SDK shows the model only a ToolError's message; any other exception
    # is treated as a crash and reduced to a generic "Error executing tool".
    # Expected failures must reach the model so it can correct the call.
    try:
        yield
    except EXPECTED_ERRORS as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
def add_product(
    url: str,
    target_price: int | None = None,
    notify_on_sale: bool | None = None,
    sizes: list[str] | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """Start tracking a product page, or update the settings of one already tracked.

    The URL must belong to a store an adapter supports (for example UNIQLO
    Taiwan); any other URL fails with "No adapter supports URL". This only
    registers the product: call check_product afterwards to fetch its first
    price. Returns the product record as stored, including its id.

    Args:
        url: Full product page URL.
        target_price: Whole-number price in the product's currency (TWD) at or
            below which a below_target event fires. Omit for no target.
        notify_on_sale: Whether sale-label events are reported. Defaults to
            true for a new product.
        sizes: Sizes to watch, as the store spells them (e.g. ["M", "L"]).
        name: Display name (optional).

    For a URL that is already tracked, omitted arguments keep their stored
    values and passed ones replace them.
    """
    with _report_expected_errors():
        return _get_service().add_product(url, target_price, notify_on_sale, sizes, name)


@mcp.tool()
def list_products(active_only: bool = True) -> dict[str, Any]:
    """List tracked products with their ids, settings and last known price.

    Use this to find the product_id the other tools take. Returns
    {"products": [...]}. It reads stored data only and does not contact any
    store, so prices are as of each product's last check.

    Args:
        active_only: When false, also include products that remove_product
            deactivated.
    """
    with _report_expected_errors():
        return _get_service().list_products(active_only)


@mcp.tool()
def check_product(product_id: int) -> dict[str, Any]:
    """Fetch one product's current price and stock from its store and record it.

    Writes a history row on every call. Returns the check result: current
    price, stock status and an "events" list. These events fire only when a
    state is entered, not on every check while it lasts: price_drop (lower
    than the last recorded price), below_target (crossed to at or under
    target_price), restock, stock_status (went out of stock), and sale_label
    (the store's sale label appeared or changed; dropped when the product has
    notify_on_sale off). An empty list means nothing to report.
    Fails with "Product not found" for an unknown id.

    Args:
        product_id: Id from add_product or list_products.
    """
    with _report_expected_errors():
        return _get_service().check_product(product_id)


@mcp.tool()
def check_all() -> dict[str, Any]:
    """Run check_product on every active product, for scheduled jobs.

    Returns {"checked": count, "results": [...], "events": [...],
    "errors": [{"product_id", "error"}]}. A product whose store lookup fails
    is reported in "errors" and does not stop the rest. "events" collects the
    events of every result, so an empty list means there is nothing to tell
    the user.
    """
    with _report_expected_errors():
        return _get_service().check_all()


@mcp.tool()
def price_history(product_id: int, days: int = 90) -> dict[str, Any]:
    """Return the recorded checks for one product over the last N days.

    Reads stored history only; it does not contact the store. Returns
    {"product_id", "days", "history": [...]}, empty when the product has not
    been checked in that period.

    Args:
        product_id: Id from add_product or list_products.
        days: How many days back from now to include.
    """
    with _report_expected_errors():
        return _get_service().price_history(product_id, days)


@mcp.tool()
def remove_product(product_id: int) -> dict[str, Any]:
    """Stop tracking a product.

    The product is deactivated, not deleted: check_all skips it and
    list_products hides it unless active_only is false. Returns
    {"product_id", "removed": bool}; removed is false when the id does not
    exist.

    Args:
        product_id: Id from add_product or list_products.
    """
    with _report_expected_errors():
        return _get_service().remove_product(product_id)


@mcp.tool()
def resolve_product(query: str, limit: int = 5) -> dict[str, Any]:
    """Search the supported stores for products matching a name or product code.

    Use this when the user has no product URL. It does not add anything:
    call add_product for the candidate the user picks. Returns {"query",
    "candidates": [...], "errors": [{"adapter", "error"}]}; a store whose
    lookup failed appears in "errors" while the others still return results.

    Args:
        query: Product name, partial name or product code.
        limit: Maximum number of candidates to return.
    """
    with _report_expected_errors():
        return _get_service().resolve_product(query, limit)


@mcp.tool()
def resolve_product_from_image(image_path: str, limit: int = 5) -> dict[str, Any]:
    """Read a photo of a price label with local OCR and search for the product.

    Needs the optional "ocr" extra; without it the call fails with
    "PaddleOCR is not installed". Returns an "ocr" block (provider,
    text_lines, price_hint and the query built from the text) plus the same
    candidates and errors as resolve_product. When OCR finds no usable text,
    candidates is empty and errors names the "ocr" step. It does not add
    anything.

    Args:
        image_path: Path to an image file on this machine; a missing file
            fails with FileNotFoundError.
        limit: Maximum number of candidates to return.
    """
    with _report_expected_errors():
        return _get_service().resolve_product_from_image(image_path, limit)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
