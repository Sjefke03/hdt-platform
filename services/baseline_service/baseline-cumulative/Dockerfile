FROM python:3.12-slim
WORKDIR /app
COPY model.py /app/model.py
ENV BASELINE_INPUT_DIR=/data
ENV BASELINE_OUTPUT_DIR=/data
ENTRYPOINT ["python", "/app/model.py", "--mode", "cumulative"]
