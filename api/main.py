"""REST API that serves the churn model.

Same logistic regression as the web app (coefficients in app/app_data.json).

Run locally from the project root:
    uvicorn api.main:app --reload
Then open http://127.0.0.1:8000/docs for the interactive documentation.
"""

import sys
from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from risk import churn_probability, load_app_data, risk_lines, signal_bars  # noqa: E402

DATA = load_app_data()
MODEL = DATA["model"]
MAX_BATCH = 100
RISK_LEVELS = {4: "low", 3: "medium", 2: "high", 1: "very high"}

TOP_CUSTOMER = {
    "tenure": 3,
    "contract": "Month-to-month",
    "internet_service": "Fiber optic",
    "payment_method": "Electronic check",
    "monthly_charges": 107.95,
}


class Customer(BaseModel):
    """The five inputs the model uses."""

    model_config = ConfigDict(json_schema_extra={"examples": [TOP_CUSTOMER]})

    tenure: int = Field(ge=0, le=72, description="Months with the company (0-72)")
    contract: Literal["Month-to-month", "One year", "Two year"]
    internet_service: Literal["DSL", "Fiber optic", "No"]
    payment_method: Literal[
        "Electronic check", "Mailed check", "Bank transfer (automatic)", "Credit card (automatic)"
    ]
    monthly_charges: float = Field(gt=0, le=200, description="Monthly charges")

    def to_profile(self):
        """Rename fields to the dataset column names used by risk.py."""
        return {
            "tenure": self.tenure,
            "Contract": self.contract,
            "InternetService": self.internet_service,
            "PaymentMethod": self.payment_method,
            "MonthlyCharges": self.monthly_charges,
        }


class RiskLine(BaseModel):
    item: str
    value: str
    effect: float = Field(description="Contribution to the risk score (log-odds); positive raises risk")


class Prediction(BaseModel):
    churn_probability: float = Field(ge=0, le=1)
    risk_level: Literal["low", "medium", "high", "very high"]
    lines: list[RiskLine]


class Batch(BaseModel):
    customers: list[Customer] = Field(min_length=1, max_length=MAX_BATCH)


app = FastAPI(
    title="Telco churn API",
    version="1.0.0",
    description=(
        "Churn probability for a telecom customer, from a logistic regression trained on "
        "the IBM Telco dataset. Part of the telco-churn-end-to-end project."
    ),
)


def predict_one(customer: Customer) -> Prediction:
    profile = customer.to_profile()
    probability = churn_probability(profile, MODEL)
    return Prediction(
        churn_probability=round(probability, 4),
        risk_level=RISK_LEVELS[signal_bars(probability)[0]],
        lines=[RiskLine(item=i, value=v, effect=round(e, 4)) for i, v, e in risk_lines(profile, MODEL)],
    )


@app.get("/health")
def health():
    """Check that the API is running."""
    return {"status": "ok"}


@app.get("/model")
def model_info():
    """Model coefficients and test-set AUC (no customer data)."""
    return {
        "type": "logistic regression",
        "intercept": MODEL["intercept"],
        "coefficients": MODEL["coefficients"],
        "train_size": MODEL["train_size"],
        "test_size": MODEL["test_size"],
        "auc_test": DATA["auc"]["logistic_regression_python"],
    }


@app.post("/predict", response_model=Prediction)
def predict(customer: Customer):
    """Churn probability and the effect of each input for one customer."""
    return predict_one(customer)


@app.post("/predict/batch", response_model=list[Prediction])
def predict_batch(batch: Batch):
    """Score up to 100 customers in one request, in the same order."""
    return [predict_one(c) for c in batch.customers]
