from django.db import migrations

FORWARD = """
CREATE FUNCTION intelligence_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Intelligence history is immutable';
END;
$$;
CREATE TRIGGER intel_def_immutable BEFORE UPDATE OR DELETE ON intelligence_metricdefinition
FOR EACH ROW EXECUTE FUNCTION intelligence_immutable();
CREATE TRIGGER intel_profile_immutable BEFORE UPDATE OR DELETE ON intelligence_agentprofile
FOR EACH ROW EXECUTE FUNCTION intelligence_immutable();
CREATE TRIGGER intel_snapshot_immutable BEFORE UPDATE OR DELETE ON intelligence_snapshot
FOR EACH ROW EXECUTE FUNCTION intelligence_immutable();
CREATE TRIGGER intel_publication_immutable BEFORE UPDATE OR DELETE ON intelligence_publication
FOR EACH ROW EXECUTE FUNCTION intelligence_immutable();

CREATE FUNCTION intelligence_publication_scope() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE same_scope boolean;
BEGIN
  IF EXISTS (SELECT 1 FROM intelligence_snapshot s WHERE s.id=NEW.snapshot_id AND s.maker_id=NEW.checker_id)
  THEN RAISE EXCEPTION 'Independent publication checker required'; END IF;
  IF NEW.supersedes_id IS NOT NULL THEN
    SELECT (a.tenant_id=b.tenant_id AND a.scope_kind=b.scope_kind AND a.scope_id=b.scope_id
            AND a.start=b.start AND a.end=b.end AND da.code=db.code
            AND (da.version<db.version OR (da.version=db.version AND a.revision<b.revision)))
    INTO same_scope
    FROM intelligence_publication p
    JOIN intelligence_snapshot a ON p.snapshot_id=a.id
    JOIN intelligence_snapshot b ON b.id=NEW.snapshot_id
    JOIN intelligence_metricdefinition da ON da.id=a.definition_id
    JOIN intelligence_metricdefinition db ON db.id=b.definition_id
    WHERE p.id=NEW.supersedes_id;
    IF same_scope IS DISTINCT FROM TRUE THEN
      RAISE EXCEPTION 'Publication restatement scope/version mismatch';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER intel_publication_scope BEFORE INSERT ON intelligence_publication
FOR EACH ROW EXECUTE FUNCTION intelligence_publication_scope();

CREATE FUNCTION intelligence_agent_run_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Agent run history is immutable'; END IF;
  IF OLD.status<>'pending' OR NEW.status<>'complete' OR
     ROW(OLD.tenant_id,OLD.user_id,OLD.profile_id,OLD.key,OLD.request_digest,
         OLD.requested_at,OLD.snapshot_ids)
     IS DISTINCT FROM ROW(NEW.tenant_id,NEW.user_id,NEW.profile_id,NEW.key,NEW.request_digest,
         NEW.requested_at,NEW.snapshot_ids)
  THEN RAISE EXCEPTION 'Invalid agent run update'; END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER intel_run_guard BEFORE UPDATE OR DELETE ON intelligence_agentrun
FOR EACH ROW EXECUTE FUNCTION intelligence_agent_run_guard();
"""

REVERSE = """
DROP TRIGGER intel_run_guard ON intelligence_agentrun;
DROP TRIGGER intel_publication_scope ON intelligence_publication;
DROP TRIGGER intel_publication_immutable ON intelligence_publication;
DROP TRIGGER intel_snapshot_immutable ON intelligence_snapshot;
DROP TRIGGER intel_profile_immutable ON intelligence_agentprofile;
DROP TRIGGER intel_def_immutable ON intelligence_metricdefinition;
DROP FUNCTION intelligence_agent_run_guard();
DROP FUNCTION intelligence_publication_scope();
DROP FUNCTION intelligence_immutable();
"""

class Migration(migrations.Migration):
    dependencies=[("intelligence","0001_initial")]
    operations=[migrations.RunSQL(FORWARD,REVERSE)]
