"""Two ways to get the same churn prediction, so the web app can compare them.

- Local engine: the calculation runs inside the web app (risk.py).
- API engine: the web app sends the customer to the REST API on AWS Lambda.

Both use the same logistic regression coefficients, so they must return the
same probability; what differs is speed, reliability and who else can use them.
"""

import json
import statistics
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from risk import churn_probability, risk_lines

DEFAULT_API_URL = "https://55eguy53wjuzcwxqcrhnspvfnm0lduwt.lambda-url.us-east-2.on.aws"


@dataclass
class Result:
    engine: str
    probability: float
    lines: list  # (label, value, effect) tuples, as in risk.risk_lines
    ms: float


def to_api_payload(profile):
    """Rename the app's profile fields to the field names the API expects."""
    return {
        "tenure": profile["tenure"],
        "contract": profile["Contract"],
        "internet_service": profile["InternetService"],
        "payment_method": profile["PaymentMethod"],
        "monthly_charges": profile["MonthlyCharges"],
    }


def local_engine(profile, model):
    start = time.perf_counter()
    probability = churn_probability(profile, model)
    lines = risk_lines(profile, model)
    return Result("Local", probability, lines, (time.perf_counter() - start) * 1000)


def api_engine(profile, api_url=DEFAULT_API_URL, timeout=15):
    """Call POST /predict on the API. Raises an exception if the call fails."""
    body = json.dumps(to_api_payload(profile)).encode("utf-8")
    request = urllib.request.Request(
        api_url.rstrip("/") + "/predict", data=body,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    start = time.perf_counter()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read())
    ms = (time.perf_counter() - start) * 1000
    lines = [(line["item"], line["value"], line["effect"]) for line in payload["lines"]]
    return Result("AWS API", payload["churn_probability"], lines, ms)


def compare(profile, model, api_url=DEFAULT_API_URL, runs=10):
    """Time both engines several times with the same customer.

    Returns one summary per engine: first call, median and fastest time (ms),
    the probability returned and how many calls failed.
    """
    summaries = []
    for name, call in (("Local", lambda: local_engine(profile, model)),
                       ("AWS API", lambda: api_engine(profile, api_url))):
        times, probability, errors = [], None, 0
        for _ in range(runs):
            try:
                result = call()
            except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError):
                errors += 1
                continue
            times.append(result.ms)
            probability = result.probability
        summaries.append({
            "engine": name,
            "first_ms": times[0] if times else None,
            "median_ms": statistics.median(times) if times else None,
            "fastest_ms": min(times) if times else None,
            "probability": probability,
            "errors": errors,
        })
    return summaries
