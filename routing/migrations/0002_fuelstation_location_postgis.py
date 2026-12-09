"""Add PostGIS location column for fuel stations.

Uses raw SQL PostGIS (geography point) so GeoDjango/GDAL is not required.
The trigger keeps `location` in sync when rows are inserted or their
latitude/longitude changes.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("routing", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
            CREATE EXTENSION IF NOT EXISTS postgis;

            ALTER TABLE routing_fuelstation
                ADD COLUMN IF NOT EXISTS location geography(Point, 4326);

            UPDATE routing_fuelstation
            SET location = ST_SetSRID(ST_MakePoint(longitude, latitude), 4326)::geography
            WHERE location IS NULL;

            ALTER TABLE routing_fuelstation
                ALTER COLUMN location SET NOT NULL;

            CREATE INDEX IF NOT EXISTS routing_fuelstation_location_gist
                ON routing_fuelstation USING GIST (location);

            CREATE OR REPLACE FUNCTION routing_fuelstation_set_location()
            RETURNS trigger AS $$
            BEGIN
                IF NEW.latitude IS NOT NULL AND NEW.longitude IS NOT NULL THEN
                    NEW.location := ST_SetSRID(
                        ST_MakePoint(NEW.longitude, NEW.latitude), 4326
                    )::geography;
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;

            DROP TRIGGER IF EXISTS routing_fuelstation_location_trigger
                ON routing_fuelstation;
            CREATE TRIGGER routing_fuelstation_location_trigger
                BEFORE INSERT OR UPDATE OF latitude, longitude
                ON routing_fuelstation
                FOR EACH ROW
                EXECUTE FUNCTION routing_fuelstation_set_location();
            """,
            reverse_sql="""
            DROP TRIGGER IF EXISTS routing_fuelstation_location_trigger
                ON routing_fuelstation;
            DROP FUNCTION IF EXISTS routing_fuelstation_set_location();
            DROP INDEX IF EXISTS routing_fuelstation_location_gist;
            ALTER TABLE routing_fuelstation DROP COLUMN IF EXISTS location;
            """,
        ),
    ]
