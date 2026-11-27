CREATE OR REPLACE FUNCTION finance_check_balance() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE jid bigint; n bigint; d numeric; c numeric;
BEGIN
  IF TG_TABLE_NAME = 'finance_journal' THEN jid := NEW.id; ELSE jid := NEW.journal_id; END IF;
  SELECT count(*), coalesce(sum(debit),0), coalesce(sum(credit),0) INTO n,d,c FROM finance_line WHERE journal_id=jid;
  IF n < 2 OR d <> c THEN RAISE EXCEPTION 'Unbalanced journal %', jid; END IF;
  RETURN NULL;
END $$;
CREATE OR REPLACE FUNCTION finance_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'Posted ledger is immutable'; END $$;
CREATE OR REPLACE FUNCTION finance_line_scope() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM finance_journal j JOIN finance_account a ON a.id = NEW.account_id
    WHERE j.id = NEW.journal_id
      AND j.tenant_id = a.tenant_id
      AND j.entity_id = a.entity_id
      AND j.posting_xid = pg_current_xact_id()::text
  ) THEN
    RAISE EXCEPTION 'Invalid scope or journal already committed';
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS fin_balance_j ON finance_journal;
CREATE CONSTRAINT TRIGGER fin_balance_j AFTER INSERT ON finance_journal DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION finance_check_balance();
DROP TRIGGER IF EXISTS fin_balance_l ON finance_line;
CREATE CONSTRAINT TRIGGER fin_balance_l AFTER INSERT ON finance_line DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION finance_check_balance();
DROP TRIGGER IF EXISTS fin_immutable_j ON finance_journal;
CREATE TRIGGER fin_immutable_j BEFORE UPDATE OR DELETE ON finance_journal FOR EACH ROW EXECUTE FUNCTION finance_immutable();
DROP TRIGGER IF EXISTS fin_immutable_l ON finance_line;
CREATE TRIGGER fin_immutable_l BEFORE UPDATE OR DELETE ON finance_line FOR EACH ROW EXECUTE FUNCTION finance_immutable();
DROP TRIGGER IF EXISTS fin_scope_l ON finance_line;
CREATE TRIGGER fin_scope_l BEFORE INSERT ON finance_line FOR EACH ROW EXECUTE FUNCTION finance_line_scope();
