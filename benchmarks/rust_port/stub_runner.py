#!/usr/bin/env python3
"""A model runner that does no work: answers every executable.runner.request at once.

Used by `stack.py up ... --stub-runner` so bench.py measures the platform's own overhead
(API → bus → data manager → orchestrator → results → database) without container start-up.
"""
import json

import pika

CURVE = {"timestamps_min": [5.0 * i for i in range(49)],
         "values": [5.0 + 0.1 * i for i in range(49)], "unit": "mmol/L"}

conn = pika.BlockingConnection(pika.ConnectionParameters("localhost"))
ch = conn.channel()
for q in ("executable.runner.request", "executable.runner.results"):
    ch.queue_declare(q, durable=True)
ch.basic_qos(prefetch_count=100)


def on_run(c, m, _p, body):
    try:
        p = json.loads(body)["payload"]
        p["run_id"], p["executable_id"], p["inputs"].items()
    except (ValueError, KeyError, TypeError, AttributeError):   # resilience.py sends such messages
        return c.basic_ack(m.delivery_tag)
    # cardio steps echo their inputs so downstream sources resolve; others emit a curve
    outputs = {**{k: v for k, v in p["inputs"].items() if v is not None}, "plasma_glucose_sim": CURVE,
               "cumulative_glucose_sim": CURVE}
    c.basic_publish("", "executable.runner.results", json.dumps({"message": "results", "payload": {
        "run_id": p["run_id"], "executable_id": p["executable_id"], "outputs": outputs,
        "status": "ok", "error": None, "execution_ms": 0, "stage_timings": None}}),
        pika.BasicProperties(delivery_mode=2))
    c.basic_ack(m.delivery_tag)


ch.basic_consume("executable.runner.request", on_run)
ch.start_consuming()
