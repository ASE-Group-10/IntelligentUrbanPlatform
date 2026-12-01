CREATE ROLE supabase_auth_admin LOGIN PASSWORD 'local-browser-test';
CREATE SCHEMA auth AUTHORIZATION supabase_auth_admin;
ALTER ROLE supabase_auth_admin SET search_path = auth, public;
