FROM python:3.11-slim
WORKDIR /app
COPY management_data_manager/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shared /app/shared
COPY management_data_manager /app/management_data_manager
ENV PYTHONPATH=/app
CMD ["python", "-m", "management_data_manager.service"]
