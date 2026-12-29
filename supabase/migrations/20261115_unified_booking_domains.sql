-- Additive migration: unify doctors and dentists under Healthcare,
-- lawyers under Legal, and hotels under Hotel. Existing rows are preserved.
-- Run after the original schema.sql. No tables or user data are dropped.

alter table public.calendar_bookings
    drop constraint if exists calendar_bookings_booking_type_check;

alter table public.calendar_bookings
    add constraint calendar_bookings_booking_type_check
    check (booking_type in (
        'healthcare', 'legal', 'hotel',
        -- legacy values retained for rows written by older Riley builds
        'doctor', 'dentist', 'lawyer', 'room',
        'service', 'flight'
    ));

create index if not exists idx_calendar_domain_start
    on public.calendar_bookings (booking_type, start_at desc);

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
