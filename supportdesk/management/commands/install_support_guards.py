from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

GUARDS = """
CREATE OR REPLACE FUNCTION supportdesk_reject_history_change()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Support policy and event history is immutable';
END;
$$;
DROP TRIGGER IF EXISTS sd_event_immutable ON supportdesk_event;
CREATE TRIGGER sd_event_immutable BEFORE UPDATE OR DELETE ON supportdesk_event
FOR EACH ROW EXECUTE FUNCTION supportdesk_reject_history_change();
DROP TRIGGER IF EXISTS sd_policy_immutable ON supportdesk_policy;
CREATE TRIGGER sd_policy_immutable BEFORE UPDATE OR DELETE ON supportdesk_policy
FOR EACH ROW EXECUTE FUNCTION supportdesk_reject_history_change();

CREATE OR REPLACE FUNCTION supportdesk_ticket_scope()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM supportdesk_policy p
        WHERE p.id = NEW.policy_id AND p.tenant_id = NEW.tenant_id AND p.priority = NEW.priority
    ) THEN RAISE EXCEPTION 'Support ticket policy scope mismatch'; END IF;
    IF TG_OP = 'UPDATE' THEN
        IF ROW(NEW.tenant_id,NEW.policy_id,NEW.key,NEW.fingerprint,NEW.requester_id,
               NEW.category,NEW.priority,NEW.title,NEW.description,NEW.opened_at,
               NEW.response_due,NEW.resolution_due)
        IS DISTINCT FROM
           ROW(OLD.tenant_id,OLD.policy_id,OLD.key,OLD.fingerprint,OLD.requester_id,
               OLD.category,OLD.priority,OLD.title,OLD.description,OLD.opened_at,
               OLD.response_due,OLD.resolution_due)
        THEN RAISE EXCEPTION 'Cannot change support ticket identity or original SLA'; END IF;
    END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS sd_ticket_scope ON supportdesk_ticket;
CREATE TRIGGER sd_ticket_scope BEFORE INSERT OR UPDATE ON supportdesk_ticket
FOR EACH ROW EXECUTE FUNCTION supportdesk_ticket_scope();

CREATE OR REPLACE FUNCTION supportdesk_failure_scope()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.ticket_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM supportdesk_ticket t WHERE t.id = NEW.ticket_id AND t.tenant_id = NEW.tenant_id
    ) THEN RAISE EXCEPTION 'Support failure scope mismatch'; END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS sd_failure_scope ON supportdesk_failure;
CREATE TRIGGER sd_failure_scope BEFORE INSERT OR UPDATE ON supportdesk_failure
FOR EACH ROW EXECUTE FUNCTION supportdesk_failure_scope();
"""

class Command(BaseCommand):
    help = "Install PostgreSQL history and reference-scope guards after migration."
    def handle(self, *args, **kwargs):
        if connection.vendor != "postgresql":
            raise CommandError("PostgreSQL required")
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(GUARDS)
        self.stdout.write(self.style.SUCCESS("Support history guards installed"))
