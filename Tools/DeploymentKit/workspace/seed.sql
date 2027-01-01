-- A minimal local fixture. Add approved application migrations and synthetic data in the host policy.
CREATE TABLE nova_workspace_services (
    service text PRIMARY KEY,
    environment text NOT NULL CHECK(environment = 'development'),
    deployment text NOT NULL CHECK(deployment = 'testing')
);
INSERT INTO nova_workspace_services VALUES ('auth-api','development','testing'), ('gateway','development','testing');
