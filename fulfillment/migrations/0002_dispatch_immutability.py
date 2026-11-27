from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("fulfillment", "0001_initial")]

    operations = [
        migrations.RunSQL(
            sql="""
                CREATE FUNCTION fulfillment_reject_dispatch_edit() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION 'Posted dispatch records are immutable';
                END;
                $$;

                CREATE TRIGGER fulfillment_immutable_dispatch
                BEFORE UPDATE OR DELETE ON fulfillment_dispatch
                FOR EACH ROW EXECUTE FUNCTION fulfillment_reject_dispatch_edit();

                CREATE TRIGGER fulfillment_immutable_allocation
                BEFORE UPDATE OR DELETE ON fulfillment_dispatchallocation
                FOR EACH ROW EXECUTE FUNCTION fulfillment_reject_dispatch_edit();
            """,
            reverse_sql="""
                DROP TRIGGER fulfillment_immutable_allocation ON fulfillment_dispatchallocation;
                DROP TRIGGER fulfillment_immutable_dispatch ON fulfillment_dispatch;
                DROP FUNCTION fulfillment_reject_dispatch_edit();
            """,
        ),
    ]
