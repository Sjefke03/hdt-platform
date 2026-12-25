//! Postgres pool plus three helpers that prepare each statement once per connection.

use anyhow::{Context, Result};
use deadpool_postgres::{Manager, ManagerConfig, Pool, RecyclingMethod};
pub use deadpool_postgres::{GenericClient, Object as Client, Transaction};
use tokio_postgres::types::ToSql;
pub use tokio_postgres::{types::Json, Row};
pub use uuid::Uuid;

use crate::config::{num, var};

pub type Params<'a> = &'a [&'a (dyn ToSql + Sync)];

#[derive(Clone)]
pub struct Db(Pool);

impl Db {
    pub fn from_env() -> Result<Db> {
        let mut pg = tokio_postgres::Config::new();
        pg.host(var("DB_HOST", "localhost"))
            .port(num("DB_PORT", 5432))
            .dbname(var("DB_NAME", "platform"))
            .user(var("DB_USER", "platform"))
            .password(var("DB_PASS", "platformpass"))
            // Plan each prepared statement once. Left to itself, Postgres plans some of the larger
            // joins again on every call, which takes far longer than running them.
            .options("-c plan_cache_mode=force_generic_plan");
        let mgr = Manager::from_config(
            pg,
            tokio_postgres::NoTls,
            ManagerConfig { recycling_method: RecyclingMethod::Fast },
        );
        // Postgres allows 100 connections by default and seven services share it.
        Ok(Db(Pool::builder(mgr).max_size(num("DB_POOL_SIZE", 10)).build()?))
    }

    pub async fn get(&self) -> Result<Client> {
        self.0.get().await.context("no database connection")
    }
}

pub async fn rows(c: &impl GenericClient, sql: &str, p: Params<'_>) -> Result<Vec<Row>> {
    let st = c.prepare_cached(sql).await?;
    Ok(c.query(&st, p).await?)
}

/// The first row, if any.
pub async fn opt(c: &impl GenericClient, sql: &str, p: Params<'_>) -> Result<Option<Row>> {
    Ok(rows(c, sql, p).await?.into_iter().next())
}

pub async fn exec(c: &impl GenericClient, sql: &str, p: Params<'_>) -> Result<u64> {
    let st = c.prepare_cached(sql).await?;
    Ok(c.execute(&st, p).await?)
}

/// Could trying again later succeed? True when the database was unreachable or refused the
/// work for a passing reason, false when it rejected the statement itself.
pub fn is_transient(e: &anyhow::Error) -> bool {
    e.chain().any(|c| {
        if let Some(pg) = c.downcast_ref::<tokio_postgres::Error>() {
            return match pg.code() {
                // 08 connection, 40 deadlock/serialisation, 53 out of resources, 57P shutdown
                Some(code) => ["08", "40", "53", "57P"].iter().any(|p| code.code().starts_with(p)),
                None => pg.is_closed() || std::error::Error::source(pg).is_some_and(|s| s.is::<std::io::Error>()),
            };
        }
        c.is::<deadpool_postgres::PoolError>()
    })
}

/// The database's own message for an error, without the driver's wrapping.
pub fn message(e: &anyhow::Error) -> String {
    e.chain()
        .find_map(|c| c.downcast_ref::<tokio_postgres::Error>()?.as_db_error())
        .map_or_else(|| format!("{e:#}"), |d| d.message().to_owned())
}

/// Parse an id that came from a client. The message is Python's, which clients see.
pub fn uuid(s: &str) -> Result<Uuid> {
    Uuid::parse_str(s).map_err(|_| anyhow::anyhow!("badly formed hexadecimal UUID string"))
}
