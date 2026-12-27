-- A reading of the past is signed like a receipt, but no decision can be based on one.
ALTER TABLE ledger DROP CONSTRAINT ledger_kind_check;
ALTER TABLE ledger ADD CONSTRAINT ledger_kind_check
    CHECK (kind IN ('receipt', 'decision', 'past_reading'));
