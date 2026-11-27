from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("warehouse", "0005_receiving_policy")]

    operations = [
        migrations.RunSQL(
            sql="""
                CREATE FUNCTION warehouse_guard_record() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                    IF TG_TABLE_NAME = 'warehouse_operation' AND TG_OP = 'UPDATE' THEN
                        IF OLD.result = '{}'::jsonb
                           AND NEW.result <> '{}'::jsonb
                           AND to_jsonb(OLD) - 'result' = to_jsonb(NEW) - 'result' THEN
                            RETURN NEW;
                        END IF;
                    END IF;
                    RAISE EXCEPTION 'Posted warehouse records are immutable';
                END;
                $$;
                CREATE TRIGGER warehouse_operation_guard
                    BEFORE UPDATE OR DELETE ON warehouse_operation
                    FOR EACH ROW EXECUTE FUNCTION warehouse_guard_record();
                CREATE TRIGGER warehouse_valuation_guard
                    BEFORE UPDATE OR DELETE ON warehouse_valuedmovement
                    FOR EACH ROW EXECUTE FUNCTION warehouse_guard_record();
                CREATE TRIGGER warehouse_audit_guard
                    BEFORE UPDATE OR DELETE ON identity_auditevent
                    FOR EACH ROW WHEN (OLD.action LIKE 'warehouse.%')
                    EXECUTE FUNCTION warehouse_guard_record();
            """,
            reverse_sql="""
                DROP TRIGGER warehouse_audit_guard ON identity_auditevent;
                DROP TRIGGER warehouse_valuation_guard ON warehouse_valuedmovement;
                DROP TRIGGER warehouse_operation_guard ON warehouse_operation;
                DROP FUNCTION warehouse_guard_record();
            """,
        ),
    ]
