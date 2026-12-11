import os
import secrets
from pathlib import Path
from unittest.mock import Mock

import pytest
from psycopg import sql

from planwake import lab
from planwake.errors import PlanwakeError


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes and FIFO")
def test_credentials_reject_links_shared_permissions_and_fifo(tmp_path: Path) -> None:
    secret = tmp_path / "credentials"
    lab.write_env(secret)
    link = tmp_path / "link"
    link.symlink_to(secret)
    with pytest.raises(PlanwakeError, match="safely open"):
        lab.config_from_env(link)
    secret.chmod(0o640)
    with pytest.raises(PlanwakeError, match="private regular file"):
        lab.config_from_env(secret)
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(PlanwakeError, match="private regular file"):
        lab.config_from_env(fifo)


@pytest.fixture
def disposable_names(lab_config, monkeypatch):
    token = secrets.token_hex(12)
    names = ("planwake_test_a_" + token, "planwake_test_b_" + token)
    monkeypatch.setattr(lab, "FIXTURE_A", names[0])
    monkeypatch.setattr(lab, "FIXTURE_B", names[1])
    with lab.connect_lab(lab_config, lab.LAB_DB, admin=True) as control:
        control.autocommit = True
        assert control.execute("SELECT identity FROM planwake_control.lab").fetchall() == [
            (lab.LAB_MARKER,)
        ]
        assert not control.execute(
            "SELECT 1 FROM pg_database WHERE datname=ANY(%s)", (list(names),)
        ).fetchall()
        try:
            yield names, control
        finally:
            for name in names:
                control.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))


@pytest.mark.postgres
def test_existing_unmarked_second_target_prevents_all_setup(campus, lab_config, disposable_names):
    (first, second), control = disposable_names
    control.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(second)))
    with lab.connect_lab(lab_config, second, admin=True) as connection:
        connection.execute("CREATE TABLE public.keep_this (id int)")
    # Record a server-side digest to detect password rotation without exporting the verifier.
    prior = control.execute(
        "SELECT md5(rolpassword) FROM pg_authid WHERE rolname=%s", (lab.READER_ROLE,)
    ).fetchall()
    with pytest.raises(PlanwakeError, match="unmarked or unowned"):
        lab.setup_case(lab_config, campus.seed, campus.case("target-loans"), reset=True)
    assert not control.execute("SELECT 1 FROM pg_database WHERE datname=%s", (first,)).fetchall()
    with lab.connect_lab(lab_config, second, admin=True) as connection:
        assert connection.execute(
            "SELECT to_regclass('public.keep_this') IS NOT NULL, to_regnamespace('campus') IS NULL"
        ).fetchone() == (True, True)
    assert (
        control.execute(
            "SELECT md5(rolpassword) FROM pg_authid WHERE rolname=%s", (lab.READER_ROLE,)
        ).fetchall()
        == prior
    )


@pytest.mark.postgres
def test_rebuild_preserves_external_dependents_and_checks_ownership(
    campus, lab_config, disposable_names
):
    (first, second), _ = disposable_names
    case = campus.case("target-loans")
    lab.setup_case(lab_config, campus.seed, case)
    with lab.connect_lab(lab_config, first, admin=True) as connection:
        original = connection.execute("SELECT 'campus.loans'::regclass::oid").fetchone()
    with lab.connect_lab(lab_config, second, admin=True) as connection:
        connection.execute("CREATE VIEW public.retained AS SELECT id FROM campus.loans")
    with pytest.raises(PlanwakeError, match="dependent objects"):
        lab.setup_case(lab_config, campus.seed, case, reset=True)
    with lab.connect_lab(lab_config, first, admin=True) as connection:
        assert connection.execute("SELECT 'campus.loans'::regclass::oid").fetchone() == original
    with lab.connect_lab(lab_config, second, admin=True) as connection:
        assert connection.execute("SELECT 1 FROM public.retained LIMIT 1").fetchone() == (1,)
        connection.execute("ALTER SCHEMA planwake_meta OWNER TO planwake_reader")
    with pytest.raises(PlanwakeError, match="unmarked or unowned"):
        lab.setup_case(lab_config, campus.seed, case)
    with (
        pytest.raises(PlanwakeError, match="unmarked or unowned"),
        lab.query_session(lab_config, second, campus.seed, "standard"),
    ):
        pytest.fail("accepted changed fixture ownership")


@pytest.mark.postgres
def test_provisioning_sends_scram_verifier(lab_config, disposable_names, monkeypatch):
    _, control = disposable_names
    role = "planwake_test_reader_" + secrets.token_hex(12)
    monkeypatch.setattr(lab, "READER_ROLE", role)
    assert not lab.reader_exists(control)
    # The control proxy inspects the client-generated DDL without enabling database statement logs.
    captured = []
    proxy = Mock(wraps=control)
    proxy.pgconn = control.pgconn

    def execute(query, *args):
        if isinstance(query, sql.Composed):
            text = query.as_string(control)
            captured.append("SCRAM-SHA-256$" in text and lab_config.reader_password not in text)
        return control.execute(query, *args)

    proxy.execute.side_effect = execute
    try:
        for exists in (False, True):
            assert lab.reader_exists(control) is exists
            lab.provision_role(proxy, lab_config.reader_password, existing=exists)
        assert captured == [True, True]
    finally:
        control.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


@pytest.mark.postgres
def test_interrupted_first_seed_can_retry(campus, lab_config, disposable_names, monkeypatch):
    names, control = disposable_names
    token = secrets.token_hex(16)
    temporary = "planwake_stage_" + token
    case = campus.case("target-loans")
    # The temporary database belongs exclusively to this test.
    assert not control.execute(
        "SELECT 1 FROM pg_database WHERE datname=%s", (temporary,)
    ).fetchall()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(lab.secrets, "token_hex", lambda _: token)
            patch.setattr(lab, "initialize_fixture", Mock(side_effect=PlanwakeError("interrupted")))
            with pytest.raises(PlanwakeError, match="interrupted"):
                lab.setup_case(lab_config, campus.seed, case)
        assert not control.execute(
            "SELECT 1 FROM pg_database WHERE datname=ANY(%s)", (list(names),)
        ).fetchall()
        lab.setup_case(lab_config, campus.seed, case)
        with lab.query_session(lab_config, names[1], campus.seed, "standard") as connection:
            assert connection.execute("SELECT count(*) FROM campus.loans").fetchone() == (
                lab.LOAN_COUNT,
            )
    finally:
        control.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(temporary)))
