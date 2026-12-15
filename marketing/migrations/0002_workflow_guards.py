from django.db import migrations


SCOPE_SQL = """
CREATE FUNCTION marketing_guard_scope() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE valid boolean;
BEGIN
    CASE TG_TABLE_NAME
        WHEN 'marketing_entityaccess' THEN
            SELECT EXISTS (
                SELECT 1 FROM identity_legalentity e JOIN identity_membership m ON e.tenant_id = m.tenant_id
                WHERE e.id = NEW.entity_id AND m.id = NEW.member_id
            ) INTO valid;
        WHEN 'marketing_campaign' THEN
            SELECT EXISTS (
                SELECT 1 FROM identity_legalentity e WHERE e.id = NEW.entity_id AND e.tenant_id = NEW.tenant_id
            ) AND (NEW.checker_id IS NULL OR NEW.checker_id <> NEW.maker_id) INTO valid;
        WHEN 'marketing_projectaccess' THEN
            SELECT EXISTS (
                SELECT 1 FROM marketing_entityaccess g JOIN marketing_campaign c ON c.entity_id = g.entity_id
                WHERE g.id = NEW.grant_id AND c.id = NEW.campaign_id
            ) INTO valid;
        WHEN 'marketing_upload' THEN
            SELECT octet_length(NEW.content) BETWEEN 1 AND 5242880
                AND encode(sha256(NEW.content), 'hex') = NEW.sha256 INTO valid;
        WHEN 'marketing_record' THEN
            SELECT (NEW.checker_id IS NULL OR NEW.checker_id <> NEW.maker_id)
                AND (NEW.parent_id IS NULL OR EXISTS (
                    SELECT 1 FROM marketing_record r
                    WHERE r.id = NEW.parent_id AND r.campaign_id = NEW.campaign_id AND r.approved IS NOT NULL
                ))
                AND (NEW.upload_id IS NULL OR EXISTS (
                    SELECT 1 FROM marketing_upload u WHERE u.id = NEW.upload_id AND u.campaign_id = NEW.campaign_id
                )) INTO valid;
        WHEN 'marketing_schemeoffer' THEN
            SELECT EXISTS (
                SELECT 1 FROM marketing_record r JOIN marketing_campaign c ON c.id = r.campaign_id
                JOIN sales_scheme s ON s.tenant_id = c.tenant_id
                LEFT JOIN masterdata_distributor d ON d.id = NEW.distributor_id
                LEFT JOIN masterdata_outlet o ON o.id = NEW.outlet_id
                WHERE r.id = NEW.record_id AND s.id = NEW.scheme_id AND r.kind = 'scheme' AND r.approved IS NOT NULL
                  AND (NEW.distributor_id IS NULL OR d.tenant_id = c.tenant_id)
                  AND (NEW.outlet_id IS NULL OR o.tenant_id = c.tenant_id)
            ) INTO valid;
        WHEN 'marketing_claimmapping' THEN
            SELECT EXISTS (
                SELECT 1 FROM identity_legalentity e
                JOIN masterdata_distributor d ON d.tenant_id = e.tenant_id
                JOIN finance_account expense ON expense.tenant_id = e.tenant_id AND expense.entity_id = e.id
                JOIN finance_partyaccount p ON p.tenant_id = e.tenant_id AND p.entity_id = e.id
                JOIN finance_account control ON control.id = p.control_id AND control.entity_id = e.id
                                              AND control.tenant_id = e.tenant_id
                JOIN masterdata_supplier supplier ON supplier.id = p.party_id AND supplier.tenant_id = e.tenant_id
                WHERE e.id = NEW.entity_id AND d.id = NEW.distributor_id AND expense.id = NEW.expense_id
                  AND expense.kind = 'expense' AND p.id = NEW.party_id AND p.side = 'AP' AND control.kind = 'liability'
            ) AND (NEW.checker_id IS NULL OR NEW.checker_id <> NEW.maker_id) INTO valid;
        WHEN 'marketing_claim' THEN
            SELECT EXISTS (
                SELECT 1 FROM marketing_campaign c
                JOIN marketing_claimmapping m ON m.entity_id = c.entity_id AND m.distributor_id = NEW.distributor_id
                JOIN marketing_upload u ON u.campaign_id = c.id
                JOIN finance_period p ON p.entity_id = c.entity_id AND p.tenant_id = c.tenant_id
                WHERE c.id = NEW.campaign_id AND c.entity_id = NEW.entity_id AND c.checker_id IS NOT NULL
                  AND m.id = NEW.mapping_id AND m.checker_id IS NOT NULL
                  AND u.id = NEW.evidence_id AND u.purpose = 'claim' AND p.id = NEW.period_id
                  AND NEW.date BETWEEN c.start AND c.end AND NEW.date BETWEEN p.start AND p.end
                  AND (NEW.open_item_id IS NULL OR EXISTS (
                      SELECT 1 FROM finance_openitem oi JOIN finance_intent i ON i.id = oi.intent_id
                      WHERE oi.id = NEW.open_item_id AND oi.tenant_id = c.tenant_id AND oi.entity_id = c.entity_id
                        AND i.tenant_id = c.tenant_id AND i.entity_id = c.entity_id AND i.maker_id = NEW.maker_id
                        AND i.period_id = NEW.period_id AND i.date = NEW.date AND i.reversal_of_id IS NULL
                        AND oi.document_no = NEW.document AND oi.due = NEW.due AND oi.amount = NEW.amount
                        AND oi.party_id = m.party_id
                  ))
            ) INTO valid;
        WHEN 'marketing_posasset' THEN
            SELECT EXISTS (
                SELECT 1 FROM marketing_record r WHERE r.id = NEW.registration_id AND r.campaign_id = NEW.campaign_id
                  AND r.kind = 'posm' AND r.approved IS NOT NULL
            ) INTO valid;
        WHEN 'marketing_custodyevent' THEN
            SELECT EXISTS (
                SELECT 1 FROM marketing_posasset a JOIN marketing_campaign c ON c.id = a.campaign_id
                JOIN marketing_upload u ON u.campaign_id = c.id JOIN masterdata_outlet o ON o.tenant_id = c.tenant_id
                WHERE a.id = NEW.asset_id AND u.id = NEW.evidence_id AND u.purpose = 'custody' AND o.id = NEW.outlet_id
            ) INTO valid;
    END CASE;

    IF NOT COALESCE(valid, false) THEN
        RAISE EXCEPTION 'Invalid marketing scope or workflow linkage';
    END IF;
    RETURN NEW;
END $$;
"""


IMMUTABLE_SQL = """
CREATE FUNCTION marketing_guard_changes() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND TG_TABLE_NAME IN ('marketing_campaign', 'marketing_record', 'marketing_claimmapping') THEN
        IF OLD.checker_id IS NULL AND NEW.checker_id IS NOT NULL
           AND to_jsonb(OLD) - 'checker_id' - 'approved' = to_jsonb(NEW) - 'checker_id' - 'approved' THEN
            RETURN NEW;
        END IF;
    ELSIF TG_OP = 'UPDATE' AND TG_TABLE_NAME = 'marketing_claim' THEN
        IF OLD.open_item_id IS NULL AND OLD.cancelled_at IS NULL
           AND ((NEW.open_item_id IS NOT NULL AND NEW.cancelled_at IS NULL)
                OR (NEW.cancelled_at IS NOT NULL AND NEW.open_item_id IS NULL))
           AND to_jsonb(OLD) - 'open_item_id' - 'cancelled_at' - 'cancelled_by_id' - 'cancellation_reason'
               = to_jsonb(NEW) - 'open_item_id' - 'cancelled_at' - 'cancelled_by_id' - 'cancellation_reason' THEN
            RETURN NEW;
        END IF;
    ELSIF TG_TABLE_NAME = 'finance_intent' THEN
        IF NOT EXISTS (
            SELECT 1 FROM marketing_claim c JOIN finance_openitem i ON i.id = c.open_item_id WHERE i.intent_id = OLD.id
        ) THEN
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END IF;
    ELSIF TG_TABLE_NAME = 'finance_openitem' THEN
        IF NOT EXISTS (SELECT 1 FROM marketing_claim WHERE open_item_id = OLD.id) THEN
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END IF;
    ELSIF TG_TABLE_NAME = 'sales_scheme' THEN
        IF NOT EXISTS (SELECT 1 FROM marketing_schemeoffer WHERE scheme_id = OLD.id) THEN
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END IF;
    END IF;
    RAISE EXCEPTION 'Marketing workflow records are immutable';
END $$;
"""


SCOPE_TABLES = (
    "marketing_entityaccess", "marketing_campaign", "marketing_projectaccess", "marketing_upload",
    "marketing_record", "marketing_schemeoffer", "marketing_claimmapping", "marketing_claim",
    "marketing_posasset", "marketing_custodyevent",
)
IMMUTABLE_TABLES = (
    "marketing_campaign", "marketing_record", "marketing_claimmapping", "marketing_claim",
    "marketing_upload", "marketing_schemeoffer", "marketing_posasset", "marketing_custodyevent",
    "finance_intent", "finance_openitem", "sales_scheme",
)


class Migration(migrations.Migration):
    dependencies = [("marketing", "0001_initial")]

    operations = [
        migrations.RunSQL(
            sql=SCOPE_SQL + IMMUTABLE_SQL + "\n".join(
                f"CREATE TRIGGER mkt_scope BEFORE INSERT OR UPDATE ON {table}"
                " FOR EACH ROW EXECUTE FUNCTION marketing_guard_scope();"
                for table in SCOPE_TABLES
            ) + "\n".join(
                f"CREATE TRIGGER mkt_immutable BEFORE UPDATE OR DELETE ON {table}"
                " FOR EACH ROW EXECUTE FUNCTION marketing_guard_changes();"
                for table in IMMUTABLE_TABLES
            ),
            reverse_sql="\n".join(f"DROP TRIGGER mkt_scope ON {table};" for table in SCOPE_TABLES)
            + "\n".join(f"DROP TRIGGER mkt_immutable ON {table};" for table in IMMUTABLE_TABLES)
            + "DROP FUNCTION marketing_guard_scope(); DROP FUNCTION marketing_guard_changes();",
        ),
    ]
