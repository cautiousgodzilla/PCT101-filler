-- Update an existing PCT Form Filler database to support the firm signature editor.
alter table public.firms
  add column if not exists firm_fax text not null default '',
  add column if not exists signing_agent_signature text not null default '';

notify pgrst, 'reload schema';
