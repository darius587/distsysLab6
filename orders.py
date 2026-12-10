from os import getenv
from threading import Lock
from uuid import uuid4

import requests
from flask import Flask, jsonify

from lab_common import json_fields, log


app = Flask(__name__)
orders = {}
order_lock = Lock()
PARTICIPANTS = {
    "Catalog": ("http://127.0.0.1:5001", ("product_id", "quantity")),
    "Payment": ("http://127.0.0.1:5004", ("user_id", "amount")),
}
HTTP_TIMEOUT = 2


def send(service, action, payload):
    tx = payload["transaction_id"]
    url, _ = PARTICIPANTS[service]
    log("Order", f"{action.upper()} request", tx, participant=service, payload=payload)
    try:
        response = requests.post(f"{url}/{action}", json=payload, timeout=HTTP_TIMEOUT)
        response.raise_for_status()
        reply = response.json()
        if not isinstance(reply, dict) or reply.get("transaction_id") != tx:
            raise ValueError("invalid transaction_id in reply")
        if action == "prepare":
            if reply.get("vote") not in ("YES", "NO"):
                raise ValueError("invalid PREPARE vote")
            log("Order", "vote received", tx, participant=service, vote=reply["vote"])
        else:
            if reply.get("decision") != action.upper() or reply.get("status") != "ok":
                raise ValueError("invalid decision acknowledgement")
            log("Order", "decision acknowledged", tx, participant=service, decision=action.upper())
        return reply, None
    except (requests.RequestException, ValueError) as error:
        log("Order", "HTTP request failed", tx, participant=service, endpoint=action, error=str(error))
        return {}, str(error)


@app.get("/health")
def health():
    return jsonify(service="Order", status="ok", run_id=getenv("LAB6_RUN_ID"))


@app.get("/orders")
def get_orders():
    with order_lock:
        return jsonify(list(orders.values()))


@app.get("/orders/<transaction_id>")
def get_order(transaction_id):
    with order_lock:
        order = orders.get(transaction_id)
        if order is None:
            return jsonify(transaction_id=transaction_id, error="order not found"), 404
        return jsonify(order)


@app.post("/reset")
def reset():
    with order_lock:
        orders.clear()
    return jsonify(status="ok")


@app.post("/orders")
def create_order():
    fields = ("product_id", "user_id", "quantity", "amount")
    try:
        data = json_fields(*fields)
    except ValueError as error:
        return jsonify(error=str(error)), 400

    tx = str(uuid4())
    order = {
        "transaction_id": tx,
        **{field: data[field] for field in fields},
        "catalog_vote": None,
        "payment_vote": None,
        "decision": None,
        "status": "NEW",
    }
    with order_lock:
        orders[tx] = order.copy()

    prepare_errors = {}
    for service, (_, keys) in PARTICIPANTS.items():
        payload = {"transaction_id": tx, **{key: order[key] for key in keys}}
        reply, error = send(service, "prepare", payload)
        order[f"{service.lower()}_vote"] = reply.get("vote", "ERROR")
        if error is not None:
            prepare_errors[service] = error

    decision = "COMMIT" if (order["catalog_vote"], order["payment_vote"]) == ("YES", "YES") else "ABORT"
    order["decision"] = decision
    if prepare_errors:
        order["prepare_errors"] = prepare_errors
    with order_lock:
        orders[tx] = order.copy()
    log("Order", "global decision", tx, decision=decision)

    delivery_errors = {}
    for service in PARTICIPANTS:
        _, error = send(service, decision.lower(), {"transaction_id": tx})
        if error is not None:
            delivery_errors[service] = error

    if delivery_errors:
        order["delivery_errors"] = delivery_errors
    else:
        order["status"] = "COMMITTED" if decision == "COMMIT" else "ABORTED"

    with order_lock:
        orders[tx] = order
    log("Order", "order outcome", tx, decision=decision, status=order["status"],
        delivery_errors=delivery_errors)
    return jsonify(order), 502 if delivery_errors else 201


if __name__ == "__main__":
    app.run(port=5003, debug=False, threaded=True)
