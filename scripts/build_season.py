"""1シーズン分の MLB・マイナー全階層のデータを取得し、DuckDB に入れるバッチ。

使い方:
    uv run python scripts/build_season.py 2025
    uv run python scripts/build_season.py 2025 --refresh   # キャッシュを無視して取り直す
    uv run python scripts/build_season.py 2025 --interval 2  # リクエスト間隔を2秒にする

API への負荷を抑えるため、リクエストは1本ずつ、既定で1秒以上の間隔を空けて送る。
1年分で約500回（初回のみ。2回目以降はキャッシュを使う）なので、初回は10分前後かかる。

処理の流れ:
    1. 球団一覧（対象年度と前年度）            /teams
    2. チームごとの打撃・投球成績                /stats?teamId=...   （約230チーム × 2）
    3. 選手マスタ                                /sports/{id}/players と /people
    4. 移籍記録（前年10月1日〜対象年度末）      /transactions?startDate&endDate（1か月ずつ）
       → 階層と昇格・降格を判定し、成績の行にリハビリ出場の印を付ける
    5. DuckDB へ書き込み、リーグ平均を計算し、指標ビューを作る

API の応答は data/raw/seasons/<年度>/ に保存する。途中で止まっても、再実行すれば取得済みの分は再利用する。
ただし、まだ終わっていない月の移籍記録は毎回取り直す。シーズン中に成績を更新したいときは --refresh を付ける。
移籍記録を前年10月から取るのは、リハビリ判定で使う「4月15日時点の所属先」を割り出すため。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bbdash import career, db, statsapi  # noqa: E402

PEOPLE_BATCH = 100


class RawCache:
    """API 応答を JSON ファイルとして保存し、次回はファイルから読む。"""

    def __init__(self, root: Path, refresh: bool) -> None:
        self.root = root
        self.refresh = refresh

    def get(self, name: str, fetch: Callable[[], Any], cacheable: bool = True) -> Any:
        """cacheable=False のときは保存済みの内容を使わず、毎回 API から取り直す（保存はする）。"""
        path = self.root / f"{name}.json"
        if cacheable and path.exists() and not self.refresh:
            return json.loads(path.read_text())
        data = fetch()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False))
        return data


def log(msg: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def month_ranges(start: dt.date, end: dt.date) -> list[tuple[str, str]]:
    out = []
    cur = start
    while cur <= end:
        nxt = (cur.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
        out.append((cur.isoformat(), min(nxt - dt.timedelta(days=1), end).isoformat()))
        cur = nxt
    return out


def run_each(fn: Callable, items: list, label: str) -> list:
    """items を1件ずつ順番に処理する（API には同時に1本しか接続しない）。"""
    results = []
    for i, item in enumerate(items, 1):
        results.append(fn(item))
        if i % 50 == 0 or i == len(items):
            log(f"  {label}: {i}/{len(items)}")
    return results


def build(season: int, refresh: bool, db_path: Path) -> None:
    started = time.time()
    cache = RawCache(ROOT / "data" / "raw" / "seasons" / str(season), refresh)

    # 1. 球団一覧 ---------------------------------------------------------
    log("1/5 球団一覧")
    teams_by_season: career.TeamsBySeason = {}
    for s in (season - 1, season):
        raw = cache.get(f"teams_{s}", lambda s=s: statsapi.fetch_teams(s))
        teams_by_season[s] = statsapi.normalize_teams(raw)
    teams = teams_by_season[season]
    # 成績と選手を取る球団。マイナーが中止の年度は、空の応答しか返らないマイナーを省く（球団一覧には残す）
    minors_cancelled = season in statsapi.MINORS_CANCELLED_SEASONS
    raw_target = [t for t in raw if t["id"] in teams and (not minors_cancelled or teams[t["id"]]["sport_id"] == 1)]
    log(f"  {season}年: {len(teams)} 球団" + ("（マイナー中止のため、成績は MLB だけ取得）" if minors_cancelled else ""))

    # 2. チームごとの成績 -------------------------------------------------
    log("2/5 チームごとの打撃・投球成績")
    jobs = [(tid, group) for tid in sorted(t["id"] for t in raw_target) for group in ("hitting", "pitching")]

    def fetch_stats(job: tuple[int, str]) -> tuple[str, list[dict]]:
        tid, group = job
        splits = cache.get(
            f"stats/{group}_{tid}", lambda: statsapi.fetch_team_stats(tid, season, group)
        )
        return group, splits

    batting, pitching = [], []
    for group, splits in run_each(fetch_stats, jobs, "成績"):
        if group == "hitting":
            batting += statsapi.normalize_batting(splits)
        else:
            pitching += statsapi.normalize_pitching(splits)
    # リーグは球団一覧の値に揃える（/stats の league 名は略称で返るため ID だけ使う）
    for r in batting + pitching:
        r["league_id"] = teams.get(r["team_id"], {}).get("league_id", r["league_id"])
    log(f"  打撃 {len(batting)} 行 / 投球 {len(pitching)} 行")

    # 3. 選手マスタ -------------------------------------------------------
    log("3/5 選手マスタ")
    people: dict[int, dict] = {}
    for sport_id in sorted({t["sport"]["id"] for t in raw_target}):  # API 側の ID（5442 を含む）
        raw = cache.get(
            f"players_sport{sport_id}", lambda sid=sport_id: statsapi.fetch_sport_players(sid, season)
        )
        for p in raw:
            people.setdefault(p["id"], p)
    stat_ids = {r["player_id"] for r in batting + pitching}
    missing = sorted(stat_ids - people.keys())
    for i in range(0, len(missing), PEOPLE_BATCH):
        chunk = missing[i : i + PEOPLE_BATCH]
        raw = cache.get(f"people/missing_{i:05d}", lambda c=chunk: statsapi.fetch_people(c))
        for p in raw:
            people[p["id"]] = p
    players = [statsapi.normalize_person(people[pid]) for pid in sorted(stat_ids) if pid in people]
    log(f"  成績のある選手 {len(stat_ids)} 人（うち個別取得 {len(missing)} 人）")
    if len(players) < len(stat_ids):
        log(f"  ⚠ 選手情報が取れなかった選手: {len(stat_ids) - len(players)} 人")

    # 4. 移籍記録 ---------------------------------------------------------
    log("4/5 移籍記録")
    tx_start = dt.date(season - 1, 10, 1)
    tx_end = min(dt.date(season, 12, 31), dt.date.today())  # 進行中の年度は今日まで
    ranges = month_ranges(tx_start, tx_end)

    today = dt.date.today()

    def fetch_tx(rng: tuple[str, str]) -> list[dict]:
        # まだ終わっていない月（今月）の記録は増えていくので、保存済みの内容は使わない
        month_finished = dt.date.fromisoformat(rng[1]) < today
        return cache.get(
            f"transactions/{rng[0]}",
            lambda: statsapi.fetch_transactions_range(*rng),
            cacheable=month_finished,
        )

    raw_tx = [t for chunk in run_each(fetch_tx, ranges, "移籍記録") for t in chunk]
    raw_tx = [t for t in raw_tx if t.get("person", {}).get("id") in stat_ids]
    transactions = career.enrich_transactions(
        statsapi.normalize_transactions(raw_tx), teams_by_season
    )
    log(f"  対象選手の記録 {len(transactions)} 件")

    tx_by_player: dict[int, list[dict]] = defaultdict(list)
    for t in transactions:
        tx_by_player[t["player_id"]].append(t)

    def with_rehab(rows: list[dict]) -> list[dict]:
        by_player: dict[int, list[dict]] = defaultdict(list)
        for r in rows:
            by_player[r["player_id"]].append(r)
        out = []
        for pid, player_rows in by_player.items():
            out += career.flag_rehab(player_rows, tx_by_player.get(pid, []))
        return out

    batting = with_rehab(batting)
    pitching = with_rehab(pitching)
    n_rehab = sum(1 for r in batting + pitching if r["rehab"])
    log(f"  リハビリの印が付いた行 {n_rehab} 行")

    # 5. DuckDB -----------------------------------------------------------
    log(f"5/5 DuckDB へ書き込み ({db_path.relative_to(ROOT) if db_path.is_relative_to(ROOT) else db_path})")
    team_rows = [{"season": season, "team_id": tid} | t for tid, t in teams.items()]
    con = db.connect(db_path)
    try:
        db.upsert_players(con, players)
        db.replace_season(
            con,
            season,
            teams=team_rows,
            batting=batting,
            pitching=pitching,
            transactions=transactions,
            transactions_range=(tx_start.isoformat(), tx_end.isoformat()),
        )
        db.create_views(con)
        summary = con.execute(
            """
            SELECT level, count(*) AS rows, count(DISTINCT player_id) AS players
            FROM season_batting WHERE season = ? GROUP BY level ORDER BY min(sport_id)
            """,
            [season],
        ).fetchall()
    finally:
        con.close()

    for level, rows, n in summary:
        log(f"  打撃 {level:>3}: {rows} 行 / {n} 人")
    log(f"完了（{time.time() - started:.0f} 秒）")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("season", type=int)
    parser.add_argument("--refresh", action="store_true", help="キャッシュを無視して API から取り直す")
    parser.add_argument("--db", type=Path, default=db.DEFAULT_DB_PATH, help="DuckDB ファイルのパス")
    parser.add_argument(
        "--interval",
        type=float,
        default=statsapi.DEFAULT_MIN_INTERVAL,
        help=f"API リクエストの最小間隔（秒）。既定 {statsapi.DEFAULT_MIN_INTERVAL}",
    )
    args = parser.parse_args()
    statsapi.set_min_interval(args.interval)
    build(args.season, args.refresh, args.db)


if __name__ == "__main__":
    main()
