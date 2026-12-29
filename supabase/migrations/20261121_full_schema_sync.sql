-- ============================================================
-- Consolidated idempotent migration for existing Supabase projects
-- Run this once in Supabase -> SQL Editor -> Run.
-- Safe to re-run; preserves all existing customers, calls, and bookings.
-- ============================================================

-- 1. Ensure customer columns and nullable phone_number exist
alter table public.customers add column if not exists first_name text;
alter table public.customers add column if not exists last_name text;
alter table public.customers add column if not exists session_key text;
create unique index if not exists customers_session_key_key on public.customers(session_key);
alter table public.customers alter column phone_number drop not null;

-- 2. Ensure calls.summary exists
alter table public.calls add column if not exists summary text;

-- 3. Update calendar_bookings check constraint to accept canonical domains
--    ('healthcare', 'legal', 'hotel') alongside legacy values.
alter table public.calendar_bookings
    drop constraint if exists calendar_bookings_booking_type_check;

alter table public.calendar_bookings
    add constraint calendar_bookings_booking_type_check
    check (booking_type in (
        'healthcare', 'legal', 'hotel',
        'doctor', 'dentist', 'lawyer', 'room',
        'service', 'flight'
    ));

create index if not exists idx_calendar_domain_start
    on public.calendar_bookings (booking_type, start_at desc);

-- 4. Update atomic simulated-calendar RPC to support unified booking domains
create or replace function public.create_demo_calendar_booking(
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
returns setof public.calendar_bookings
language plpgsql
security definer
set search_path = public
as $$
declare
    v_overlap_count integer;
begin
    perform pg_advisory_xact_lock(hashtext(p_resource_id));

    select count(*) into v_overlap_count
      from public.calendar_bookings
     where resource_id = p_resource_id
       and status = 'demo_confirmed'
       and start_at < p_end_at
       and end_at > p_start_at;

    if p_booking_type in ('healthcare', 'legal', 'doctor', 'dentist', 'lawyer', 'service')
       and v_overlap_count > 0 then
        raise exception 'That simulated slot was just taken.';
    end if;

    if p_booking_type in ('hotel', 'room', 'flight')
       and v_overlap_count >= greatest(p_capacity, 1) then
        raise exception 'No simulated capacity remains for that option.';
    end if;

    return query
    insert into public.calendar_bookings
        (id, booking_type, resource_id, customer_id, call_id,
         start_at, end_at, details, status)
    values
        (p_id, p_booking_type, p_resource_id, p_customer_id, p_call_id,
         p_start_at, p_end_at, p_details, 'demo_confirmed')
    returning *;
end;
$$;

grant execute on function public.create_demo_calendar_booking(
    uuid, text, text, uuid, uuid, timestamptz, timestamptz, jsonb, integer
) to service_role;

-- 5. Create csv_providers table for user-supplied dentist/hotel CSV records
create table if not exists public.csv_providers (
    id           text primary key,
    category     text not null,
    name         text not null,
    pincode      text not null,
    rating       numeric(2,1),
    city         text,
    price_text   text,
    source_file  text,
    created_at   timestamptz not null default now()
);
create index if not exists idx_csv_providers_lookup
    on public.csv_providers (category, pincode, rating);
alter table public.csv_providers enable row level security;
drop policy if exists "service_role_all_csv_providers" on public.csv_providers;
create policy "service_role_all_csv_providers" on public.csv_providers
    for all using (auth.role() = 'service_role');

-- 6. Refresh PostgREST schema cache
notify pgrst, 'reload schema';
