# Architecture and design decisions

Versión en español: [architecture.es.md](architecture.es.md)

This document explains how the parts of the project fit together, why each
technology was chosen over its alternatives, and what was measured. Each
decision lists the options considered and the trade-offs accepted.

## 1. System overview

```mermaid
flowchart LR
    visitor["Visitor's browser"] --> app["Web app<br/>Streamlit Community Cloud"]
    app -->|"local engine"| app
    app -->|"AWS API engine (HTTPS)"| url["Lambda Function URL"]
    systems["Other systems<br/>(CRM, mobile app)"] --> url
    url --> lambda["AWS Lambda<br/>container: FastAPI + Uvicorn"]
    app -->|"retention message"| gemini["Google Gemini API"]
```

```mermaid
flowchart LR
    push["git push to main"] --> tests["GitHub Actions<br/>pytest + Docker smoke test"]
    tests -->|"all tests pass"| build["Build image"]
    build --> ecr["Amazon ECR"]
    ecr --> lambda["AWS Lambda<br/>function updated"]
```

```mermaid
flowchart LR
    csv["IBM Telco CSV<br/>(not in the repo)"] --> tools["Excel, Python,<br/>PostgreSQL, Power BI"]
    csv --> export["export_app_data.py"]
    export --> json["app/app_data.json<br/>coefficients + totals"]
    json --> app["Web app"]
    json --> api["REST API image"]
```

| Component | Technology | Role |
|---|---|---|
| Analysis | Excel, Python, PostgreSQL, Power BI | The same churn analysis in four tools, cross-checked figure by figure |
| Model | Logistic regression, 5 inputs | Churn probability; its coefficients are stored in `app/app_data.json` |
| Web app | Streamlit on Streamlit Community Cloud | Risk simulator, customer-list scoring, engine comparison and charts for people |
| REST API | FastAPI + Uvicorn | The same model for other programs (`/predict`, `/predict/batch`) |
| Packaging | Docker image (`python:3.12-slim`) | One artifact that runs the same locally, in CI and on AWS |
| Hosting | AWS Lambda + Function URL | Runs the container only when a request arrives |
| Image registry | Amazon ECR | Stores the API images; keeps the last 3 |
| CI/CD | GitHub Actions | Tests every push and deploys `main` to AWS |
| Retention messages | Google Gemini (OpenAI-compatible API) | Writes a short message for a customer |

## 2. What happens on a request

1. A program sends `POST /predict` with a customer's five inputs as JSON.
2. The Lambda Function URL receives the HTTPS request.
3. If no container is running, Lambda starts one from the image (a
   **cold start**). The AWS Lambda Web Adapter starts Uvicorn and waits until
   `GET /health` answers before passing requests on.
4. FastAPI validates the input. Impossible values, such as a negative tenure
   or an unknown contract, are rejected with a 422 error.
5. `app/risk.py` adds each input's effect to the intercept and converts the
   total into a probability.
6. The API returns the probability, a risk level and the effect of each input.
7. If more requests follow, the same container answers them (a **warm**
   request). After a period without traffic, Lambda stops it.

The web app and the API share `app/risk.py`, so both return identical results.

## 3. Measurements

Measured on 8 December 2026 from the Streamlit Community Cloud server, with the
"Run comparison" button in the web app: 17 requests per engine for the same
customer (3 months, month-to-month, fiber optic, electronic check, 107.95).

| Engine | First call | Median | Fastest | Probability | Failed calls |
|---|---|---|---|---|---|
| Local (inside the web app) | 0.018 ms | 0.006 ms | 0.006 ms | 0.8032 | 0 |
| AWS API (Lambda) | 4,190 ms | 182.8 ms | 179.5 ms | 0.8032 | 0 |

What the numbers show:

- **Accuracy is identical.** Both engines use the same coefficients.
- **The first API call took about 4.2 seconds**: Lambda had to start the
  container. The following calls took about 180 ms.
- **A warm API call is about 30,000 times slower than the local calculation**,
  yet still under a fifth of a second, which feels instant to a person. Almost
  all of that time is the network round trip between the web app's server and
  AWS (us-east-2, Ohio); the calculation itself takes microseconds.
- These figures depend on the network path and on whether Lambda was idle, so
  they are a single measurement, not a benchmark.

## 4. Decisions

### D1. Serve the logistic regression, not the Random Forest

- **Options:** logistic regression (AUC 0.818) or Random Forest (AUC 0.830 with
  5 inputs, 0.838 with 45 columns).
- **Decision:** logistic regression.
- **Why:** each input's effect can be shown and explained, which the risk
  "bill" in the web app depends on. It is also the same model that was built in
  Excel, so every tool can be checked against it.
- **Trade-off:** about 0.02 AUC lower, measured on a single train/test split.

### D2. Offer the model both inside the web app and as an API

- **Options:** calculation inside the web app only, API only, or both.
- **Decision:** both, with the API as the source of truth for other systems and
  the local calculation as a fallback.

| Situation | Local (inside the web app) | API (Lambda) |
|---|---|---|
| One person uses the simulator | Faster: no network trip | Slower: about 180 ms per answer |
| Another system (CRM, mobile app) needs the risk | Not possible | Any program can call it |
| The model is retrained | Every copy must be updated | Update once; every system gets it |
| Many requests at the same time | Limited to one small server | Lambda starts more copies |
| The internet or AWS is down | Keeps working | Fails, so the web app falls back to local |
| Cost | Free | Free up to 1 million requests a month |
| First request after a quiet period | Instant | Cold start (about 4 s measured) |

### D3. Host the API on AWS Lambda

| Option | How it runs | Cost for low traffic | Main drawback |
|---|---|---|---|
| **AWS Lambda** (chosen) | Starts the container per request, stops when idle | Free tier: 1 million requests and 400,000 GB-seconds a month | Cold starts (about 4 s measured) |
| AWS App Runner | Managed container service | Paid while running | Closed to new customers since 30 April 2026 |
| Amazon ECS (Fargate, Express Mode) | Containers that keep running | Paid for running tasks even with no traffic | More pieces to configure (cluster, networking) |
| A virtual server (Amazon EC2) | A server switched on all the time | Paid every hour it is on | Operating system updates, security and scaling are manual |
| Render (free plan) | Container from the Dockerfile, no credit card | Free | Sleeps after 15 minutes idle; about a minute to wake up |

- **Why Lambda:** an API with occasional traffic fits the pay-per-request model,
  stays within the free tier and needs no server maintenance. It also matches
  the AWS skills that data and cloud roles ask for.
- **When it would change:** with steady, heavy traffic all day, a service that
  keeps containers running (such as ECS) can cost less per request and avoids
  cold starts.

### D4. Deploy the API as a container image

- **Options:** a Lambda `.zip` package with the Python code, or a container image.
- **Decision:** container image.
- **Why:** the same image runs on a laptop with `docker run`, in the CI smoke
  test and on Lambda. The AWS Lambda Web Adapter only runs inside Lambda, so the
  API code did not change.
- **Details:** a whitelist `.dockerignore` keeps `.env` and the data out of the
  image; the container runs as a non-root user; only FastAPI and Uvicorn are
  installed, so the image stays small.

### D5. Store images in Amazon ECR with a lifecycle rule

- **Decision:** a private ECR repository that keeps only the last 3 images.
- **Why:** Lambda pulls images from ECR in the same account and region. Keeping
  3 images allows a rollback to the previous version while keeping storage tiny.
  A rule based on age was rejected because it could delete the image the
  function is using if the code goes unchanged for a while.

### D6. Let GitHub Actions deploy with OIDC, not stored keys

- **Options:** an AWS access key saved as a GitHub secret, or OpenID Connect.
- **Decision:** OIDC with an IAM role.
- **Why:** GitHub receives short-lived credentials for each run and no
  long-lived key exists that could leak. The role trusts only this repository's
  `main` branch and can only push to this ECR repository and update this one
  Lambda function (least privilege).
- **Lesson learned:** GitHub repositories created after 15 July 2026 identify
  themselves with immutable owner and repository IDs in the OIDC subject claim
  (`repo:owner@id/repo@id:ref:refs/heads/main`). The role's trust policy had to
  use that format before AWS accepted the request.

### D7. Deploy only after the tests pass

- **Decision:** one workflow with three jobs: `pytest` (Python, API and SQL
  tests against a temporary PostgreSQL 17 server), `docker` (builds the image
  and checks that `/predict` returns 0.8032) and `deploy`, which runs only on
  `main` and only if both test jobs pass.
- **Lesson learned:** Lambda accepts only single-architecture images without
  provenance or SBOM attestations, so the deploy job builds with
  `--platform linux/amd64 --provenance=false --sbom=false`.

### D8. Keep costs under control

- AWS Budgets: an alert on any spend and a 1 USD monthly budget with an alert
  at 50%.
- Lambda only runs when a request arrives; the free tier covers far more
  traffic than a portfolio project receives.
- ECR keeps only the last 3 images.
- Kill switch: setting the function's reserved concurrency to 0 stops it
  immediately.
- The web app limits live LLM messages to 3 per visit and falls back to a saved
  real example.

### D9. Publish summaries, never customer rows

- The web app and the API use only `app/app_data.json`: model coefficients and
  aggregated figures. The CSV is not in the repository.
- The LLM receives seven profile fields and no customer ID.

## 5. Limits and what would change in production

| Today | In a production system |
|---|---|
| Public Function URL with no authentication | API Gateway with API keys or OAuth, and rate limits per client |
| Cold starts of a few seconds | Provisioned concurrency to keep containers warm, at an extra cost |
| Coefficients copied into a JSON file | A model registry with versioned models and automatic retraining |
| Budget alerts only | Monitoring and alarms on errors and latency (Amazon CloudWatch) |
| One train/test split | Cross-validation and monitoring of the model's accuracy over time |
| Trained on the IBM Telco sample | Retrained on the company's own customer data |

## References

- [AWS App Runner availability change](https://docs.aws.amazon.com/ja_jp/apprunner/latest/dg/apprunner-availability-change.html)
- [AWS Lambda pricing](https://www.aws.amazon.com/lambda/pricing/)
- [AWS Lambda Web Adapter](https://aws.github.io/aws-lambda-web-adapter)
- [Lambda container image errors (manifest formats)](https://www.repost.aws/knowledge-center/lambda-ecr-image-errors)
- [GitHub: immutable subject claims for OIDC tokens](https://github.blog/changelog/2026-04-23-immutable-subject-claims-for-github-actions-oidc-tokens)
- [GitHub OIDC reference](https://docs.github.com/en/actions/reference/security/oidc)
- [Render free plan limits](https://render.com/docs/free)
