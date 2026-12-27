"""Route the question to a read-only tool. Ignore all model-generated prose."""

import asyncio

import httpx
from pydantic import SecretStr

from backend.support.tools import TOOL_INSTRUCTIONS, TOOLS


async def choose_tool(question: str, key: SecretStr) -> tuple[str, str] | None:
    if not key:
        return None
    try:
        async with asyncio.timeout(5), httpx.AsyncClient() as client:
            response = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {key.get_secret_value()}"},
                json={
                    "model": "openai/gpt-oss-20b",
                    "temperature": 0,
                    "max_completion_tokens": 512,
                    "messages": [
                        {"role": "system", "content": TOOL_INSTRUCTIONS},
                        {"role": "user", "content": question},
                    ],
                    "tools": TOOLS,
                    "tool_choice": "required",
                },
            )
            response.raise_for_status()
            (choice,) = response.json()["choices"]
            (call,) = choice["message"]["tool_calls"]
            if call["type"] != "function":
                return None
            function = call["function"]
            name, args = function["name"], function["arguments"]
            if isinstance(name, str) and isinstance(args, str):
                return name, args
    except (
        httpx.HTTPError,
        TimeoutError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
    ):
        # The local tool still works during provider or response format failures.
        return None
    return None
