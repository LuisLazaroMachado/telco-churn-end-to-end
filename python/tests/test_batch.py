"""Tests for scoring a customer list (app/batch.py). The API is faked: no network."""

import io
import json
import sys
from pathlib import Path

import pandas as pd

APP = Path(__file__).resolve().parents[2] / "app"
sys.path.insert(0, str(APP))

import batch  # noqa: E402
from risk import load_app_data  # noqa: E402

MODEL = load_app_data()["model"]
SAMPLE = (APP / "sample_customers.csv").read_bytes()


def sample():
    return batch.read_customer_csv(SAMPLE)


def test_template_has_no_real_customers_and_all_rows_score():
    df = sample()
    assert df["customer_id"].str.startswith("DEMO-").all()
    result, missing, used = batch.score_table(df, MODEL)
    assert missing == [] and used == "Local"
    assert (result["error"] == "").all()
    assert result.loc[0, "churn_probability"] == 0.8032  # same customer as the simulator


def test_extra_columns_are_kept():
    result, _, _ = batch.score_table(sample(), MODEL)
    assert list(result.columns[:2]) == ["customer_id", "tenure"]
    assert {"churn_probability", "risk_level", "top_driver", "error"} <= set(result.columns)


def test_bad_rows_get_a_reason_and_the_rest_still_score():
    df = sample()
    df.loc[3, "contract"] = "Weekly"
    df.loc[4, "tenure"] = "-2"
    result, _, _ = batch.score_table(df, MODEL)
    assert result.loc[3, "error"].startswith("Line 5: contract 'Weekly'")
    assert result.loc[4, "error"].startswith("Line 6: tenure '-2'")
    assert (result["error"] == "").sum() == 6


def test_missing_columns_are_reported():
    df = sample().drop(columns=["contract"])
    result, missing, _ = batch.score_table(df, MODEL)
    assert result is None and missing == ["contract"]


def test_semicolon_csv_and_other_header_spellings():
    text = "ID;Tenure;Contract;InternetService;Payment Method;MonthlyCharges\nX1;3;month-to-month;fiber optic;electronic check;107,95\n"
    df = batch.read_customer_csv(text.encode("latin-1"))
    columns, missing = batch.find_columns(df.columns)
    assert missing == []
    result, _, _ = batch.score_table(df, MODEL)
    # values are matched without case, and the decimal comma "107,95" is read as 107.95
    assert result.loc[0, "error"] == ""
    assert result.loc[0, "churn_probability"] == 0.8032


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def test_api_engine_sends_batches_of_100(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        customers = json.loads(request.data)["customers"]
        calls.append(len(customers))
        assert request.full_url.endswith("/predict/batch")
        return FakeResponse(json.dumps([
            {"churn_probability": 0.5, "risk_level": "high",
             "lines": [{"item": "Contract", "value": c["contract"], "effect": 1.0}]}
            for c in customers
        ]).encode())

    monkeypatch.setattr(batch.urllib.request, "urlopen", fake_urlopen)
    df = pd.concat([sample()] * 30, ignore_index=True)  # 240 rows
    result, _, used = batch.score_table(df, MODEL, engine="AWS API", api_url="https://example.test")
    assert calls == [100, 100, 40] and used == "AWS API"
    assert (result["risk_level"] == "high").all()


def test_api_failure_falls_back_to_local(monkeypatch):
    def down(request, timeout):
        raise OSError("no route")

    monkeypatch.setattr(batch.urllib.request, "urlopen", down)
    result, _, used = batch.score_table(sample(), MODEL, engine="AWS API", api_url="https://example.test")
    assert used == "Local (AWS API unavailable)"
    assert result.loc[0, "churn_probability"] == 0.8032


SPANISH_CSV = (
    "Cliente;Antigüedad (meses);Tipo de contrato;Servicio de internet;Forma de pago;Cargo mensual\n"
    "C1;3;Mensual;Fibra óptica;Cheque electrónico;107,95\n"
    "C2;60;Dos años;DSL;Transferencia bancaria;65,50\n"
    "C3;12;Trimestral;Fibra;Tarjeta;89,10\n"
    "C4;5;Mensual;Cable;Efectivo;50\n"
)


def test_spanish_headers_are_matched_automatically():
    df = batch.read_customer_csv(SPANISH_CSV.encode("latin-1"))
    columns, missing = batch.find_columns(df.columns)
    assert missing == []
    assert columns["tenure"] == "Antigüedad (meses)"
    assert columns["monthly_charges"] == "Cargo mensual"


def test_spanish_categories_are_recognised_and_unknown_ones_listed():
    df = batch.read_customer_csv(SPANISH_CSV.encode("latin-1"))
    columns, _ = batch.find_columns(df.columns)
    assert batch.suggest_value("contract", "Mensual") == "Month-to-month"
    assert batch.suggest_value("internet_service", "Fibra óptica") == "Fiber optic"
    assert batch.unknown_values(df, columns) == {
        "contract": ["Trimestral"],
        "internet_service": ["Cable"],
        "payment_method": ["Efectivo"],
    }


def test_user_choices_translate_unknown_values():
    df = batch.read_customer_csv(SPANISH_CSV.encode("latin-1"))
    columns, _ = batch.find_columns(df.columns)
    # first customer is the simulator's default customer, written in Spanish
    result, _, _ = batch.score_table(df, MODEL, columns=columns)
    assert result.loc[0, "churn_probability"] == 0.8032
    assert result.loc[2, "error"].startswith("Line 4: contract 'Trimestral'")
    # the user says "Trimestral" means a one-year contract and "Cable" means DSL
    value_map = {"contract": {"Trimestral": "One year"}, "internet_service": {"Cable": "DSL"},
                 "payment_method": {"Efectivo": "Mailed check"}}
    result, _, _ = batch.score_table(df, MODEL, columns=columns, value_map=value_map)
    assert (result["error"] == "").all()


def test_columns_chosen_by_the_user_are_used():
    df = pd.DataFrame({"a": ["3"], "b": ["Month-to-month"], "c": ["Fiber optic"],
                       "d": ["Electronic check"], "e": ["107.95"]})
    assert batch.find_columns(df.columns)[1] == batch.REQUIRED  # nothing recognised
    chosen = {"tenure": "a", "contract": "b", "internet_service": "c", "payment_method": "d", "monthly_charges": "e"}
    result, missing, _ = batch.score_table(df, MODEL, columns=chosen)
    assert missing == [] and result.loc[0, "churn_probability"] == 0.8032
