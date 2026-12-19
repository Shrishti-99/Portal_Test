from core.error_monitor import normalize_message, normalize_resource, split_regressions


def rec(kind, key, status=None, sig=None):
    return {"kind": kind, "status_code": status, "resource_key": key, "signature": sig or f"{kind}|{status or ''}|{key}|"}


def test_resource_key_is_host_market_query_and_id_independent():
    a = normalize_resource("https://portal.mazdaeur.com/mme/files/app.js?v=123", "mme")
    b = normalize_resource("https://mme.portal.mazdaeur.com/files/app.js?v=999", "mme")
    assert a == b == "/files/app.js"
    assert normalize_resource("https://x.com/a/3f9c2b7d11aa/b/42") == "/a/#/b/#"


def test_message_normalisation_masks_numbers_and_urls():
    assert normalize_message("Failed at line 42 https://x.com/p/7?q=1", None) == normalize_message("failed at line 99 https://y.com/p/8", None)


def test_errors_present_on_old_portal_are_not_regressions():
    old = [rec("http", "/img/logo.png", 404), rec("console", "/x.js", sig="console||/x.js|boom")]
    new = [rec("http", "/img/logo.png", 404), rec("console", "/x.js", sig="console||/x.js|boom"), rec("http", "/new/missing.js", 404)]
    regressions, pre = split_regressions(old, new)
    assert [r["resource_key"] for r in regressions] == ["/new/missing.js"]
    assert len(pre) == 2
