-- Menus fetched from Dine On Campus by scripts/sync_menus.py (run on a residential IP)
-- and served by the backend. Public read-only; only the service role writes.
create table if not exists public.cached_menus (
  location_name text not null,
  period_name text not null,
  menu_date date not null,
  payload jsonb not null,
  fetched_at timestamp with time zone not null default now(),
  constraint cached_menus_location_period_date_key
    unique (location_name, period_name, menu_date)
);

alter table public.cached_menus enable row level security;

create policy "Anyone can read cached menus"
on public.cached_menus
for select
to anon, authenticated
using (true);

-- No insert/update/delete policies: RLS denies those to anon and authenticated.
-- Privileges are also narrowed explicitly as a second layer.
revoke insert, update, delete, truncate on public.cached_menus from anon, authenticated;
grant select on public.cached_menus to anon, authenticated;
grant select, insert, update, delete on public.cached_menus to service_role;
