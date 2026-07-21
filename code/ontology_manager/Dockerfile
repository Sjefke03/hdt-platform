FROM python:3.11-slim
WORKDIR /app
COPY ontology_manager/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shared /app/shared
COPY ontology_manager /app/ontology_manager
ENV PYTHONPATH=/app
CMD ["python", "-m", "ontology_manager.service"]
