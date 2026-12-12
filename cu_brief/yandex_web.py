"""Read the web services using the student's interactive Yandex 360 session."""

from urllib.parse import urljoin, urlsplit

from .common import Api, Problem, checked, same_origin

BASE = {"mail": "https://mail.yandex.ru", "yandex": "https://calendar.yandex.ru"}


def page(api, path="/"):
    url = same_origin(api.base, path)
    for _ in range(5):
        with api.http.get(url, timeout=(8, 20), allow_redirects=False) as res:
            if res.is_redirect:
                target = urljoin(url, res.headers["Location"])
                location = urlsplit(target)
                if location.scheme == "https" and (
                    location.netloc == "passport.yandex.ru"
                    or (
                        location.netloc == "id.yandex.ru"
                        and location.path.rstrip("/") == "/auth"
                    )
                ):
                    name = "mail" if api.base == BASE["mail"] else "yandex"
                    raise Problem(
                        f"Yandex session expired. Run cu-brief connect {name}"
                    )
                url = same_origin(api.base, target)
                continue
            checked(res)
            return res.text
    raise Problem("Yandex sign-in redirect did not finish")


def authorized(source, creds, *, pull=False):
    if creds["base"] != BASE[source]:
        return False
    api = Api(BASE[source], creds)
    try:
        config, documents = bootstrap(api)
        domains = {
            "edu.centraluniversity.ru",
            "edu.cu.ru",
            "cu.ru",
            "centraluniversity.ru",
        }
        for d in documents:
            account = (
                (d.get("models") or {}).get("account-information", {})
                if isinstance(d.get("models", {}), dict)
                else {}
            )
            for obj in (
                d,
                d.get("user"),
                account.get("data") if isinstance(account, dict) else None,
            ):
                if isinstance(obj, dict) and any(
                    str(obj.get(k, "")).lower().rsplit("@", 1)[-1] in domains
                    for k in (
                        "shortname",
                        "yandex_account",
                        "account",
                        "login",
                        "email",
                    )
                ):
                    if pull:
                        name, key = (
                            ("folders", "folder")
                            if source == "mail"
                            else ("get-user-layers", "layers")
                        )
                        if not isinstance(model(api, config, name, {}).get(key), list):
                            raise Problem("Unexpected Yandex collection list")
                    return True
        return False
    finally:
        api.http.close()


def bootstrap(api):
    import json

    from bs4 import BeautifulSoup

    documents = []
    for script in BeautifulSoup(page(api), "html.parser").select("script"):
        try:
            value = json.loads(script.string or "")
        except ValueError:
            continue
        if isinstance(value, dict):
            documents.append(value)
    config = next(
        (doc for doc in documents if doc.get("uid") and doc.get("ckey")), None
    )
    if not config:
        raise Problem("Yandex did not return its application data. Try again later")
    return config, documents


def model(api, config, name, params):
    headers = {
        "Origin": api.base,
        "Referer": api.base + "/",
        "X-Requested-With": "XMLHttpRequest",
    }
    payload = {"models": [{"name": name, "params": params}]}
    if api.base == BASE["mail"]:
        path = "/web-api/models/liza1"
        query = {"_m": name}
        payload.update(_ckey=config["ckey"], _uid=config["uid"])
    elif api.base == BASE["yandex"]:
        path = "/api/models"
        query = {"_models": name}
        headers.update(
            {
                "x-yandex-maya-ckey": config["ckey"],
                "x-yandex-maya-uid": str(config["uid"]),
                "x-yandex-maya-timezone": "Europe/Moscow",
            }
        )
    else:
        raise Problem("Unknown Yandex service")
    with api.request("POST", path, params=query, json=payload, headers=headers) as res:
        data = res.json()["models"][0]
    if data.get("status") != "ok" or "data" not in data:
        raise Problem("Yandex did not return " + name)
    return data["data"]
