# Aurio v2 catalogue migration

Activate the project's virtual environment, start PostgreSQL, and run:

```powershell
python -m alembic upgrade head
python -m alembic current
```

The migration uses `DATABASE_URL` from the environment or `.env`. `run.bat`
also applies pending migrations before starting the API. Fresh Docker volumes
still initialize the original catalogue first; Alembic then imports v2. CI uses
the same sequence. Alembic also supports starting from an empty PostgreSQL database.
Do not stamp the revision without running it.

The complete source SQL is frozen under `migrations/data/aurio_v2/`, copied from
`C:\Users\JEFF\Desktop\aurio_2.0_data`. No external folder is required at runtime.
The schema and data import run in one Alembic transaction, following
[Alembic's migration environment pattern](https://github.com/sqlalchemy/alembic/blob/main/docs/build/tutorial.rst).

All six tables, foreign keys, checks, identity sequences, JSON fields, views and
the sunroof synchronization trigger are retained in the `aurio` schema:
`models`, `powertrains`, `vehicles`, `vehicle_features`, `regions`, `regional_prices`.
The trigger has a fixed schema search path so later feature edits update the
correct normalized vehicle table.

The original `public.vehicles` table is retained as `public.vehicles_legacy`.
`public.vehicles_backup` is untouched. The application now reads a compatibility
view named `public.vehicles` with this mapping:

| Application field | New source |
| --- | --- |
| id | aurio.vehicles.id |
| brand, model | aurio.models.brand, model |
| variant | aurio.vehicles.variant |
| price | aurio.vehicles.ex_showroom_inr (INR) |
| vehicle_type | aurio.models.body_type, with display capitalization |

SUV and MPV retain their uppercase spelling. Existing filters, top-three ranking,
details, and response fields remain unchanged. All source listings are included;
there is no lifecycle filter. Prices remain ex-showroom, without city-specific
charges. Extra specifications are stored but are not exposed by application tools.
The supplied specifications and prices are synthetic demonstration data.

IDs belong to the new dataset: an old saved vehicle ID can identify a different
vehicle after migration. Start a new conversation when switching catalogues.
The compatibility view is for reads; future writes should target the normalized
tables through repositories.

Before migrating a deployed database, save a PostgreSQL backup. The local migration
backup for this change is `.verification/before-aurio-v2.dump` (ignored by Git).

```sql
SELECT count(*) FROM public.vehicles;
SELECT count(*) FROM aurio.models;
SELECT * FROM public.vehicles ORDER BY id LIMIT 5;
```

To restore the original catalogue, first back up any subsequent v2 edits, then run:

```powershell
python -m alembic downgrade base
```

Downgrade deletes the imported `aurio` objects and restores the original table
with its original data and IDs. It refuses to remove unexpected dependent objects.
Re-upgrade reloads the frozen dataset; it does not restore edits made after import.
