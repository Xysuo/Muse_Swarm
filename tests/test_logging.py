import logging

from muse_swarm.logging_setup import RedactFilter, redact


def test_redact_tokens_but_not_device_user_code():
    raw = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature "
        "access_token=super-secret device_code=device-secret 验证码: ABCD-EFGH"
    )
    cleaned = redact(raw)
    assert "super-secret" not in cleaned
    assert "device-secret" not in cleaned
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "ABCD-EFGH" in cleaned
    assert "Bearer [REDACTED]" in cleaned


def test_log_filter_redacts_formatted_args(caplog):
    logger = logging.getLogger("muse_swarm.test.redact")
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    logger.propagate = True
    logger.addFilter(RedactFilter())
    with caplog.at_level(logging.INFO, logger="muse_swarm.test.redact"):
        logger.info("got access_token=%s", "super-secret-value")
    assert "super-secret-value" not in caplog.text
    assert "[REDACTED]" in caplog.text
