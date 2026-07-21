FROM python:3.11-slim
WORKDIR /app
COPY executable_runners/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shared /app/shared
COPY executable_runners /app/executable_runners
ENV PYTHONPATH=/app
CMD ["python", "-m", "executable_runners.service"]
