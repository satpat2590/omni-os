# Apple Health autonomous integration: feasibility

Can Omni pull Apple Health data on a schedule **without per-type user consent**?

**No.** Every supported Apple path requires the person to grant access. There is no
server-side HealthKit API, and iCloud Health data is not readable by third parties.

This note covers the current plugin (`lib/src/omnikit/plugins/providers/apple_health.py`)
and the canonical shapes in `docs/PLUGIN-DATA-MODEL.md`.

## Paths

| Path | Autonomous pull? | Consent | What Omni can get |
|---|---|---|---|
| **HealthKit** (on-device iOS/watchOS API) | After a one-time grant, background delivery is possible while the device is unlocked | Required, **per data type**, read and write separately | Workouts, HR, resting HR, sleep, steps, and other HealthKit types the user approved |
| **Health Records** (clinical FHIR in HealthKit) | Same as HealthKit | Required, **per clinical type** | Clinic records, not wearable telemetry |
| **iCloud Health sync** | No third-party API | N/A | Apple syncs the owner's devices. End-to-end encrypted with 2FA. Omni cannot read it |
| **Health app "Export All Health Data"** | Manual export only | User initiates the export | Full XML (`export.xml`) the current plugin already parses |
| **Encrypted device backup extract** | Fragile, not a product path | Device unlock / backup password | Out of scope: private, brittle, and not an Apple API |

HealthKit also hides denial: a refused read looks like an empty result. Access is revoked
when the device locks (Protected Unless Open), except during an active workout session.

## Current plugin

`apple_health` is `local_export`. It reads `OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH`
(`export.xml` or `export.json`) and emits the same `workout` and `daily_hr` shapes as WHOOP.
That path is honest: the owner exports, Omni parses. It is not autonomous.

## Recommendation

1. **Keep the local export plugin** as the supported host ingest path (macOS, Linux, Windows).
2. **Do not** scrape iCloud, HealthKit databases, or device backups.
3. **Next product step**, if autonomous sync is required: a small iOS companion that
   requests HealthKit read for the types Omni already models (`workout`, heart rate,
   resting heart rate, sleep), then writes canonical `PluginRecord`s to the host.
   The person still grants each type once; later pulls can run in the background after
   that grant.
4. Clinical Health Records stay out of the wearable plugin. They need a separate
   consent surface and a FHIR mapper.

Until that companion exists, Apple Health remains export-driven. WHOOP remains the
autonomous wearable source.
