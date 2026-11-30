import pytest


@pytest.fixture(autouse=True)
def _fresh_premium_rate_limits():
    """The premium rate limiters are process-wide; every test starts with empty windows."""
    from api.routes import premium
    for limiter in (premium.ORDER_LIMIT, premium.CAPTURE_LIMIT):
        limiter._hits.clear()
    yield
