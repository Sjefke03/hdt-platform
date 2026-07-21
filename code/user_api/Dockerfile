FROM python:3.11-slim
WORKDIR /app
COPY user_api/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shared /app/shared
COPY user_api /app/user_api
ENV PYTHONPATH=/app
CMD ["python", "-m", "user_api.service"]
