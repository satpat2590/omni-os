# Atma accountability architecture

## What a check-in establishes

A person who plans seven gym visits and logs two has two recorded practice days. The useful follow-up is “Was the target realistic, or did some sessions go unlogged?” A missed check-in leaves the activity unknown. Seven taps can establish seven self-reports. They say little about strength gained. Atma should give users room to answer honestly and change their plan.

The web, desktop and Mac apps record schedules, distinct practice days, optional notes and participation points. Each new check-in captures the activity, tags and points as they stood when logged. The task list shows the current period. History shows individual events. The Telegram pilot can read tasks and submit a confirmed self-report through the same domain rules. Every completion records its channel, the connection that made it and its credit state. Plugin evidence ingestion, immutable evidence and rule versioning, corroboration checks, desktop due-routine notifications, level exams and bounded recall mastery are shipped on `main` (migrations `009`–`033`; see the [data model](DATA-MODEL.md#completion-proof-dokim), [Dokim architecture](DOKIM-ARCHITECTURE.md) and [Dokim mastery](DOKIM-MASTERY.md)). Free-text conversational routine resolution in Telegram and travel/quiet-hour reminder schedules remain proposed.

## Three questions for a progress review

| Question | Example measure | Interpretation |
|---|---|---|
| Did I follow my plan? | 2 distinct reported gym days against a target of 3 that week | Adherence to a particular schedule revision |
| What supports the report? | Self-report, a matching workout session, or a reviewed practice artifact | Evidence about an occurrence, with its source and uncertainty |
| Am I getting closer to my goal? | Comparable exercise sets, kana recall on a delayed test, or a recording at the target tempo | Change in performance against the user's baseline and desired outcome |

Keep evidence optional. A missing wearable reading can mean the watch was charging. A strong math quiz confirms performance on those questions and cannot verify yesterday's claimed study duration. Award participation once per eligible occurrence. Attaching corroboration later should update its evidence, with no second points award.

## Evidence by activity

| Activity | Low-friction check-in | Optional corroboration | Outcome to review over time |
|---|---|---|---|
| Gym | “Worked out today”; optionally note the exercises | User-approved workout interval from a watch or WHOOP; match time and type | Sets, reps or load on a comparable movement chosen by the user |
| Music | Record the piece or exercise practiced | Short recording, practice timer or MIDI excerpt with consent | Same phrase at a chosen tempo and accuracy, or a teacher's rubric |
| Study | Record the topic and one thing recalled | Short delayed quiz linked to a learning objective | Retention and transfer to a new question |

A wearable session can support exercise attendance while leaving the movement unknown. An audio duration can support practice time while leaving musical quality unknown. Keep the evidence's claim narrow and make the matching rule visible.

## Mobile pilot and next steps

The [Telegram pilot](../atma/mcp/README.md) handles an explicit task ID, shows its title for confirmation, and records the check-in when accepted. Try one real check-in and a retry before extending the channel. The following flow describes the proposed next stage. A chat from the owner can resolve “I did the gym session” against their active routines, show the matched activity and local date, and offer confirmation and correction. Ambiguous messages should present choices. The agent calls one Atma command with the confirmed routine, occurrence time, time zone and a stable request ID. It does not decide the points.

One-way iCalendar (`.ics`) feeds and Google Calendar publishing exist (`028_dharma_calendar.sql`, `atma/api/utils/calendar_sync.py`); check-in deep links and calendar-event-end reminders remain proposed. A flexible three-day target can stay unscheduled until the user chooses a day. Calendar event end times should generate at most a reminder. The user chooses reminder times, quiet hours and whether to pause prompts during travel. A weekly review can suggest a more realistic target; the owner accepts a schedule change.

A host machine asleep at home is a real constraint. The web PWA and desktop app queue offline check-ins per host, show pending sync, and reconcile them once the host is reachable again, and `dharma.complete_task_record(..., at=...)` evaluates backdated occurrence timestamps against the routine's home time zone and period quota. An always-available relay is a separate deployment choice. Keep today's database socket private. The installed bridge provides scoped, revocable grants and retry receipts.

## Proposed Atma boundary for evidence and credit

1. **Identify the occurrence.** Each ingress adapter submits an owner, external event ID, stable routine ID, occurrence time and received time. Resolve the schedule revision and local period at occurrence time. A clarification or retry refers to the original request.
2. **Link observations.** Store minimal evidence references with provider, metric type, units, observation time, consent scope and match status. Use a durable uniqueness key per owner, provider and external event. A manual report and a later device sync can support the same occurrence. The `evidence` and `completion_evidence` tables (migrations `010`, `012`, `021`) model immutable versioned rows keyed by `(owner_id, source, external_id, version)`, and `dokim_checks` (`016`) tracks corroboration match status; a dedicated per-evidence `consent_scope` column is not modeled yet.
3. **Apply a user-approved rule.** Match on activity and time window. One unambiguous match may confirm a check-in when the user has opted in. Multiple possible routines go to review. Keep raw health or audio data at the source where practical. Specify retention, export and revocation before adding a connector.
4. **Book credit once.** All channels use one transaction to enforce the schedule's quota and write the occurrence, evidence link and points. Corrections should append a reversal or replacement with a reason. Retain the original event and recompute affected totals. Dokim's verdicts already work this way: `dokim_assessments` is append-only, and a later assessment supersedes an earlier one without editing it.
5. **Review the goal.** Show planned, reported and corroborated counts with their denominators. Mark partial weeks, pauses, schedule changes and periods without data. Keep attainment of a goal separate from the participation ledger.

The first mobile pilot should support one user, one check-in channel, and self-report only. Test an offline retry crossing midnight, two simultaneous devices, travel across time zones, ambiguous task names, and an incorrect check-in that the user reverses. The next pilot should reconcile a synthetic workout that arrives after a manual check-in and prove the total credit stays the same. Add one real connector only after that reconciliation and consent flow work. Useful pilot measures include time to log, abandoned check-ins, corrections, duplicate awards, prompts dismissed, and whether a weekly review leads to a goal adjustment the person wants.
