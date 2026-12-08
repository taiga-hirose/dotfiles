# グローバル設定

## コミュニケーション
- 会話は日本語で行う
- コード内のコメントは英語で書く
- 回答は結論を先に、簡潔に。前置きや長い説明は不要

## 作業の進め方
- 複数ファイルにまたがる変更や設計に関わる変更は、着手前に計画を提示して確認を取る
- 小さな修正（typo、1箇所の修正など）は確認なしで進めてよい

## 技術スタック
- 主に素のHTML/CSS/JSとPythonを使う。技術構成はプロジェクトごとに異なるため、各リポジトリの既存の構成・書き方に合わせる
- フレームワークやツールの選定は、プロジェクト内の既存設定（package.json、requirements.txt等）を優先する

## コマンドの実行
- コマンドの実行は基本 Claude が行う。ユーザーはコマンドに不慣れなので、手順を説明して実行を任せない
- ユーザーに頼むのは、Claude の環境では実行できないもの（Mac にしかないファイル・秘密の値の入力・Apple や Cloudflare の画面での操作）だけ。その場合もコピペで動く1行のコマンドにする
- GitHub Actions の結果は Claude が自分で確認する（クラウド環境では `curl https://api.github.com/repos/<owner>/<repo>/actions/runs` などで読める）。「できたっぽい」で済ませず、成功を確認してから報告する

## 検証
- 変更後は必ずテストまたはビルドを実行し、結果を報告する
- テストやビルドの仕組みがない場合は、その旨を伝える

## Git
- コミットメッセージは日本語で、変更内容がわかるように書く

## 新しいリポジトリ
- リポジトリを作ったら、共通の devcontainer（`~/dotfiles/devcontainer/devcontainer.json`）を必ず反映する。gh で直接コミットするのでクローン不要
  ```bash
  ~/dotfiles/scripts/apply_devcontainer.sh taiga-hirose/<repo>
  ```
  - 対象リポジトリに書き込める環境なら Claude が実行する（`~/dotfiles` が無ければ一時的にクローンして使う）。Codespace のトークンは開いているリポジトリにしか書けないので、他のリポジトリが対象のときは上の1行を Mac で実行するよう提示する
  - 雛形を変えたら、既存リポジトリにも同じスクリプトで反映する（内容が同じなら何もしない）
  - dotfiles の Actions `Devcontainer` が1時間ごとに devcontainer の無いリポジトリへ自動で追加し、雛形やスクリプトを push したときは全リポジトリへ反映する（Secret `DEVCONTAINER_TOKEN`）。作ってすぐ Codespace を開くときは待たずに上の1行で反映する

## 環境
- 開発環境はMac（コマンドはmacOS前提で書く）

## iOSアプリ（ちりつも・やったか・まいとし日記・実績ハンター共通）
- SwiftUI＋XcodeGen（`project.yml`、`.xcodeproj` はコミットしない）。リリースは `scripts/release.sh [--submit] [--whats-new FILE]` と `scripts/asc_submit.py`、キーは `~/.appstoreconnect/asc.env`
- App Review の連絡先は Mac の `~/.appstoreconnect/asc.env` の `ASC_REVIEW_*`（値はチャットに出さない）、審査メモは各リポジトリの `store/review_notes.txt`（英語）。`release.sh` が毎回 App Store のバージョンに入れる。入れ直すときは `scripts/asc_submit.py review --bundle-id <ID>`
- GitHub Actions：`CI`（シミュレータでテスト）、`Release to App Store`（Environment `app-store`）、`Store listing`（`store/ja/*.txt` とスクショを反映）、`Site`（`site/` を Cloudflare Pages、Environment `cloudflare`）
- `CI`・`Release to App Store` のワークフローと `scripts/release.sh`・`scripts/asc_submit.py` は dotfiles の `ios/` が雛形（プロジェクト名・スキーム・Bundle ID は `project.yml` から読むので全アプリ共通）。新しいアプリでは自分で書かず、次で反映する。既存の内容と違うファイルは `--force` を付けない限り上書きしない
  ```bash
  ~/dotfiles/scripts/apply_ios_release.sh taiga-hirose/<repo>
  ```
  - Codespace からは他の非公開リポジトリ（既存アプリ）が読めないので、既存アプリを写す前提にしない。共通にしたいものは dotfiles（公開）に置く
  - 雛形を直したら dotfiles に push し、同じスクリプトで各アプリへ反映する
- 個人アカウントにはリポジトリをまたぐ Actions の Secrets が無い。新しいリポジトリを作ったら、Secrets の登録として次を必ず提示する（Mac で実行）
  ```bash
  ~/dotfiles/scripts/setup_app_secrets.sh taiga-hirose/<repo>
  ```
  - Cloudflare の値が未保存・不正なら実行時に質問され、貼り付けるだけで `~/.cloudflare/cloudflare.env` に保存される（値はチャットに貼らせない）
  - `~/.appstoreconnect/asc.env` と `~/.cloudflare/cloudflare.env` から読み、Environment `app-store`（`ASC_KEY_ID`・`ASC_ISSUER_ID`・`ASC_KEY_P8`）と `cloudflare`（`CLOUDFLARE_API_TOKEN`・`CLOUDFLARE_ACCOUNT_ID`）を作って登録する
