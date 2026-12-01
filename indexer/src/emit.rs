//! Notifies the rest of the system (Python engine, Go services) that a block was processed.
//! Postgres is the source of truth; the stream is a wake-up signal. Emit failures never stop indexing.
use crate::types::*;
use async_trait::async_trait;
use serde_json::json;

pub const STREAM_BLOCK_PROCESSED: &str = "stream:block_processed";
pub const STREAM_ORACLE_UPDATE: &str = "stream:oracle_update";

#[async_trait]
pub trait Emitter: Send + Sync {
    async fn block_processed(
        &self,
        protocol: &str,
        chain_id: u64,
        h: &Header,
        positions_changed: usize,
    );
    /// A Chainlink round changed (schemas/json/oracle_update.v1.json).
    async fn oracle_update(&self, chain_id: u64, feed: &FeedInfo, upd: &FeedRead, block: &Header);
}

pub struct NoopEmitter;
#[async_trait]
impl Emitter for NoopEmitter {
    async fn oracle_update(&self, _: u64, _: &FeedInfo, _: &FeedRead, _: &Header) {}
    async fn block_processed(&self, _: &str, _: u64, _: &Header, _: usize) {}
}

/// Builds a `block_processed.v1` message (schemas/json/block_processed.v1.json).
pub fn block_processed_message(
    protocol: &str,
    chain_id: u64,
    h: &Header,
    positions_changed: usize,
    trace_id: &str,
) -> String {
    json!({
        "schema_version": 1,
        "trace_id": trace_id,
        "protocol": protocol,
        "chain_id": chain_id,
        "block_number": h.number,
        "block_hash": hash_str(&h.hash),
        "ts": iso8601(h.timestamp),
        "positions_changed": positions_changed,
    })
    .to_string()
}

/// Builds an `oracle_update.v1` message.
pub fn oracle_update_message(
    chain_id: u64,
    feed: &FeedInfo,
    u: &FeedRead,
    block: &Header,
    trace_id: &str,
) -> String {
    json!({
        "schema_version": 1,
        "trace_id": trace_id,
        "chain_id": chain_id,
        "feed": addr_str(&feed.feed),
        "kind": feed.kind.as_str(),
        "asset": feed.asset.as_ref().map(addr_str),
        "description": feed.description,
        "block_number": block.number,
        "round_id": u.round_id.to_string(),
        "answer": u.answer.to_string(),
        "decimals": feed.decimals,
        "started_at": iso8601(u.started_at),
        "updated_at": iso8601(u.updated_at),
    })
    .to_string()
}

/// Unix seconds -> "YYYY-MM-DDTHH:MM:SSZ" (UTC) without a date library.
pub fn iso8601(ts: u64) -> String {
    let days = (ts / 86_400) as i64;
    let secs = ts % 86_400;
    // civil-from-days (Howard Hinnant's algorithm)
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = if m <= 2 { y + 1 } else { y };
    format!(
        "{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}Z",
        secs / 3600,
        (secs % 3600) / 60,
        secs % 60
    )
}

pub struct RedisEmitter {
    conn: redis::aio::ConnectionManager,
    maxlen: usize,
}

impl RedisEmitter {
    pub async fn connect(url: &str) -> anyhow::Result<Self> {
        let client = redis::Client::open(url)?;
        let conn = redis::aio::ConnectionManager::new(client).await?;
        Ok(Self {
            conn,
            maxlen: 10_000,
        })
    }
}

#[async_trait]
impl Emitter for RedisEmitter {
    async fn block_processed(
        &self,
        protocol: &str,
        chain_id: u64,
        h: &Header,
        positions_changed: usize,
    ) {
        let trace = format!("{chain_id}-{}-{}", h.number, &hash_str(&h.hash)[2..10]);
        let msg = block_processed_message(protocol, chain_id, h, positions_changed, &trace);
        self.xadd(STREAM_BLOCK_PROCESSED, msg).await;
    }

    async fn oracle_update(&self, chain_id: u64, feed: &FeedInfo, upd: &FeedRead, block: &Header) {
        let trace = format!(
            "{chain_id}-{}-{}",
            block.number,
            &addr_str(&feed.feed)[2..10]
        );
        let msg = oracle_update_message(chain_id, feed, upd, block, &trace);
        self.xadd(STREAM_ORACLE_UPDATE, msg).await;
    }
}

impl RedisEmitter {
    async fn xadd(&self, stream: &str, msg: String) {
        let mut conn = self.conn.clone();
        let res: redis::RedisResult<String> = redis::cmd("XADD")
            .arg(stream)
            .arg("MAXLEN")
            .arg("~")
            .arg(self.maxlen)
            .arg("*")
            .arg("data")
            .arg(msg)
            .query_async(&mut conn)
            .await;
        if let Err(e) = res {
            crate::metrics::EMIT_ERRORS.inc();
            tracing::warn!(error = %e, stream, "redis XADD failed (indexing continues)");
        }
    }
}

#[async_trait]
impl Emitter for Box<dyn Emitter> {
    async fn block_processed(
        &self,
        protocol: &str,
        chain_id: u64,
        h: &Header,
        positions_changed: usize,
    ) {
        (**self)
            .block_processed(protocol, chain_id, h, positions_changed)
            .await
    }

    async fn oracle_update(&self, chain_id: u64, feed: &FeedInfo, upd: &FeedRead, block: &Header) {
        (**self).oracle_update(chain_id, feed, upd, block).await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use alloy::primitives::B256;

    #[test]
    fn iso8601_known_values() {
        assert_eq!(iso8601(0), "1970-01-01T00:00:00Z");
        assert_eq!(iso8601(1_700_000_000), "2023-11-14T22:13:20Z");
        assert_eq!(iso8601(951_782_400), "2000-02-29T00:00:00Z"); // leap day
    }

    #[test]
    fn oracle_message_has_required_schema_fields_and_signed_answers() {
        use alloy::primitives::{Address, I256, U256};
        let h = Header {
            number: 9,
            hash: B256::repeat_byte(1),
            parent_hash: B256::repeat_byte(2),
            timestamp: 1_700_000_000,
        };
        let feed = FeedInfo {
            feed: Address::repeat_byte(0xfe),
            asset: None,
            description: "ETH / USD".into(),
            decimals: 8,
            kind: FeedKind::Price,
        };
        let u = FeedRead {
            feed: feed.feed,
            round_id: U256::from(18_446_744_073_709_551_617u128),
            answer: I256::try_from(-5i64).unwrap(),
            started_at: 1_699_999_000,
            updated_at: 1_699_999_990,
        };
        let v: serde_json::Value =
            serde_json::from_str(&oracle_update_message(1, &feed, &u, &h, "t")).unwrap();
        for k in [
            "schema_version",
            "trace_id",
            "chain_id",
            "feed",
            "block_number",
            "round_id",
            "answer",
            "updated_at",
        ] {
            assert!(v.get(k).is_some(), "missing {k}");
        }
        assert_eq!(v["answer"], "-5");
        assert_eq!(v["round_id"], "18446744073709551617"); // > 2^64: strings, never JSON numbers
        assert_eq!(v["kind"], "price");
    }

    #[test]
    fn message_matches_schema_fields() {
        let h = Header {
            number: 7,
            hash: B256::repeat_byte(1),
            parent_hash: B256::repeat_byte(2),
            timestamp: 1_700_000_000,
        };
        let v: serde_json::Value =
            serde_json::from_str(&block_processed_message("aave_v3", 1, &h, 3, "t")).unwrap();
        for k in [
            "schema_version",
            "trace_id",
            "protocol",
            "chain_id",
            "block_number",
            "block_hash",
            "ts",
        ] {
            assert!(v.get(k).is_some(), "missing {k}");
        }
        assert_eq!(v["schema_version"], 1);
        assert_eq!(v["block_number"], 7);
    }
}
