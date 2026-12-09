"""Score a whole customer list (CSV) with the churn model.

Used by the "Score a customer list" tab of the web app. Rows are validated
one by one, so a bad row gets a clear error and the rest are still scored.
Extra columns (customer ID, name, ...) are kept in the result.

A company does not need to rename anything: the app suggests which of its
columns holds each input and how its category names (for example "Mensual")
map to the model's ("Month-to-month"), and the user can correct both.
"""

import io
import json
import re
import unicodedata
import urllib.request

import pandas as pd

from engines import DEFAULT_API_URL
from risk import churn_probability, risk_lines, signal_bars

MAX_ROWS = 1000
API_BATCH_SIZE = 100  # the API accepts up to 100 customers per request

CONTRACTS = ["Month-to-month", "One year", "Two year"]
INTERNET = ["DSL", "Fiber optic", "No"]
PAYMENTS = ["Electronic check", "Mailed check", "Bank transfer (automatic)", "Credit card (automatic)"]
OPTIONS = {"contract": CONTRACTS, "internet_service": INTERNET, "payment_method": PAYMENTS}
RISK_LEVELS = {4: "low", 3: "medium", 2: "high", 1: "very high"}

# Header spellings recognised automatically (English and Spanish), compared
# after removing accents and everything but letters
ALIASES = {
    "tenure": {"tenure", "tenuremonths", "months", "antiguedad", "antiguedadmeses", "meses", "mesescliente"},
    "contract": {"contract", "contrato", "tipocontrato", "tipodecontrato"},
    "internet_service": {"internetservice", "internet", "serviciointernet", "serviciodeinternet"},
    "payment_method": {"paymentmethod", "payment", "metodopago", "metododepago", "formapago",
                       "formadepago", "pago"},
    "monthly_charges": {"monthlycharges", "monthlycharge", "cargomensual", "cargosmensuales",
                        "mensualidad", "pagomensual"},
}
REQUIRED = list(ALIASES)

# Category names recognised automatically (English and Spanish)
SYNONYMS = {
    "contract": {
        "monthtomonth": "Month-to-month", "mensual": "Month-to-month", "mesames": "Month-to-month",
        "oneyear": "One year", "anual": "One year", "unano": "One year", "ano": "One year",
        "twoyear": "Two year", "twoyears": "Two year", "dosanos": "Two year", "bianual": "Two year",
    },
    "internet_service": {
        "dsl": "DSL", "adsl": "DSL",
        "fiberoptic": "Fiber optic", "fiber": "Fiber optic", "fibra": "Fiber optic", "fibraoptica": "Fiber optic",
        "no": "No", "none": "No", "sininternet": "No", "ninguno": "No",
    },
    "payment_method": {
        "electroniccheck": "Electronic check", "chequeelectronico": "Electronic check",
        "mailedcheck": "Mailed check", "chequeporcorreo": "Mailed check", "cheque": "Mailed check",
        "banktransferautomatic": "Bank transfer (automatic)", "banktransfer": "Bank transfer (automatic)",
        "transferencia": "Bank transfer (automatic)", "transferenciabancaria": "Bank transfer (automatic)",
        "transferenciabancariaautomatica": "Bank transfer (automatic)",
        "creditcardautomatic": "Credit card (automatic)", "creditcard": "Credit card (automatic)",
        "tarjeta": "Credit card (automatic)", "tarjetadecredito": "Credit card (automatic)",
        "tarjetadecreditoautomatica": "Credit card (automatic)",
    },
}


def _key(text):
    """Lowercase letters only, accents removed: 'Antigüedad (meses)' -> 'antiguedadmeses'."""
    plain = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", plain.lower())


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
    """Suggest the file's column for each input; list the inputs with no match."""
    found = {}
    for field, names in ALIASES.items():
        match = next((c for c in columns if _key(c) in names), None)
        if match is not None:
            found[field] = match
    missing = [field for field in REQUIRED if field not in found]
    return found, missing


def suggest_value(field, value):
    """The model's category for a value from the file, or None if not recognised."""
    return SYNONYMS[field].get(_key(value))


def unknown_values(df, columns):
    """Distinct values in the category columns that are not recognised automatically."""
    unknown = {}
    for field in OPTIONS:
        values = sorted({str(v).strip() for v in df[columns[field]] if str(v).strip()})
        pending = [v for v in values if suggest_value(field, v) is None]
        if pending:
            unknown[field] = pending
    return unknown


def _choice(field, value, value_map):
    text = str(value).strip()
    chosen = value_map.get(field, {}).get(text) or suggest_value(field, text)
    if chosen is None:
        raise ValueError(f"{field} '{text}' is not one of {', '.join(OPTIONS[field])}")
    return chosen


def validate_row(row, columns, value_map=None):
    """Return the model profile for one row, or raise ValueError with the reason."""
    value_map = value_map or {}
    raw_tenure = str(row[columns["tenure"]]).strip()
    try:
        tenure = float(raw_tenure.replace(",", "."))
    except ValueError:
        raise ValueError(f"tenure '{raw_tenure}' is not a number") from None
    if not tenure.is_integer() or not 0 <= tenure <= 72:
        raise ValueError(f"tenure '{raw_tenure}' must be a whole number from 0 to 72")

    raw_charges = str(row[columns["monthly_charges"]]).strip()
    try:
        # accept a decimal comma (107,95), as Excel writes it in Spanish
        number = raw_charges.replace(",", ".") if raw_charges.count(",") == 1 and "." not in raw_charges else raw_charges
        charges = float(number)
    except ValueError:
        raise ValueError(f"monthly_charges '{raw_charges}' is not a number") from None
    if not 0 < charges <= 200:
        raise ValueError(f"monthly_charges '{raw_charges}' must be above 0 and at most 200")

    return {
        "tenure": int(tenure),
        "Contract": _choice("contract", row[columns["contract"]], value_map),
        "InternetService": _choice("internet_service", row[columns["internet_service"]], value_map),
        "PaymentMethod": _choice("payment_method", row[columns["payment_method"]], value_map),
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


def score_table(df, model, engine="Local", api_url=DEFAULT_API_URL, columns=None, value_map=None):
    """Validate and score every row of a customer table.

    `columns` maps each input to the file's column (suggested automatically when
    not given); `value_map` translates the file's category names, per input.
    Returns (result table, missing inputs, engine actually used). The result
    keeps the original columns and adds churn_probability, risk_level,
    top_driver and error. If the API fails, the local engine is used instead.
    """
    if columns is None:
        columns, missing = find_columns(df.columns)
    else:
        missing = [field for field in REQUIRED if not columns.get(field)]
    if missing:
        return None, missing, engine

    profiles, positions, errors = [], [], []
    for i, (_, row) in enumerate(df.iterrows()):
        try:
            profiles.append(validate_row(row, columns, value_map))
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
