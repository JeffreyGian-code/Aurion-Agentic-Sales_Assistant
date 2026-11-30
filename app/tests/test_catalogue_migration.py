"""PostgreSQL integration checks; DATABASE_URL must point at a test database."""

from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.database import engine


def test_complete_dataset_and_mapping():
    expected = {
        "models": 87, "powertrains": 158, "vehicles": 681,
        "vehicle_features": 68100, "regions": 12, "regional_prices": 8172,
    }
    with engine.connect() as connection:
        for table, count in expected.items():
            assert connection.exec_driver_sql(f"SELECT count(*) FROM aurio.{table}").scalar_one() == count
        assert connection.exec_driver_sql("""
            SELECT count(*) FROM public.vehicles app
            JOIN aurio.vehicles v ON v.id = app.id
            JOIN aurio.models m ON m.id = v.model_id
            WHERE app.brand = m.brand AND app.model = m.model
              AND app.variant = v.variant AND app.price = v.ex_showroom_inr
              AND lower(app.vehicle_type) = lower(replace(m.body_type, '_', ' '))
        """).scalar_one() == 681
        assert connection.exec_driver_sql("""
            SELECT count(*) FROM aurio.vehicles v
            JOIN aurio.powertrains p ON p.id = v.powertrain_id
            WHERE v.model_id <> p.model_id
        """).scalar_one() == 0
        for table in ("models", "powertrains", "vehicles", "regions"):
            assert connection.exec_driver_sql(f"""
                SELECT pg_sequence_last_value(pg_get_serial_sequence('aurio.{table}', 'id')::regclass)
                       >= (SELECT max(id) FROM aurio.{table})
            """).scalar_one()


def test_sunroof_trigger_uses_normalized_tables():
    # Roll back edits, and exercise the trigger with the application's default
    # search path rather than the special import search path.
    with engine.connect() as connection, connection.begin() as transaction:
        connection.exec_driver_sql("SET LOCAL search_path TO public")
        connection.execute(text("""
            UPDATE aurio.vehicle_features SET availability = 'UNAVAILABLE'
            WHERE vehicle_id = 1
              AND feature_code IN ('conventional_sunroof', 'panoramic_sunroof')
        """))
        assert connection.exec_driver_sql("""
            SELECT sunroof_available, sunroof_type FROM aurio.vehicles WHERE id = 1
        """).one() == ("NO", None)
        connection.exec_driver_sql("""
            UPDATE aurio.vehicle_features SET availability = 'OPTIONAL'
            WHERE vehicle_id = 1 AND feature_code = 'panoramic_sunroof'
        """)
        assert connection.exec_driver_sql("""
            SELECT sunroof_available, sunroof_type FROM aurio.vehicles WHERE id = 1
        """).one() == ("YES", "PANORAMIC")
        transaction.rollback()


def test_downgrade_restores_legacy_and_reupgrade():
    config = Config("alembic.ini")
    with engine.connect() as connection, connection.begin() as transaction:
        config.attributes["connection"] = connection
        legacy = connection.exec_driver_sql(
            "SELECT * FROM public.vehicles_legacy ORDER BY id"
        ).all()
        command.downgrade(config, "base")
        assert connection.exec_driver_sql("SELECT * FROM public.vehicles ORDER BY id").all() == legacy
        assert connection.exec_driver_sql("SELECT to_regnamespace('aurio')").scalar_one() is None
        command.upgrade(config, "head")
        assert connection.exec_driver_sql("SELECT count(*) FROM public.vehicles").scalar_one() == 681
        assert connection.exec_driver_sql(
            "SELECT * FROM public.vehicles_legacy ORDER BY id"
        ).all() == legacy
        transaction.rollback()
