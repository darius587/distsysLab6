from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
import requests

import catalog
import orders
import payment


PARTICIPANTS = [
    ("catalog", "product_id", "quantity", "stock", 10),
    ("payment", "user_id", "amount", "balance", 50000),
]


def body(id_field, value_field, value, tx=None):
    return {"transaction_id": tx or str(uuid4()), id_field: 1, value_field: value}


@pytest.fixture
def clients():
    result = {
        "catalog": catalog.app.test_client(),
        "payment": payment.app.test_client(),
        "order": orders.app.test_client(),
    }
    for client in result.values():
        assert client.post("/reset").status_code == 200
    return result


def state(client):
    return client.get("/state").get_json()


@pytest.mark.parametrize("name,id_field,value_field,total_field,total", PARTICIPANTS)
def test_prepare_reserves_without_changing_actual_total(clients, name, id_field, value_field, total_field, total):
    client = clients[name]
    data = body(id_field, value_field, 2)
    reply = client.post("/prepare", json=data).get_json()
    snapshot = state(client)
    assert reply["vote"] == "YES"
    assert reply["transaction_id"] == data["transaction_id"]
    assert reply[total_field] == snapshot[total_field] == total
    assert snapshot[f"available_{total_field}"] == total - 2
    assert snapshot["reservations"] == {data["transaction_id"]: {id_field: 1, value_field: 2}}


@pytest.mark.parametrize("name,id_field,value_field,total_field,total", PARTICIPANTS)
def test_prepare_votes_no_for_insufficient_resources(clients, name, id_field, value_field, total_field, total):
    client = clients[name]
    assert client.post("/prepare", json=body(id_field, value_field, total + 1)).get_json()["vote"] == "NO"
    assert state(client)["reservations"] == {}
    assert state(client)[total_field] == total


@pytest.mark.parametrize("name,id_field,value_field,total_field,total", PARTICIPANTS)
def test_commit_applies_reservation_only_once(clients, name, id_field, value_field, total_field, total):
    client = clients[name]
    data = body(id_field, value_field, 2)
    tx = {"transaction_id": data["transaction_id"]}
    assert client.post("/prepare", json=data).get_json()["vote"] == "YES"
    assert client.post("/prepare", json=data).get_json()["vote"] == "YES"
    for _ in range(2):
        assert client.post("/commit", json=tx).get_json()["decision"] == "COMMIT"
        assert state(client)[total_field] == total - 2
        assert state(client)["reservations"] == {}
    assert client.post("/abort", json=tx).status_code == 409
    assert state(client)[total_field] == total - 2


@pytest.mark.parametrize("name,id_field,value_field,total_field,total", PARTICIPANTS)
def test_abort_releases_reservation(clients, name, id_field, value_field, total_field, total):
    client = clients[name]
    data = body(id_field, value_field, 2)
    assert client.post("/prepare", json=data).get_json()["vote"] == "YES"
    assert client.post("/abort", json={"transaction_id": data["transaction_id"]}).get_json()["decision"] == "ABORT"
    snapshot = state(client)
    assert snapshot[total_field] == snapshot[f"available_{total_field}"] == total
    assert snapshot["reservations"] == {}


@pytest.mark.parametrize("name,id_field,value_field,total_field,total", PARTICIPANTS)
def test_abort_without_reservation_blocks_late_prepare(clients, name, id_field, value_field, total_field, total):
    client = clients[name]
    data = body(id_field, value_field, 2)
    tx = {"transaction_id": data["transaction_id"]}
    for _ in range(2):
        assert client.post("/abort", json=tx).get_json()["decision"] == "ABORT"
    assert client.post("/prepare", json=data).get_json()["vote"] == "NO"
    assert client.post("/commit", json=tx).status_code == 409
    assert state(client)[total_field] == total
    assert state(client)["reservations"] == {}


@pytest.mark.parametrize("name,id_field,value_field,total_field,total", PARTICIPANTS)
def test_concurrent_prepares_cannot_over_reserve(clients, name, id_field, value_field, total_field, total):
    app = clients[name].application

    def prepare(_):
        data = body(id_field, value_field, total - 1)
        with app.test_client() as client:
            return client.post("/prepare", json=data).get_json()["vote"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(prepare, range(2))) == ["NO", "YES"]
    snapshot = state(clients[name])
    assert snapshot[f"available_{total_field}"] == 1
    assert len(snapshot["reservations"]) == 1


def bridge_http(monkeypatch, clients, fail=None):
    calls = []

    def post(url, json, timeout):
        parsed = urlsplit(url)
        service = {5001: "catalog", 5004: "payment"}[parsed.port]
        calls.append((service, parsed.path, json.copy()))
        if fail == (service, parsed.path):
            raise requests.Timeout("simulated timeout")
        flask_response = clients[service].post(parsed.path, json=json)
        response = requests.Response()
        response.status_code = flask_response.status_code
        response.url = url
        response._content = flask_response.data
        return response

    monkeypatch.setattr(orders.requests, "post", post)
    return calls


@pytest.mark.parametrize(
    "quantity,amount,votes,decision,status,stock,balance",
    [
        (2, 20000, ("YES", "YES"), "COMMIT", "COMMITTED", 8, 30000),
        (20, 20000, ("NO", "YES"), "ABORT", "ABORTED", 10, 50000),
        (6, 60000, ("YES", "NO"), "ABORT", "ABORTED", 10, 50000),
        (20, 60000, ("NO", "NO"), "ABORT", "ABORTED", 10, 50000),
    ],
)
def test_coordinated_order(clients, monkeypatch, quantity, amount, votes, decision, status, stock, balance):
    calls = bridge_http(monkeypatch, clients)
    payload = {"product_id": 1, "user_id": 1, "quantity": quantity, "amount": amount}
    response = clients["order"].post("/orders", json=payload)
    assert response.status_code == 201
    order = response.get_json()
    tx = order["transaction_id"]
    assert UUID(tx).version == 4
    assert (order["catalog_vote"], order["payment_vote"]) == votes
    assert (order["decision"], order["status"]) == (decision, status)
    assert calls == [
        ("catalog", "/prepare", body("product_id", "quantity", quantity, tx)),
        ("payment", "/prepare", body("user_id", "amount", amount, tx)),
        ("catalog", f"/{decision.lower()}", {"transaction_id": tx}),
        ("payment", f"/{decision.lower()}", {"transaction_id": tx}),
    ]
    assert state(clients["catalog"])["stock"] == stock
    assert state(clients["payment"])["balance"] == balance
    assert not state(clients["catalog"])["reservations"]
    assert not state(clients["payment"])["reservations"]
    assert clients["order"].get(f"/orders/{tx}").get_json() == order
    assert clients["order"].get("/orders").get_json() == [order]


@pytest.mark.parametrize(
    "invalid",
    [
        {"product_id": None}, {"user_id": False}, {"quantity": 0}, {"quantity": -1},
        {"quantity": 2.5}, {"amount": -1}, {"amount": 0}, {"amount": "20000"},
    ],
)
def test_invalid_order_fields(clients, invalid):
    payload = {"product_id": 1, "user_id": 1, "quantity": 2, "amount": 20000, **invalid}
    assert clients["order"].post("/orders", json=payload).status_code == 400
    assert clients["order"].get("/orders").get_json() == []


@pytest.mark.parametrize("payload", [{}, [], "text"])
def test_invalid_order_body(clients, payload):
    assert clients["order"].post("/orders", json=payload).status_code == 400


@pytest.mark.parametrize("name,id_field,value_field,total_field,total", PARTICIPANTS)
def test_invalid_participant_input(clients, name, id_field, value_field, total_field, total):
    client = clients[name]
    assert client.post("/prepare", json={id_field: 1, value_field: 1}).status_code == 400
    assert client.post("/prepare", json=body(id_field, value_field, True)).status_code == 400
    assert client.post("/abort", json={"transaction_id": " "}).status_code == 400
    assert client.post("/commit", json={"transaction_id": "unprepared"}).status_code == 409
    assert state(client)[total_field] == total
    assert state(client)["reservations"] == {}


@pytest.mark.parametrize("service", ["catalog", "payment"])
def test_prepare_timeout_causes_abort(clients, monkeypatch, service):
    calls = bridge_http(monkeypatch, clients, fail=(service, "/prepare"))
    payload = {"product_id": 1, "user_id": 1, "quantity": 2, "amount": 20000}
    order = clients["order"].post("/orders", json=payload).get_json()
    assert order[f"{service}_vote"] == "ERROR"
    assert service.capitalize() in order["prepare_errors"]
    assert (order["decision"], order["status"]) == ("ABORT", "ABORTED")
    assert [path for _, path, _ in calls] == ["/prepare", "/prepare", "/abort", "/abort"]
    assert state(clients["catalog"])["stock"] == 10
    assert state(clients["payment"])["balance"] == 50000
    assert not state(clients["catalog"])["reservations"]
    assert not state(clients["payment"])["reservations"]


@pytest.mark.parametrize("service", ["catalog", "payment"])
def test_failed_commit_delivery_does_not_abort(clients, monkeypatch, service):
    calls = bridge_http(monkeypatch, clients, fail=(service, "/commit"))
    payload = {"product_id": 1, "user_id": 1, "quantity": 2, "amount": 20000}
    response = clients["order"].post("/orders", json=payload)
    order = response.get_json()
    tx = order["transaction_id"]
    assert response.status_code == 502
    assert (order["decision"], order["status"]) == ("COMMIT", "NEW")
    assert set(order["delivery_errors"]) == {service.capitalize()}
    assert [path for _, path, _ in calls] == ["/prepare", "/prepare", "/commit", "/commit"]
    assert tx in state(clients[service])["reservations"]
    other = "payment" if service == "catalog" else "catalog"
    assert not state(clients[other])["reservations"]
    assert clients["order"].get(f"/orders/{tx}").get_json() == order
