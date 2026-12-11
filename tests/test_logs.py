

def test_http_request_urls_are_not_logged():
    """A push endpoint URL identifies a device: httpx2's per-request INFO lines stay quiet."""
    import logging
    from piglet.logs import setup_logging
    setup_logging("INFO")
    assert logging.getLogger("httpx2").getEffectiveLevel() == logging.WARNING
