FROM python:3.12-slim
WORKDIR /app
COPY model.py /app/model.py
ENV FLAT_INPUT_DIR=/data
ENV FLAT_OUTPUT_DIR=/data
ENTRYPOINT ["python", "/app/model.py", "--mode", "cumulative"]
