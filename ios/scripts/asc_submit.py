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

Environment: ASC_KEY_ID, ASC_ISSUER_ID, ASC_KEY_PATH (path to AuthKey_XXXX.p8).
Optional: ASC_REVIEW_FIRST_NAME, ASC_REVIEW_LAST_NAME, ASC_REVIEW_EMAIL, ASC_REVIEW_PHONE (+81 ...).
Requires: pyjwt, cryptography, pyyaml.
"""
import argparse
import base64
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


def call(method, path, params=None, body=None):
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token())
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req) as res:
            raw = res.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, e.read().decode(errors="replace")) from None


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
    return {"PROJECT_NAME": project, "SCHEME": scheme, "APP_TARGET": target, "BUNDLE_ID": bundle_id}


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


def set_review_details(app_id):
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
            text = f.read().strip()
        if text:
            set_whats_new(build["id"], text)
    ensure_internal_group(app["id"], build["id"])
    set_review_details(app["id"])
    log(f"TestFlight で配信できる状態になりました（ビルド {build_number}）")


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
    except ApiError as e:
        sys.exit(f"App Store Connect API エラー: {e}")


if __name__ == "__main__":
    main()
