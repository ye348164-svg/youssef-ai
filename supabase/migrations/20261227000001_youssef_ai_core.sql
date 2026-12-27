-- YOUSSEF AI core schema for Supabase (project: youssef-ai).
-- Run once in the Supabase dashboard SQL editor, or with the Supabase CLI
-- (`supabase db push`). Idempotent where reasonable: re-running is safe.
-- Every table has Row Level Security enabled with per-user policies based
-- on auth.uid(); the publishable key can only ever see the caller's rows.
-- The secret/service-role key bypasses RLS and must stay server-only.

create extension if not exists pgcrypto;

-- updated_at maintenance -------------------------------------------------
create or replace function public.youssef_touch_updated_at()
returns trigger
language plpgsql
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

-- profiles ---------------------------------------------------------------
create table if not exists public.profiles (
  id uuid primary key references auth.users (id) on delete cascade,
  display_name text not null default '',
  language text not null default 'ar' check (language in ('ar', 'en')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- conversations / messages ----------------------------------------------
create table if not exists public.conversations (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid()
    references auth.users (id) on delete cascade,
  title text not null default '',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists public.messages (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid()
    references auth.users (id) on delete cascade,
  conversation_id uuid not null
    references public.conversations (id) on delete cascade,
  role text not null check (role in ('user', 'assistant', 'system', 'tool')),
  content text not null default '',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- memories ---------------------------------------------------------------
create table if not exists public.memories (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid()
    references auth.users (id) on delete cascade,
  content text not null,
  kind text not null default 'note',
  tags text not null default '',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- projects / agent tasks ---------------------------------------------------
create table if not exists public.projects (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid()
    references auth.users (id) on delete cascade,
  name text not null,
  description text not null default '',
  status text not null default 'active',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists public.agent_tasks (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid()
    references auth.users (id) on delete cascade,
  project_id uuid references public.projects (id) on delete set null,
  parent_id uuid references public.agent_tasks (id) on delete set null,
  goal text not null,
  status text not null default 'queued',
  result jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- files metadata (bytes live in the private user-files storage bucket) ----
create table if not exists public.files (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null default auth.uid()
    references auth.users (id) on delete cascade,
  bucket text not null default 'user-files',
  path text not null,
  filename text not null default '',
  content_type text not null default 'application/octet-stream',
  size_bytes bigint not null default 0 check (size_bytes >= 0),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (bucket, path)
);

-- indexes ------------------------------------------------------------------
create index if not exists conversations_user_idx
  on public.conversations (user_id, updated_at desc);
create index if not exists messages_conversation_idx
  on public.messages (conversation_id, created_at);
create index if not exists messages_user_idx
  on public.messages (user_id, created_at desc);
create index if not exists memories_user_idx
  on public.memories (user_id, created_at desc);
create index if not exists projects_user_idx
  on public.projects (user_id, updated_at desc);
create index if not exists agent_tasks_user_idx
  on public.agent_tasks (user_id, created_at desc);
create index if not exists agent_tasks_project_idx
  on public.agent_tasks (project_id);
create index if not exists files_user_idx
  on public.files (user_id, created_at desc);

-- updated_at triggers --------------------------------------------------------
do $$
declare
  t text;
begin
  foreach t in array array[
    'profiles', 'conversations', 'messages', 'memories',
    'projects', 'agent_tasks', 'files'
  ] loop
    execute format('drop trigger if exists %I_touch on public.%I', t, t);
    execute format(
      'create trigger %I_touch before update on public.%I '
      'for each row execute function public.youssef_touch_updated_at()',
      t, t);
  end loop;
end $$;

-- Row Level Security: each person sees and changes only their own rows ----
alter table public.profiles enable row level security;
alter table public.conversations enable row level security;
alter table public.messages enable row level security;
alter table public.memories enable row level security;
alter table public.projects enable row level security;
alter table public.agent_tasks enable row level security;
alter table public.files enable row level security;

-- profiles is keyed by the user id itself.
drop policy if exists profiles_own on public.profiles;
create policy profiles_own on public.profiles
  for all to authenticated
  using (auth.uid() = id)
  with check (auth.uid() = id);

do $$
declare
  t text;
begin
  foreach t in array array[
    'conversations', 'messages', 'memories',
    'projects', 'agent_tasks', 'files'
  ] loop
    execute format('drop policy if exists %I_own on public.%I', t, t);
    execute format(
      'create policy %I_own on public.%I for all to authenticated '
      'using (auth.uid() = user_id) with check (auth.uid() = user_id)',
      t, t);
  end loop;
end $$;

-- A profile row appears automatically when someone registers.
create or replace function public.youssef_handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
begin
  insert into public.profiles (id, display_name)
  values (new.id, coalesce(new.raw_user_meta_data ->> 'display_name', ''))
  on conflict (id) do nothing;
  return new;
end;
$$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.youssef_handle_new_user();

-- Private storage bucket: one folder per user, <user_id>/<filename>. -----
insert into storage.buckets (id, name, public)
values ('user-files', 'user-files', false)
on conflict (id) do nothing;

drop policy if exists user_files_own on storage.objects;
create policy user_files_own on storage.objects
  for all to authenticated
  using (
    bucket_id = 'user-files'
    and (storage.foldername(name))[1] = auth.uid()::text
  )
  with check (
    bucket_id = 'user-files'
    and (storage.foldername(name))[1] = auth.uid()::text
  );
