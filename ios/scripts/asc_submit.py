#!/usr/bin/env python3
"""App Store Connect API helper used by scripts/release.sh.
Shared by the iOS app repos; the source of truth is ios/scripts/asc_submit.py in taiga-hirose/dotfiles.

Commands:
  config                                    Print project settings read from project.yml as shell variables.
  team-id                                   Print the Team ID (read from the account's certificates).
  prepare    --bundle-id ID --name NAME     Register the bundle ID if needed and check that the app exists.
  testflight --bundle-id ID --build-number N [--whats-new FILE]
                                            Wait for the uploaded build, set "What to Test",
                                            and make it available to an internal TestFlight group.
                                            Also fills in App Review information (see `review`).
  review     --bundle-id ID                 Set the App Review contact (ASC_REVIEW_* in asc.env) and the
                                            notes (store/review_notes.txt) on the editable App Store version.
  check-version --bundle-id ID --version V  Stop if V is not higher than a version already approved
                                            (App Store Connect refuses builds for a closed version).
  listing    --bundle-id ID --version V --file FILE [--dry-run]
                                            Create or update one language of the store page (e.g. English) from
                                            a JSON file: locale, name, subtitle, privacyPolicyUrl (app info) and
                                            description, keywords, promotionalText, supportUrl, marketingUrl
                                            (version). Creates App Store version V if needed.
  screenshots --bundle-id ID --version V --dir DIR [--dry-run]
                                            Make the store page show the images in DIR (e.g. store/screenshots):
                                            DIR/<locale>/*.png or *.jpg, shown in file name order. The device size
                                            is found from the pixel size; if a size fits several, use
                                            DIR/<locale>/<placement group>/. Languages and device sizes with no
                                            files in DIR are left alone. Creates App Store version V if needed.
  submit     --bundle-id ID --build-number N --version V --whats-new FILE [--dry-run]
                                            Get App Store version V ready (create it, or reuse the one being
                                            edited), attach build N, set "What's New" and the review
                                            information, and submit it for App Review. The version is
                                            released automatically once approved. --dry-run only prints
                                            what would be done.
                                            If an earlier run stopped right before submitting (the version is
                                            READY_FOR_REVIEW with build N), run it again: it only submits.
                                            If FILE has a "## What's New (English)" heading, the text above it
                                            goes to Japanese and the text under it to the other languages.

Environment: ASC_KEY_ID, ASC_ISSUER_ID, ASC_KEY_PATH (path to AuthKey_XXXX.p8).
Optional: ASC_REVIEW_FIRST_NAME, ASC_REVIEW_LAST_NAME, ASC_REVIEW_EMAIL, ASC_REVIEW_PHONE (+81 ...).
Requires: pyjwt, cryptography, pyyaml.
"""
import argparse
import base64
import hashlib
import json
import os
import plistlib
import shlex
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.appstoreconnect.apple.com"


class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body


def token():
    import jwt

    with open(os.environ["ASC_KEY_PATH"]) as f:
        key = f.read()
    now = int(time.time())
    payload = {"iss": os.environ["ASC_ISSUER_ID"], "iat": now, "exp": now + 15 * 60, "aud": "appstoreconnect-v1"}
    return jwt.encode(payload, key, algorithm="ES256", headers={"kid": os.environ["ASC_KEY_ID"], "typ": "JWT"})


REQUEST_TIMEOUT = 60       # seconds for one request (App Store Connect sometimes stalls)
RETRY_WAITS = (5, 15, 45)  # seconds to wait before each retry


def call(method, path, params=None, body=None):
    """One API request. GET and PATCH (safe to repeat) are retried on timeouts, network errors and
    429 / 5xx; POST is sent once so nothing gets created twice."""
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    waits = RETRY_WAITS if method in ("GET", "PATCH") else ()
    for attempt in range(len(waits) + 1):
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "Bearer " + token())
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as res:
                raw = res.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            error = ApiError(e.code, e.read().decode(errors="replace"))
            if e.code != 429 and e.code < 500:
                raise error from None
        except (TimeoutError, urllib.error.URLError, ConnectionError) as e:
            error = e
        if attempt == len(waits):
            raise error
        log(f"App Store Connect への通信に失敗しました（{error}）。{waits[attempt]} 秒後にやり直します")
        time.sleep(waits[attempt])


def log(message):
    print(message, file=sys.stderr, flush=True)


# --- config ----------------------------------------------------------------

def project_config(path="project.yml"):
    """Project name, scheme, app target and bundle ID, following XcodeGen conventions."""
    import yaml

    with open(path, encoding="utf-8") as f:
        spec = yaml.safe_load(f)
    project = spec["name"]
    targets = spec.get("targets", {})
    apps = [name for name, t in targets.items() if t.get("type") == "application"]
    if not apps:
        sys.exit("project.yml に type: application のターゲットがありません")
    target = project if project in apps else apps[0]

    settings = targets[target].get("settings", {}) or {}
    bundle_id = (settings.get("base", {}) or {}).get("PRODUCT_BUNDLE_IDENTIFIER") or settings.get("PRODUCT_BUNDLE_IDENTIFIER")
    if not bundle_id:
        prefix = (spec.get("options", {}) or {}).get("bundleIdPrefix")
        if not prefix:
            sys.exit("Bundle ID を project.yml から決められません（PRODUCT_BUNDLE_IDENTIFIER か bundleIdPrefix が必要）")
        bundle_id = f"{prefix}.{target}"

    scheme = target
    for name, s in (spec.get("schemes", {}) or {}).items():
        if target in ((s.get("build", {}) or {}).get("targets", {}) or {}):
            scheme = name
            break

    # MARKETING_VERSION: the target's settings win over the project's.
    version = ""
    for block in (settings, spec.get("settings", {}) or {}):
        for scope in ((block.get("base", {}) or {}), block):
            if scope.get("MARKETING_VERSION"):
                version = str(scope["MARKETING_VERSION"])
                break
        if version:
            break
    return {"PROJECT_NAME": project, "SCHEME": scheme, "APP_TARGET": target, "BUNDLE_ID": bundle_id,
            "MARKETING_VERSION": version}


# --- team id ---------------------------------------------------------------

def team_id():
    if os.environ.get("DEVELOPMENT_TEAM"):
        return os.environ["DEVELOPMENT_TEAM"]
    from cryptography import x509
    from cryptography.x509.oid import NameOID

    certs = call("GET", "/v1/certificates", {"limit": 200}).get("data", [])
    for cert in certs:
        content = cert["attributes"].get("certificateContent")
        if not content:
            continue
        der = base64.b64decode(content)
        units = x509.load_der_x509_certificate(der).subject.get_attributes_for_oid(NameOID.ORGANIZATIONAL_UNIT_NAME)
        if units:
            return units[0].value
    profiles = call("GET", "/v1/profiles", {"limit": 50}).get("data", [])
    for profile in profiles:
        content = profile["attributes"].get("profileContent")
        if not content:
            continue
        raw = base64.b64decode(content)
        start, end = raw.find(b"<?xml"), raw.find(b"</plist>")
        if start >= 0 and end > start:
            ids = plistlib.loads(raw[start:end + len(b"</plist>")]).get("TeamIdentifier", [])
            if ids:
                return ids[0]
    sys.exit("Team ID を取得できませんでした。環境変数 DEVELOPMENT_TEAM に Team ID を入れて実行してください。")


# --- prepare ---------------------------------------------------------------

def find_app(bundle_id):
    apps = call("GET", "/v1/apps", {"filter[bundleId]": bundle_id}).get("data", [])
    return next((a for a in apps if a["attributes"]["bundleId"] == bundle_id), None)


def prepare(bundle_id, name):
    found = call("GET", "/v1/bundleIds", {"filter[identifier]": bundle_id}).get("data", [])
    if not any(b["attributes"]["identifier"] == bundle_id for b in found):
        call("POST", "/v1/bundleIds", body={"data": {
            "type": "bundleIds",
            "attributes": {"identifier": bundle_id, "name": name, "platform": "IOS"},
        }})
        log(f"Bundle ID を登録しました: {bundle_id}")
    else:
        log(f"Bundle ID は登録済み: {bundle_id}")

    app = find_app(bundle_id)
    if app is None:
        log("")
        log(f"App Store Connect にアプリがまだありません（Bundle ID: {bundle_id}）。")
        log("App Store Connect の「アプリ」→「＋」→「新規App」で作成してください。API ではアプリを作成できません。")
        sys.exit(2)
    log(f"アプリ: {app['attributes']['name']} (id {app['id']})")


# --- testflight ------------------------------------------------------------

def wait_for_build(app_id, build_number, timeout=45 * 60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        builds = call("GET", "/v1/builds", {"filter[app]": app_id, "filter[version]": build_number, "limit": 1}).get("data", [])
        if builds:
            state = builds[0]["attributes"].get("processingState")
            log(f"ビルド {build_number}: {state}")
            if state == "VALID":
                return builds[0]
            if state in ("FAILED", "INVALID"):
                sys.exit(f"ビルド {build_number} の処理に失敗しました（{state}）。")
        else:
            log(f"ビルド {build_number}: App Store Connect に届くのを待っています")
        time.sleep(30)
    sys.exit(f"ビルド {build_number} が {timeout // 60} 分以内に処理されませんでした。")


def set_whats_new(build_id, text):
    existing = call("GET", f"/v1/builds/{build_id}/betaBuildLocalizations").get("data", [])
    ja = next((l for l in existing if l["attributes"]["locale"].startswith("ja")), None)
    if ja:
        call("PATCH", f"/v1/betaBuildLocalizations/{ja['id']}", body={"data": {
            "type": "betaBuildLocalizations", "id": ja["id"], "attributes": {"whatsNew": text}}})
    else:
        call("POST", "/v1/betaBuildLocalizations", body={"data": {
            "type": "betaBuildLocalizations",
            "attributes": {"locale": "ja", "whatsNew": text},
            "relationships": {"build": {"data": {"type": "builds", "id": build_id}}}}})
    log("「テスト内容」を設定しました")


def ensure_internal_group(app_id, build_id):
    groups = call("GET", "/v1/betaGroups", {"filter[app]": app_id, "limit": 200}).get("data", [])
    group = next((g for g in groups if g["attributes"].get("isInternalGroup")), None)
    if group is None:
        group = call("POST", "/v1/betaGroups", body={"data": {
            "type": "betaGroups",
            "attributes": {"name": "内部テスト", "isInternalGroup": True, "hasAccessToAllBuilds": True},
            "relationships": {"app": {"data": {"type": "apps", "id": app_id}}}}})["data"]
        log("内部テストのグループを作成しました")

    if not group["attributes"].get("hasAccessToAllBuilds"):
        call("POST", f"/v1/betaGroups/{group['id']}/relationships/builds",
             body={"data": [{"type": "builds", "id": build_id}]})

    # Add every App Store Connect user of the team as an internal tester.
    try:
        users = call("GET", "/v1/users", {"limit": 200}).get("data", [])
    except ApiError as e:
        log(f"ユーザー一覧を取得できませんでした（{e.status}）。テスターは App Store Connect で追加してください。")
        return
    for user in users:
        attrs = user["attributes"]
        try:
            call("POST", "/v1/betaTesters", body={"data": {
                "type": "betaTesters",
                "attributes": {"email": attrs["username"], "firstName": attrs.get("firstName", ""), "lastName": attrs.get("lastName", "")},
                "relationships": {"betaGroups": {"data": [{"type": "betaGroups", "id": group["id"]}]}}}})
            log(f"テスターに追加: {attrs['username']}")
        except ApiError as e:
            if e.status == 409:
                log(f"テスター登録済み: {attrs['username']}")
            else:
                log(f"テスターを追加できませんでした（{attrs['username']}、{e.status}）")


REVIEW_ENV = {
    "contactFirstName": "ASC_REVIEW_FIRST_NAME",
    "contactLastName": "ASC_REVIEW_LAST_NAME",
    "contactEmail": "ASC_REVIEW_EMAIL",
    "contactPhone": "ASC_REVIEW_PHONE",
}
REVIEW_NOTES_PATH = "store/review_notes.txt"
EDITABLE_STATES = {"PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED", "METADATA_REJECTED", "INVALID_BINARY"}


def set_review_details(app_id, version=None):
    """Fill in App Review information on the version being prepared. Skips quietly if not configured."""
    attrs = {key: os.environ[env] for key, env in REVIEW_ENV.items() if os.environ.get(env)}
    if len(attrs) < len(REVIEW_ENV):
        log("審査の連絡先（ASC_REVIEW_*）が asc.env に無いので、App Review の情報は入れません")
        return
    if os.path.exists(REVIEW_NOTES_PATH):
        with open(REVIEW_NOTES_PATH, encoding="utf-8") as f:
            notes = f.read().strip()
        if notes:
            attrs["notes"] = notes
    if version is None:
        versions = call("GET", f"/v1/apps/{app_id}/appStoreVersions", {"filter[platform]": "IOS", "limit": 10})["data"]
        version = next((v for v in versions if v["attributes"]["appStoreState"] in EDITABLE_STATES), None)
    if version is None:
        log("編集できる App Store のバージョンが無いので、App Review の情報は入れません")
        return
    detail = call("GET", f"/v1/appStoreVersions/{version['id']}/appStoreReviewDetail").get("data")
    if detail:
        if not detail["attributes"].get("demoAccountName"):
            attrs["demoAccountRequired"] = False
        call("PATCH", f"/v1/appStoreReviewDetails/{detail['id']}", body={"data": {
            "type": "appStoreReviewDetails", "id": detail["id"], "attributes": attrs}})
    else:
        attrs["demoAccountRequired"] = False
        call("POST", "/v1/appStoreReviewDetails", body={"data": {
            "type": "appStoreReviewDetails", "attributes": attrs,
            "relationships": {"appStoreVersion": {"data": {"type": "appStoreVersions", "id": version["id"]}}}}})
    log(f"App Review の情報を入れました（バージョン {version['attributes']['versionString']}"
        + ("、メモあり）" if "notes" in attrs else "、メモなし）"))


def review(bundle_id):
    app = find_app(bundle_id)
    if app is None:
        sys.exit(f"アプリが見つかりません: {bundle_id}")
    set_review_details(app["id"])


def testflight(bundle_id, build_number, whats_new_path):
    app = find_app(bundle_id)
    if app is None:
        sys.exit(f"アプリが見つかりません: {bundle_id}")
    build = wait_for_build(app["id"], build_number)
    if whats_new_path:
        with open(whats_new_path, encoding="utf-8") as f:
            text = split_whats_new(f.read())[0]  # TestFlight testers read the Japanese part
        if text:
            set_whats_new(build["id"], text)
    ensure_internal_group(app["id"], build["id"])
    set_review_details(app["id"])
    log(f"TestFlight で配信できる状態になりました（ビルド {build_number}）")


# --- check-version / submit -------------------------------------------------

# A version in one of these states is approved (or past it); its version number is closed for new builds.
APPROVED_STATES = {
    "PENDING_APPLE_RELEASE", "PENDING_DEVELOPER_RELEASE", "PROCESSING_FOR_APP_STORE", "READY_FOR_SALE",
    "PREORDER_READY_FOR_SALE", "REPLACED_WITH_NEW_VERSION", "DEVELOPER_REMOVED_FROM_SALE", "REMOVED_FROM_SALE",
    "ACCEPTED", "READY_FOR_DISTRIBUTION",
}
# Submitted and waiting for or in review.
IN_REVIEW_STATES = {"WAITING_FOR_REVIEW", "IN_REVIEW"}
# In a review submission that was never sent (an earlier `submit` stopped right before the last step).
# It can no longer be edited, but it can be submitted as it is.
UNSENT_STATES = {"READY_FOR_REVIEW"}


def version_key(text):
    """ "1.10.2" -> (1, 10, 2), so versions compare as numbers."""
    try:
        return tuple(int(part) for part in text.split("."))
    except ValueError:
        sys.exit(f"バージョン番号の形式が読めません: {text}")


def app_versions(app_id):
    return call("GET", f"/v1/apps/{app_id}/appStoreVersions", {"filter[platform]": "IOS", "limit": 50})["data"]


def require_app(bundle_id):
    app = find_app(bundle_id)
    if app is None:
        sys.exit(f"アプリが見つかりません: {bundle_id}")
    return app


def check_version(bundle_id, version_string):
    if not version_string:
        sys.exit("project.yml に MARKETING_VERSION がありません")
    app = require_app(bundle_id)
    approved = [v["attributes"]["versionString"] for v in app_versions(app["id"])
                if v["attributes"]["appStoreState"] in APPROVED_STATES]
    latest = max(approved, key=version_key, default=None)
    if latest and version_key(version_string) <= version_key(latest):
        sys.exit(f"バージョン {version_string} は、審査を通ったバージョン {latest} より上げる必要があります。"
                 " project.yml の MARKETING_VERSION を上げてください。")
    log(f"バージョン {version_string}: OK" + (f"（審査を通った最新は {latest}）" if latest else ""))


class Changes:
    """Sends changes to App Store Connect, or only prints them with --dry-run."""

    def __init__(self, dry_run):
        self.dry_run = dry_run

    def send(self, description, method, path, body):
        if self.dry_run:
            log(f"[dry-run] 実行すると → {description}")
            return None
        result = call(method, path, body=body)
        log(description)
        return result


def find_build(app_id, build_number, dry_run):
    if not dry_run:
        return wait_for_build(app_id, build_number)
    builds = call("GET", "/v1/builds", {"filter[app]": app_id, "filter[version]": build_number, "limit": 1}).get("data", [])
    if not builds:
        sys.exit(f"ビルド {build_number} が App Store Connect にありません。")
    state = builds[0]["attributes"].get("processingState")
    log(f"ビルド {build_number}: {state}")
    return builds[0]


def prepare_store_version(app_id, version_string, changes):
    """The App Store version to submit: the one with this number, else the one being edited (renamed), else a new one."""
    versions = app_versions(app_id)
    same = next((v for v in versions if v["attributes"]["versionString"] == version_string), None)
    if same:
        state = same["attributes"]["appStoreState"]
        if state in IN_REVIEW_STATES:
            log(f"バージョン {version_string} はもう審査に出ています（{state}）。")
            sys.exit(0)
        if state not in EDITABLE_STATES:
            sys.exit(f"バージョン {version_string} は編集できない状態です（{state}）。project.yml のバージョンを上げてください。")
        log(f"編集中のバージョン {version_string} を使います（{state}）")
        if same["attributes"].get("releaseType") != "AFTER_APPROVAL":
            changes.send("審査を通ったら自動で公開する設定にしました", "PATCH", f"/v1/appStoreVersions/{same['id']}",
                         {"data": {"type": "appStoreVersions", "id": same["id"],
                                   "attributes": {"releaseType": "AFTER_APPROVAL"}}})
        return same

    editing = next((v for v in versions if v["attributes"]["appStoreState"] in EDITABLE_STATES), None)
    if editing:
        old = editing["attributes"]["versionString"]
        changes.send(f"編集中のバージョン {old} を {version_string} に変えました", "PATCH",
                     f"/v1/appStoreVersions/{editing['id']}",
                     {"data": {"type": "appStoreVersions", "id": editing["id"],
                               "attributes": {"versionString": version_string, "releaseType": "AFTER_APPROVAL"}}})
        return editing

    created = changes.send(f"App Store のバージョン {version_string} を作りました", "POST", "/v1/appStoreVersions",
                           {"data": {"type": "appStoreVersions",
                                     "attributes": {"platform": "IOS", "versionString": version_string,
                                                    "releaseType": "AFTER_APPROVAL"},
                                     "relationships": {"app": {"data": {"type": "apps", "id": app_id}}}}})
    return created["data"] if created else None


EN_WHATS_NEW_HEADING = "## What's New (English)"


def split_whats_new(text):
    """(Japanese, English or None): the English part is the section under EN_WHATS_NEW_HEADING."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == EN_WHATS_NEW_HEADING:
            en = []
            for nxt in lines[i + 1:]:
                if nxt.startswith("#"):
                    break
                en.append(nxt)
            return "\n".join(lines[:i]).strip(), "\n".join(en).strip() or None
    return text.strip(), None


def set_store_whats_new(version, text, changes):
    """"What's New" on every language of the version: Japanese text for ja, the English section
    (if the file has one) for the others."""
    ja_text, en_text = split_whats_new(text)
    if version is None:
        log("[dry-run] 「このバージョンの新機能」を入れます" + ("（英語の欄あり）" if en_text else ""))
        return
    localizations = call("GET", f"/v1/appStoreVersions/{version['id']}/appStoreVersionLocalizations").get("data", [])
    if not localizations:
        sys.exit("このバージョンに言語の情報がありません。App Store Connect で説明文などを入れてください。")
    for loc in localizations:
        locale = loc["attributes"]["locale"]
        body = ja_text if locale.startswith("ja") or not en_text else en_text
        changes.send(f"「このバージョンの新機能」を入れました（{locale}）", "PATCH",
                     f"/v1/appStoreVersionLocalizations/{loc['id']}",
                     {"data": {"type": "appStoreVersionLocalizations", "id": loc["id"],
                               "attributes": {"whatsNew": body}}})


APP_INFO_FIELDS = ("name", "subtitle", "privacyPolicyUrl")
VERSION_FIELDS = ("description", "keywords", "promotionalText", "supportUrl", "marketingUrl")
LISTING_LIMITS = {"name": 30, "subtitle": 30, "promotionalText": 170, "keywords": 100, "description": 4000}


def read_listing(path):
    with open(path, encoding="utf-8") as f:
        spec = json.load(f)
    if not spec.get("locale"):
        sys.exit(f"{path}: \"locale\"（例: en-US）が必要です")
    for key, limit in LISTING_LIMITS.items():
        if len(spec.get(key) or "") > limit:
            sys.exit(f"{path}: {key} が {len(spec[key])} 文字です（{limit} 文字まで）")
    return spec


def editable_app_info(app_id):
    infos = call("GET", f"/v1/apps/{app_id}/appInfos").get("data", [])
    for info in infos:
        attrs = info["attributes"]
        if (attrs.get("state") or attrs.get("appStoreState")) in EDITABLE_STATES:
            return info
    states = ", ".join(str(i["attributes"].get("state")) for i in infos)
    sys.exit(f"編集できる App 情報がありません（{states}）。審査中のバージョンがあれば、終わってから実行してください。")


def upsert_localization(kind, parent_type, parent_id, locale, want, changes):
    """Create or update one localization (kind = appInfoLocalizations / appStoreVersionLocalizations)."""
    current = call("GET", f"/v1/{parent_type}/{parent_id}/{kind}").get("data", [])
    loc = next((l for l in current if l["attributes"]["locale"] == locale), None)
    if loc:
        diff = {k: v for k, v in want.items() if loc["attributes"].get(k) != v}
        if not diff:
            log(f"{kind}（{locale}）: 変更なし")
            return
        changes.send(f"{kind}（{locale}）を更新しました: {', '.join(sorted(diff))}", "PATCH",
                     f"/v1/{kind}/{loc['id']}", {"data": {"type": kind, "id": loc["id"], "attributes": diff}})
        return
    relationship = "appInfo" if parent_type == "appInfos" else "appStoreVersion"
    changes.send(f"{kind}（{locale}）を作りました: {', '.join(sorted(want))}", "POST", f"/v1/{kind}",
                 {"data": {"type": kind, "attributes": dict(want, locale=locale),
                           "relationships": {relationship: {"data": {"type": parent_type, "id": parent_id}}}}})


def listing(bundle_id, version_string, path, dry_run):
    spec = read_listing(path)
    locale = spec["locale"]
    app = require_app(bundle_id)
    changes = Changes(dry_run)
    for key in APP_INFO_FIELDS + VERSION_FIELDS:
        if spec.get(key):
            text = spec[key].replace("\n", " ")
            log(f"  {key}（{len(spec[key])} 文字）: {text[:60]}" + ("…" if len(text) > 60 else ""))

    # The app info becomes editable only once there is a version being prepared, so do the version first.
    version = prepare_store_version(app["id"], version_string, changes)
    if version is None:
        log(f"[dry-run] 実行すると → バージョン {version_string} の {locale} に名前・説明文などを入れます")
    else:
        info = editable_app_info(app["id"])
        upsert_localization("appInfoLocalizations", "appInfos", info["id"], locale,
                            {k: spec[k] for k in APP_INFO_FIELDS if spec.get(k)}, changes)
        upsert_localization("appStoreVersionLocalizations", "appStoreVersions", version["id"], locale,
                            {k: spec[k] for k in VERSION_FIELDS if spec.get(k)}, changes)
    log("[dry-run] 何も変えていません。" if dry_run else
        f"{locale} のストアページを入れました。スクリーンショットは screenshots コマンドで入れてください。")


# --- screenshots ------------------------------------------------------------
# Uses the App Asset Library (App Store Connect API 4.5+): upload an image once, then place it on each language.
# The older appScreenshotSets / appScreenshots resources are deprecated.

SCREENSHOT_EXTENSIONS = (".png", ".jpg", ".jpeg")
SCREENSHOTS_PER_GROUP = 10                               # Apple's limit per language and device size
ASSET_UPLOADING = {"AWAITING_UPLOAD", "UPLOAD_COMPLETE"}  # not processed yet
ASSET_UNUSABLE = {"AWAITING_UPLOAD", "FAILED", "ARCHIVED"}
ASSET_TIMEOUT = 10 * 60


def image_info(path):
    """(width, height, has_alpha) of a PNG or JPEG, read from the file itself."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        return width, height, data[25] in (4, 6) or b"tRNS" in data[:data.find(b"IDAT")]
    if data[:2] == b"\xff\xd8":
        pos = 2
        while pos + 9 < len(data) and data[pos] == 0xFF:
            marker = data[pos + 1]
            if marker == 0xFF:  # padding
                pos += 1
                continue
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                return int.from_bytes(data[pos + 7:pos + 9], "big"), int.from_bytes(data[pos + 5:pos + 7], "big"), False
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    sys.exit(f"{path}: PNG か JPEG として読めません")


def screenshot_groups():
    """[(placement group, width, height)] accepted for screenshots, from Apple's reference data."""
    ref = call("GET", "/v1/appAssetLibraryRefData",
               {"fields[appAssetLibraryRefData]": "imageSpecs,placementTypes"})["data"][0]["attributes"]
    specs = {s["specId"]: s["dimensions"] for s in ref["imageSpecs"]}
    return [(m["placementGroupId"], specs[i]["minWidth"], specs[i]["minHeight"])
            for t in ref["placementTypes"] if t["placementTypeId"] == "APP_SCREENSHOT"
            for m in t["specMappings"] for i in m["specs"] if i in specs]


def read_screenshots(directory):
    """{locale: {placement group: [(path, reference name)]}}, checked before anything is changed."""
    if not os.path.isdir(directory):
        sys.exit(f"スクリーンショットのフォルダがありません: {directory}")
    accepted = screenshot_groups()
    plan, errors = {}, []
    for locale in sorted(os.listdir(directory)):
        root = os.path.join(directory, locale)
        if locale.startswith(".") or not os.path.isdir(root):
            continue
        for folder, subfolders, names in os.walk(root):
            subfolders.sort()
            forced = os.path.relpath(folder, root)  # "." or the name of a placement group
            for name in sorted(names):
                if name.startswith(".") or not name.lower().endswith(SCREENSHOT_EXTENSIONS):
                    continue
                path = os.path.join(folder, name)
                width, height, alpha = image_info(path)
                groups = sorted({g for g, w, h in accepted if (w, h) == (width, height)})
                if forced != ".":
                    if forced not in {g for g, _, _ in accepted}:
                        errors.append(f"{path}: フォルダ名 {forced} は端末の枠の名前ではありません")
                        continue
                    groups = [g for g in groups if g == forced]
                if alpha:
                    errors.append(f"{path}: 透過（アルファチャンネル）つきの画像は使えません")
                if not groups:
                    errors.append(f"{path}: {width}x{height} は受け付けられないサイズです")
                elif len(groups) > 1:
                    errors.append(f"{path}: {width}x{height} は複数の枠に合います。{locale}/<枠の名前>/ に入れてください"
                                  f"（{', '.join(groups)}）")
                else:
                    with open(path, "rb") as f:
                        digest = hashlib.sha256(f.read()).hexdigest()[:16]
                    files = plan.setdefault(locale, {}).setdefault(groups[0], [])
                    if f"screenshot-{digest}" in [reference for _, reference in files]:
                        errors.append(f"{path}: 同じ画像が 2 枚あります")
                    files.append((path, f"screenshot-{digest}"))
    for locale, groups in plan.items():
        for group, files in groups.items():
            if len(files) > SCREENSHOTS_PER_GROUP:
                errors.append(f"{locale} / {group}: {len(files)} 枚あります（{SCREENSHOTS_PER_GROUP} 枚まで）")
    if errors:
        sys.exit("スクリーンショットに問題があります。何も変えていません。\n  " + "\n  ".join(errors))
    if not plan:
        sys.exit(f"{directory} にスクリーンショットがありません（{directory}/ja/01.png のように置いてください）")
    return plan


def upload_part(operation, data):
    """Send one part to Apple's storage. The URL is already signed, so the API token must not be sent."""
    part = data[operation["offset"]:operation["offset"] + operation["length"]]
    headers = {h["name"]: h["value"] for h in operation.get("requestHeaders") or []}
    for wait in RETRY_WAITS + (None,):
        req = urllib.request.Request(operation["url"], data=part, method=operation["method"], headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT * 5):
                return
        except urllib.error.HTTPError as e:
            if wait is None or (e.code != 429 and e.code < 500):
                raise ApiError(e.code, e.read().decode(errors="replace")) from None
        except (TimeoutError, urllib.error.URLError, ConnectionError):
            if wait is None:
                raise
        time.sleep(wait)


def ensure_images(app_id, files):
    """{reference name: library image ID}. Uploads only the images that the library doesn't have yet."""
    library = call("GET", f"/v1/apps/{app_id}/assetLibrary")["data"]["id"]
    ids, waiting = {}, {}
    for path, reference in files:
        if reference in ids:
            continue
        found = call("GET", f"/v1/appAssetLibraries/{library}/images", {"filter[referenceName]": reference})["data"]
        usable = next((i for i in found if i["attributes"].get("referenceName") == reference
                       and i["attributes"]["state"] not in ASSET_UNUSABLE), None)
        if usable:
            ids[reference] = usable["id"]
            waiting[usable["id"]] = path
            continue
        with open(path, "rb") as f:
            data = f.read()
        image = call("POST", "/v1/appAssetLibraryImages", body={"data": {
            "type": "appAssetLibraryImages",
            "attributes": {"fileName": os.path.basename(path), "fileSize": len(data),
                           "category": "APP_SCREENSHOTS_AND_PREVIEWS", "referenceName": reference},
            "relationships": {"assetLibrary": {"data": {"type": "appAssetLibraries", "id": library}}}}})["data"]
        for operation in image["attributes"]["uploadOperations"]:
            upload_part(operation, data)
        call("PATCH", f"/v1/appAssetLibraryImages/{image['id']}", body={"data": {
            "type": "appAssetLibraryImages", "id": image["id"], "attributes": {"uploaded": True}}})
        log(f"アップロードしました: {path}")
        ids[reference] = image["id"]
        waiting[image["id"]] = path

    deadline = time.time() + ASSET_TIMEOUT
    while waiting:
        for image_id, path in list(waiting.items()):
            attrs = call("GET", f"/v1/appAssetLibraryImages/{image_id}")["data"]["attributes"]
            if attrs["state"] == "FAILED":
                sys.exit(f"{path}: App Store Connect が画像を受け付けませんでした（{attrs.get('stateDetails')}）")
            if attrs["state"] not in ASSET_UPLOADING:
                del waiting[image_id]
        if waiting:
            if time.time() > deadline:
                sys.exit("画像の処理が終わりません。しばらくしてから もう一度実行してください（続きから再開します）。")
            time.sleep(5)
    return ids


def current_screenshots(localization_id):
    """{placement group: [(placement ID, reference name)]} in display order."""
    res = call("GET", f"/v1/appStoreVersionLocalizations/{localization_id}/placements", {
        "filter[placementType]": "APP_SCREENSHOT", "sort": "placementGroupPosition", "include": "image", "limit": 200})
    names = {i["id"]: i["attributes"].get("referenceName") for i in res.get("included", [])}
    current = {}
    for p in res["data"]:
        image = ((p.get("relationships", {}).get("image") or {}).get("data") or {}).get("id")
        current.setdefault(p["attributes"]["placementGroup"], []).append((p["id"], names.get(image)))
    return current


def place_screenshots(localization_id, group, current, files, ids):
    """Make one device size of one language show exactly these files, in this order."""
    target = {"appStoreVersionLocalization": {"data": {"type": "appStoreVersionLocalizations", "id": localization_id}}}
    wanted = [reference for _, reference in files]
    placed = {}
    for placement_id, reference in current:
        if reference in wanted and reference not in placed:
            placed[reference] = placement_id
        else:  # only leaves the page; the image stays in the library
            call("DELETE", f"/v1/appAssetLibraryPlacements/{placement_id}")
    for reference in wanted:
        if reference not in placed:
            placed[reference] = call("POST", "/v1/appAssetLibraryPlacements", body={"data": {
                "type": "appAssetLibraryPlacements",
                "attributes": {"placementType": "APP_SCREENSHOT", "placementGroup": group},
                "relationships": dict(target, image={
                    "data": {"type": "appAssetLibraryImages", "id": ids[reference]}})}})["data"]["id"]
    call("POST", "/v1/appAssetLibraryPlacementOrderingRequests", body={"data": {
        "type": "appAssetLibraryPlacementOrderingRequests", "attributes": {"placementGroup": group},
        "relationships": dict(target, orderedPlacements={
            "data": [{"type": "appAssetLibraryPlacements", "id": placed[r]} for r in wanted]})}})


def screenshots(bundle_id, version_string, directory, dry_run):
    app = require_app(bundle_id)
    plan = read_screenshots(directory)
    version = prepare_store_version(app["id"], version_string, Changes(dry_run))
    localizations = {}
    if version is not None:
        localizations = {l["attributes"]["locale"]: l["id"] for l in call(
            "GET", f"/v1/appStoreVersions/{version['id']}/appStoreVersionLocalizations", {"limit": 200})["data"]}
        missing = [locale for locale in plan if locale not in localizations]
        if missing:
            sys.exit(f"ストアページに無い言語です: {', '.join(missing)}。先に listing で作るか、フォルダ名を直してください"
                     f"（今ある言語: {', '.join(sorted(localizations))}）")

    todo = []
    for locale, groups in plan.items():
        current = current_screenshots(localizations[locale]) if version is not None else {}
        for group, files in groups.items():
            now = current.get(group, [])
            if [reference for _, reference in now] == [reference for _, reference in files]:
                log(f"スクリーンショット {locale} / {group}: 変更なし（{len(files)} 枚）")
            elif dry_run:
                log(f"[dry-run] 実行すると → {locale} / {group} の {len(now)} 枚を、次の {len(files)} 枚に入れ替えます: "
                    + ", ".join(os.path.basename(path) for path, _ in files))
            else:
                todo.append((locale, group, now, files))
    if dry_run:
        log("[dry-run] 何も変えていません。")
        return
    # Upload everything first, so a failed upload never leaves the page without screenshots.
    ids = ensure_images(app["id"], [f for _, _, _, files in todo for f in files]) if todo else {}
    for locale, group, now, files in todo:
        place_screenshots(localizations[locale], group, now, files, ids)
        log(f"スクリーンショット {locale} / {group}: {len(files)} 枚を入れました")


def submit_for_review(app_id, version, changes):
    """Puts the version in a review submission (reusing an open one) and submits it."""
    open_ones = call("GET", "/v1/reviewSubmissions", {
        "filter[app]": app_id, "filter[platform]": "IOS", "filter[state]": "READY_FOR_REVIEW", "limit": 5}).get("data", [])
    if open_ones:
        submission = open_ones[0]
        log("作りかけの審査提出を使います")
    else:
        created = changes.send("審査提出を作りました", "POST", "/v1/reviewSubmissions",
                               {"data": {"type": "reviewSubmissions", "attributes": {"platform": "IOS"},
                                         "relationships": {"app": {"data": {"type": "apps", "id": app_id}}}}})
        submission = created["data"] if created else None

    included = False
    if submission is not None and version is not None:
        items = call("GET", f"/v1/reviewSubmissions/{submission['id']}/items", {"include": "appStoreVersion"}).get("data", [])
        included = any(((i.get("relationships", {}).get("appStoreVersion", {}) or {}).get("data") or {}).get("id")
                       == version["id"] for i in items)
    if not included:
        changes.send("バージョンを審査提出に入れました", "POST", "/v1/reviewSubmissionItems",
                     {"data": {"type": "reviewSubmissionItems", "relationships": {
                         "reviewSubmission": {"data": {"type": "reviewSubmissions",
                                                       "id": submission["id"] if submission else "new"}},
                         "appStoreVersion": {"data": {"type": "appStoreVersions",
                                                      "id": version["id"] if version else "new"}}}}})
    changes.send("審査に提出しました", "PATCH", f"/v1/reviewSubmissions/{submission['id'] if submission else 'new'}",
                 {"data": {"type": "reviewSubmissions", "id": submission["id"] if submission else "new",
                           "attributes": {"submitted": True}}})


def submit(bundle_id, build_number, version_string, whats_new_path, dry_run):
    with open(whats_new_path, encoding="utf-8") as f:
        whats_new = f.read().strip()
    if not whats_new:
        sys.exit(f"{whats_new_path} が空です。「このバージョンの新機能」に入れる文章が必要です。")
    check_version(bundle_id, version_string)
    app = require_app(bundle_id)
    changes = Changes(dry_run)

    build = find_build(app["id"], build_number, dry_run)
    same = next((v for v in app_versions(app["id"]) if v["attributes"]["versionString"] == version_string), None)
    if same and same["attributes"]["appStoreState"] in UNSENT_STATES:
        # An earlier run stopped before sending: finish it, as long as it has the same build
        attached = call("GET", f"/v1/appStoreVersions/{same['id']}/build").get("data") or {}
        if attached.get("id") != build["id"]:
            sys.exit(f"バージョン {version_string} は 別のビルド（{(attached.get('attributes') or {}).get('version')}）で"
                     " 審査提出が作りかけです。App Store Connect の画面で その提出を取り消してから やり直してください。")
        log(f"バージョン {version_string} は 前回 提出の直前で止まっていました。そのまま審査に出します")
        submit_for_review(app["id"], same, changes)
        log("[dry-run] 何も変えていません。" if dry_run else
            f"バージョン {version_string}（ビルド {build_number}）を審査に出しました。審査を通ると自動で公開されます。")
        return
    version = prepare_store_version(app["id"], version_string, changes)
    if version is not None and not dry_run:
        # Read it again: renaming or creating may have changed what the API returns.
        version = call("GET", f"/v1/appStoreVersions/{version['id']}")["data"]

    target = version["id"] if version else "new"
    changes.send(f"ビルド {build_number} をバージョン {version_string} に紐づけました", "PATCH",
                 f"/v1/appStoreVersions/{target}/relationships/build",
                 {"data": {"type": "builds", "id": build["id"]}})
    set_store_whats_new(version, whats_new, changes)
    if dry_run:
        log("[dry-run] App Review の連絡先と審査メモを入れます")
    else:
        set_review_details(app["id"], version)
    submit_for_review(app["id"], version, changes)
    if dry_run:
        log(f"[dry-run] ここまでの内容で、バージョン {version_string}（ビルド {build_number}）を審査に出します。何も変えていません。")
    else:
        log(f"バージョン {version_string}（ビルド {build_number}）を審査に出しました。審査を通ると自動で公開されます。")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("config")
    sub.add_parser("team-id")
    p = sub.add_parser("prepare")
    p.add_argument("--bundle-id", required=True)
    p.add_argument("--name", required=True)
    t = sub.add_parser("testflight")
    t.add_argument("--bundle-id", required=True)
    t.add_argument("--build-number", required=True)
    t.add_argument("--whats-new")
    r = sub.add_parser("review")
    r.add_argument("--bundle-id", required=True)
    c = sub.add_parser("check-version")
    c.add_argument("--bundle-id", required=True)
    c.add_argument("--version", required=True)
    lst = sub.add_parser("listing")
    lst.add_argument("--bundle-id", required=True)
    lst.add_argument("--version", required=True)
    lst.add_argument("--file", required=True)
    lst.add_argument("--dry-run", action="store_true")
    sh = sub.add_parser("screenshots")
    sh.add_argument("--bundle-id", required=True)
    sh.add_argument("--version", required=True)
    sh.add_argument("--dir", required=True)
    sh.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("submit")
    s.add_argument("--bundle-id", required=True)
    s.add_argument("--build-number", required=True)
    s.add_argument("--version", required=True)
    s.add_argument("--whats-new", required=True)
    s.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.command == "config":
        for key, value in project_config().items():
            print(f"{key}={shlex.quote(value)}")
        return

    for name in ("ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_KEY_PATH"):
        if not os.environ.get(name):
            sys.exit(f"{name} が設定されていません")

    try:
        if args.command == "team-id":
            print(team_id())
        elif args.command == "prepare":
            prepare(args.bundle_id, args.name)
        elif args.command == "testflight":
            testflight(args.bundle_id, args.build_number, args.whats_new)
        elif args.command == "review":
            review(args.bundle_id)
        elif args.command == "check-version":
            check_version(args.bundle_id, args.version)
        elif args.command == "listing":
            listing(args.bundle_id, args.version, args.file, args.dry_run)
        elif args.command == "screenshots":
            screenshots(args.bundle_id, args.version, args.dir, args.dry_run)
        elif args.command == "submit":
            submit(args.bundle_id, args.build_number, args.version, args.whats_new, args.dry_run)
    except ApiError as e:
        sys.exit(f"App Store Connect API エラー: {e}")


if __name__ == "__main__":
    main()
