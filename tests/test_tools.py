"""Tests for the assistant's order lookup tool (no LLM, no database)."""

import json

from app.tools import run_tool


def test_known_order_is_found():
    result = json.loads(run_tool("get_order_status", '{"order_id": "4521"}'))
    assert result["found"] is True
    assert result["status"] == "shipped"


def test_five_digit_order_number_is_rejected():
    result = json.loads(run_tool("get_order_status", '{"order_id": "45210"}'))
    assert result["error"] == "Invalid arguments"