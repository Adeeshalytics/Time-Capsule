ALTER TABLE quarantine ADD COLUMN fact_id uuid REFERENCES facts (fact_id);
ALTER TABLE quarantine ADD CHECK (fact_id IS NULL OR status = 'released');
GRANT UPDATE (fact_id) ON quarantine TO capsule_app;
