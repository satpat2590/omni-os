-- Dokim schema and normalized daily workout view over public.plugin_records (OMNI-148).
--
-- Creates the `dokim` schema and `dokim.daily_workouts` (plus `dokim.whoop_daily_workouts`
-- convenience slice) aggregating `public.plugin_records` rows with `record_type = 'workout'`
-- by (owner_id, plugin_id, UTC as_of_date).
--
-- Columns projected by `dokim.daily_workouts`:
--   owner_id           INTEGER          Owner ID
--   plugin_id          TEXT             Plugin / provider ID (e.g. 'whoop', 'apple_health')
--   as_of_date         DATE             UTC calendar date of observed_at
--   did_workout        BOOLEAN          TRUE when at least one workout exists on that UTC date
--   workout_duration   DOUBLE PRECISION Total workout duration in minutes (nullable)
--   calories_burned    DOUBLE PRECISION Total kilocalories (kilojoules / 4.184) when present, else NULL
--   zone3_plus_minutes DOUBLE PRECISION Total minutes in HR zones 3+4+5 (ms / 60000.0) when present, else NULL
--   strain             DOUBLE PRECISION Peak workout strain on that UTC date (nullable)
--   sport              TEXT             Primary sport label for that UTC date (nullable)
--
-- Fully schema-qualified and idempotent so re-running under search_path = '' is safe.

CREATE SCHEMA IF NOT EXISTS dokim;

CREATE OR REPLACE VIEW dokim.daily_workouts AS
SELECT
    r.owner_id,
    r.plugin_id,
    (r.observed_at AT TIME ZONE 'UTC')::date AS as_of_date,
    TRUE AS did_workout,
    pg_catalog.round(
        SUM(
            COALESCE(
                NULLIF(r.normalized->>'duration_min', '')::numeric,
                CASE
                    WHEN r.ended_at IS NOT NULL THEN
                        (EXTRACT(EPOCH FROM (r.ended_at - r.observed_at)) / 60.0)::numeric
                    ELSE NULL::numeric
                END
            )
        ),
        2
    )::double precision AS workout_duration,
    pg_catalog.round(
        SUM(NULLIF(r.normalized->>'kilojoules', '')::numeric) / 4.184,
        2
    )::double precision AS calories_burned,
    pg_catalog.round(
        SUM(
            CASE
                WHEN pg_catalog.jsonb_typeof(r.normalized->'zone_duration_ms') = 'object'
                     AND r.normalized->'zone_duration_ms' <> '{}'::jsonb
                THEN (
                    COALESCE(
                        NULLIF(r.normalized->'zone_duration_ms'->>'zone_3', '')::numeric,
                        NULLIF(r.normalized->'zone_duration_ms'->>'zone_three_milli', '')::numeric,
                        0
                    )
                    + COALESCE(
                        NULLIF(r.normalized->'zone_duration_ms'->>'zone_4', '')::numeric,
                        NULLIF(r.normalized->'zone_duration_ms'->>'zone_four_milli', '')::numeric,
                        0
                    )
                    + COALESCE(
                        NULLIF(r.normalized->'zone_duration_ms'->>'zone_5', '')::numeric,
                        NULLIF(r.normalized->'zone_duration_ms'->>'zone_five_milli', '')::numeric,
                        0
                    )
                ) / 60000.0
                ELSE NULL::numeric
            END
        ),
        2
    )::double precision AS zone3_plus_minutes,
    MAX(NULLIF(r.normalized->>'strain', '')::double precision) AS strain,
    (
        ARRAY_AGG(
            NULLIF(pg_catalog.btrim(r.normalized->>'sport'), '')
            ORDER BY COALESCE(NULLIF(r.normalized->>'duration_min', '')::double precision, 0) DESC,
                     r.observed_at DESC
        )
    )[1] AS sport
FROM public.plugin_records AS r
WHERE r.record_type = 'workout'
GROUP BY r.owner_id, r.plugin_id, (r.observed_at AT TIME ZONE 'UTC')::date;

CREATE OR REPLACE VIEW dokim.whoop_daily_workouts AS
SELECT
    owner_id,
    plugin_id,
    as_of_date,
    did_workout,
    workout_duration,
    calories_burned,
    zone3_plus_minutes,
    strain,
    sport
FROM dokim.daily_workouts
WHERE plugin_id = 'whoop';
