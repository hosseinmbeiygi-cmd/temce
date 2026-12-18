from scripts.run_backlog_sync import resolve_job_names


def test_resolve_job_names_accepts_symbol_details_alias():
    assert resolve_job_names("symbol-details") == ["brsapi_symbol_details_all"]
