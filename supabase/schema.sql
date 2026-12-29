-- ============================================================
-- Voice Agent Supabase Schema
-- Run this in the Supabase SQL editor (or via `supabase db push`)
-- ============================================================

create extension if not exists "uuid-ossp";
create extension if not exists pgcrypto;
create extension if not exists btree_gist;

-- ---------------------------------------------------------
-- Customers
-- ---------------------------------------------------------
create table if not exists customers (
    id              uuid primary key default gen_random_uuid(),
    phone_number    text unique,
    session_key     text unique,
    first_name      text,
    last_name       text,
    full_name       text,
    email           text,
    notes           text,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);

alter table customers add column if not exists first_name text;
alter table customers add column if not exists last_name text;
alter table customers add column if not exists session_key text unique;
alter table customers alter column phone_number drop not null;

-- ---------------------------------------------------------
-- Voice sessions (one row per local voice or chat session)
-- ---------------------------------------------------------
create table if not exists calls (
    id              uuid primary key default gen_random_uuid(),
    customer_id     uuid references customers(id),
    call_sid        text unique,              -- internal local session reference; no telephony provider
    direction       text not null default 'local_voice', -- local_voice | local_chat
    status          text not null default 'in_progress', -- in_progress | completed | failed | dropped
    started_at      timestamptz not null default now(),
    ended_at        timestamptz,
    duration_seconds integer,
    end_reason      text,
    summary         text,
    metadata        jsonb default '{}'::jsonb
);
alter table calls add column if not exists summary text;

-- ---------------------------------------------------------
-- Chat / turn-by-turn transcript history for each call
-- ---------------------------------------------------------
create table if not exists chat_history (
    id              uuid primary key default gen_random_uuid(),
    call_id         uuid references calls(id) on delete cascade,
    customer_id     uuid references customers(id),
    role            text not null,             -- user | assistant | system | tool
    content         text not null,
    tool_name       text,
    tool_args       jsonb,
    tool_result     jsonb,
    created_at      timestamptz not null default now()
);

-- ---------------------------------------------------------
-- Appointments
-- ---------------------------------------------------------
create table if not exists appointments (
    id              uuid primary key default gen_random_uuid(),
    customer_id     uuid references customers(id) not null,
    call_id         uuid references calls(id),
    service_id      text not null,
    staff_id        text not null,
    location_id     text not null,
    start_time      timestamptz not null,
    end_time        timestamptz not null,
    status          text not null default 'booked', -- booked | cancelled | rescheduled | completed | no_show
    previous_appointment_id uuid references appointments(id), -- set when created via reschedule
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now(),
    constraint appointments_valid_time check (end_time > start_time)
);

create index if not exists idx_appointments_staff_time
    on appointments (staff_id, start_time, end_time)
    where status = 'booked';

create index if not exists idx_appointments_customer
    on appointments (customer_id);

-- Prevent concurrent requests from booking overlapping slots for the same staff member.
-- If upgrading a database with existing overlapping bookings, clean those rows first.
do $$ begin
    if not exists (select 1 from pg_constraint where conname = 'appointments_no_overlapping_bookings') then
        alter table appointments add constraint appointments_no_overlapping_bookings
            exclude using gist (staff_id with =, tstzrange(start_time, end_time, '[)') with &&)
            where (status = 'booked');
    end if;
end $$;

-- ---------------------------------------------------------
-- Call/appointment status history (audit trail)
-- ---------------------------------------------------------
create table if not exists status_events (
    id              uuid primary key default gen_random_uuid(),
    entity_type     text not null,   -- 'call' | 'appointment'
    entity_id       uuid not null,
    old_status      text,
    new_status      text not null,
    changed_by      text default 'agent', -- agent | customer | system
    created_at      timestamptz not null default now()
);


-- ---------------------------------------------------------
-- Simulated calendar entries (never provider bookings)
-- ---------------------------------------------------------
create table if not exists calendar_bookings (
    id              uuid primary key default gen_random_uuid(),
    booking_type    text not null check (booking_type in ('healthcare','legal','hotel','doctor','dentist','lawyer','service','flight','room')),
    resource_id     text not null,
    customer_id     uuid references customers(id) on delete cascade,
    call_id         uuid references calls(id) on delete cascade,
    start_at        timestamptz not null,
    end_at          timestamptz not null,
    details         jsonb not null default '{}'::jsonb,
    status          text not null default 'demo_confirmed'
                    check (status in ('demo_confirmed','cancelled')),
    created_at      timestamptz not null default now(),
    constraint calendar_bookings_valid_time check (end_at > start_at)
);
-- Permit generic real-world local services (salons, mechanics, tutors, etc.).
alter table calendar_bookings drop constraint if exists calendar_bookings_booking_type_check;
alter table calendar_bookings add constraint calendar_bookings_booking_type_check
    check (booking_type in ('healthcare','legal','hotel','doctor','dentist','lawyer','service','flight','room'));

-- Search snapshots preserve what Riley showed the caller and which source supplied it.
create table if not exists provider_searches (
    id              uuid primary key default gen_random_uuid(),
    category        text not null,
    location_query  text,
    query           text,
    data_source     text not null,
    result_count    integer not null default 0,
    results         jsonb not null default '[]'::jsonb,
    created_at      timestamptz not null default now()
);
create index if not exists idx_provider_searches_created
    on provider_searches(created_at desc);
alter table provider_searches enable row level security;
drop policy if exists "service_role_all_provider_searches" on provider_searches;
create policy "service_role_all_provider_searches" on provider_searches
    for all using (auth.role() = 'service_role');

create index if not exists idx_calendar_resource_dates
    on calendar_bookings(resource_id, start_at, end_at, status);
create index if not exists idx_calendar_customer
    on calendar_bookings(customer_id, start_at desc);

-- Atomic simulated-calendar write. Advisory lock serializes writes per resource.
create or replace function create_demo_calendar_booking(
    p_id uuid,
    p_booking_type text,
    p_resource_id text,
    p_customer_id uuid,
    p_call_id uuid,
    p_start_at timestamptz,
    p_end_at timestamptz,
    p_details jsonb,
    p_capacity integer
)
returns setof calendar_bookings
language plpgsql
security definer
set search_path = public
as $$
declare
    v_overlap_count integer;
begin
    perform pg_advisory_xact_lock(hashtext(p_resource_id));
    select count(*) into v_overlap_count
      from calendar_bookings
     where resource_id = p_resource_id
       and status = 'demo_confirmed'
       and start_at < p_end_at
       and end_at > p_start_at;

    if p_booking_type in ('healthcare','legal','doctor','dentist','lawyer','service') and v_overlap_count > 0 then
        raise exception 'That simulated slot was just taken.';
    end if;
    if p_booking_type in ('flight','hotel','room') and v_overlap_count >= greatest(p_capacity, 1) then
        raise exception 'No simulated capacity remains for that option.';
    end if;

    return query
    insert into calendar_bookings
        (id, booking_type, resource_id, customer_id, call_id, start_at, end_at, details, status)
    values
        (p_id, p_booking_type, p_resource_id, p_customer_id, p_call_id,
         p_start_at, p_end_at, p_details, 'demo_confirmed')
    returning *;
end;
$$;
grant execute on function create_demo_calendar_booking(uuid,text,text,uuid,uuid,timestamptz,timestamptz,jsonb,integer) to service_role;

alter table calendar_bookings enable row level security;
drop policy if exists "service_role_all_calendar_bookings" on calendar_bookings;
create policy "service_role_all_calendar_bookings" on calendar_bookings
    for all using (auth.role() = 'service_role');

-- ---------------------------------------------------------
-- Helper trigger to keep updated_at fresh
-- ---------------------------------------------------------
create or replace function set_updated_at()
returns trigger as $$
begin
  new.updated_at = now();
  return new;
end;
$$ language plpgsql;

drop trigger if exists trg_customers_updated on customers;
create trigger trg_customers_updated before update on customers
    for each row execute function set_updated_at();

drop trigger if exists trg_appointments_updated on appointments;
create trigger trg_appointments_updated before update on appointments
    for each row execute function set_updated_at();

-- ---------------------------------------------------------
-- Row Level Security (enable + service-role-only policies)
-- The voice agent backend uses the Supabase service role key,
-- which bypasses RLS. These policies just lock down anon/public access.
-- ---------------------------------------------------------
alter table customers enable row level security;
alter table calls enable row level security;
alter table chat_history enable row level security;
alter table appointments enable row level security;
alter table status_events enable row level security;

drop policy if exists "service_role_all_customers" on customers;
create policy "service_role_all_customers" on customers
    for all using (auth.role() = 'service_role');
drop policy if exists "service_role_all_calls" on calls;
create policy "service_role_all_calls" on calls
    for all using (auth.role() = 'service_role');
drop policy if exists "service_role_all_chat_history" on chat_history;
create policy "service_role_all_chat_history" on chat_history
    for all using (auth.role() = 'service_role');
drop policy if exists "service_role_all_appointments" on appointments;
create policy "service_role_all_appointments" on appointments
    for all using (auth.role() = 'service_role');
drop policy if exists "service_role_all_status_events" on status_events;
create policy "service_role_all_status_events" on status_events
    for all using (auth.role() = 'service_role');

-- ---------------------------------------------------------
-- User-supplied provider CSVs (dentists, ...) -- see migrations/20261121_*.sql
-- ---------------------------------------------------------
create table if not exists public.csv_providers (
    id           text primary key,            -- stable hash of category|name|pincode (re-import is idempotent)
    category     text not null,               -- 'Dentist', 'Hotel', ...
    name         text not null,
    pincode      text not null,
    rating       numeric(2,1),
    city         text,
    price_text   text,
    source_file  text,
    created_at   timestamptz not null default now()
);
create index if not exists idx_csv_providers_lookup on public.csv_providers (category, pincode, rating);
alter table public.csv_providers enable row level security;
drop policy if exists "service_role_all_csv_providers" on public.csv_providers;
create policy "service_role_all_csv_providers" on public.csv_providers
    for all using (auth.role() = 'service_role');
