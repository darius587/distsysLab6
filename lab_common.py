"""Input validation and structured service events."""

import json
from datetime import datetime, timezone

from flask import request


def json_fields(*positive_ints, transaction=False):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("JSON object required")
    if transaction:
        transaction_id = data.get("transaction_id")
        if not isinstance(transaction_id, str) or not transaction_id.strip():
            raise ValueError("transaction_id must be a non-empty string")
    for field in positive_ints:
        value = data.get(field)
        if type(value) is not int or value <= 0:
            raise ValueError(f"{field} must be a positive integer")
    return data


def event(service, action, transaction_id=None, **details):
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        "service": service,
        "transaction_id": transaction_id,
        "event": action,
        **details,
    }


def log(service, action, transaction_id, **details):
    print(json.dumps(event(service, action, transaction_id, **details)), flush=True)
