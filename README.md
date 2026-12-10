# Laboratory Work 6 — Coordinated Order Creation

## Objective

Create an order only when Catalog can hold the items and Payment can hold the money. The three Flask services send JSON over HTTP.

## Services and initial data

| Service | Port | Role | Initial data |
| --- | --- | --- | --- |
| Catalog | 5001 | Participant | Product 1, Laptop, stock 10, price 10000 |
| Order | 5003 | Coordinator | Empty order list |
| Payment | 5004 | Participant | User 1, balance 50000 |

```text
Client --> Order (5003)
              |---- PREPARE, then COMMIT or ABORT ----> Catalog (5001)
              |<----------- vote, then reply -----------
              |
              |---- PREPARE, then COMMIT or ABORT ----> Payment (5004)
              |<----------- vote, then reply -----------
```

## How Two-Phase Commit works

Order creates a UUID. The same ID is used in the requests, replies, and logs for that order.

1. **Phase 1 — PREPARE.** Order asks both services to hold resources. Each service checks what is available after other holds. It votes `YES` and makes a hold if it has enough. Otherwise it votes `NO`. The actual stock and balance stay the same.
2. **Phase 2 — COMMIT or ABORT.** Order chooses `COMMIT` when both votes are `YES`. Catalog takes the items from stock and Payment takes the money from the balance. With a `NO` or a PREPARE error, Order chooses `ABORT`. Both services remove any hold for the order. The actual values stay the same on ABORT.

The order starts as `NEW`. It becomes `COMMITTED` or `ABORTED` when both services confirm the decision.

## Install and start on Windows

Use Windows PowerShell. Run all commands below from the project root folder.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Open three PowerShell windows in this folder. Run one command in each window.

```powershell
.\.venv\Scripts\python.exe catalog.py
.\.venv\Scripts\python.exe orders.py
.\.venv\Scripts\python.exe payment.py
```

## Run experiments and tests

All 33 automated tests passed. All three required HTTP experiments passed.

Stop the manual servers with **Ctrl+C** before the experiment run. The runner starts and stops its own servers. It checks the three cases over HTTP, prints PASS or FAIL, and writes [RESULTS.md](RESULTS.md) and [logs/combined.log](logs/combined.log). Timestamps in the log use UTC.

```powershell
.\.venv\Scripts\python.exe run_experiments.py
.\.venv\Scripts\python.exe -m pytest -q
```

## REST API

Use `http://127.0.0.1` with the port for each service. Set `Content-Type: application/json` for requests with a JSON body.

| Service | Request | What it does |
| --- | --- | --- |
| All | `GET /health` | Shows if the service is ready |
| All | `POST /reset` | Restores this service's start data |
| Catalog | `GET /products/1` | Shows the Laptop, price, and actual stock |
| Payment | `GET /users/1` | Shows the user and actual balance |
| Catalog, Payment | `GET /state` | Shows actual and available values and all holds |
| Catalog, Payment | `POST /prepare` | Checks the request, may make a hold, and returns a vote |
| Catalog, Payment | `POST /commit` | Applies the hold with this transaction ID |
| Catalog, Payment | `POST /abort` | Drops any hold with this transaction ID |
| Order | `POST /orders` | Runs both phases for a new order |
| Order | `GET /orders` | Lists orders |
| Order | `GET /orders/<transaction_id>` | Shows one order and its outcome |

Catalog PREPARE needs `transaction_id`, `product_id`, and `quantity`. Payment PREPARE needs `transaction_id`, `user_id`, and `amount`. COMMIT and ABORT need only `transaction_id`. All number fields in a request must be positive integers. Invalid input returns HTTP 400. A passed COMMIT or ABORT returns HTTP 201 from `POST /orders`, with the outcome in `status`.

## Manual demo in Postman

### Show all three order cases

1. Check `GET http://127.0.0.1:5001/health`, `GET http://127.0.0.1:5003/health`, and `GET http://127.0.0.1:5004/health`.
2. Before **each** case, send these requests with an empty body.

   ```text
   POST http://127.0.0.1:5001/reset
   POST http://127.0.0.1:5003/reset
   POST http://127.0.0.1:5004/reset
   ```

3. Use `GET http://127.0.0.1:5001/state` and `GET http://127.0.0.1:5004/state` before the order to show stock 10, balance 50000, and empty `reservations`.
4. Send `POST http://127.0.0.1:5003/orders` with one of the bodies below.

   **Successful order**

   ```json
   {"product_id": 1, "user_id": 1, "quantity": 2, "amount": 20000}
   ```

   **Insufficient stock**

   ```json
   {"product_id": 1, "user_id": 1, "quantity": 20, "amount": 20000}
   ```

   **Insufficient balance**

   ```json
   {"product_id": 1, "user_id": 1, "quantity": 6, "amount": 60000}
   ```

5. Copy the `transaction_id` from the reply. Use `GET http://127.0.0.1:5003/orders/<transaction_id>` with that ID. Show the two votes, the decision, and the order status. Find the same ID in all three service windows.
6. Repeat both `GET /state` requests. The successful order leaves stock 8 and balance 30000. The two ABORT cases leave stock 10 and balance 50000. All three cases leave `reservations` empty. Look for `reservation released` in the Payment window for the stock case and in the Catalog window for the balance case.

### Pause between PREPARE and COMMIT

The order endpoint runs both phases in one request. To see the states between phases, reset all three services and send the participant requests yourself. Use the same ID in all four requests.

| Request | JSON body |
| --- | --- |
| `POST http://127.0.0.1:5001/prepare` | `{"transaction_id":"a3d6b4f0-918d-4c73-9ce4-da5781ea7740","product_id":1,"quantity":2}` |
| `POST http://127.0.0.1:5004/prepare` | `{"transaction_id":"a3d6b4f0-918d-4c73-9ce4-da5781ea7740","user_id":1,"amount":20000}` |

After both `YES` replies, open both `GET /state` URLs. Stock is 10 and balance is 50000. Available stock is 8 and available balance is 30000. Both states show the hold with this ID. Then send the two COMMIT requests.

| Request | JSON body |
| --- | --- |
| `POST http://127.0.0.1:5001/commit` | `{"transaction_id":"a3d6b4f0-918d-4c73-9ce4-da5781ea7740"}` |
| `POST http://127.0.0.1:5004/commit` | `{"transaction_id":"a3d6b4f0-918d-4c73-9ce4-da5781ea7740"}` |

Open both state URLs again. Stock is now 8, balance is 30000, and the holds are gone. The direct requests test the participants. Use `POST /orders` to show how Order makes the global decision.

## Screenshots

The [screenshots](screenshots/) folder has 33 screenshots from the practice experiments.

## Lab limits

- The client can set `amount` apart from `quantity` and `price`. This lets us test the two votes one at a time. In a real shop, the server must calculate the cost.
- All service data is in memory. A restart clears it. The lab has no durable transaction log, automatic retries for decisions, or automatic recovery.
- If a PREPARE call fails, Order records an `ERROR` vote and chooses ABORT. If a COMMIT or ABORT call fails, Order keeps its decision, leaves the order `NEW`, and returns HTTP 502 with `delivery_errors`. One service may have applied COMMIT while the other still has a hold.
- Use reset only between local tests, after all calls for the prior test have stopped.
