-- Atomic monthly caps (OMNI-169): a budgeted Core job reserves its remaining
-- monthly budget on the running row before work starts. Concurrent starts see
-- that reservation, so two runs cannot both spend the same remainder.
-- finish() clears reserved_usd and writes the actual cost_usd.

alter table core.runs add column if not exists reserved_usd numeric(12, 6);
