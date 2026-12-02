"""Tests for the REST API (api/main.py), using FastAPI's test client."""

import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from api.main import MAX_BATCH, TOP_CUSTOMER, app  # noqa: E402

client = TestClient(app)


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_predict_top_customer_matches_project():
    # 0.80 is the probability from retention_message.py and the web app
    response = client.post("/predict", json=TOP_CUSTOMER)
    assert response.status_code == 200
    body = response.json()
    assert round(body["churn_probability"], 2) == 0.80
    assert body["risk_level"] == "very high"
    assert [line["item"] for line in body["lines"]] == [
        "Tenure", "Contract", "Internet", "Payment", "Monthly charges"]


def test_two_year_contract_lowers_risk():
    two_year = {**TOP_CUSTOMER, "contract": "Two year"}
    low = client.post("/predict", json=two_year).json()["churn_probability"]
    high = client.post("/predict", json=TOP_CUSTOMER).json()["churn_probability"]
    assert low < high


def test_invalid_values_are_rejected():
    for bad in ({"tenure": -1}, {"tenure": 100}, {"contract": "Weekly"}, {"monthly_charges": 0}):
        assert client.post("/predict", json={**TOP_CUSTOMER, **bad}).status_code == 422


def test_missing_field_is_rejected():
    incomplete = {k: v for k, v in TOP_CUSTOMER.items() if k != "contract"}
    assert client.post("/predict", json=incomplete).status_code == 422


def test_batch_keeps_order():
    customers = [TOP_CUSTOMER, {**TOP_CUSTOMER, "contract": "Two year"}]
    response = client.post("/predict/batch", json={"customers": customers})
    assert response.status_code == 200
    single = [client.post("/predict", json=c).json() for c in customers]
    assert response.json() == single


def test_batch_size_is_limited():
    too_many = {"customers": [TOP_CUSTOMER] * (MAX_BATCH + 1)}
    assert client.post("/predict/batch", json=too_many).status_code == 422
    assert client.post("/predict/batch", json={"customers": []}).status_code == 422


def test_model_endpoint_has_no_customer_data():
    body = client.get("/model").json()
    assert body["train_size"] == 5635 and body["test_size"] == 1408
    assert "customerID" not in str(body)
