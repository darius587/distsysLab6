"""The reservation and decision rules shared by Catalog and Payment."""

from os import getenv
from threading import Lock

from flask import Flask, jsonify

from lab_common import json_fields, log


def participant_app(service, resource_url, initial, id_field, total_field, value_field):
    app = Flask(service)
    lock = Lock()
    resource = initial.copy()
    reservations = {}
    decisions = {}
    available_field = f"available_{total_field}"

    def available():
        return resource[total_field] - sum(item[value_field] for item in reservations.values())

    @app.get("/health")
    def health():
        return jsonify(service=service, status="ok", run_id=getenv("LAB6_RUN_ID"))

    @app.get(resource_url)
    def get_resource():
        with lock:
            return jsonify(resource)

    @app.get("/state")
    def state():
        with lock:
            return jsonify({
                **resource,
                available_field: available(),
                "reservations": reservations,
            })

    @app.post("/reset")
    def reset():
        with lock:
            resource.update(initial)
            reservations.clear()
            decisions.clear()
        return jsonify(status="ok")

    @app.post("/prepare")
    def prepare():
        try:
            data = json_fields(id_field, value_field, transaction=True)
        except ValueError as error:
            return jsonify(error=str(error)), 400

        tx = data["transaction_id"]
        reservation = {id_field: data[id_field], value_field: data[value_field]}
        with lock:
            log(service, "PREPARE received", tx, **reservation)
            if tx in decisions:
                vote, reason = "NO", "transaction already decided"
            elif tx in reservations:
                if reservations[tx] != reservation:
                    return jsonify(transaction_id=tx, error="reservation mismatch"), 409
                vote, reason = "YES", "existing reservation"
            elif data[id_field] != resource[id_field]:
                vote, reason = "NO", "unknown resource"
            elif data[value_field] > available():
                vote, reason = "NO", "insufficient resources"
            else:
                reservations[tx] = reservation
                vote, reason = "YES", "reservation created"

            snapshot = {
                total_field: resource[total_field],
                available_field: available(),
                "reservation": reservations.get(tx),
            }
            log(service, "PREPARE vote", tx, vote=vote, reason=reason, **snapshot)
            return jsonify(transaction_id=tx, vote=vote, reason=reason, **snapshot)

    def finish(decision):
        try:
            tx = json_fields(transaction=True)["transaction_id"]
        except ValueError as error:
            return jsonify(error=str(error)), 400

        with lock:
            log(service, "decision received", tx, decision=decision)
            previous = decisions.get(tx)
            if previous is not None and previous != decision:
                return jsonify(transaction_id=tx, error="conflicting decision"), 409

            reservation = reservations.get(tx)
            if previous == decision:
                action = "decision already applied"
            elif decision == "COMMIT":
                if reservation is None:
                    return jsonify(transaction_id=tx, error="reservation required"), 409
                resource[total_field] -= reservation[value_field]
                action = "reservation applied"
            else:
                action = "reservation released" if reservation else "no reservation to release"

            # Remember ABORT even without a reservation. A late PREPARE must vote NO.
            reservations.pop(tx, None)
            decisions[tx] = decision
            snapshot = {
                total_field: resource[total_field],
                available_field: available(),
                "reservations_remaining": len(reservations),
            }
            log(service, action, tx, decision=decision, reservation=reservation, **snapshot)
            return jsonify(transaction_id=tx, decision=decision, status="ok", **snapshot)

    @app.post("/commit")
    def commit():
        return finish("COMMIT")

    @app.post("/abort")
    def abort():
        return finish("ABORT")

    return app
