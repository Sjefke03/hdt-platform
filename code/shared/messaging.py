"""
messaging.py — BaseService + @produces / @consumes decorators.

How it works:
  1. registry.yaml defines which service may produce/consume which queues.
  2. @produces("queue.name") / @consumes("queue.name") tag methods at definition time.
  3. BaseService.__init__ calls _validate_registry(), which walks all tagged methods
     and raises RegistryViolation immediately if any permission is missing.
  4. @produces wraps the method: the return dict is schema-validated then published.
  5. @consumes methods are auto-registered as AMQP consumers in _start_consuming();
     incoming message bodies are schema-validated before the handler is called.
"""

import inspect
import json
import logging
import os
import threading
import time
import uuid
from functools import wraps
from pathlib import Path
from typing import Optional, Type

import pika
import yaml
from pydantic import BaseModel, ValidationError

from .schemas import SCHEMA_MAP

# ---------------------------------------------------------------------------
# Unified logger
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
logging.getLogger("pika").setLevel(logging.CRITICAL)
_logger = logging.getLogger("messaging")

_VERBOSE_PRODUCE = os.environ.get("VERBOSE_PRODUCE", "").lower() in ("1", "true", "yes")
_VERBOSE_CONSUME = os.environ.get("VERBOSE_CONSUME", "").lower() in ("1", "true", "yes")


def _log_produce(service: str, queue: str, payload: dict):
    if _VERBOSE_PRODUCE:
        _logger.info("PRODUCE  %-5s -> %-5s  %s", service, queue, json.dumps(payload))
    else:
        _logger.info("PRODUCE  %-5s -> %s", service, queue)


def _log_consume(service: str, queue: str, payload: dict):
    if _VERBOSE_CONSUME:
        _logger.info("CONSUME  %-5s <- %-5s  %s", service, queue, json.dumps(payload))
    else:
        _logger.info("CONSUME  %-5s <- %s", service, queue)

# ---------------------------------------------------------------------------
# Load registry once at import time
# ---------------------------------------------------------------------------
_REGISTRY_PATH = Path(__file__).parent / "registry.yaml"

with open(_REGISTRY_PATH) as _f:
    _REGISTRY: dict = yaml.safe_load(_f)


def _queue_schema(queue: str) -> Optional[Type[BaseModel]]:
    schema_name = _REGISTRY["queues"].get(queue, {}).get("schema")
    return SCHEMA_MAP.get(schema_name) if schema_name else None


def field(msg, name: str, default=None):
    """Read a field from a consumed message regardless of its shape.

    @consumes delivers either a validated Pydantic model (when the queue has a
    schema) or a plain dict (when it does not). Handlers that need a field from
    both shapes used to repeat ``msg.get(name) if isinstance(msg, dict) else
    getattr(msg, name, default)`` in ~20 places; this is the single source for
    that duality. Callers that want to coalesce a falsy/None value to a concrete
    empty container keep their trailing ``or {}`` / ``or ""``.
    """
    if isinstance(msg, dict):
        return msg.get(name, default)
    return getattr(msg, name, default)


# ---------------------------------------------------------------------------
# Decorators
# ---------------------------------------------------------------------------

def produces(queue: str):
    """
    Mark a method as producing to `queue`.

    The decorated method must return a plain dict. The decorator will:
      - validate the dict against the queue's Pydantic schema
      - publish it to RabbitMQ

    Example:
        @produces("sensor.readings")
        def send_reading(self, sensor_id: str, value: float, unit: str) -> dict:
            return {"sensor_id": sensor_id, "value": value, "unit": unit,
                    "timestamp": datetime.now(timezone.utc).isoformat()}
    """
    def decorator(fn):
        fn._produces_queue = queue  # marker read by _validate_registry

        @wraps(fn)
        def wrapper(self: "BaseService", *args, **kwargs):
            payload: dict = fn(self, *args, **kwargs)
            if payload is None:
                return

            schema = _queue_schema(queue)
            if schema:
                try:
                    schema(**payload)
                except ValidationError as exc:
                    raise ValueError(
                        f"[{self.SERVICE_NAME}] message to '{queue}' failed "
                        f"schema validation:\n{exc}"
                    ) from exc

            self._publish(queue, payload)

        return wrapper
    return decorator


def consumes(queue: str):
    """
    Mark a method as a consumer of `queue`.

    The method receives a validated Pydantic model instance (or a plain dict
    if the queue has no schema defined).

    Example:
        @consumes("sensor.readings")
        def handle_reading(self, msg: SensorReading):
            print(msg.value)
    """
    def decorator(fn):
        fn._consumes_queue = queue  # marker read by _validate_registry / _start_consuming
        return fn
    return decorator


# ---------------------------------------------------------------------------
# RegistryViolation
# ---------------------------------------------------------------------------

class RegistryViolation(Exception):
    """Raised at service startup when a decorator conflicts with registry.yaml."""


# ---------------------------------------------------------------------------
# BaseService
# ---------------------------------------------------------------------------

class BaseService:
    """
    Base class for all RabbitMQ services.

    Subclasses must set SERVICE_NAME to a key that exists in registry.yaml.
    They decorate producer methods with @produces and consumer methods with
    @consumes. BaseService enforces registry permissions and handles the
    AMQP boilerplate.

    Pure producers should override run() and call _connect() then their
    producer methods directly. Pure consumers (and hybrid services) can
    call run() which calls _connect() + _start_consuming().
    """

    SERVICE_NAME: str = ""

    def __init__(self, host: str, user: str = "guest", password: str = "guest"):
        if not self.SERVICE_NAME:
            raise ValueError("Subclass must define SERVICE_NAME")

        self._host = host
        self._credentials = pika.PlainCredentials(user, password)
        self._connection: Optional[pika.BlockingConnection] = None
        self._channel = None

        # Separate connection used exclusively for publishing.
        # Keeps pika thread-safe when _start_consuming() runs in its own thread.
        self._pub_connection: Optional[pika.BlockingConnection] = None
        self._pub_channel = None
        self._pub_lock = threading.Lock()

        # AMQP properties of the message currently being handled by a @consumes
        # callback. Set just before the handler runs (consumption is serial:
        # prefetch_count=1, single consumer thread) so reply() can answer the
        # request's reply_to/correlation_id. Cleared when the handler returns.
        self._active_props: Optional[pika.BasicProperties] = None

        # Validate decorator usage against the registry BEFORE connecting.
        self._validate_registry()

    # ------------------------------------------------------------------
    # Registry validation
    # ------------------------------------------------------------------

    def _validate_registry(self):
        service_def = _REGISTRY["services"].get(self.SERVICE_NAME)
        if service_def is None:
            raise RegistryViolation(
                f"Service '{self.SERVICE_NAME}' is not defined in registry.yaml. "
                f"Known services: {list(_REGISTRY['services'].keys())}"
            )

        allowed_produces = set(service_def.get("produces") or [])
        allowed_consumes = set(service_def.get("consumes") or [])

        for name, method in inspect.getmembers(self.__class__, predicate=inspect.isfunction):
            q = getattr(method, "_produces_queue", None)
            if q is not None and q not in allowed_produces:
                raise RegistryViolation(
                    f"[{self.SERVICE_NAME}] method '{name}' tries to produce to '{q}', "
                    f"but registry only permits: {allowed_produces or 'none'}"
                )
            q = getattr(method, "_consumes_queue", None)
            if q is not None and q not in allowed_consumes:
                raise RegistryViolation(
                    f"[{self.SERVICE_NAME}] method '{name}' tries to consume from '{q}', "
                    f"but registry only permits: {allowed_consumes or 'none'}"
                )

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------

    def _connect(self, retries: int = 10, delay: float = 2.0):
        params = pika.ConnectionParameters(host=self._host, credentials=self._credentials)
        for attempt in range(1, retries + 1):
            try:
                self._connection = pika.BlockingConnection(params)
                self._channel = self._connection.channel()
                _logger.info("READY    %-20s connected to RabbitMQ @ %s", self.SERVICE_NAME, self._host)
                return
            except pika.exceptions.AMQPConnectionError as exc:
                _logger.warning("RETRY    %-20s attempt %d/%d: %s", self.SERVICE_NAME, attempt, retries, exc)
                time.sleep(delay)
        raise RuntimeError(f"[{self.SERVICE_NAME}] could not connect to RabbitMQ")

    def _connect_publisher(self, retries: int = 10, delay: float = 2.0):
        """Create a second connection dedicated to publishing.

        Call this before starting any background threads so that _publish()
        uses this connection instead of the consumer connection.

        heartbeat=0 disables AMQP heartbeats on this connection. The publisher
        connection sits idle between UI-triggered publishes, so it would
        otherwise be closed by RabbitMQ after the 60 s heartbeat timeout.
        """
        params = pika.ConnectionParameters(
            host=self._host,
            credentials=self._credentials,
            heartbeat=0,
        )
        for attempt in range(1, retries + 1):
            try:
                self._pub_connection = pika.BlockingConnection(params)
                self._pub_channel = self._pub_connection.channel()
                _logger.info("READY    %-20s publisher connection established", self.SERVICE_NAME)
                return
            except pika.exceptions.AMQPConnectionError as exc:
                _logger.warning("RETRY    %-20s publisher attempt %d/%d: %s", self.SERVICE_NAME, attempt, retries, exc)
                time.sleep(delay)
        raise RuntimeError(f"[{self.SERVICE_NAME}] publisher could not connect to RabbitMQ")

    def close(self):
        if self._connection and not self._connection.is_closed:
            self._connection.close()
        if self._pub_connection and not self._pub_connection.is_closed:
            self._pub_connection.close()

    # ------------------------------------------------------------------
    # Publishing (called by the @produces wrapper)
    # ------------------------------------------------------------------

    def _publish(self, queue: str, payload: dict):
        # Use the dedicated publish channel when available (thread-safe path).
        # Fall back to the main channel for services that don't run a consumer thread.
        channel = self._pub_channel if self._pub_channel is not None else self._channel
        with self._pub_lock:
            channel.queue_declare(queue=queue, durable=True)
            channel.basic_publish(
                exchange="",
                routing_key=queue,
                body=json.dumps(payload),
                properties=pika.BasicProperties(delivery_mode=2),
            )
        _log_produce(self.SERVICE_NAME, queue, payload)

    # ------------------------------------------------------------------
    # Correlated request/response RPC
    # ------------------------------------------------------------------
    # A worker that must ask another service a question and block for the
    # answer uses request_response(); the answering service replies with
    # self.reply(...). Each call gets a private, exclusive reply queue and a
    # correlation_id, so a late or leftover answer can never be mistaken for
    # this call's answer (the failure mode that scrambled model→image lookups).

    def _assert_can_produce(self, queue: str):
        """Zero-trust check for the request leg of an RPC (mirrors @produces)."""
        allowed = set((_REGISTRY["services"].get(self.SERVICE_NAME) or {}).get("produces") or [])
        if queue not in allowed:
            raise RegistryViolation(
                f"[{self.SERVICE_NAME}] request_response to '{queue}' is not permitted; "
                f"registry allows producing: {allowed or 'none'}"
            )

    def request_response(self, request_queue: str, payload: dict, timeout: float = 5.0) -> dict:
        """Publish `payload` to `request_queue` and block for the correlated reply.

        Opens a dedicated short-lived connection with a private exclusive reply
        queue. Only the message whose correlation_id matches this request is
        accepted; any stray/stale message on the reply queue is discarded.
        Raises TimeoutError if no correlated reply arrives within `timeout` —
        the caller must never proceed on a missing/foreign answer.
        """
        self._assert_can_produce(request_queue)

        schema = _queue_schema(request_queue)
        if schema:
            try:
                schema(**payload)
            except ValidationError as exc:
                raise ValueError(
                    f"[{self.SERVICE_NAME}] request to '{request_queue}' failed "
                    f"schema validation:\n{exc}"
                ) from exc

        corr_id = uuid.uuid4().hex
        result = [None]
        done = threading.Event()

        conn = pika.BlockingConnection(
            pika.ConnectionParameters(host=self._host, credentials=self._credentials)
        )
        try:
            ch = conn.channel()
            callback_queue = ch.queue_declare(queue="", exclusive=True).method.queue

            def on_response(c, method_frame, props, body):
                if props.correlation_id == corr_id:
                    result[0] = json.loads(body)
                    c.basic_ack(method_frame.delivery_tag)
                    done.set()
                else:
                    # A leftover/foreign reply — discard it, keep waiting.
                    c.basic_ack(method_frame.delivery_tag)

            ch.basic_qos(prefetch_count=1)
            ch.basic_consume(queue=callback_queue, on_message_callback=on_response)
            ch.queue_declare(queue=request_queue, durable=True)
            ch.basic_publish(
                exchange="",
                routing_key=request_queue,
                body=json.dumps(payload),
                properties=pika.BasicProperties(
                    reply_to=callback_queue,
                    correlation_id=corr_id,
                    delivery_mode=2,
                ),
            )
            _log_produce(self.SERVICE_NAME, request_queue, payload)

            deadline = time.time() + timeout
            while not done.is_set() and time.time() < deadline:
                conn.process_data_events(time_limit=0.5)
        finally:
            try:
                conn.close()
            except Exception:
                pass

        if not done.is_set():
            raise TimeoutError(
                f"[{self.SERVICE_NAME}] no correlated reply from '{request_queue}' "
                f"within {timeout}s"
            )
        return result[0] or {}

    def reply(self, payload: dict):
        """Answer the message currently being handled, on its reply_to queue.

        Routes `payload` back to the requester's private reply queue with the
        matching correlation_id. No-op (with a warning) if the inbound message
        carried no reply_to — i.e. it did not come from request_response().
        """
        props = self._active_props
        if props is None or not getattr(props, "reply_to", None):
            _logger.warning(
                "REPLY    %-20s called with no reply_to on the active message — dropping",
                self.SERVICE_NAME,
            )
            return
        channel = self._pub_channel if self._pub_channel is not None else self._channel
        with self._pub_lock:
            channel.basic_publish(
                exchange="",
                routing_key=props.reply_to,
                body=json.dumps(payload),
                properties=pika.BasicProperties(
                    correlation_id=props.correlation_id,
                    delivery_mode=1,  # reply queue is ephemeral (exclusive/auto-delete)
                ),
            )
        _log_produce(self.SERVICE_NAME, props.reply_to, payload)

    # ------------------------------------------------------------------
    # Consuming (auto-registers all @consumes methods)
    # ------------------------------------------------------------------

    def _start_consuming(self):
        handlers_registered = 0

        for _name, method in inspect.getmembers(self, predicate=inspect.ismethod):
            queue = getattr(method.__func__, "_consumes_queue", None)
            if queue is None:
                continue

            schema = _queue_schema(queue)
            self._channel.queue_declare(queue=queue, durable=True)
            self._channel.basic_qos(prefetch_count=1)

            # Capture loop variables
            def make_callback(handler, q, s, svc_name):
                def callback(ch, method_frame, _props, body):
                    # Expose the request's reply_to / correlation_id to the handler
                    # so it can answer via self.reply(...). Serial consumption makes
                    # this single slot safe.
                    self._active_props = _props
                    try:
                        data = json.loads(body)
                        if s:
                            try:
                                msg = s(**data)
                            except ValidationError as exc:
                                _logger.error(
                                    "SCHEMA_ERR %-20s <- %-25s  %s — nacking",
                                    svc_name, q, exc,
                                )
                                ch.basic_nack(
                                    delivery_tag=method_frame.delivery_tag, requeue=False
                                )
                                return
                            _log_consume(svc_name, q, data)
                            handler(msg)
                        else:
                            _log_consume(svc_name, q, data)
                            handler(data)
                        ch.basic_ack(delivery_tag=method_frame.delivery_tag)
                    finally:
                        self._active_props = None

                return callback

            self._channel.basic_consume(
                queue=queue,
                on_message_callback=make_callback(method, queue, schema, self.SERVICE_NAME),
            )
            _logger.info("READY    %-20s <- subscribed to '%s'", self.SERVICE_NAME, queue)
            handlers_registered += 1

        if handlers_registered > 0:
            self._channel.start_consuming()

    # ------------------------------------------------------------------
    # Default entry point (consumers / hybrid services)
    # ------------------------------------------------------------------

    def run(self):
        self._connect()
        self._start_consuming()
