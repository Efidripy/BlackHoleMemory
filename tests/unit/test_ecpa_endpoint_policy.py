import pytest

from blackholememory import paid_llm
from blackholememory import ecpa_endpoint_policy as policy
from blackholememory.config import settings


def test_paid_ecpa_endpoint_is_exact_and_route_is_bounded(monkeypatch):
    base = "https://shrinkface.dev/private-prefix/v1"
    monkeypatch.setattr(policy, "_central_base_url", lambda: base)
    assert policy.validate_paid_ecpa_endpoint(base) == base
    assert policy.validate_paid_ecpa_request_url(f"{base}/chat/completions").endswith("/chat/completions")
    for candidate in (
        "http://127.0.0.1:8317/v1",
        "https://other.invalid/private-prefix/v1",
        f"{base}?x=1",
        f"{base}/responses",
    ):
        with pytest.raises(policy.PaidECPAEndpointError):
            policy.validate_paid_ecpa_endpoint(candidate)


def test_paid_tier_fails_closed_without_local_fallback(monkeypatch):
    monkeypatch.setattr(paid_llm, "load_paid_ecpa_config", lambda: (_ for _ in ()).throw(policy.PaidECPAEndpointError("missing")))
    monkeypatch.setattr(settings, "llm_tier", "paid")
    monkeypatch.setattr(settings, "paid_llm_base_url", "")
    monkeypatch.setattr(settings, "paid_llm_model", "")
    monkeypatch.setattr(settings, "paid_llm_api_key", "")
    assert paid_llm.paid_ready() is False
    with pytest.raises(policy.PaidECPAEndpointError):
        paid_llm.chat_endpoint()
