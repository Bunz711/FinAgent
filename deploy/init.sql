-- Bootstrap an application role on the first initialization of an empty volume.
\getenv app_password FINAGENT_DB_PASSWORD
CREATE ROLE finagent LOGIN PASSWORD :'app_password' NOSUPERUSER NOCREATEDB NOCREATEROLE;
GRANT USAGE, CREATE ON SCHEMA public TO finagent;
