# Demo processing Lambda: a streaming web server (server.py) run by the AWS Lambda Web Adapter.
# Build from the repo root:
#   docker build --provenance=false -f backend/process/Dockerfile -t invoice2erp-process .
# Locally it is a plain web server: docker run -p 8080:8080 invoice2erp-process
FROM python:3.12-slim

# The adapter runs as a Lambda extension and forwards Function URL requests to the server.
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 /lambda-adapter /opt/extensions/lambda-adapter

# EasyOCR models are downloaded at build time, so a cold start never fetches them.
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    EASYOCR_MODULE_PATH=/opt/easyocr \
    PORT=8080 \
    AWS_LWA_PORT=8080 \
    AWS_LWA_READINESS_CHECK_PATH=/healthz \
    AWS_LWA_INVOKE_MODE=response_stream

COPY backend/process/requirements.txt /tmp/requirements.txt
RUN pip install --extra-index-url https://download.pytorch.org/whl/cpu -r /tmp/requirements.txt boto3 \
 && python -c "import easyocr; easyocr.Reader(['en'], gpu=False, verbose=False)" \
 && chmod -R a+rX /opt/easyocr

# Lambda only allows writes under /tmp.
ENV HOME=/tmp
WORKDIR /app
COPY erp.py ./
COPY src/ ./src/
COPY master_data/ ./master_data/
COPY backend/process/server.py ./

CMD ["python", "server.py"]
