---
name: start-app
description: Streamlit アプリの起動・停止・再起動と、Tailscale 経由でスマホや外出先の PC から開けるかの確認までの手順。「アプリを起動して」「アプリを止めて」「アプリを再起動して」「スマホから見たい」と頼まれたとき、または bbdash/ を変更してアプリの再起動が必要になったときに使う。
---

# アプリの起動と停止（start-app）

Streamlit アプリを起動し、ローカルと Tailscale 経由の両方で開けることを確認する手順。

## 前提

- アプリは **127.0.0.1（このPCからの接続だけ）** で待ち受ける。外からは、Tailscale の `tailscale serve` が中継する。
  - `--server.address 0.0.0.0` にはしない。自宅の LAN にも公開されてしまう。
  - Windows のファイアウォールの設定はいらない。
- `tailscale serve --bg 8501` の設定は PC を再起動しても残る。毎回設定し直す必要はない。
- Tailscale の URL（`https://<PC名>.<tailnet名>.ts.net/`）は、リポジトリが公開なので**ファイルに書かない**。毎回 `tailscale serve status` で確かめてユーザーに伝える。
- 開けるのは、同じ Tailscale アカウントでログインしている機器だけ。

## 1. すでに動いていないか確認する

```powershell
try { (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8501/_stcore/health -TimeoutSec 2).Content } catch { 'not running' }
```

- `ok` が返れば起動済み。起動を頼まれたときは、そのことと URL を伝えて終わる。再起動を頼まれたときは、2 の停止をしてから 3 へ進む。
- `not running` なら 3 へ進む。

## 2. 停止

このセッションで起動したものは、バックグラウンドタスクを止める（TaskStop）。
そのあと、ほかのセッションで起動したものや、残ったプロセスも止める。

```powershell
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*streamlit*run*app/streamlit_app.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
```

1 のヘルスチェックで `not running` になったことを確認する。

## 3. 起動

PowerShell ツールで `run_in_background: true` で実行する。

```powershell
$env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')
uv run streamlit run app/streamlit_app.py --server.headless true --server.address 127.0.0.1 --server.port 8501
```

- 1行目は、uv を入れた直後などでツールのシェルの PATH が古いときのため。
- 起動したら、ヘルスチェックを最大30秒繰り返して `ok` になるのを待つ。

```powershell
$ok=$false; for ($i=0; $i -lt 30; $i++) { Start-Sleep 1; try { if ((Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8501/_stcore/health -TimeoutSec 2).Content -eq 'ok') { $ok=$true; break } } catch {} }; "health: $ok"
```

`False` のままなら、バックグラウンドタスクの出力ファイルでエラーを確認する。

## 4. Tailscale の中継を確認する

```powershell
& 'C:\Program Files\Tailscale\tailscale.exe' serve status
```

- `https://....ts.net (tailnet only)` と `proxy http://127.0.0.1:8501` が出れば OK。
- 何も出ないときは `tailscale serve --bg 8501` で設定し直す。
- `Logged out.` や接続エラーが出るときは、ユーザーに Tailscale へのログインを頼む。
- Tailscale が入っていない PC（もう1台の PC など）では、この手順を飛ばし、ローカルの URL だけを伝える。

続けて、Tailscale 経由でも応答するか確かめる（URL は serve status の値）。初回は証明書の発行で数十秒かかることがある。

```powershell
Invoke-WebRequest -UseBasicParsing https://<serve status の URL>/_stcore/health -TimeoutSec 30
```

## 5. 報告

- ローカルの URL（http://localhost:8501）と Tailscale の URL を伝える。
- アプリはこのセッションの裏で動いていること、止めたいときは「アプリを止めて」と言えばよいことを伝える。
- `bbdash/` を変更したあとは再起動が必要なこと（`app/` 以下はページの読み直しで反映される）。
