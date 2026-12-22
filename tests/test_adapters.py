from __future__ import annotations

from typing import Any

import httpx
import pytest

from retail_price_tracker_mcp.adapters.uniqlo_tw import (
    UniqloTwAdapter,
    _candidate_from_product,
    _search_query_for_code,
)
from retail_price_tracker_mcp.models import Product


class FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "bad status",
                request=httpx.Request("POST", "https://example.test"),
                response=httpx.Response(self.status_code),
            )

    def json(self) -> dict[str, Any]:
        return self.payload


def test_uniqlo_tw_supports_product_url():
    adapter = UniqloTwAdapter()
    url = "https://www.uniqlo.com/tw/zh_TW/products/E471234-000"
    assert adapter.supports(url)
    assert adapter.parse_product_code(url) == "E471234-000"


def test_uniqlo_tw_supports_uppercase_host_and_explicit_port():
    # Copy-pasted or normalized links must not fall through to "No adapter
    # supports URL": hosts are case-insensitive and may carry a default port.
    adapter = UniqloTwAdapter()
    assert adapter.supports("https://WWW.UNIQLO.COM/tw/zh_TW/products/E471234-000")
    assert adapter.supports("https://www.uniqlo.com:443/tw/zh_TW/products/E471234-000")


def test_uniqlo_tw_supports_product_code_query():
    adapter = UniqloTwAdapter()
    url = "https://www.uniqlo.com/tw/zh_TW/product-detail.html?productCode=u0000000053128"
    assert adapter.supports(url)
    assert adapter.parse_product_code(url) == "u0000000053128"


def test_uniqlo_tw_fetches_price_from_search_api(monkeypatch):
    def fake_post(*args: Any, **kwargs: Any) -> FakeResponse:
        assert kwargs["json"]["description"] == "475355"
        return FakeResponse(
            {
                "success": True,
                "resp": [
                    {
                        "productList": [
                            {
                                "productCode": "u0000000053128",
                                "productName": "AIRism棉質寬版圓領T恤 475355",
                                "shortName": "AIRism棉質寬版圓領T恤",
                                "minPrice": 390,
                                "originPrice": 590,
                                "priceColor": "red",
                                "stock": "Y",
                                "pubSuffix": "000",
                            }
                        ]
                    }
                ],
            }
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    adapter = UniqloTwAdapter()
    product = Product(
        id=1,
        url="https://www.uniqlo.com/tw/zh_TW/products/E475355-000",
        adapter=adapter.name,
        target_price=390,
    )
    result = adapter.check(product)
    assert result.current_price == 390
    assert result.name == "AIRism棉質寬版圓領T恤"
    assert result.sale_label == "sale"
    assert result.raw["origin_price"] == 590


@pytest.mark.parametrize(
    ("suffix", "wine_stock", "expected_price", "expected_listing"),
    [
        # The -000 listing is retired: the style's cheapest in-stock listing stands in.
        ("000", "Y", 390, "u0000000055274"),
        ("000", "N", 490, "u0000000055983"),
        # Also while the URL's own listing is still on sale at a higher price.
        ("052", "Y", 390, "u0000000055274"),
    ],
)
def test_uniqlo_tw_prefers_own_listing_over_successor_naming_the_style(
    monkeypatch, suffix, wine_stock, expected_price, expected_listing
):
    # Live capture (2026-12-22): style 486091 was split into clearance listings and
    # its successor 491707 ranks first while still naming 486091 in its title.
    listings = [
        {
            "productCode": "u0000000055441",
            "code": "491707",
            "omsProductCode": "491707000",
            "productName": "女裝 棉質舒適九分褲 486091 / 482243 491707",
            "minPrice": 790,
            "originPrice": 790,
            "stock": "Y",
        },
        {
            "productCode": "u0000000055983",
            "code": "486091",
            "omsProductCode": "486091052",
            "productName": "女裝 棉質舒適九分褲 482243 486091  特價商品",
            "minPrice": 490,
            "originPrice": 790,
            "stock": "Y",
        },
        {
            "productCode": "u0000000055274",
            "code": "486091",
            "omsProductCode": "486091051",
            "productName": "女裝 棉質舒適九分褲 486091  特價商品",
            "minPrice": 390,
            "originPrice": 790,
            "stock": wine_stock,
        },
    ]
    monkeypatch.setattr(
        httpx, "post", lambda *a, **k: FakeResponse({"resp": [{"productList": listings}]})
    )
    adapter = UniqloTwAdapter()
    product = Product(
        id=1,
        url=f"https://www.uniqlo.com/tw/zh_TW/products/E486091-{suffix}",
        adapter=adapter.name,
    )
    result = adapter.check(product)
    assert result.current_price == expected_price
    assert result.raw["matched_product_code"] == expected_listing
    # The reported link opens the listing whose price is reported.
    assert result.url.endswith(f"/product-detail.html?productCode={expected_listing}")


def test_uniqlo_tw_does_not_fabricate_price_when_no_match(monkeypatch):
    def fake_post(*args: Any, **kwargs: Any) -> FakeResponse:
        return FakeResponse({"success": True, "resp": [{"productList": []}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    adapter = UniqloTwAdapter()
    product = Product(
        id=1,
        url="https://www.uniqlo.com/tw/zh_TW/products/E471234-000",
        adapter=adapter.name,
    )
    result = adapter.check(product)
    assert result.current_price is None
    assert result.events[0]["event_type"] == "unsupported_live_fetch"


def test_uniqlo_tw_check_survives_non_json_body(monkeypatch):
    # An HTTP 200 with a non-JSON body (maintenance page, truncated response)
    # must take the safe unsupported path, not raise out of check().
    class NonJsonResponse:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> Any:
            import json

            return json.loads("<html>maintenance</html>")

    monkeypatch.setattr(httpx, "post", lambda *a, **k: NonJsonResponse())
    adapter = UniqloTwAdapter()
    product = Product(
        id=1,
        url="https://www.uniqlo.com/tw/zh_TW/products/E475355-000",
        adapter=adapter.name,
    )
    result = adapter.check(product)
    assert result.events[0]["event_type"] == "unsupported_live_fetch"


def test_uniqlo_tw_check_survives_non_dict_payload(monkeypatch):
    class ArrayResponse:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> Any:
            return ["unexpected", "shape"]

    monkeypatch.setattr(httpx, "post", lambda *a, **k: ArrayResponse())
    adapter = UniqloTwAdapter()
    product = Product(
        id=1,
        url="https://www.uniqlo.com/tw/zh_TW/products/E475355-000",
        adapter=adapter.name,
    )
    result = adapter.check(product)
    assert result.events[0]["event_type"] == "unsupported_live_fetch"


def test_uniqlo_tw_does_not_use_unrelated_first_result(monkeypatch):
    # A description search can return non-empty fuzzy results that have nothing
    # to do with the tracked code; check() must not present the first one as
    # this product's price.
    def fake_post(*args: Any, **kwargs: Any) -> FakeResponse:
        return FakeResponse(
            {
                "success": True,
                "resp": [
                    {
                        "productList": [
                            {
                                "productCode": "u0000000099999",
                                "productName": "毫無關聯的外套",
                                "shortName": "毫無關聯的外套",
                                "minPrice": 1990,
                                "originPrice": 1990,
                                "stock": "Y",
                            }
                        ]
                    }
                ],
            }
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    adapter = UniqloTwAdapter()
    product = Product(
        id=1,
        url="https://www.uniqlo.com/tw/zh_TW/products/E471234-000",
        adapter=adapter.name,
    )
    result = adapter.check(product)
    assert result.current_price is None
    assert result.name is None
    assert result.events[0]["event_type"] == "unsupported_live_fetch"


def test_uniqlo_tw_failed_fetch_reports_no_observation(monkeypatch):
    # A failed fetch learned nothing: it must not re-present the stored price
    # as a fresh observation (that fabricates history rows and re-triggers
    # price events from stale data).
    def fake_post(*args: Any, **kwargs: Any) -> FakeResponse:
        raise httpx.ConnectError("boom")

    monkeypatch.setattr(httpx, "post", fake_post)
    adapter = UniqloTwAdapter()
    product = Product(
        id=1,
        url="https://www.uniqlo.com/tw/zh_TW/products/E471234-000",
        adapter=adapter.name,
        current_price=350,
        target_price=400,
    )
    result = adapter.check(product)
    assert result.current_price is None
    assert result.events[0]["event_type"] == "unsupported_live_fetch"


def test_uniqlo_tw_check_does_not_emit_stock_events(monkeypatch):
    # Stock transitions are the service's job (it knows the previous state);
    # an adapter emitting stock_status on every out-of-stock check spams the
    # cron summary with unchanged information.
    def fake_post(*args: Any, **kwargs: Any) -> FakeResponse:
        return FakeResponse(
            {
                "success": True,
                "resp": [
                    {
                        "productList": [
                            {
                                "productCode": "u0000000053128",
                                "productName": "AIRism棉質寬版圓領T恤 475355",
                                "minPrice": 390,
                                "stock": "N",
                            }
                        ]
                    }
                ],
            }
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    adapter = UniqloTwAdapter()
    product = Product(
        id=1,
        url="https://www.uniqlo.com/tw/zh_TW/products/E475355-000",
        adapter=adapter.name,
    )
    result = adapter.check(product)
    assert result.stock_status == "N"
    assert "stock_status" not in [event["event_type"] for event in result.events]


def test_uniqlo_tw_missing_stock_field_is_no_observation(monkeypatch):
    # A live capture (2026-07-24) confirms `stock` is a Y/N-style string flag.
    # When the field is absent, fabricating an "unknown" observation made
    # Y -> unknown look like a sellout and unknown -> Y like a restock;
    # missing must mean "no observation" (None), which the service skips.
    def fake_post(*args: Any, **kwargs: Any) -> FakeResponse:
        return FakeResponse(
            {
                "success": True,
                "resp": [
                    {
                        "productList": [
                            {
                                "productCode": "u0000000053128",
                                "productName": "AIRism棉質寬版圓領T恤 475355",
                                "minPrice": 390,
                            }
                        ]
                    }
                ],
            }
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    adapter = UniqloTwAdapter()
    product = Product(
        id=1,
        url="https://www.uniqlo.com/tw/zh_TW/products/E475355-000",
        adapter=adapter.name,
    )
    result = adapter.check(product)
    assert result.current_price == 390
    assert result.stock_status is None


def test_candidate_url_is_checkable_via_style_code():
    # resolve() must build a URL that check_product can re-fetch: it has to carry
    # the searchable 6-digit style code, not the internal `productCode` (u...),
    # which the description-search API cannot look up.
    product = {
        "productCode": "u0000000054386",
        "code": "486091",
        "pubSuffix": "000",
        "productName": "女裝 棉質舒適九分褲 486091",
        "shortName": "棉質舒適九分褲",
        "minPrice": 790,
        "originPrice": 790,
        "stock": "Y",
    }
    candidate = _candidate_from_product(product)
    assert candidate["url"] == "https://www.uniqlo.com/tw/zh_TW/products/E486091-000"
    code = UniqloTwAdapter().parse_product_code(candidate["url"])
    assert _search_query_for_code(code) == "486091"


def test_uniqlo_tw_resolves_product_candidates(monkeypatch):
    def fake_post(*args: Any, **kwargs: Any) -> FakeResponse:
        assert kwargs["json"]["description"] == "AIRism"
        assert kwargs["json"]["pageSize"] == 5
        return FakeResponse(
            {
                "success": True,
                "resp": [
                    {
                        "productList": [
                            {
                                "productCode": "u0000000053128",
                                "productName": "AIRism棉質寬版圓領T恤 475355",
                                "shortName": "AIRism棉質寬版圓領T恤",
                                "minPrice": 590,
                                "originPrice": 590,
                                "priceColor": "black",
                                "stock": "Y",
                                "pubSuffix": "000",
                                "defaultColor": "COL07",
                            }
                        ]
                    }
                ],
            }
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    candidates = UniqloTwAdapter().resolve("AIRism", limit=5)
    assert candidates == [
        {
            "adapter": "uniqlo_tw",
            "product_code": "u0000000053128",
            "name": "AIRism棉質寬版圓領T恤",
            "url": "https://www.uniqlo.com/tw/zh_TW/products/E475355-000",
            "current_price": 590,
            "origin_price": 590,
            "currency": "TWD",
            "sale_label": None,
            "stock_status": "Y",
            "raw": {
                "price_color": "black",
                "pub_suffix": "000",
                "default_color": "COL07",
            },
        }
    ]
