"""Tests for the web app's two prediction engines (app/engines.py).

The API engine is tested with a fake HTTP response, so no network is used.
"""

import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

import engines  # noqa: E402
from risk import load_app_data  # noqa: E402

MODEL = load_app_data()["model"]
PROFILE = {
    "tenure": 3,
    "Contract": "Month-to-month",
    "InternetService": "Fiber optic",
    "PaymentMethod": "Electronic check",
    "MonthlyCharges": 107.95,
}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def fake_urlopen_from_local(request, timeout):
    """Answer like the real API would, using the local calculation."""
    sent = json.loads(request.data)
    assert request.full_url.endswith("/predict")
    assert sent == engines.to_api_payload(PROFILE)
    local = engines.local_engine(PROFILE, MODEL)
    body = {
        "churn_probability": round(local.probability, 4),
        "risk_level": "very high",
        "lines": [{"item": i, "value": v, "effect": round(e, 4)} for i, v, e in local.lines],
    }
    return FakeResponse(json.dumps(body).encode())


def test_local_engine_matches_project_figure():
    result = engines.local_engine(PROFILE, MODEL)
    assert result.engine == "Local"
    assert round(result.probability, 4) == 0.8032


def test_payload_uses_api_field_names():
    assert engines.to_api_payload(PROFILE) == {
        "tenure": 3,
        "contract": "Month-to-month",
        "internet_service": "Fiber optic",
        "payment_method": "Electronic check",
        "monthly_charges": 107.95,
    }


def test_api_engine_returns_same_probability(monkeypatch):
    monkeypatch.setattr(engines.urllib.request, "urlopen", fake_urlopen_from_local)
    api = engines.api_engine(PROFILE, "https://example.test/")
    assert api.engine == "AWS API"
    assert api.probability == round(engines.local_engine(PROFILE, MODEL).probability, 4)
    assert [line[0] for line in api.lines] == ["Tenure", "Contract", "Internet", "Payment", "Monthly charges"]


def test_api_engine_raises_when_unreachable(monkeypatch):
    def down(request, timeout):
        raise urllib.error.URLError("no route")
    monkeypatch.setattr(engines.urllib.request, "urlopen", down)
    with pytest.raises(urllib.error.URLError):
        engines.api_engine(PROFILE, "https://example.test")


def test_compare_counts_failed_api_calls(monkeypatch):
    def down(request, timeout):
        raise urllib.error.URLError("no route")
    monkeypatch.setattr(engines.urllib.request, "urlopen", down)
    local_row, api_row = engines.compare(PROFILE, MODEL, "https://example.test", runs=3)
    assert local_row["errors"] == 0 and local_row["median_ms"] is not None
    assert api_row["errors"] == 3 and api_row["median_ms"] is None


def test_compare_with_working_api(monkeypatch):
    monkeypatch.setattr(engines.urllib.request, "urlopen", fake_urlopen_from_local)
    local_row, api_row = engines.compare(PROFILE, MODEL, "https://example.test", runs=4)
    assert api_row["errors"] == 0
    assert abs(local_row["probability"] - api_row["probability"]) < 1e-4
