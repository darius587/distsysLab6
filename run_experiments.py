"""Run the three services, check the scenarios, and write observed results."""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from uuid import UUID, uuid4

import requests

from lab_common import event


ROOT = Path(__file__).resolve().parent
SERVICES = {
    "Catalog": (5001, "catalog.py"),
    "Order": (5003, "orders.py"),
    "Payment": (5004, "payment.py"),
}
BASE = {service: f"http://127.0.0.1:{port}" for service, (port, _) in SERVICES.items()}
SCENARIOS = [
    ("Successful order", 2, 20000, "YES", "YES", "COMMIT", "COMMITTED", 8, 30000),
    ("Insufficient stock", 20, 20000, "NO", "YES", "ABORT", "ABORTED", 10, 50000),
    ("Insufficient balance", 6, 60000, "YES", "NO", "ABORT", "ABORTED", 10, 50000),
]
COLUMNS = (
    "Scenario", "Catalog vote", "Payment vote", "Decision", "Stock before",
    "Stock after", "Balance before", "Balance after", "Reservations remaining", "Result",
)


def check_ports():
    for port, _ in SERVICES.values():
        with socket.socket() as probe:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError as error:
                raise RuntimeError(f"Port {port} is unavailable. Close its service and try again.") from error


def read_events(stream, records):
    with stream:
        for line in stream:
            if line.startswith("{"):
                records.append(json.loads(line))


def wait_for_health(processes, run_id):
    deadline = monotonic() + 10
    for service, process in processes.items():
        while monotonic() < deadline:
            if process.poll() is not None:
                port, _ = SERVICES[service]
                raise RuntimeError(f"{service} stopped during startup. Check port {port}.")
            try:
                response = requests.get(f"{BASE[service]}/health", timeout=0.5)
                if response.ok and response.json() == {
                    "service": service, "status": "ok", "run_id": run_id,
                }:
                    break
            except requests.RequestException:
                pass
            sleep(0.1)
        else:
            raise RuntimeError(f"{service} did not become ready.")


def request(method, service, path, **kwargs):
    response = requests.request(method, BASE[service] + path, timeout=15, **kwargs)
    response.raise_for_status()
    return response.json()


def run_scenario(scenario):
    name, quantity, amount, catalog_vote, payment_vote, decision, status, stock, balance = scenario
    start = event("Runner", "experiment started")
    markers = [start]
    row = {"Scenario": name}
    tx = None
    try:
        for service in SERVICES:
            request("POST", service, "/reset")

        catalog_before = request("GET", "Catalog", "/state")
        payment_before = request("GET", "Payment", "/state")
        row["Stock before"] = catalog_before["stock"]
        row["Balance before"] = payment_before["balance"]
        markers.append(event("Runner", "initial state", catalog=catalog_before, payment=payment_before))
        response = requests.post(
            BASE["Order"] + "/orders", timeout=15,
            json={"product_id": 1, "user_id": 1, "quantity": quantity, "amount": amount},
        )
        order = response.json()
        tx = order.get("transaction_id")
        row["Catalog vote"] = order.get("catalog_vote")
        row["Payment vote"] = order.get("payment_vote")
        row["Decision"] = order.get("decision")

        catalog_after = request("GET", "Catalog", "/state")
        payment_after = request("GET", "Payment", "/state")
        row.update({
            "Stock after": catalog_after["stock"],
            "Balance after": payment_after["balance"],
            "Reservations remaining": len(catalog_after["reservations"]) + len(payment_after["reservations"]),
        })
        markers.append(event("Runner", "final state", catalog=catalog_after, payment=payment_after, order=order))
        response.raise_for_status()

        checks = {
            "order HTTP status": response.status_code == 201,
            "transaction UUID": tx is not None and UUID(tx).version == 4,
            "catalog vote": row["Catalog vote"] == catalog_vote,
            "payment vote": row["Payment vote"] == payment_vote,
            "decision": row["Decision"] == decision,
            "order status": order["status"] == status,
            "stored order": request("GET", "Order", f"/orders/{tx}") == order,
            "initial stock and reservations": row["Stock before"] == 10 and not catalog_before["reservations"],
            "initial balance and reservations": row["Balance before"] == 50000 and not payment_before["reservations"],
            "final stock and availability": row["Stock after"] == catalog_after["available_stock"] == stock,
            "final balance and availability": row["Balance after"] == payment_after["available_balance"] == balance,
            "remaining reservations": row["Reservations remaining"] == 0,
        }
        failures = [label for label, passed in checks.items() if not passed]
    except (requests.RequestException, ValueError, AttributeError, KeyError, TypeError) as error:
        failures = [str(error)]

    result = "FAIL" if failures else "PASS"
    row["Result"] = result
    markers.append(event("Runner", "experiment finished", result=result, failures=failures))
    for marker in markers:
        marker["transaction_id"] = tx
    print(f"{result} - {name}", flush=True)
    for failure in failures:
        print(f"  {failure}", flush=True)
    return row, markers


def save_results(runs, service_events):
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    with (logs / "combined.log").open("w", encoding="utf-8") as log_file:
        for row, markers in runs:
            start, end = markers[0]["timestamp"], markers[-1]["timestamp"]
            events = [item for item in service_events if start <= item["timestamp"] <= end]
            for item in sorted(markers + events, key=lambda item: item["timestamp"]):
                entry = {"experiment": row["Scenario"], **item}
                log_file.write(json.dumps(entry) + "\n")

    def table_line(values):
        return "| " + " | ".join("-" if value is None else str(value) for value in values) + " |"

    table = [table_line(COLUMNS), table_line(["---"] * len(COLUMNS))]
    table += [table_line(row.get(column) for column in COLUMNS) for row, _ in runs]
    report = "# Experiment Results\n\nGenerated by `run_experiments.py` from the HTTP responses.\n\n"
    (ROOT / "RESULTS.md").write_text(report + "\n".join(table) + "\n", encoding="utf-8")


def main():
    processes = {}
    readers = []
    records = {}
    runs = []
    try:
        check_ports()
        run_id = str(uuid4())
        env = {**os.environ, 'LAB6_RUN_ID': run_id}
        for service, (_, script) in SERVICES.items():
            process = subprocess.Popen(
                [sys.executable, "-B", "-u", script], cwd=ROOT, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, env=env, encoding="utf-8", errors="replace",
            )
            processes[service] = process
            records[service] = []
            reader = Thread(target=read_events, args=(process.stdout, records[service]))
            reader.start()
            readers.append(reader)

        wait_for_health(processes, run_id)
        for scenario in SCENARIOS:
            runs.append(run_scenario(scenario))
    except (OSError, RuntimeError) as error:
        print(f"Experiment runner: {error}", file=sys.stderr)
        return 1
    finally:
        for process in processes.values():
            if process.poll() is None:
                process.terminate()
        for process in processes.values():
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for reader in readers:
            reader.join()

    save_results(runs, [item for events in records.values() for item in events])
    return int(any(row["Result"] != "PASS" for row, _ in runs))


if __name__ == "__main__":
    raise SystemExit(main())
