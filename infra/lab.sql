CREATE SCHEMA planwake_control;
REVOKE ALL ON SCHEMA planwake_control FROM PUBLIC;
CREATE TABLE planwake_control.lab (identity text PRIMARY KEY);
INSERT INTO planwake_control.lab VALUES ('planwake-disposable-lab-v1');
