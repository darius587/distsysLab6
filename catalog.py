from participant import participant_app


app = participant_app(
    "Catalog", "/products/1",
    {"id": 1, "product_id": 1, "name": "Laptop", "price": 10000, "stock": 10},
    "product_id", "stock", "quantity",
)

if __name__ == "__main__":
    app.run(port=5001, debug=False, threaded=True)
