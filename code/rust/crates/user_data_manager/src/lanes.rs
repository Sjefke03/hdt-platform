//! Per-user ordering. Different users are served concurrently, but one user's writes happen in
//! the order they were sent, and a read sees every write sent before it.

use std::collections::HashMap;
use std::future::Future;
use std::sync::{Arc, Mutex};

use futures_util::FutureExt;
use tokio::sync::RwLock;

#[derive(Default)]
pub struct Lanes(Mutex<HashMap<String, Arc<RwLock<()>>>>);

impl Lanes {
    /// Join `user`'s queue now; the returned future resolves to a guard when it is our turn.
    /// Call this in delivery order, before any await: the place in line is taken by the call.
    pub fn enter(&self, user: &str, write: bool) -> impl Future<Output = Box<dyn Send>> + Send + use<> {
        let lane = {
            let mut lanes = self.0.lock().unwrap();
            if lanes.len() > 10_000 {
                lanes.retain(|_, lane| Arc::strong_count(lane) > 1);
            }
            lanes.entry(user.to_owned()).or_default().clone()
        };
        let mut turn = async move {
            if write {
                Box::new(lane.write_owned().await) as Box<dyn Send>
            } else {
                Box::new(lane.read_owned().await)
            }
        }
        .boxed();
        // tokio's RwLock is first come, first served from the first poll.
        let now = (&mut turn).now_or_never();
        async move {
            match now {
                Some(guard) => guard,
                None => turn.await,
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn turns_are_taken_when_entering_not_when_awaiting() {
        let lanes = Lanes::default();
        let first = lanes.enter("a", true);
        let mut read = Box::pin(lanes.enter("a", false));
        let mut last = Box::pin(lanes.enter("a", true));
        assert!((&mut last).now_or_never().is_none() && (&mut read).now_or_never().is_none());
        assert!(lanes.enter("b", true).now_or_never().is_some(), "other users do not wait");
        drop(first.await);
        assert!((&mut last).now_or_never().is_none(), "the earlier read goes first");
        drop(read.await);
        last.await;
    }
}
