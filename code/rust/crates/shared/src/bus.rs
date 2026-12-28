//! RabbitMQ access for every service.
//!
//! Queue names, message shapes and delivery guarantees are the ones in `messaging.py`, so a
//! Rust service and a Python service can stand in for each other on the same broker. What
//! differs is cost: queues are declared once at startup instead of on every publish, messages
//! are handled concurrently instead of one at a time, and an RPC reuses one reply queue
//! instead of opening a connection per call.

use std::collections::HashMap;
use std::future::Future;
use std::panic::AssertUnwindSafe;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use anyhow::{bail, Context, Result};
use futures_util::stream::{select_all, StreamExt};
use futures_util::FutureExt;
use lapin::message::Delivery;
use lapin::options::{
    BasicAckOptions, BasicConsumeOptions, BasicNackOptions, BasicPublishOptions, BasicQosOptions,
    QueueDeclareOptions,
};
use lapin::types::FieldTable;
use lapin::uri::{AMQPAuthority, AMQPScheme, AMQPUri, AMQPUserInfo};
use lapin::{BasicProperties, Channel, Connection, ConnectionProperties};
use serde_json::{json, Value};
use tokio::sync::oneshot;
use tokio::task::JoinSet;

use crate::config::{flag, var};
use crate::json::Obj;
use crate::registry::{permissions, Permissions};
use crate::{db, log};

/// Pause before a message goes back on the queue because the database was unavailable.
const RETRY_DELAY: Duration = Duration::from_secs(2);
/// How long handlers already running may take to finish after SIGTERM. Docker kills at 10 s.
const DRAIN: Duration = Duration::from_secs(8);

/// A schema-valid message.
#[derive(Debug, Default)]
pub struct Msg {
    pub queue: String,
    pub message: String,
    /// An object or null.
    pub payload: Value,
    /// Top-level fields other than `message` and `payload` (the two upload queues have some).
    pub extra: Obj,
    reply_to: Option<String>,
    correlation_id: Option<String>,
}

impl Msg {
    /// Validate a message body against the queue's schema.
    pub fn parse(queue: &str, body: &[u8]) -> Result<Msg> {
        let Value::Object(mut o) = serde_json::from_slice(body)? else {
            bail!("message is not a JSON object");
        };
        let message = match o.remove("message") {
            None => "default".to_owned(),
            Some(Value::String(s)) => s,
            Some(_) => bail!("message: Input should be a valid string"),
        };
        let payload = o.remove("payload").unwrap_or(Value::Null);
        if !matches!(payload, Value::Null | Value::Object(_)) {
            bail!("payload: Input should be a valid dictionary");
        }
        let required = match queue {
            "management.executable.upload" => "manifest",
            "management.service.upload" => "service_manifest",
            _ => "",
        };
        if !required.is_empty() && !o.get(required).is_some_and(Value::is_object) {
            bail!("{required}: a dictionary is required");
        }
        Ok(Msg { queue: queue.to_owned(), message, payload, extra: o, reply_to: None, correlation_id: None })
    }

    /// `payload or {}`, moved out of the message.
    pub fn take_payload(&mut self) -> Obj {
        match self.payload.take() {
            Value::Object(o) => o,
            _ => Obj::new(),
        }
    }

    pub fn has_reply_to(&self) -> bool {
        self.reply_to.is_some()
    }
}

type Pending = Mutex<HashMap<String, oneshot::Sender<Value>>>;

struct Inner {
    service: &'static str,
    permissions: &'static Permissions,
    connection: Connection,
    publisher: Channel,
    pending: Pending,
    reply_queue: tokio::sync::OnceCell<String>,
    verbose_produce: bool,
    verbose_consume: bool,
}

#[derive(Clone)]
pub struct Bus(Arc<Inner>);

impl Bus {
    /// Connect as `service`, waiting for the broker to come up, and declare its queues.
    pub async fn connect(service: &'static str) -> Result<Bus> {
        let permissions = permissions(service)?;
        let host = var("RABBITMQ_HOST", "localhost");
        let uri = AMQPUri {
            scheme: AMQPScheme::AMQP,
            authority: AMQPAuthority {
                userinfo: AMQPUserInfo {
                    username: var("RABBITMQ_USER", "guest"),
                    password: var("RABBITMQ_PASS", "guest"),
                },
                host: host.clone(),
                port: 5672,
            },
            vhost: "/".into(),
            query: Default::default(),
        };
        let mut attempt = 1;
        let connection = loop {
            let props = ConnectionProperties::default().with_connection_name(service.into());
            match Connection::connect_uri(uri.clone(), props).await {
                Ok(c) => break c,
                Err(e) if attempt < 10 => {
                    log!("WARNING", "RETRY    {service:<20} attempt {attempt}/10: {e}");
                    attempt += 1;
                    tokio::time::sleep(Duration::from_secs(2)).await;
                }
                Err(e) => return Err(e).context("could not connect to RabbitMQ"),
            }
        };
        let publisher = connection.create_channel().await?;
        for queue in permissions.produces.union(&permissions.consumes) {
            publisher
                .queue_declare(queue.as_str().into(), QueueDeclareOptions::durable(), FieldTable::default())
                .await
                .with_context(|| format!("declaring {queue}"))?;
        }
        log!("INFO", "READY    {service:<20} connected to RabbitMQ @ {host}");
        Ok(Bus(Arc::new(Inner {
            service,
            permissions,
            connection,
            publisher,
            pending: Pending::default(),
            reply_queue: tokio::sync::OnceCell::new(),
            verbose_produce: flag("VERBOSE_PRODUCE"),
            verbose_consume: flag("VERBOSE_CONSUME"),
        })))
    }

    /// Send `{message, payload}` to a queue this service is allowed to produce to.
    pub async fn publish(&self, queue: &str, message: &str, payload: Value) -> Result<()> {
        self.publish_body(queue, &json!({"message": message, "payload": payload})).await
    }

    /// Send a message whose top-level shape is not `{message, payload}`.
    pub async fn publish_body(&self, queue: &str, body: &Value) -> Result<()> {
        self.check_produce(queue)?;
        self.send(queue, body, BasicProperties::default().with_delivery_mode(2)).await
    }

    fn check_produce(&self, queue: &str) -> Result<()> {
        if !self.0.permissions.produces.contains(queue) {
            bail!("[{}] tries to produce to '{queue}', which registry.yaml does not permit", self.0.service);
        }
        Ok(())
    }

    async fn send(&self, queue: &str, body: &Value, props: BasicProperties) -> Result<()> {
        let bytes = serde_json::to_vec(body)?;
        self.0
            .publisher
            .basic_publish("".into(), queue.into(), BasicPublishOptions::default(), &bytes, props)
            .await?;
        let service = self.0.service;
        if self.0.verbose_produce {
            log!("INFO", "PRODUCE  {service:<5} -> {queue:<5}  {}", String::from_utf8_lossy(&bytes));
        } else {
            log!("INFO", "PRODUCE  {service:<5} -> {queue}");
        }
        Ok(())
    }

    /// Ask another service a question and wait for its correlated answer.
    pub async fn request(&self, queue: &str, message: &str, payload: Value, timeout: Duration) -> Result<Value> {
        self.check_produce(queue)?;
        let reply_queue = self.0.reply_queue.get_or_try_init(|| self.open_reply_queue()).await?;
        let id = uuid::Uuid::new_v4().simple().to_string();
        let (tx, rx) = oneshot::channel();
        self.0.pending.lock().unwrap().insert(id.clone(), tx);
        let props = BasicProperties::default()
            .with_delivery_mode(2)
            .with_reply_to(reply_queue.as_str().into())
            .with_correlation_id(id.as_str().into());
        let sent = self.send(queue, &json!({"message": message, "payload": payload}), props).await;
        let answer = match sent {
            Ok(()) => tokio::time::timeout(timeout, rx).await,
            Err(e) => {
                self.0.pending.lock().unwrap().remove(&id);
                return Err(e);
            }
        };
        self.0.pending.lock().unwrap().remove(&id);
        match answer {
            Ok(Ok(v)) => Ok(v),
            _ => bail!("[{}] no correlated reply from '{queue}' within {}s", self.0.service, timeout.as_secs()),
        }
    }

    async fn open_reply_queue(&self) -> Result<String> {
        let ch = self.0.connection.create_channel().await?;
        let opts = QueueDeclareOptions { exclusive: true, auto_delete: true, ..Default::default() };
        let name = ch.queue_declare("".into(), opts, FieldTable::default()).await?.name().to_string();
        let opts = BasicConsumeOptions { no_ack: true, ..Default::default() };
        let mut replies = ch.basic_consume(name.as_str().into(), "".into(), opts, FieldTable::default()).await?;
        let me = self.clone();
        tokio::spawn(async move {
            let _keep_open = ch;
            while let Some(Ok(d)) = replies.next().await {
                let id = d.properties.correlation_id().as_ref().map(ToString::to_string).unwrap_or_default();
                // A reply nobody waits for any more (timed out) is dropped here.
                if let Some(tx) = me.0.pending.lock().unwrap().remove(&id) {
                    let _ = tx.send(serde_json::from_slice(&d.data).unwrap_or(Value::Null));
                }
            }
        });
        Ok(name)
    }

    /// Answer a message that came from `request`.
    pub async fn reply(&self, to: &Msg, message: &str, payload: Value) -> Result<()> {
        let Some(queue) = &to.reply_to else {
            log!("WARNING", "REPLY    {:<20} no reply_to on the message, dropping", self.0.service);
            return Ok(());
        };
        let mut props = BasicProperties::default().with_delivery_mode(1);
        if let Some(id) = &to.correlation_id {
            props = props.with_correlation_id(id.as_str().into());
        }
        self.send(queue, &json!({"message": message, "payload": payload}), props).await
    }

    /// Consume `queues`, running up to `prefetch` handlers per queue at once, until SIGTERM
    /// (returns `Ok`) or until the broker connection is lost (returns `Err`; the container's
    /// restart policy reconnects).
    ///
    /// `handler` itself is called one message at a time in delivery order; only the futures it
    /// returns run concurrently. A handler that needs ordering takes its place in line before
    /// returning the future.
    ///
    /// A message is acknowledged when its handler succeeds. If the database was unreachable it
    /// goes back on the queue after a pause. Any other failure gets one retry and is then
    /// dropped with an error in the log, so one bad message cannot take the service down.
    pub async fn serve<F, Fut>(&self, queues: &[&str], prefetch: u16, handler: F) -> Result<()>
    where
        F: Fn(Msg) -> Fut,
        Fut: Future<Output = Result<()>> + Send + 'static,
    {
        let service = self.0.service;
        let channel = self.0.connection.create_channel().await?;
        channel.basic_qos(prefetch, BasicQosOptions::default()).await?;
        let mut streams = Vec::new();
        for &queue in queues {
            if !self.0.permissions.consumes.contains(queue) {
                bail!("[{service}] tries to consume from '{queue}', which registry.yaml does not permit");
            }
            let consumer = channel
                .basic_consume(queue.into(), "".into(), BasicConsumeOptions::default(), FieldTable::default())
                .await?;
            log!("INFO", "READY    {service:<20} <- subscribed to '{queue}'");
            let queue = queue.to_owned();
            // A consumer that ends means its queue or the connection is gone.
            let ended = futures_util::stream::once(async { None });
            streams.push(consumer.map(Some).chain(ended).map(move |d| (queue.clone(), d)).boxed());
        }
        let mut deliveries = select_all(streams);
        let mut running = JoinSet::new();
        let stop = shutdown_signal();
        tokio::pin!(stop);
        loop {
            let (queue, delivery) = tokio::select! {
                () = &mut stop => break,
                Some(_) = running.join_next(), if !running.is_empty() => continue,
                next = deliveries.next() => match next {
                    Some((queue, Some(Ok(d)))) => (queue, d),
                    Some((queue, Some(Err(e)))) => return Err(e).with_context(|| format!("consuming {queue}")),
                    Some((queue, None)) => bail!("the consumer of {queue} was cancelled"),
                    None => bail!("nothing to consume"),
                },
            };
            let mut msg = match Msg::parse(&queue, &delivery.data) {
                Ok(m) => m,
                Err(e) => {
                    log!("ERROR", "SCHEMA_ERR {service:<20} <- {queue:<25}  {e:#}, nacking");
                    delivery.nack(BasicNackOptions { requeue: false, ..Default::default() }).await?;
                    continue;
                }
            };
            if self.0.verbose_consume {
                log!("INFO", "CONSUME  {service:<5} <- {queue:<5}  {}", String::from_utf8_lossy(&delivery.data));
            } else {
                log!("INFO", "CONSUME  {service:<5} <- {queue}");
            }
            msg.reply_to = delivery.properties.reply_to().as_ref().map(ToString::to_string).filter(|s| !s.is_empty());
            msg.correlation_id = delivery.properties.correlation_id().as_ref().map(ToString::to_string);
            let work = handler(msg);
            running.spawn(settle(service, queue, delivery, work));
        }
        log!("INFO", "STOP     {service:<20} finishing {} message(s)", running.len());
        let _ = tokio::time::timeout(DRAIN, async { while running.join_next().await.is_some() {} }).await;
        let _ = self.0.connection.close(200, "shutdown".into()).await;
        Ok(())
    }
}

/// Run one handler and tell the broker how it went.
async fn settle(service: &str, queue: String, d: Delivery, work: impl Future<Output = Result<()>>) {
    let result = AssertUnwindSafe(work)
        .catch_unwind()
        .await
        .unwrap_or_else(|_| Err(anyhow::anyhow!("handler panicked")));
    let settled = match result {
        Ok(()) => d.ack(BasicAckOptions::default()).await,
        Err(e) => {
            let transient = db::is_transient(&e);
            let requeue = transient || !d.redelivered;
            let next = if requeue { "will retry" } else { "giving up on this message" };
            log!("ERROR", "HANDLER  {service:<20} <- {queue}: {e:#}; {next}");
            if transient {
                tokio::time::sleep(RETRY_DELAY).await;
            }
            d.nack(BasicNackOptions { requeue, ..Default::default() }).await
        }
    };
    if let Err(e) = settled {
        log!("ERROR", "ACK      {service:<20} <- {queue}: {e}");
    }
}

pub async fn shutdown_signal() {
    use tokio::signal::unix::{signal, SignalKind};
    let mut term = signal(SignalKind::terminate()).expect("SIGTERM handler");
    tokio::select! {
        _ = term.recv() => {}
        _ = tokio::signal::ctrl_c() => {}
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn messages_are_validated_like_the_pydantic_schemas() {
        let m = Msg::parse("user.api.request", br#"{"payload":{"a":1}}"#).unwrap();
        assert_eq!((m.message.as_str(), &m.payload), ("default", &json!({"a": 1})));
        assert!(Msg::parse("user.api.request", br#"{"message":"x","payload":null}"#).unwrap().payload.is_null());
        for bad in ["[]", "nope", r#"{"message":1}"#, r#"{"payload":[1]}"#] {
            assert!(Msg::parse("user.api.request", bad.as_bytes()).is_err(), "{bad}");
        }
        assert!(Msg::parse("management.executable.upload", br#"{"payload":{}}"#).is_err());
        let up = Msg::parse("management.executable.upload", br#"{"manifest":{"name":"x"}}"#).unwrap();
        assert_eq!(up.extra["manifest"]["name"], "x");
    }
}
