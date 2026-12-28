-- The signed chain starts at 1, so nothing may come before it.
ALTER TABLE facts ADD CONSTRAINT facts_position_check CHECK (position >= 1);
