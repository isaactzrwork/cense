-- Game save for the Cense farm (single row until per-user accounts arrive).
-- `state` holds coins, xp, plots, animals, barn inventory and decorations as JSON.
-- The other columns are the server's reward bookkeeping, so rewards for money habits
-- are computed from real data and can't be inflated by editing the client.
-- Run once in the Supabase SQL editor.
create table farm_state (
    id integer primary key default 1 check (id = 1),
    state jsonb not null default '{}'::jsonb,
    last_claim_at timestamptz,
    last_budget_day date,
    emergency_fund_high numeric(12,2),
    invested_high numeric(12,2),
    updated_at timestamptz not null default now()
);

insert into farm_state (id) values (1);

alter table farm_state enable row level security;
