# Container image for the churn prediction API (api/main.py).
#
# Build:  docker build -t telco-churn-api .
# Run:    docker run --rm -p 8000:8000 telco-churn-api
# Docs:   http://127.0.0.1:8000/docs

FROM python:3.12-slim

# Do not write .pyc files; print logs straight away
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv

# Install dependencies first, so this layer is cached when only the code changes
COPY api/requirements.txt api/requirements.txt
RUN pip install --no-cache-dir -r api/requirements.txt

# Only the files the API needs (see .dockerignore)
COPY api/ api/
COPY app/risk.py app/app_data.json app/

# AWS Lambda Web Adapter: lets the same image run on AWS Lambda.
# It only starts inside Lambda; locally the API runs as a normal web server.
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.0.0 /lambda-adapter /opt/extensions/lambda-adapter
ENV AWS_LWA_PORT=8000 \
    AWS_LWA_READINESS_CHECK_PATH=/health

# Run as a regular user, not as root
RUN useradd --create-home apiuser
USER apiuser

EXPOSE 8000

# Lets Docker (and the cloud) check that the API is alive
HEALTHCHECK --interval=30s --timeout=3s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"

CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
