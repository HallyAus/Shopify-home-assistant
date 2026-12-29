"""Bounded, synthetic GraphQL tests for order pagination."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from test_currency import _load_integration


def page(cursor, more=True):
    return {
        "orders": {
            "edges": [],
            "pageInfo": {"hasNextPage": more, "endCursor": cursor},
        }
    }


@pytest.mark.parametrize(
    "method",
    [
        "get_unfulfilled_orders_count",
        "get_total_orders_count",
        "get_pending_payment_orders_count",
        "get_partially_fulfilled_orders_count",
        "get_current_month_revenue",
        "get_today_data",
        "get_week_data",
        "get_ytd_revenue",
        "get_last_30_days_data",
        "get_busiest_month",
    ],
)
def test_all_reports_stop_on_a_cursor_cycle(method):
    _load_integration()
    from custom_components.shopify_ha.api import ShopifyAPIError, ShopifyGraphQLClient

    client = ShopifyGraphQLClient("example.myshopify.com", "", mock_mode=True)
    # The count endpoints fall back to pagination when ordersCount is absent.
    initial = [{}] if method.endswith("orders_count") else []
    client._execute_graphql = AsyncMock(
        side_effect=[
            *initial,
            page("a"),
            page("b"),
            page("a"),
            AssertionError("extra request"),
        ]
    )
    with pytest.raises(ShopifyAPIError, match="pagination"):
        asyncio.run(getattr(client, method)())
    assert client._execute_graphql.await_count == len(initial) + 3
    assert client._total_orders_cache is None


@pytest.mark.parametrize(
    "invalid", [page(None), page(""), page(42), {"orders": {"edges": []}}]
)
def test_missing_next_cursor_or_page_metadata_never_returns_a_partial_total(invalid):
    _load_integration()
    from custom_components.shopify_ha.api import ShopifyAPIError, ShopifyGraphQLClient

    client = ShopifyGraphQLClient("example.myshopify.com", "", mock_mode=True)
    client._execute_graphql = AsyncMock(
        side_effect=[{}, invalid, AssertionError("extra request")]
    )
    with pytest.raises(ShopifyAPIError, match="pagination"):
        asyncio.run(client.get_total_orders_count())
    assert client._total_orders_cache is None


def test_terminal_page_and_cursor_reuse_in_later_refreshes():
    _load_integration()
    from custom_components.shopify_ha.api import ShopifyGraphQLClient

    client = ShopifyGraphQLClient("example.myshopify.com", "", mock_mode=True)
    first = page("a")
    first["orders"]["edges"] = [{"node": {}}]
    last = page(None, more=False)
    last["orders"]["edges"] = [{"node": {}}, {"node": {}}]
    client._execute_graphql = AsyncMock(side_effect=[{}, first, last] * 2)
    for _ in range(2):
        assert asyncio.run(client.get_total_orders_count(force_refresh=True)) == 3
        assert client._execute_graphql.await_args.args[1]["after"] == "a"


def test_partial_refresh_marks_only_the_broken_metric_unavailable_and_recovers():
    _, _, _, descriptions, Sensor, _ = _load_integration()
    from types import SimpleNamespace

    from custom_components.shopify_ha.api import (
        ShopifyGraphQLClient,
        SENSOR_TOTAL_ORDERS,
    )

    async def exercise():
        client = ShopifyGraphQLClient("example.myshopify.com", "", mock_mode=True)
        total = ShopifyGraphQLClient("example.myshopify.com", "", mock_mode=True)
        total._execute_graphql = AsyncMock(
            side_effect=[{}, page(None), {}, page(None, more=False)]
        )
        client.get_total_orders_count = total.get_total_orders_count
        coordinator = SimpleNamespace(
            shop_domain=client.shop_domain, last_update_success=True
        )
        entry = SimpleNamespace(entry_id="fixture")
        sensors = {d.key: Sensor(coordinator, d, entry) for d in descriptions}
        coordinator.data = await client.fetch_all_data()
        assert coordinator.data.failed_sensors == {SENSOR_TOTAL_ORDERS}
        assert not sensors[SENSOR_TOTAL_ORDERS].available
        assert sensors[SENSOR_TOTAL_ORDERS].native_value is None
        coordinator.data = await client.fetch_all_data()
        assert not coordinator.data.failed_sensors
        assert sensors[SENSOR_TOTAL_ORDERS].available
        assert sensors[SENSOR_TOTAL_ORDERS].native_value == 0

    asyncio.run(exercise())
