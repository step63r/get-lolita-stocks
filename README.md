# stock-watcher

販売サイトを5分＋0〜60秒ごとにポーリングし、在庫切れ以外になった商品を LINE Messaging API で通知する個人用システム。通知は bot の友だち全員へのブロードキャストで送る（宛先のユーザーIDは不要）。AWS 構成は CDK (Python) で管理する。

## 構成

```
EventBridge Scheduler rate(5 min)
  → Lambda (Python 3.13, VPC外)  … 0〜60秒待機 → ページ/在庫画像を取得 → 判定
      → DynamoDB（品目ごとの状態・月間送信数）
      → LINE broadcast（トークンは SSM Parameter Store SecureString）
  → CloudWatch Logs(30日) / EMF メトリクス → Alarm → SNS(メール)
```

| パス | 内容 |
|---|---|
| `config/targets.toml` | ポーリング対象と判定条件（ここを編集してデプロイ） |
| `src/stock_watcher/` | Lambda 本体。`extractors/` にサイトごとの抽出・判定ロジック |
| `infra/` | CDK アプリ |
| `tests/` | pytest（実ページを保存した fixture を使用） |

### 誤報・連続通知の抑止

- **連続確認**: 同じ「在庫切れ以外」の状態を `confirm_count` 回（既定2回、約10分）続けて観測したときだけ確定する
- **エッジトリガ**: 確定状態が SOLD_OUT → 在庫切れ以外 に変わったときだけ通知する。再通知は SOLD_OUT に戻ったことが確定した後
- **クールダウン**: 同じ品目には `cooldown_hours`（既定6時間）以内に再通知しない
- **1実行1通**: その回に検知した品目はまとめて1通で送る
- **月間上限**: ブロードキャストは「1回の送信 × 友だちの人数」の通数を消費するため、送信回数の上限を `monthly_cap ÷ subscribers`（既定 150÷1、JSTの暦月）とする。上限に達したら LINE には送らず SNS メールに切り替え、8割に達した時点でもメールで知らせる。友だちの人数が変わったら `config/targets.toml` の `subscribers` を直してデプロイする（自前のカウンタなので厳密な値ではない）
- **取得失敗は無視**: 404・タイムアウト・抽出0件は状態を変えず、通知もしない（メトリクス `FetchErrors` にだけ記録する）

### 在庫判定（marymagdalene.jp）

一覧HTMLには在庫状況が書かれておらず、色ごとの固定URLの画像 `http://www.shopmaker.jp/zaiko_img/jb035235/<品番>-<色>.gif` の中身がサーバ側で差し替わる方式になっている。そこで画像の SHA-256 を `soldout_hashes` / `available_hashes` と照合する。どちらにも一致しない画像は `UNKNOWN`（在庫切れ以外）として通知される。通知文には「未登録の在庫画像」と画像URLが付くので、画像を確認したらハッシュを `available_hashes` に登録すること。

在庫ありのときの表示は未確認なので、画像そのものが価格ラベルやボタンなど別の要素に置き換わる場合にも備えている。品目は在庫画像の有無ではなく色の行（`td.ilcolor2` / `td.ilorder2`）で見つける。在庫画像のない行は「在庫画像がなく表示が変化」という `UNKNOWN` として通知し、その行に表示されていた文字を通知文に添える。品目キーは注文リンクの `number=` を優先して使うため、表示が変わっても同じ品目として追跡できる。行そのものがページから消えた場合は、掲載終了と区別できないので通知しない。

```powershell
# 画像のハッシュを調べる（PowerShell 7）
$u = "http://www.shopmaker.jp/zaiko_img/jb035235/062-0601-1.gif"
(Get-FileHash -Algorithm SHA256 -InputStream ([IO.MemoryStream]::new((Invoke-WebRequest $u).Content))).Hash.ToLower()
```

> サイト側に「在庫切れでもカートボタンが表示される／在庫状況が正しく反映されない場合がある」という告知がある。画像による判定も実態とずれる可能性がある。

## 前提

- Python 3.13、Node.js 22
- AWS CDK CLI **2.1149.0 以上**（`aws-cdk-lib` 2.278 の出力を読むために必要）
  ```powershell
  npm install -g aws-cdk@latest
  ```
- デプロイ先は `ap-northeast-1` 固定（変える場合は `-c region=...`）

## セットアップ

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt
pytest
```

ローカルで実サイトに対して判定だけを確認する（LINE・AWS には一切アクセスしない）:

```powershell
$env:PYTHONPATH = "src"; python -m stock_watcher.local_run --dry-run
# 連続確認の挙動を見る場合
$env:PYTHONPATH = "src"; python -m stock_watcher.local_run --dry-run --runs 3 --interval 10
```

## LINE の設定

1. LINE Official Account Manager で公式アカウントを作り、Messaging API を有効にする（2024年9月以降、LINE Developers コンソールからはチャネルを直接作れない）。その後 LINE Developers コンソールで作られたチャネルを開き、［Messaging API設定］タブで **チャネルアクセストークン（長期）** を発行する
2. 通知を受け取る人に bot を友だち追加してもらう。友だち全員に届くので、bot の ID や QR コードは通知を受け取る人以外に教えない
3. LINE Official Account Manager で「応答メッセージ」をオフにする（友だちが誤って発言したときの自動返信を止めるため）
4. チャネルアクセストークンを SSM Parameter Store に SecureString として登録する（値はリポジトリに置かない）

```powershell
aws ssm put-parameter --region ap-northeast-1 --type SecureString --name /stock-watcher/line/channel-access-token --value "<チャネルアクセストークン>"
```

## デプロイ

```powershell
.\.venv\Scripts\Activate.ps1
cdk bootstrap aws://<アカウントID>/ap-northeast-1   # 初回のみ
cdk diff -c alertEmail=<アラート通知先メールアドレス>
cdk deploy -c alertEmail=<アラート通知先メールアドレス>
```

- 送信を止めて試運転したい場合は `-c dryRun=true` を付ける（判定はするが LINE には送らない）
- デプロイ後に SNS から届く確認メールの「Confirm subscription」を押す
- CDK の出力先は `cdk.out` ではなく `build/cdk.out` にしている（`cdk.json` の `output`）。VS Code の拡張機能が起動する `cdk lsp` が `cdk.out` 配下のディレクトリを開いたままにするため、バンドル後のリネームが `EPERM: operation not permitted, rename ...-building` で失敗するのを避けるため

### 動作確認

```powershell
$fn = aws cloudformation describe-stacks --region ap-northeast-1 --stack-name StockWatcher --query "Stacks[0].Outputs[?OutputKey=='FunctionName'].OutputValue" --output text
# LINE へのテスト送信（月間カウンタを1消費する）
aws lambda invoke --region ap-northeast-1 --function-name $fn --cli-binary-format raw-in-base64-out --payload '{"test_notification": true}' out.json; Get-Content out.json
# ジッタなしで1回ポーリング
aws lambda invoke --region ap-northeast-1 --function-name $fn --cli-binary-format raw-in-base64-out --payload '{"skip_jitter": true}' out.json; Get-Content out.json
```

## 監視対象の追加

`config/targets.toml` に `[[targets]]` を追加して `cdk deploy` する。HTML の要素やテキストだけで判定できるサイトは汎用の `css_selector` extractor を使う（オプションは [css_selector.py](src/stock_watcher/extractors/css_selector.py) 冒頭を参照）。

```toml
[[targets]]
id = "example-dress"
url = "https://example.com/dress/"
extractor = "css_selector"
[targets.options]
item_selector = "li.product"
key_attr = "data-sku"
name_selector = ".name"
link_selector = "a"
soldout_selector = ".soldout"
```

独自の判定が必要な場合は `src/stock_watcher/extractors/` にモジュールを追加し、`validate(target)` と `extract(target, page, ctx)` を実装して `EXTRACTORS` に登録する。

## アラーム（SNS メール）

| アラーム | 条件 |
|---|---|
| PollerErrors | Lambda が3回連続でエラー終了（LINE 送信失敗を含む） |
| FetchErrors | 30分間、毎回の実行で取得・抽出エラーがあった |
| PollerStalled | 30分間 Lambda が起動していない |

## 費用の目安（概算・未検証）

Lambda（月約8,640回、ジッタ待ち込みで平均約35秒 × 256MB ≒ 7.7万GB秒）と Scheduler は無料枠内に収まる見込み。DynamoDB オンデマンドは状態が変わったときだけ書き込むので数円程度、CloudWatch アラーム3個で約$0.3、EMF カスタムメトリクス2個で約$0.6。NAT Gateway・VPC は使わない。

## 運用メモ

- DynamoDB テーブルは `RETAIN`（スタックを削除しても残る）。通知済みの状態や月間送信数を失って誤通知・上限超過が起きるのを防ぐため
- ページから消えた品目の状態レコードは残り続ける（件数が少ないため削除処理は入れていない）
