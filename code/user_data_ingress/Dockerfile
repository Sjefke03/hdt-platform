FROM python:3.11-slim
WORKDIR /app
COPY user_data_ingress/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shared /app/shared
COPY user_data_ingress /app/user_data_ingress
ENV PYTHONPATH=/app
CMD ["python", "-m", "user_data_ingress.service"]
