// Generated from fraud-context 1.1.0. Do not edit.

export const CONTEXT_NAME = "fraud-context";
export const CONTEXT_HASH = "e99add9d1ef6b5a4594faf53dd10e7b684d204e9fb3a3d61b1221b739b67079c";

/** Facts for one customer. Null means missing or too old, never zero. */
export interface FraudContext {
  /** Average amount_lkr of transactions in the last 30d. Exact decimal, as text. */
  avg_amount_30d: string | null;
  /** Number of different country values in transactions in the last 7d. */
  countries_7d: number | null;
  /** Whether any device_id in devices was first seen in the last 1d. */
  new_device: boolean | null;
  /** Number of transactions in the last 1d. */
  txn_count_24h: number | null;
}
