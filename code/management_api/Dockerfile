FROM python:3.11-slim
WORKDIR /app
COPY management_api/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shared /app/shared
COPY management_api /app/management_api
ENV PYTHONPATH=/app
CMD ["python", "-m", "management_api.service"]
