"""Engine settings."""

from mca_intake.db.session import get_engine


def test_engine_keeps_sql_parameters_out_of_errors() -> None:
    """Parameters can hold email content, which must not reach logs."""
    assert get_engine().hide_parameters is True
