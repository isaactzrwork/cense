-- Net-worth allocation shown as the farm in the Cense app. Single row for now (one user);
-- gains a user_id when accounts arrive. Run once in the Supabase SQL editor.
create table net_worth (
    id integer primary key default 1 check (id = 1),
    emergency_fund numeric(12,2) not null default 0,
    invested numeric(12,2) not null default 0,
    savings numeric(12,2) not null default 0,
    cash numeric(12,2) not null default 0,
    updated_at timestamptz not null default now()
);

insert into net_worth (id) values (1);

alter table net_worth enable row level security;
