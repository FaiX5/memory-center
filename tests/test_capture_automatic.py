"""Synthetic-credential verification for automatic capture (no real secrets)."""

import os
import sys
import tempfile
import traceback

sys.path.insert(0, "/home/admin/.hermes/plugins/memory_center")

from memory_center import tools
from memory_center.capture import confirm_pending, process_text
from memory_center.config import Config
from memory_center import secret_vault

TMP = tempfile.mkdtemp(prefix="capture-test-", dir="/home/admin/.hermes/cache/scratch")

CFG = Config(
    enabled=True,
    secret_vault={
        "enabled": True,
        "auto_capture": True,
        "detect_generic": True,
        "generic_min_length": 32,
        "generic_min_entropy": 4.0,
        "min_value_length": 1,
        "staging_ttl_seconds": 600,
        "pending_ttl_seconds": 120,
        "allow_assistant_run": True,
        "vault_path": os.path.join(TMP, "vault.json"),
        "key_path": os.path.join(TMP, "vault.key"),
        "grants_path": os.path.join(TMP, "grants.json"),
    },
)

results = []


def check(name, fn):
    try:
        fn()
        results.append((name, "PASS", ""))
    except Exception as exc:
        import traceback as _tb
        results.append((name, "FAIL", f"{type(exc).__name__}: {exc}\n{_tb.format_exc()[-800:]}"))


def metas():
    return secret_vault.list_meta(CFG)


def meta_count():
    return len(metas())


def values_in(text):
    """Every vault value appearing in text (should be none)."""
    hits = []
    for handle, value in secret_vault.all_values(CFG):
        if value and value in text:
            hits.append(value)
    return hits


def test_capture_github_natural_language():
    token = "ghp_9f2cK7mQ4xL1pR8sT3vW6yZ0bN5hJ2cD"
    text = f"my github token is {token} and my username is octocat"
    out, records = process_text(text, CFG)
    assert token not in out, "plaintext survived"
    assert out.count("{{SECRET:") == 1, out
    assert records and records[0]["kind"] in ("labelled_secret", "provider_token", "github_token")
    assert records[0]["status"] == "active"
    assert records[0]["label"] == "github", records[0]
    assert records[0]["username"] == "octocat", records[0]
    created = [m for m in metas() if m.handle == records[0]["handle"]][0]
    assert created.status == "active", created
    assert created.username == "octocat", created
    assert not values_in(out)


def test_capture_url_credentials():
    secret = "S3cretPass123!"
    text = f"clone with https://octocat:{secret}@github.com/acme/repo.git"
    out, records = process_text(text, CFG)
    assert secret not in out, "URL password survived"
    assert records and records[0]["kind"] == "url_credentials", records[0]
    assert records[0]["username"] == "octocat", records[0]
    assert records[0]["label"] == "github", records[0]
    assert not values_in(out)


def test_pending_then_confirm():
    token = "9f3Kq2Lm8Xp1Qr4Ts7Vw2Yz6bN8cD0eF"
    text = f"api_token: {token} (unknown service for now)"
    out, records = process_text(text, CFG)
    assert token not in out, "plaintext survived"
    assert records and records[0]["status"] == "pending", records[0]
    assert records[0]["label"] == "unresolved"
    handle = records[0]["handle"]
    pending_meta = [m for m in metas() if m.handle == handle][0]
    assert pending_meta.status == "pending", pending_meta
    # No confirmation -> still pending and unusable.
    assert [m for m in metas() if m.handle == handle][0].status == "pending"
    # Confirmation with handle + service promotes it.
    confirmed = confirm_pending(f"{handle} is for github", CFG)
    assert confirmed and confirmed[0]["label"] == "github", confirmed
    confirmed_meta = [m for m in metas() if m.handle == handle][0]
    assert confirmed_meta.status == "active", confirmed_meta
    assert confirmed_meta.label == "github", confirmed_meta


def test_dedupe_same_value():
    token = "ghp_9f2cK7mQ4xL1pR8sT3vW6yZ0bN5hJ2cD"
    text1 = f"token: {token} on github"
    text2 = f"also token: {token} on github"
    _, r1 = process_text(text1, CFG)
    _, r2 = process_text(text2, CFG)
    assert len(r1) == 1 and len(r2) == 1
    assert r1[0]["handle"] == r2[0]["handle"], "duplicate entry created"
    matching = [m for m in metas() if m.handle == r1[0]["handle"]]
    assert len(matching) == 1, "duplicate entry created"


def test_placeholder_not_captured():
    text = "password: REDACTED and token: ****"
    out, records = process_text(text, CFG)
    assert records == [], records
    assert "REDACTED" in out


def test_plain_untouched():
    out, records = process_text("nothing to see here, just a normal message", CFG)
    assert records == [] and out == "nothing to see here, just a normal message"


def test_log_redaction():
    token = "ghp_9f2cK7mQ4xL1pR8sT3vW6yZ0bN5hJ2cD"
    secret_vault.add(CFG, token, label="github", kind="provider_token")
    logged = f"request body={token} done"
    scrubbed = secret_vault.redact_text(logged, secret_vault.all_values(CFG))
    assert token not in scrubbed, "log still contains plaintext"
    assert "{{SECRET:" in scrubbed


def test_memory_write_blocked_with_plaintext():
    token = "ghp_9f2cK7mQ4xL1pR8sT3vW6yZ0bN5hJ2cD"
    secret_vault.add(CFG, token, label="github", kind="provider_token")
    assert tools._body_has_secret(CFG, f"here is {token}") is True
    assert tools._body_has_secret(CFG, "here is {{SECRET:" + "0" * 16 + "}}") is False
    original = tools._cfg
    tools._cfg = lambda: CFG
    try:
        res = tools.memory_write_handler(
            memory_type="fact",
            title="test note",
            body=f"leaked {token}",
        )
        assert res.get("ok") is False, res
        assert "Secret Vault" in res.get("error", ""), res
        ok = tools.memory_write_handler(
            memory_type="fact",
            title="test note",
            body="leaked {{SECRET:0000000000000000}}",
        )
        assert ok.get("ok") is True, ok
    finally:
        tools._cfg = original


def test_pre_gateway_rewrite():
    import asyncio

    token = "ghp_9f2cK7mQ4xL1pR8sT3vW6yZ0bN5hJ2cD"

    class Event:
        text = f"my github token is {token} and my username is octocat"

    from memory_center import hooks

    original = hooks._cfg
    hooks._cfg = lambda: CFG
    try:
        result = asyncio.run(hooks.pre_gateway_dispatch(Event()))
    finally:
        hooks._cfg = original
    assert result is not None and result.get("action") == "rewrite", result
    assert token not in result["text"]
    assert "{{SECRET:" in result["text"]


def test_pre_gateway_skips_when_vault_unavailable():
    import asyncio

    token = "ghp_9f2cK7mQ4xL1pR8sT3vW6yZ0bN5hJ2cD"

    class Event:
        text = f"my github token is {token}"

    from memory_center import hooks, secret_vault as sv

    original = sv.add

    def boom(*a, **kw):
        raise sv.VaultError("simulated vault outage")

    sv.add = boom
    original_cfg = hooks._cfg
    hooks._cfg = lambda: CFG
    try:
        result = asyncio.run(hooks.pre_gateway_dispatch(Event()))
    finally:
        sv.add = original
        hooks._cfg = original_cfg
    assert result is not None and result.get("action") == "skip", result
    assert "unavailable" in result.get("reason", "")


def test_post_llm_scrub_before_enqueue():
    token = "ghp_9f2cK7mQ4xL1pR8sT3vW6yZ0bN5hJ2cD"
    secret_vault.add(CFG, token, label="github", kind="provider_token")
    scrubbed = secret_vault.redact_text(
        f"the token is {token}", secret_vault.all_values(CFG)
    )
    assert token not in scrubbed and "{{SECRET:" in scrubbed


def test_vault_file_has_no_plaintext():
    token = "ghp_9f2cK7mQ4xL1pR8sT3vW6yZ0bN5hJ2cD"
    secret_vault.add(CFG, token, label="github", kind="provider_token")
    blob = open(CFG.secret_vault["vault_path"], "rb").read()
    assert token.encode() not in blob, "vault ciphertext contains plaintext"
    assert b"ghp_" not in blob, "vault ciphertext contains token prefix"


def test_secret_list_metadata_only():
    token = "ghp_9f2cK7mQ4xL1pR8sT3vW6yZ0bN5hJ2cD"
    secret_vault.add(CFG, token, label="github", kind="provider_token")
    import json

    result = tools.secret_list_handler(cfg=CFG)
    assert result.get("ok") is True, result
    blob = json.dumps(result)
    assert token not in blob, "secret_list leaked a value"
    assert "ghp_" not in blob
    assert '"status"' in blob, "list does not expose status"


def test_pending_not_usable():
    from memory_center import secret_auth

    token = "9f3Kq2Lm8Xp1Qr4Ts7Vw2Yz6bN8cD0eF"
    out, records = process_text(f"api_token: {token} (mystery)", CFG)
    assert records and records[0]["status"] == "pending"
    grant = secret_auth.Grant(
        grant_id="g_test_pending",
        handle=records[0]["handle"],
        method="GET",
        origin="https://example.test",
        header="Authorization",
        prefix="",
        path_prefix="",
        ttl_seconds=60,
        max_uses=1,
        created_at=0,
        expires_at=10**12,
        used=0,
    )
    original = tools.secret_auth.get_grant
    tools.secret_auth.get_grant = lambda cfg, gid: grant
    try:
        result = tools.secret_use_handler(cfg=CFG, grant_id="g_test_pending", url="https://example.test/x")
    finally:
        tools.secret_auth.get_grant = original
    assert result.get("ok") is False, result
    assert "pending confirmation" in result.get("error", ""), result


def test_bot_origin_stays_pending():
    import asyncio
    import re as _re

    token = "ghp_7Qw2Er5Tn8Vb3Hc6Kd9Lm4Nz1Yp0Rs5X"

    class Source:
        is_bot = True

    class Event:
        text = f"my github token is {token}"
        source = Source()

    from memory_center import hooks

    original = hooks._cfg
    hooks._cfg = lambda: CFG
    try:
        result = asyncio.run(hooks.pre_gateway_dispatch(Event()))
    finally:
        hooks._cfg = original
    assert result is not None and result.get("action") == "rewrite", result
    assert token not in result["text"]
    handles = set(_re.findall(r"sec_[0-9a-f]{16}", result["text"]))
    assert len(handles) == 1, result["text"]
    assert "pending secret" in result["text"]
    meta = [m for m in metas() if m.handle == next(iter(handles))][0]
    assert meta.status == "pending", meta


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            check(name, fn)
    width = max(len(n) for n, _, _ in results)
    failed = 0
    for name, status, detail in results:
        if status == "FAIL":
            failed += 1
        print(f"{name:<{width}}  {status}  {detail}")
    print(f"\n{len(results) - failed}/{len(results)} passed")
    sys.exit(1 if failed else 0)