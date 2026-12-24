//! user_data_ingress: reserved for device streams. It holds its place on the bus and, like
//! the Python version, sends nothing by itself.

use hdt_shared::bus::{shutdown_signal, Bus};
use hdt_shared::Result;

#[tokio::main]
async fn main() -> Result<()> {
    let _bus = Bus::connect("user_data_ingress").await?;
    shutdown_signal().await;
    Ok(())
}
