from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr

pytestmark = pytest.mark.anyio


async def test_demo_is_opt_in(client):
    assert (await client.get("/demo/")).status_code == 404
    assert (await client.post(f"/demo/orders/{uuid4()}/pay")).status_code == 404


async def test_demo_checkout(app, client, auth, placed, change, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from demo.app import install_demo

    app.state.settings.webhook_secret = SecretStr("private-demo-secret")
    install_demo(app)
    page = await client.get("/demo/")
    assert page.status_code == 200
    assert "private-demo-secret" not in page.text
    url = f"/demo/orders/{placed.json()['id']}/pay"
    assert (await client.post(url)).status_code == 401
    assert (await client.post(url, headers=auth("rider"))).status_code == 403
    assert (await client.post(url, headers=auth("other_customer"))).status_code == 403
    assert (await change("ACCEPTED")).status_code == 409
    response = await client.post(url, headers=auth())
    assert response.status_code == 200
    assert response.json() == {"received": True}
    assert (await client.post(url, headers=auth())).status_code == 409
    assert (await change("ACCEPTED")).status_code == 200
