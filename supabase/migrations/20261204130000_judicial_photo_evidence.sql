create table if not exists public.judicial_evidence (
  id bigserial primary key,
  case_id bigint not null references public.judicial_cases(id) on delete cascade,
  uploader_user_id bigint not null,
  file_path text not null unique,
  file_name text not null,
  mime_type text not null check (mime_type in ('image/jpeg','image/png','image/webp','image/gif')),
  file_size bigint not null check (file_size > 0 and file_size <= 8388608),
  sha256 text not null,
  created_at timestamptz not null default now()
);
create index if not exists judicial_evidence_case_idx on public.judicial_evidence(case_id, created_at);
alter table public.judicial_evidence enable row level security;
revoke all on public.judicial_evidence from anon, authenticated;
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('judicial-evidence', 'judicial-evidence', false, 8388608,
        array['image/jpeg','image/png','image/webp','image/gif'])
on conflict (id) do update
set public = false, file_size_limit = 8388608,
    allowed_mime_types = excluded.allowed_mime_types;