-- Additive migration (nothing dropped): stores the user-supplied provider CSVs (dentists) in the database.
-- Run after schema.sql, then import with:  python scripts/import_csv_to_db.py data_dentists_hospitals.csv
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
