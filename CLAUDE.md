# baseball_dashboard

## リポジトリの目的

MLBの選手について、**マイナーリーグを含めた詳細なデータ**を確認できるダッシュボードとデータサイトを作るためのリポジトリ。

- **主な利用者：** 開発者本人（自分用の分析ツール）。見た目より、情報の密度と表示の速さを優先する。
- **目玉の体験：** 選手1人について、ルーキーリーグからMLBまでの「軌跡」（年度×階層ごとの成績推移、リーグ平均との比較、昇格や移籍のイベント）を一望できること。
- **対象：** 直近10年程度（2016年〜）に在籍した打者と投手の両方。

## 現在のフェーズ

Streamlitで試作（MVP）を作っている段階。

- 「選手検索」と「選手詳細（軌跡）」の2画面はできている。ほかに、マイナー球団の傘下関係を確認する「傘下組織」ページ（ユーザーの知見用）がある。選手比較とランキングは後回し。
- DB に入っているのは **2021〜2026年**。2020年以前も取得できるようにコードは対応済みで、取得はこれから（issue #5）。
- Statcast 系の指標は MLB だけ、MLB Stats API から取り込んでいる。空振り率は全階層にある（issue #9）。
- 試作の成功基準：任意の選手の軌跡が数秒で表示されること。

設計の詳細（決定事項、画面設計、使う指標、テーブル案、リスク）は [docs/idea.html](docs/idea.html)、対応済みの内容と確認済みの API 仕様は [docs/todo.md](docs/todo.md) にまとめてある。

**残っている課題とやりたいことは GitHub の issue で管理する**（`gh issue list`）。新しく見つかった課題や、ユーザーがやりたいと言ったことは issue に立てる（リポジトリは公開なので、個人的な情報は書かない）。ラベルは `data`（データの取得・集計）、`ui`（画面・指標）、`decision`（方針を決めるもの）、`infra`（実行環境）。issue に取り組んだときは、コミットメッセージに `#番号` を書き、完了したら閉じる。

## よく使うコマンド

```bash
uv sync                                                  # 依存ライブラリのインストール
uv run python scripts/build_season.py 2024               # 1シーズン分を取得して DuckDB に入れる（約2分）
uv run python scripts/build_season.py 2027 --refresh     # シーズン中の成績を最新にする（手動で、見たいときに実行）
uv run python scripts/check_season.py 2024 --api-check 2 # 取り込んだデータを検証する
uv run python scripts/rebuild_league_avg.py              # リーグ平均と指標ビューだけを作り直す（計算方法を変えたとき）
uv run streamlit run app/streamlit_app.py                # アプリを起動する
uv run python scripts/fetch_player.py "Jackson Holliday" # 選手1人分の API 応答を確認する（調査用）
```

**`bbdash/` を変更したら、起動中の Streamlit を再起動する。** 起動ファイルが `app/` にあるため `bbdash/` は変更の監視対象外で、再起動しないと古いコードが使われ続ける（新しい関数を呼ぶと `AttributeError` になる）。`app/` 以下の変更はページを読み直せば反映される。`bbdash/` を変更したときは、ユーザーへの報告で再起動が必要なことを伝える。

アプリの起動・停止・再起動は、Skill の `start-app`（[.claude/skills/start-app/SKILL.md](.claude/skills/start-app/SKILL.md)）の手順に従う。アプリは 127.0.0.1 で待ち受け、スマホや外出先の PC からは Tailscale（`tailscale serve`）経由で開く。

年度単位のデータ取得・更新・作り直しは、Skill の `fetch-season`（[.claude/skills/fetch-season/SKILL.md](.claude/skills/fetch-season/SKILL.md)）の手順に従う。実行前に、年度ごとの事前チェックとユーザーの確認が必要。

## コードの構成

| 場所 | 役割 |
|---|---|
| `bbdash/statsapi.py` | MLB Stats API の取得（間隔制御・再試行つき）と整形、移籍記録の分類 |
| `bbdash/career.py` | 昇格・降格の判定、リハビリ出場の印付け |
| `bbdash/db.py` | DuckDB のスキーマ、年度単位の入れ替え、リーグ平均、指標ビュー |
| `bbdash/queries.py` | 画面用のクエリ |
| `scripts/build_season.py` | 1シーズン分の取得バッチ |
| `scripts/check_season.py` | 取り込んだデータの検証 |
| `app/` | Streamlit アプリ（`charts.py` が軌跡グラフ、`views/` が各ページ） |
| `data/` | DuckDB（`baseball.duckdb`）と API 応答のキャッシュ（`raw/`）。Git の管理外 |

## データの扱いの約束事

- **チームは名前ではなく ID でつなぐ。** 球団名は年度によって変わる（例：Bowie Baysox → Chesapeake Baysox）。表示名は `teams` テーブルのその年度の名前を使う。
- **階層は `sport_id` で揃える（`statsapi.canonical_sport_id`）。** 2020年以前には Short-Season A（15、ラベルは `A-`）がある。2019〜2020年の Pioneer League と Appalachian League は 5442 で返るので、16（Rk）に読み替える。メキシカンリーグ（リーグ ID 125）は取り込まない。
- **2020年はマイナーが中止で、成績は MLB（60試合）だけ。** 小サンプルの基準や指標はほかの年と同じに扱う。
- **成績はチーム単位で保存する。** 同じ年・同じ階層の複数球団の合算は、ビュー（`batting_stats` / `pitching_stats`）の `grain = 'level'` の行で計算する。`grain = 'team'` がチーム別の行。
- **リハビリ出場には印を付ける。** 成績の行の `rehab` 列が `'rehab'`（リハビリだけ）か `'mixed'`（通常の出場と混在）。軌跡グラフで降格と見間違えないようにするため。
- **リーグ平均はリーグ単位**（階層単位ではない）で、リハビリ出場も母集団に含める。**打撃の平均は投手（`primary_pos = 'P'`）を除く。** パークファクターの補正はしていない。
- **打撃の総合指標は wRC+。** wOBA の重みはリーグ・年度ごとに BaseRuns から導く（`db.py` の冒頭に計算方法）。リーグ平均や指標の計算を変えたら `scripts/rebuild_league_avg.py` で作り直す（API には問い合わせない）。
- **Statcast 系の指標は MLB だけ使う**（`statcast_season`、`pitch_arsenal`）。API はマイナーにも値を返すが無効（打球速度は MLB の値、xBA は打率より .25 ほど低い）。投手の打球速度もファウルを含むため使わない。空振り率（`plate_discipline`）は全階層で使えるが、2019年のコンプレックスリーグのように計測が不完全なリーグは除いている。
- **新しい移籍記録の種別コード**が出たら、`statsapi.classify_transaction` に分類を足す。所属先が変わるものは `career.ROSTER_EVENTS` にも足す。`check_season.py` の検証で検出できる。

## 主なデータソース

- **MLB Stats API**（`statsapi.mlb.com/api/v1`）：選手情報、年度×階層の成績、移籍・昇格の記録
- **Baseball Savant**：使わない。[MLB の利用規約](https://www.mlb.com/official-information/terms-of-use)が自動スクリプトでの収集を禁じているため、スクリプトで取得しない（issue #9）

### API 利用時の注意

- MLB Stats API の利用規約（[copyright.txt](http://gdx.mlb.com/components/copyright.txt)）では、「個人的・非商用・大量取得でない利用」だけが許可されている。取得したデータを一般公開するサイトは、この範囲を超える可能性が高い。
- APIキーも公表された回数制限もないが、負荷をかけないようにする。リクエストは `bbdash.statsapi.get_json` を通し、1本ずつ、既定で1秒以上の間隔を空けて送る。
- 成績は階層ごとに一括で取る（`statsapi.fetch_sport_team_stats`。1年度あたり、空振り率と Statcast も含めて合計80〜90リクエスト）。チームごとに取ると約500リクエストになる。
- 取得結果は `data/raw/` に保存して使い回し、同じデータを何度も取りに行かない。

## 言語

ユーザーとのやり取りとドキュメントは日本語で書く。
