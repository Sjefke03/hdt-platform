FROM python:3.12-slim
WORKDIR /app
COPY model.py /app/model.py
ENV DEMO_INPUT_DIR=/data
ENV DEMO_OUTPUT_DIR=/data
ENTRYPOINT ["python", "/app/model.py"]
