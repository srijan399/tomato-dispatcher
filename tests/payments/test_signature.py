import pytest

from backend.payments.signature import valid_signature

# OpenSSL dgst -sha256 -hmac local-test-key over the timestamp, dot and BODY.
BODY = b'{"id": "evt_1"}'
STAMP = 1700000000
DIGEST = "3fd9ffe0857d419e7b7f01a265365becf709bd2a176ad342b8c0b3603238c234"
HEADER = f"t={STAMP},v1={DIGEST}"


@pytest.mark.parametrize("offset", [-301, -300, 0, 300, 301])
def test_signed_timestamp_window(offset):
    assert valid_signature(BODY, HEADER, "local-test-key", STAMP + offset, 300) == (
        abs(offset) <= 300
    )


@pytest.mark.parametrize(
    "body, header",
    [
        (b'{"id":"evt_1"}', HEADER),
        (BODY, f"t={STAMP + 1},v1={DIGEST}"),
        (BODY, f"t={STAMP},v1={'0' * 64}"),
        (BODY, f"t={STAMP},v1=nonhex"),
        (BODY, f"t=invalid,v1={DIGEST}"),
        (BODY, HEADER + ",v1=" + DIGEST),
        (BODY, f"v1={DIGEST}"),
        (BODY, ""),
    ],
)
def test_invalid_signature(body, header):
    assert not valid_signature(body, header, "local-test-key", STAMP, 300)
