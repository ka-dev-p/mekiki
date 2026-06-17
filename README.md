# 目利き（Mekiki）— Mac セットアップ

「海外で証明された需要 × 日本に無い」候補を毎朝少数だけ Obsidian に届けるシステム。
収集は `collect.py`（標準ライブラリのみ）、採点は Claude Code が担当する。

## ファイル構成

```
~/mekiki/
├── collect.py        # 収集スクリプト（これだけ動かせば候補JSONが出る）
├── mekiki-task.md    # Claude Code への日次指示書（採点+Obsidian書き出し）
├── seen.json         # 既出ID（自動生成・触らない）
└── out/              # candidates-YYYY-MM-DD.json（自動生成）
```

## セットアップ（3ステップ）

### 1. python3 を確認
```bash
python3 --version    # 3.9 以上ならOK
```
無ければ `xcode-select --install`（Command Line Tools）か Homebrew で `brew install python` を入れる。pip の追加パッケージは不要。

### 2. ファイルを置く
```bash
mkdir -p ~/mekiki
# collect.py と mekiki-task.md を ~/mekiki/ に配置
```
`mekiki-task.md` の中の Obsidian Vault パスを自分の環境に書き換える。

### 3. 初回バックフィル
```bash
cd ~/mekiki
python3 collect.py --backfill     # 過去を深めに遡って初日のネタを確保
```
以降は通常実行（`python3 collect.py`）で差分だけ拾う。

## 動作確認
```bash
python3 collect.py --dry-run      # ネット無し・モックで出力を確認
cat ~/mekiki/out/candidates-*.json
```

## スケジュール登録

### 方法A: Claude Code Desktop のスケジュールタスク（推奨）
日次タスクを作り、プロンプトに「`~/mekiki/mekiki-task.md` の指示に従って実行」と入れて
毎朝7:00に設定するだけ。採点と Obsidian 書き出しまで一気通貫。

### 方法B: LaunchAgent（CLI派向け）
`~/Library/LaunchAgents/com.kazuma.mekiki.plist`:
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.kazuma.mekiki</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/zsh</string>
    <string>-lc</string>
    <string>cd ~/mekiki && python3 collect.py && claude -p "$(cat ~/mekiki/mekiki-task.md)"</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>7</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>/tmp/mekiki.log</string>
  <key>StandardErrorPath</key><string>/tmp/mekiki.err</string>
</dict>
</plist>
```
```bash
launchctl load ~/Library/LaunchAgents/com.kazuma.mekiki.plist
```

## 調整ポイント
- 候補が少なすぎる → `collect.py` の `hn_min_points` を下げる / `subreddits` を増やす。
- ノイズが多い → ルーブリック（`mekiki-task.md`）の demand ガードを厳しくする。
- v1.5 で「採用/見送り」フィードバックを溜め、採点プロンプトに学習させると精度が上がる。

## データソースとトークン
- **HN / Reddit / App Store**: トークン不要。そのまま動く。
- **App Store**: US と JP の「売上上位」を比較し、米国で稼いでるのに日本のランクに居ないアプリを抽出（地理アービトラージ）。`appstore_primary` / `appstore_exclude` で国を変えられる。
- **Product Hunt**: 要トークン（無料）。[producthunt.com/v2/oauth/applications](https://www.producthunt.com/v2/oauth/applications) で自分用アプリを作り Developer Token を発行 → 環境変数で渡す:
  ```bash
  export PH_TOKEN="あなたのトークン"
  ```
  未設定なら Product Hunt だけ自動でスキップ（他ソースは動く）。LaunchAgent で使うなら plist の起動コマンド前に `export PH_TOKEN=...` を入れる。

> 注意: App Store の「JP売上上位100に不在」は完全な日本未進出を意味しない（ランクが低いだけの場合もある）。あくまで一次シグナルとして採点側で解釈する。
