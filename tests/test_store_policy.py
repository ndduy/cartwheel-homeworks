"""Student tool (HW1 Part A extension): get_store_policy."""

from __future__ import annotations

from agent import tools
from agent.agent import TOOLS_BY_ROLE
from agent.auth import AuthContext

SHOPPER_1 = AuthContext(user_id=1, role="shopper", store_id=None)


def test_store_with_override_returns_store_window(world: dict) -> None:
    result = tools.get_store_policy(SHOPPER_1, "juniper home goods")
    assert result["ok"] is True
    assert result["store_name"] == "Juniper Home Goods"
    assert result["return_window_days"] == 14
    assert result["return_window_source"] == "store_override"
    assert result["store_policy_id"] == "store-juniper-home-goods-policy"
    assert "14 days" in result["store_policy_body"]
    assert result["cite"] == ["cw-returns", "store-juniper-home-goods-policy"]


def test_store_without_policy_page_uses_platform_default(world: dict) -> None:
    result = tools.get_store_policy(SHOPPER_1, "blue-heron-ceramics")
    assert result["ok"] is True
    assert result["return_window_days"] == 30
    assert result["return_window_source"] == "platform_default"
    assert result["store_policy_id"] is None
    assert result["cite"] == ["cw-returns"]


def test_unknown_and_empty_store(world: dict) -> None:
    missing = tools.get_store_policy(SHOPPER_1, "Juniper Home Goodz")
    assert missing["ok"] is False and missing["error"] == "not_found"
    empty = tools.get_store_policy(SHOPPER_1, "   ")
    assert empty["ok"] is False and empty["error"] == "invalid_argument"


def test_registered_for_every_role() -> None:
    for role, role_tools in TOOLS_BY_ROLE.items():
        assert "get_store_policy" in {t.name for t in role_tools}, role
