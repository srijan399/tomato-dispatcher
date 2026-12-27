"""Groq can choose a read, but cannot supply a customer or order identifier."""

import json

from backend.support.delays import classify_delay
from backend.support.facts import OrderFacts

TOOL_INSTRUCTIONS = (
    "Choose exactly one tool for the authenticated order. "
    "For questions about lateness, delays or waiting, call get_delay_reason. "
    "It already includes the current status. "
    "For location, progress or ETA, call get_order_status."
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    }
    for name, description in {
        "get_order_status": "Look up the current delivery stage and travel ETA.",
        "get_delay_reason": "Get status and the reason for a late order.",
    }.items()
]


def run_tool(name: str, arguments: str, facts: OrderFacts) -> dict:
    """Use only the snapshot authorized by the server for this request."""
    if json.loads(arguments) != {}:
        raise ValueError("Support tools take no arguments")
    if name == "get_order_status":
        return facts.model_dump(mode="json", exclude={"offer", "dispatch_attempts"})
    if name == "get_delay_reason":
        return facts.model_dump(mode="json") | {"reason": classify_delay(facts)}
    raise ValueError("Unknown support tool")
