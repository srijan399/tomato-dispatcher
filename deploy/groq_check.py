"""Read Groq's model list without sending prompts or printing credentials."""

import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

key = os.environ.get("GROQ_API_KEY", "").strip()
request = Request("https://api.groq.com/openai/v1/models")
request.add_header("User-Agent", "TomatoLive/0.1 (local deployment check)")
if key:
    request.add_header("Authorization", f"Bearer {key}")

try:
    with urlopen(request, timeout=10) as response:
        models = json.load(response)["data"]
except HTTPError as error:
    if error.code == 401 and not key:
        raise SystemExit(
            "Groq reachable (HTTP 401). Set GROQ_API_KEY in .env to verify access."
        ) from None
    raise SystemExit(f"Groq model list failed with HTTP {error.code}.") from None
except URLError as error:
    raise SystemExit(f"Groq connection failed: {error.reason}") from None

if not key or not models:
    raise SystemExit("Could not verify authenticated Groq model access.")
print(f"PASS: Groq authenticated, {len(models)} models returned.")
