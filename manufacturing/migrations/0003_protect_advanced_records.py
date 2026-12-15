from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("manufacturing", "0002_recall_costcharge_recalllot")]

    operations = [
        migrations.RunSQL(
            sql="""
                CREATE FUNCTION manufacturing_guard_advanced_record() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION 'Posted manufacturing charges and recall records are immutable';
                END;
                $$;

                CREATE TRIGGER mfg_charge_immutable
                    BEFORE UPDATE OR DELETE ON manufacturing_costcharge
                    FOR EACH ROW EXECUTE FUNCTION manufacturing_guard_advanced_record();
                CREATE TRIGGER mfg_recall_immutable
                    BEFORE UPDATE OR DELETE ON manufacturing_recall
                    FOR EACH ROW EXECUTE FUNCTION manufacturing_guard_advanced_record();
                CREATE TRIGGER mfg_recall_lot_immutable
                    BEFORE UPDATE OR DELETE ON manufacturing_recalllot
                    FOR EACH ROW EXECUTE FUNCTION manufacturing_guard_advanced_record();
            """,
            reverse_sql="""
                DROP TRIGGER mfg_recall_lot_immutable ON manufacturing_recalllot;
                DROP TRIGGER mfg_recall_immutable ON manufacturing_recall;
                DROP TRIGGER mfg_charge_immutable ON manufacturing_costcharge;
                DROP FUNCTION manufacturing_guard_advanced_record();
            """,
        ),
    ]
