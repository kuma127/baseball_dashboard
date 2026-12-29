# 対応が必要な点（選手1人分のデータ取得で判明）

調査日: 2026-11-28
調査に使った選手: Jackson Holliday (702616)、Juan Soto (665742)、Jackson Jobe (695549)、Jackson Chourio (694192)
関連コード: [bbdash/statsapi.py](../bbdash/statsapi.py)、[bbdash/career.py](../bbdash/career.py)、[scripts/fetch_player.py](../scripts/fetch_player.py)

## 未対応・残っている課題

残っている課題とやりたいことは、GitHub の issue で管理している（https://github.com/kuma127/baseball_dashboard/issues ）。新しい課題も issue に立てる。このファイルにあった課題は次の issue に移した。

| 元の課題 | issue |
|---|---|
| A. 通常の出場とリハビリ出場が混ざった成績を分ける（1 の残り） | [#6](https://github.com/kuma127/baseball_dashboard/issues/6) |
| B. 移籍記録のイベントをグラフにどう出すか（4 の残り） | [#8](https://github.com/kuma127/baseball_dashboard/issues/8) |
| C. 2020年以前の年度を取得する前の対応 | [#5](https://github.com/kuma127/baseball_dashboard/issues/5)（親）、[#1](https://github.com/kuma127/baseball_dashboard/issues/1) Short-Season A、[#2](https://github.com/kuma127/baseball_dashboard/issues/2) メキシカンリーグ、[#3](https://github.com/kuma127/baseball_dashboard/issues/3) 2020年、[#4](https://github.com/kuma127/baseball_dashboard/issues/4) 投手の打席 |

## 対応済み

### 1. リハビリ出場の成績を区別する → `career.flag_rehab()`

- 成績の行（年度×チーム）に `rehab` 列を付ける。値は `None`（通常）、`"rehab"`（リハビリだけ）、`"mixed"`（両方の可能性あり）。
- **判定方法：**
  - リハビリ：その年度に、そのチームへのリハビリ出場の記録がある。
  - 通常：その年度の4月15日時点の所属先がそのチームか、その年度にそのチームへの所属変更がある。
- 基準日を3月1日にすると、前年のチームが残って誤判定する（例：Soto の2017年 GCL）。そのため、マイナー開幕直後の4月15日にしている。
- MLB 選手のリハビリだけでなく、マイナー選手のリハビリ（例：Jobe の2023年、A+ から Rk／A へ）にも対応している。

### 2. マイナー間の移動が昇格か降格かを判定する → `career.enrich_transactions()`

- `/teams?sportIds=1,11,12,13,14,16&season=<年度>` で、年度ごとの「チームID → 階層」の対応表を作る。取得結果は `data/raw/teams/<年度>.json` にキャッシュする。
- 割り当て（`ASG`）を、移動前後の階層の比較で `promoted`（昇格）／`demoted`（降格）／`lateral`（同じ階層）／`assigned`（最初の割り当て）に分ける。
- 移動先が対応表にないチーム（アマチュアの Perfect Game など）は `other` にする。
- 移動元なしで MLB 球団へ割り当てる記録（「assigned to Washington Nationals.」など）は、組織への割り当てなので `other` にする。MLB への昇格は `SE`／`CU` で記録される。

### 3. チームは名前ではなくIDでつなぐ

- 照合はすべてチームIDで行う。
- 移籍記録の球団名は、その年度の球団一覧の名前に置き換える（例：2023年の記録では「Chesapeake Baysox」ではなく「Bowie Baysox」と表示）。

### 4. 移籍記録の分類を全種別コードに広げる → `statsapi.classify_transaction()`

2024〜2026年の全記録を集計して、次のように分類した。

| 種別コード | イベント | 所属先が変わるか | 内容 |
|---|---|---|---|
| `OUT` | `outrighted` | ○ | 40人枠から外してマイナーへ（ほぼ MLB → AAA） |
| `CLW` | `claimed` | ○ | ウェーバーで他球団が獲得 |
| `R5` / `R5M` | `rule5` | ○ | ルール5ドラフト（R5M はマイナーフェーズ）。2023年以前はドラフト当日の `CLW`（2023年は `DR`）で記録されているので、日付で見分ける（`statsapi.RULE5_DRAFT_DAYS`） |
| `RTN` | `returned` | ○ | ルール5で獲得した選手の返却 |
| `DES` | `dfa` | — | DFA（designated for assignment） |
| `REL` | `released` | — | 解雇 |
| `DFA` | `free_agent` | — | コード名に反して、中身は「FA を選択（elected free agency）」 |
| `RET` | `retired` | — | 引退 |
| `PUR` / `ACQ` / `OBT` / `CP` | `signed` | ○ | 独立リーグ球団などからの獲得（`ACQ` 以降は2026年から使われている） |
| `DEI` | `other` | — | 出場資格なし（所属先は変わらない） |

「所属先が変わる」イベントは、リハビリ判定に使う所属先の計算（`career.ROSTER_EVENTS`）にも含めている。

### その他の修正

- 同じ日・同じイベント・同じ移動元と移動先の重複記録を1件にまとめる（説明文の表記揺れは無視する）。
- FA 契約（`SFA`）を `signed` に含めた。
- 外国人選手（Chourio：DSL から開始）でも、昇格の流れとリハビリの判定が正しく取れることを確認した。

## 参考：確認済みのAPI仕様

- `leagueListId=mlb_milb` を指定すると、MLBとマイナー全階層の年度別成績が1回で取れる（`sportIds` に複数並べるとMLBしか返らない）。
- 同じ年に複数球団へ所属した場合、チーム別の行に加えて合算行（チームが空で `numTeams` 付き）が返る。マイナー全体の合算行（階層が空）も返る。保存するのはチーム別の行だけ。
- 投球回は `77.1` 形式なので、計算にはアウト数（`outs`）を使う。
- 成績データにはその年の年齢（`age`）が入っている。
- `/teams` の `season` を指定すると、その年度の球団名と階層が返る（同じチームIDでも年度によって名前が変わる）。
- 移籍記録には、同じ内容の記録が重複して入っていることがある。
