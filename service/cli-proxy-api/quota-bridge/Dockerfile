FROM python:3.12-slim-bookworm
WORKDIR /app
COPY quota_bridge.py dashboard.html ./
CMD ["python", "-Bu", "quota_bridge.py", "--host", "0.0.0.0", "--port", "8080"]
