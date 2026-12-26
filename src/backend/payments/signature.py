import hmac
import re


def valid_signature(
    body: bytes, header: str, secret: str, now: int, tolerance: int
) -> bool:
    match = re.fullmatch(r"t=([0-9]{1,12}),[ \t]*v1=([0-9a-fA-F]{64})", header)
    if not match:
        return False
    timestamp, digest = match.groups()
    if abs(now - int(timestamp)) > tolerance:
        return False
    signed = timestamp.encode() + b"." + body
    expected = hmac.digest(secret.encode(), signed, "sha256")
    return hmac.compare_digest(expected, bytes.fromhex(digest))
