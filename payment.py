from participant import participant_app


app = participant_app(
    "Payment", "/users/1", {"user_id": 1, "balance": 50000},
    "user_id", "balance", "amount",
)

if __name__ == "__main__":
    app.run(port=5004, debug=False, threaded=True)
