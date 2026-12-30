"""DuckDB に入れた1シーズン分のデータを検証する。build_season.py の実行後に使う。

使い方:
    uv run python scripts/check_season.py 2025
    uv run python scripts/check_season.py 2025 --api-check 2   # 2チーム分を API の球団集計と照合する

確認する内容:
    1. 階層ごとの件数（行数・選手数）
    2. リーグ平均（MLB は OPS .700〜.750、防御率 3.8〜4.6 程度なら妥当。打撃は投手を除く）
    2b. wOBA の重み（MLB は尺度 1.15〜1.26、wHR 2.0 前後なら妥当）
    3. 欠損（選手情報がない、リーグが空）
    4. 移籍記録の重複
    5. 分類されていない種別コード（新しいコードが出ていないか）
    6. （--api-check）DB の合計と API の球団集計の一致
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bbdash import db, statsapi  # noqa: E402

# classify_transaction で意図的に other にしている種別コード
KNOWN_OTHER_CODES = {"SC", "ASG", "NUM", "SU", "LON", "DEC", "DEI", "TRN"}  # TRN は冬季リーグの球団間の移動

MLB_OPS_RANGE = (0.680, 0.790)  # 投手を除く。最も高い2019年のナ・リーグが .776（投手を含めると .753）
MLB_ERA_RANGE = (3.6, 4.8)
# FanGraphs の公表値（2016〜2025年）はおおむね scale 1.15〜1.26、wHR 1.94〜2.09
MLB_WOBA_SCALE_RANGE = (1.10, 1.35)
MLB_W_HR_RANGE = (1.85, 2.20)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("season", type=int)
    parser.add_argument("--db", type=Path, default=db.DEFAULT_DB_PATH)
    parser.add_argument("--api-check", type=int, default=0, metavar="N", help="API と照合するチーム数（既定 0）")
    args = parser.parse_args()
    season = args.season

    con = duckdb.connect(str(args.db), read_only=True)
    problems: list[str] = []

    print(f"■ 1. 階層ごとの件数（{season}年）")
    print(con.sql(f"""
        SELECT t.level,
               count(DISTINCT t.team_id) AS teams,
               (SELECT count(*) FROM season_batting b WHERE b.season = {season} AND b.sport_id = t.sport_id) AS batting_rows,
               (SELECT count(*) FROM season_pitching p WHERE p.season = {season} AND p.sport_id = t.sport_id) AS pitching_rows
        FROM teams t WHERE t.season = {season}
        GROUP BY t.level, t.sport_id ORDER BY t.sport_id
    """))
    n_rows = con.execute(f"SELECT count(*) FROM season_batting WHERE season = {season}").fetchall()[0][0]
    if n_rows == 0:
        problems.append("打撃成績が0行（その年度のデータがない）")

    print("■ 2. リーグ平均")
    print(con.sql(f"""
        SELECT t.level, t.league, b.pa, round(b.avg_age, 1) AS age, round(b.ops, 3) AS ops,
               round(b.k_pct, 3) AS k_pct, round(p.era, 2) AS era
        FROM league_avg_batting b
        JOIN league_avg_pitching p USING (season, league_id)
        JOIN (SELECT DISTINCT league_id, league, level, sport_id FROM teams WHERE season = {season}) t USING (league_id)
        WHERE b.season = {season}
        ORDER BY t.sport_id, t.league
    """))
    for league, ops, era in con.execute(f"""
        SELECT l.league_id, b.ops, p.era FROM league_avg_batting b
        JOIN league_avg_pitching p USING (season, league_id)
        JOIN (SELECT DISTINCT league_id FROM teams WHERE season = {season} AND sport_id = 1) l USING (league_id)
        WHERE b.season = {season}
    """).fetchall():
        if not (MLB_OPS_RANGE[0] <= ops <= MLB_OPS_RANGE[1]) or not (MLB_ERA_RANGE[0] <= era <= MLB_ERA_RANGE[1]):
            problems.append(f"MLB リーグ {league} の平均が想定外（OPS {ops:.3f}, ERA {era:.2f}）")

    print("■ 2b. wOBA の重み（BaseRuns から導出。打撃の平均は投手を除く）")
    print(con.sql(f"""
        SELECT t.level, t.league, round(b.woba, 3) AS woba, round(b.woba_scale, 3) AS scale, round(b.r_pa, 3) AS r_pa,
               round(b.w_bb, 2) AS w_bb, round(b.w_1b, 2) AS w_1b, round(b.w_2b, 2) AS w_2b,
               round(b.w_3b, 2) AS w_3b, round(b.w_hr, 2) AS w_hr
        FROM league_avg_batting b
        JOIN (SELECT DISTINCT league_id, league, level, sport_id FROM teams WHERE season = {season}) t USING (league_id)
        WHERE b.season = {season}
        ORDER BY t.sport_id, t.league
    """))
    for league, scale, w_hr in con.execute(f"""
        SELECT l.league_id, b.woba_scale, b.w_hr FROM league_avg_batting b
        JOIN (SELECT DISTINCT league_id FROM teams WHERE season = {season} AND sport_id = 1) l USING (league_id)
        WHERE b.season = {season}
    """).fetchall():
        if scale is None or not (MLB_WOBA_SCALE_RANGE[0] <= scale <= MLB_WOBA_SCALE_RANGE[1]) \
                or not (MLB_W_HR_RANGE[0] <= w_hr <= MLB_W_HR_RANGE[1]):
            problems.append(f"MLB リーグ {league} の wOBA の重みが想定外（scale {scale}, wHR {w_hr}）")

    print("■ 2c. 空振り率と Statcast（空振り率がない階層は、計測が不完全で除いたもの）")
    rows = con.execute(
        """SELECT sport_id, sum(whiffs) / sum(swings), sum(swings) / sum(volume) FROM plate_discipline
           WHERE season = ? AND grp = 'pitching' GROUP BY 1 ORDER BY 1""", [season],
    ).fetchall()
    for sid, whiff, per_pa in rows:
        print(f"  {statsapi.LEVELS[sid]:<4} 空振り率 {whiff:.1%}  1打席あたりのスイング {per_pa:.2f}")
        if not 0.20 <= whiff <= 0.35:
            problems.append(f"{statsapi.LEVELS[sid]} の空振り率が想定外です（{whiff:.1%}）")
    if not rows:
        problems.append("空振り率のデータがありません")
    # 期待値は MLB の実際の値に近いはず。大きくずれたら、API が無効な値を返している
    n, diff, ev = con.execute(
        """SELECT count(*), sum((c.xba - s.avg) * s.ab) / sum(s.ab), sum(c.ev_avg * c.bbe) / sum(c.bbe)
           FROM statcast_season c JOIN batting_stats s
             ON s.season = c.season AND s.player_id = c.player_id AND s.sport_id = 1 AND s.grain = 'level'
           WHERE c.season = ? AND c.grp = 'hitting' AND s.pa >= 100""", [season],
    ).fetchone()
    if not n or abs(diff) > 0.015 or not 86 <= ev <= 91:
        problems.append(f"MLB の Statcast の値が想定外です（{n} 人、xBA−打率 {diff}、打球速度 {ev}）")
    else:
        print(f"  MLB 100打席以上 {n} 人：xBA−打率 {diff:+.3f}、平均打球速度 {ev:.1f} mph")

    print("■ 3. 欠損")
    missing = con.execute(f"""
        SELECT
          (SELECT count(DISTINCT s.player_id) FROM (
              SELECT player_id FROM season_batting WHERE season = {season}
              UNION SELECT player_id FROM season_pitching WHERE season = {season}) s
           LEFT JOIN players p USING (player_id) WHERE p.player_id IS NULL),
          (SELECT count(*) FROM season_batting WHERE season = {season} AND league_id IS NULL)
          + (SELECT count(*) FROM season_pitching WHERE season = {season} AND league_id IS NULL)
    """).fetchall()[0]
    print(f"  選手情報がない選手: {missing[0]} 人 / リーグが空の行: {missing[1]} 行\n")
    if missing[0]:
        problems.append(f"選手情報がない選手が {missing[0]} 人")
    if missing[1]:
        problems.append(f"リーグが空の行が {missing[1]} 行")

    print("■ 4. 移籍記録の重複")
    dup = con.execute("""
        SELECT count(*) FROM (
            SELECT player_id, date, event, from_team_id, to_team_id, description, count(*) AS c
            FROM transactions GROUP BY ALL HAVING c > 1)
    """).fetchall()[0][0]
    print(f"  重複: {dup} 件\n")
    if dup:
        problems.append(f"移籍記録の重複が {dup} 件")

    print("■ 5. 分類されていない種別コード")
    rows = con.execute(f"""
        SELECT type_code, count(*) AS n, any_value(description) AS example
        FROM transactions
        WHERE event = 'other' AND year(date) = {season}
        GROUP BY 1 ORDER BY n DESC
    """).fetchall()
    for code, n, example in rows:
        flag = "" if code in KNOWN_OTHER_CODES else "  ← 未確認のコード"
        print(f"  {code:>4} {n:>6}  {example[:80]}{flag}")
        if code not in KNOWN_OTHER_CODES:
            problems.append(f"未確認の種別コード {code}（{n} 件）。classify_transaction への追加を検討")
    print()

    if args.api_check:
        print(f"■ 6. API の球団集計との照合（{args.api_check} チーム）")
        teams = con.execute(f"""
            SELECT team_id, name FROM teams WHERE season = {season}
            AND team_id IN (SELECT team_id FROM season_batting WHERE season = {season})
            ORDER BY sport_id DESC, team_id LIMIT {args.api_check}
        """).fetchall()
        for team_id, name in teams:
            data = statsapi.get_json(
                f"/teams/{team_id}/stats", {"stats": "season", "group": "hitting", "season": season}
            )
            api_pa = data["stats"][0]["splits"][0]["stat"]["plateAppearances"]
            db_pa = con.execute(
                f"SELECT sum(pa) FROM season_batting WHERE season = {season} AND team_id = {team_id}"
            ).fetchall()[0][0]
            ok = "一致" if api_pa == db_pa else "不一致"
            print(f"  {name}: API {api_pa} 打席 / DB {db_pa} 打席 → {ok}")
            if api_pa != db_pa:
                problems.append(f"{name} の打席数が API と不一致（API {api_pa} / DB {db_pa}）")
        print()

    print("■ 結果")
    if problems:
        for p in problems:
            print(f"  ⚠ {p}")
        sys.exit(1)
    print("  問題なし")


if __name__ == "__main__":
    main()
