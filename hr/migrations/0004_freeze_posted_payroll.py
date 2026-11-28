from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("hr", "0003_bankbatch_evidence_hrrecord_leave_payroll_controller_and_more")]

    operations = [
        migrations.RunSQL(
            """
            CREATE FUNCTION hr_guard_payroll_snapshot() RETURNS trigger
            LANGUAGE plpgsql AS $$
            DECLARE is_posted boolean;
            BEGIN
                IF TG_OP <> 'INSERT' THEN
                    SELECT journal_id IS NOT NULL INTO is_posted
                    FROM hr_payroll WHERE id = OLD.run_id FOR UPDATE;
                    IF is_posted THEN RAISE EXCEPTION 'Posted payroll snapshot is immutable'; END IF;
                END IF;
                IF TG_OP <> 'DELETE' THEN
                    SELECT journal_id IS NOT NULL INTO is_posted
                    FROM hr_payroll WHERE id = NEW.run_id FOR UPDATE;
                    IF is_posted THEN RAISE EXCEPTION 'Posted payroll snapshot is immutable'; END IF;
                    RETURN NEW;
                END IF;
                RETURN OLD;
            END $$;
            CREATE TRIGGER hr_payroll_snapshot_guard BEFORE INSERT OR UPDATE OR DELETE ON hr_payslip
            FOR EACH ROW EXECUTE FUNCTION hr_guard_payroll_snapshot();

            CREATE FUNCTION hr_guard_payroll_run() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF OLD.journal_id IS NOT NULL THEN
                    RAISE EXCEPTION 'Posted payroll run is immutable';
                END IF;
                IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER hr_payroll_run_guard BEFORE UPDATE OR DELETE ON hr_payroll
            FOR EACH ROW EXECUTE FUNCTION hr_guard_payroll_run();

            CREATE FUNCTION hr_guard_posted_intent() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF EXISTS (SELECT 1 FROM hr_payroll WHERE intent_id = OLD.id AND journal_id IS NOT NULL) THEN
                    RAISE EXCEPTION 'Posted payroll intent is immutable';
                END IF;
                IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER hr_posted_intent_guard BEFORE UPDATE OR DELETE ON finance_intent
            FOR EACH ROW EXECUTE FUNCTION hr_guard_posted_intent();
            """,
            reverse_sql="""
            DROP TRIGGER hr_posted_intent_guard ON finance_intent;
            DROP FUNCTION hr_guard_posted_intent();
            DROP TRIGGER hr_payroll_run_guard ON hr_payroll;
            DROP FUNCTION hr_guard_payroll_run();
            DROP TRIGGER hr_payroll_snapshot_guard ON hr_payslip;
            DROP FUNCTION hr_guard_payroll_snapshot();
            """,
        ),
    ]
