"""Score a whole customer list (CSV) with the churn model.

Used by the "Score a customer list" tab of the web app. Rows are validated
one by one, so a bad row gets a clear error and the rest are still scored.
Extra columns (customer ID, name, ...) are kept in the result.
"""

import io
import json
import re
import urllib.request

import pandas as pd

from engines import DEFAULT_API_URL
from risk import churn_probability, risk_lines, signal_bars

MAX_ROWS = 1000
API_BATCH_SIZE = 100  # the API accepts up to 100 customers per request

CONTRACTS = ["Month-to-month", "One year", "Two year"]
INTERNET = ["DSL", "Fiber optic", "No"]
PAYMENTS = ["Electronic check", "Mailed check", "Bank transfer (automatic)", "Credit card (automatic)"]
RISK_LEVELS = {4: "low", 3: "medium", 2: "high", 1: "very high"}

# Accepted header spellings, compared after removing everything but letters
ALIASES = {
    "tenure": {"tenure", "tenuremonths", "months"},
    "contract": {"contract"},
    "internet_service": {"internetservice", "internet"},
    "payment_method": {"paymentmethod", "payment"},
    "monthly_charges": {"monthlycharges", "monthlycharge"},
}
REQUIRED = list(ALIASES)


def _key(name):
    return re.sub(r"[^a-z]", "", str(name).lower())


def read_customer_csv(data):
    """Read uploaded CSV bytes into a table of text values.

    Detects the separator (a comma, or the semicolon that Excel uses in Spanish
    and other languages) and falls back to Latin-1 when the file is not UTF-8.
    """
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    return pd.read_csv(io.StringIO(text), sep=None, engine="python", dtype=str, keep_default_na=False)


def find_columns(columns):
    """Map each required field to the file's column name; list the missing ones."""
    found = {}
    for field, names in ALIASES.items():
        match = next((c for c in columns if _key(c) in names), None)
        if match is not None:
            found[field] = match
    missing = [field for field in REQUIRED if field not in found]
    return found, missing


def _choice(value, options, label):
    text = str(value).strip()
    for option in options:
        if text.lower() == option.lower():
            return option
    raise ValueError(f"{label} '{text}' is not one of {', '.join(options)}")


def validate_row(row, columns):
    """Return the model profile for one row, or raise ValueError with the reason."""
    raw_tenure = str(row[columns["tenure"]]).strip()
    try:
        tenure = float(raw_tenure)
    except ValueError:
        raise ValueError(f"tenure '{raw_tenure}' is not a number") from None
    if not tenure.is_integer() or not 0 <= tenure <= 72:
        raise ValueError(f"tenure '{raw_tenure}' must be a whole number from 0 to 72")

    raw_charges = str(row[columns["monthly_charges"]]).strip()
    try:
        # accept a decimal comma (107,95), as Excel writes it in Spanish
        charges = float(raw_charges.replace(",", ".") if raw_charges.count(",") == 1 and "." not in raw_charges else raw_charges)
    except ValueError:
        raise ValueError(f"monthly_charges '{raw_charges}' is not a number") from None
    if not 0 < charges <= 200:
        raise ValueError(f"monthly_charges '{raw_charges}' must be above 0 and at most 200")

    return {
        "tenure": int(tenure),
        "Contract": _choice(row[columns["contract"]], CONTRACTS, "contract"),
        "InternetService": _choice(row[columns["internet_service"]], INTERNET, "internet_service"),
        "PaymentMethod": _choice(row[columns["payment_method"]], PAYMENTS, "payment_method"),
        "MonthlyCharges": charges,
    }


def _top_driver(lines):
    """The input that raises the risk the most, or 'none' if nothing raises it."""
    item, value, effect = max(lines, key=lambda line: line[2])
    return f"{item}: {value}" if effect > 0 else "none"


def score_local(profiles, model):
    results = []
    for profile in profiles:
        probability = churn_probability(profile, model)
        results.append({
            "churn_probability": round(probability, 4),
            "risk_level": RISK_LEVELS[signal_bars(probability)[0]],
            "top_driver": _top_driver(risk_lines(profile, model)),
        })
    return results


def score_api(profiles, api_url=DEFAULT_API_URL, timeout=30):
    """Score through POST /predict/batch, in groups of up to 100 customers."""
    results = []
    for start in range(0, len(profiles), API_BATCH_SIZE):
        chunk = profiles[start:start + API_BATCH_SIZE]
        body = json.dumps({"customers": [{
            "tenure": p["tenure"], "contract": p["Contract"], "internet_service": p["InternetService"],
            "payment_method": p["PaymentMethod"], "monthly_charges": p["MonthlyCharges"],
        } for p in chunk]}).encode("utf-8")
        request = urllib.request.Request(
            api_url.rstrip("/") + "/predict/batch", data=body,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            predictions = json.loads(response.read())
        for prediction in predictions:
            lines = [(line["item"], line["value"], line["effect"]) for line in prediction["lines"]]
            results.append({
                "churn_probability": prediction["churn_probability"],
                "risk_level": prediction["risk_level"],
                "top_driver": _top_driver(lines),
            })
    return results


def score_table(df, model, engine="Local", api_url=DEFAULT_API_URL):
    """Validate and score every row of a customer table.

    Returns (result table, missing columns, engine actually used). The result
    keeps the original columns and adds churn_probability, risk_level,
    top_driver and error. If the API fails, the local engine is used instead.
    """
    columns, missing = find_columns(df.columns)
    if missing:
        return None, missing, engine

    profiles, positions, errors = [], [], []
    for i, (_, row) in enumerate(df.iterrows()):
        try:
            profiles.append(validate_row(row, columns))
            positions.append(i)
            errors.append("")
        except ValueError as problem:
            errors.append(f"Line {i + 2}: {problem}")  # line 1 is the header

    used = engine
    if engine == "AWS API" and profiles:
        try:
            scores = score_api(profiles, api_url)
        except Exception:
            scores, used = score_local(profiles, model), "Local (AWS API unavailable)"
    else:
        scores = score_local(profiles, model)

    result = df.copy()
    result["churn_probability"] = pd.NA
    result["risk_level"] = ""
    result["top_driver"] = ""
    for i, score in zip(positions, scores):
        result.iloc[i, result.columns.get_loc("churn_probability")] = score["churn_probability"]
        result.iloc[i, result.columns.get_loc("risk_level")] = score["risk_level"]
        result.iloc[i, result.columns.get_loc("top_driver")] = score["top_driver"]
    result["error"] = errors
    return result, [], used
