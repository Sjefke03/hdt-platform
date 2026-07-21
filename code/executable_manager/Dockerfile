FROM python:3.11-slim
WORKDIR /app
COPY executable_manager/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shared /app/shared
COPY executable_manager /app/executable_manager
ENV PYTHONPATH=/app
CMD ["python", "-m", "executable_manager.service"]
