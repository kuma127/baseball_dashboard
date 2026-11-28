"""DuckDB のスキーマ定義、書き込み、リーグ平均と指標ビューの作成。

テーブル（年度単位で入れ替える）:
    teams              年度ごとの球団（階層・リーグ・当時の名前）
    players            選手マスタ（最新の取得内容で上書き）
    season_batting     年度×選手×チームの打撃成績（rehab 列付き）
    season_pitching    年度×選手×チームの投球成績（rehab 列付き）
    transactions       移籍記録（階層と昇格・降格の判定付き）
    league_avg_batting / league_avg_pitching
                       年度×リーグの平均（season_* から計算。リハビリ出場も母集団に含める）

ビュー:
    batting_stats / pitching_stats
        率系の指標とリーグ平均比（100 = 平均）を計算したもの。
        grain = 'team'  : チーム別の行
        grain = 'level' : 同じ年度・同じ階層の複数チームを合算した行（team_id は NULL）
        合算行のリーグ平均は、打席数（投手はアウト数）で加重平均する（途中でリーグが変わる場合のため）。
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

DEFAULT_DB_PATH = Path(__file__).resolve().parents[1] / "data" / "baseball.duckdb"

SCHEMA = """
CREATE TABLE IF NOT EXISTS teams (
    season        INTEGER NOT NULL,
    team_id       INTEGER NOT NULL,
    name          VARCHAR NOT NULL,
    sport_id      INTEGER NOT NULL,
    level         VARCHAR NOT NULL,
    league_id     INTEGER,
    league        VARCHAR,
    parent_org_id INTEGER,
    abbreviation  VARCHAR,
    location      VARCHAR,
    venue         VARCHAR,
    division      VARCHAR,
    PRIMARY KEY (season, team_id)
);

CREATE TABLE IF NOT EXISTS players (
    player_id   INTEGER PRIMARY KEY,
    name        VARCHAR NOT NULL,
    birth_date  DATE,
    bats        VARCHAR,
    throws      VARCHAR,
    primary_pos VARCHAR,
    draft_year  INTEGER,
    mlb_debut   DATE,
    active      BOOLEAN
);

CREATE TABLE IF NOT EXISTS season_batting (
    season    INTEGER NOT NULL,
    player_id INTEGER NOT NULL,
    team_id   INTEGER NOT NULL,
    sport_id  INTEGER NOT NULL,
    level     VARCHAR NOT NULL,
    league_id INTEGER,
    age       INTEGER,
    g INTEGER, pa INTEGER, ab INTEGER, h INTEGER, doubles INTEGER, triples INTEGER, hr INTEGER,
    bb INTEGER, ibb INTEGER, hbp INTEGER, so INTEGER, sf INTEGER, sh INTEGER, sb INTEGER, cs INTEGER,
    rehab     VARCHAR,  -- NULL / 'rehab' / 'mixed'
    PRIMARY KEY (season, player_id, team_id)
);

CREATE TABLE IF NOT EXISTS season_pitching (
    season    INTEGER NOT NULL,
    player_id INTEGER NOT NULL,
    team_id   INTEGER NOT NULL,
    sport_id  INTEGER NOT NULL,
    level     VARCHAR NOT NULL,
    league_id INTEGER,
    age       INTEGER,
    g INTEGER, gs INTEGER, outs INTEGER, tbf INTEGER, ab INTEGER, h INTEGER, hr INTEGER,
    bb INTEGER, ibb INTEGER, hbp INTEGER, so INTEGER, sf INTEGER, er INTEGER, r INTEGER,
    rehab     VARCHAR,
    PRIMARY KEY (season, player_id, team_id)
);

CREATE TABLE IF NOT EXISTS transactions (
    transaction_id INTEGER,
    player_id      INTEGER NOT NULL,
    date           DATE,
    type_code      VARCHAR,
    event          VARCHAR,
    from_team_id   INTEGER,
    from_team      VARCHAR,
    from_level     VARCHAR,
    to_team_id     INTEGER,
    to_team        VARCHAR,
    to_level       VARCHAR,
    description    VARCHAR
);

CREATE TABLE IF NOT EXISTS league_avg_batting (
    season INTEGER, sport_id INTEGER, league_id INTEGER,
    pa BIGINT, avg_age DOUBLE,
    avg DOUBLE, obp DOUBLE, slg DOUBLE, ops DOUBLE, iso DOUBLE, babip DOUBLE,
    k_pct DOUBLE, bb_pct DOUBLE, hr_pct DOUBLE,
    PRIMARY KEY (season, league_id)
);

CREATE TABLE IF NOT EXISTS league_avg_pitching (
    season INTEGER, sport_id INTEGER, league_id INTEGER,
    tbf BIGINT, outs BIGINT, avg_age DOUBLE,
    era DOUBLE, fip_const DOUBLE, whip DOUBLE, babip DOUBLE,
    k_pct DOUBLE, bb_pct DOUBLE, hr9 DOUBLE,
    PRIMARY KEY (season, league_id)
);

CREATE OR REPLACE MACRO safe_div(a, b) AS CASE WHEN b > 0 THEN a::DOUBLE / b END;
"""

BATTING_COLS = [
    "season", "player_id", "team_id", "sport_id", "level", "league_id", "age",
    "g", "pa", "ab", "h", "doubles", "triples", "hr",
    "bb", "ibb", "hbp", "so", "sf", "sh", "sb", "cs", "rehab",
]
PITCHING_COLS = [
    "season", "player_id", "team_id", "sport_id", "level", "league_id", "age",
    "g", "gs", "outs", "tbf", "ab", "h", "hr",
    "bb", "ibb", "hbp", "so", "sf", "er", "r", "rehab",
]
TEAM_COLS = [
    "season", "team_id", "name", "sport_id", "level", "league_id", "league", "parent_org_id",
    "abbreviation", "location", "venue", "division",
]

# 既存の DB に後から追加した列（CREATE TABLE IF NOT EXISTS では既存テーブルに列が増えないため）
MIGRATIONS = """
ALTER TABLE teams ADD COLUMN IF NOT EXISTS abbreviation VARCHAR;
ALTER TABLE teams ADD COLUMN IF NOT EXISTS location VARCHAR;
ALTER TABLE teams ADD COLUMN IF NOT EXISTS venue VARCHAR;
ALTER TABLE teams ADD COLUMN IF NOT EXISTS division VARCHAR;
"""
PLAYER_COLS = [
    "player_id", "name", "birth_date", "bats", "throws", "primary_pos", "draft_year", "mlb_debut", "active",
]
TRANSACTION_COLS = [
    "transaction_id", "player_id", "date", "type_code", "event",
    "from_team_id", "from_team", "from_level", "to_team_id", "to_team", "to_level", "description",
]

# 率系の指標（打撃）。集計前の行にも、リーグ合計の行にも使う。
_BATTING_RATES = """
    safe_div(h, ab)                                             AS avg,
    safe_div(h + bb + hbp, ab + bb + hbp + sf)                  AS obp,
    safe_div(h + doubles + 2 * triples + 3 * hr, ab)            AS slg,
    safe_div(h + bb + hbp, ab + bb + hbp + sf)
      + safe_div(h + doubles + 2 * triples + 3 * hr, ab)        AS ops,
    safe_div(doubles + 2 * triples + 3 * hr, ab)                AS iso,
    safe_div(h - hr, ab - so - hr + sf)                         AS babip,
    safe_div(so, pa)                                            AS k_pct,
    safe_div(bb, pa)                                            AS bb_pct,
    safe_div(hr, pa)                                            AS hr_pct
"""

_PITCHING_RATES = """
    safe_div(9 * er * 3, outs)                                  AS era,
    safe_div(3 * (bb + h), outs)                                AS whip,
    safe_div(h - hr, ab - so - hr + sf)                         AS babip,
    safe_div(so, tbf)                                           AS k_pct,
    safe_div(bb, tbf)                                           AS bb_pct,
    safe_div(9 * hr * 3, outs)                                  AS hr9
"""

VIEWS = f"""
CREATE OR REPLACE VIEW batting_lines AS
WITH team_lines AS (
    SELECT b.*, 'team' AS grain, 1 AS num_teams,
           l.obp AS lg_obp, l.slg AS lg_slg, l.iso AS lg_iso,
           l.k_pct AS lg_k_pct, l.bb_pct AS lg_bb_pct, l.avg_age AS lg_age
    FROM season_batting b
    LEFT JOIN league_avg_batting l USING (season, league_id)
),
level_lines AS (
    SELECT season, player_id, NULL::INTEGER AS team_id, sport_id, any_value(level) AS level,
           CASE WHEN count(DISTINCT league_id) = 1 THEN any_value(league_id) END AS league_id,
           max(age) AS age,
           sum(g)::BIGINT AS g, sum(pa)::BIGINT AS pa, sum(ab)::BIGINT AS ab, sum(h)::BIGINT AS h, sum(doubles)::BIGINT AS doubles,
           sum(triples)::BIGINT AS triples, sum(hr)::BIGINT AS hr, sum(bb)::BIGINT AS bb, sum(ibb)::BIGINT AS ibb, sum(hbp)::BIGINT AS hbp,
           sum(so)::BIGINT AS so, sum(sf)::BIGINT AS sf, sum(sh)::BIGINT AS sh, sum(sb)::BIGINT AS sb, sum(cs)::BIGINT AS cs,
           CASE WHEN bool_and(coalesce(rehab, '') = 'rehab') THEN 'rehab'  -- NULL（通常）を無視しない
                WHEN bool_or(rehab IS NOT NULL) THEN 'mixed' END AS rehab,
           'level' AS grain, count(*) AS num_teams,
           safe_div(sum(pa * lg_obp), sum(pa))    AS lg_obp,
           safe_div(sum(pa * lg_slg), sum(pa))    AS lg_slg,
           safe_div(sum(pa * lg_iso), sum(pa))    AS lg_iso,
           safe_div(sum(pa * lg_k_pct), sum(pa))  AS lg_k_pct,
           safe_div(sum(pa * lg_bb_pct), sum(pa)) AS lg_bb_pct,
           safe_div(sum(pa * lg_age), sum(pa))    AS lg_age
    FROM team_lines
    GROUP BY season, player_id, sport_id
)
SELECT * FROM team_lines
UNION ALL BY NAME
SELECT * FROM level_lines;

CREATE OR REPLACE VIEW batting_stats AS
WITH r AS (SELECT *, {_BATTING_RATES} FROM batting_lines)
SELECT *,
    age - lg_age                                         AS age_vs_lg,
    100 * (safe_div(obp, lg_obp) + safe_div(slg, lg_slg) - 1) AS ops_plus,
    100 * safe_div(iso, lg_iso)                          AS iso_plus,
    100 * safe_div(k_pct, lg_k_pct)                      AS k_pct_plus,
    100 * safe_div(bb_pct, lg_bb_pct)                    AS bb_pct_plus
FROM r;

CREATE OR REPLACE VIEW pitching_lines AS
WITH team_lines AS (
    SELECT p.*, 'team' AS grain, 1 AS num_teams,
           l.era AS lg_era, l.fip_const AS lg_fip_const,
           l.k_pct AS lg_k_pct, l.bb_pct AS lg_bb_pct, l.avg_age AS lg_age
    FROM season_pitching p
    LEFT JOIN league_avg_pitching l USING (season, league_id)
),
level_lines AS (
    SELECT season, player_id, NULL::INTEGER AS team_id, sport_id, any_value(level) AS level,
           CASE WHEN count(DISTINCT league_id) = 1 THEN any_value(league_id) END AS league_id,
           max(age) AS age,
           sum(g)::BIGINT AS g, sum(gs)::BIGINT AS gs, sum(outs)::BIGINT AS outs, sum(tbf)::BIGINT AS tbf, sum(ab)::BIGINT AS ab,
           sum(h)::BIGINT AS h, sum(hr)::BIGINT AS hr, sum(bb)::BIGINT AS bb, sum(ibb)::BIGINT AS ibb, sum(hbp)::BIGINT AS hbp,
           sum(so)::BIGINT AS so, sum(sf)::BIGINT AS sf, sum(er)::BIGINT AS er, sum(r)::BIGINT AS r,
           CASE WHEN bool_and(coalesce(rehab, '') = 'rehab') THEN 'rehab'  -- NULL（通常）を無視しない
                WHEN bool_or(rehab IS NOT NULL) THEN 'mixed' END AS rehab,
           'level' AS grain, count(*) AS num_teams,
           safe_div(sum(outs * lg_era), sum(outs))       AS lg_era,
           safe_div(sum(outs * lg_fip_const), sum(outs)) AS lg_fip_const,
           safe_div(sum(tbf * lg_k_pct), sum(tbf))       AS lg_k_pct,
           safe_div(sum(tbf * lg_bb_pct), sum(tbf))      AS lg_bb_pct,
           safe_div(sum(tbf * lg_age), sum(tbf))         AS lg_age
    FROM team_lines
    GROUP BY season, player_id, sport_id
)
SELECT * FROM team_lines
UNION ALL BY NAME
SELECT * FROM level_lines;

CREATE OR REPLACE VIEW pitching_stats AS
WITH r AS (
    SELECT *,
        {_PITCHING_RATES},
        outs / 3.0 AS ip,
        safe_div(3 * (13 * hr + 3 * (bb + hbp) - 2 * so), outs) + lg_fip_const AS fip
    FROM pitching_lines
)
SELECT *,
    k_pct - bb_pct                          AS k_bb_pct,
    age - lg_age                            AS age_vs_lg,
    100 * safe_div(era, lg_era)             AS era_minus,
    100 * safe_div(fip, lg_era)             AS fip_minus,  -- リーグ全体の FIP は ERA と一致するよう定数を決めている
    100 * safe_div(k_pct, lg_k_pct)         AS k_pct_plus,
    100 * safe_div(bb_pct, lg_bb_pct)       AS bb_pct_plus
FROM r;
"""

LEAGUE_AVG = [
    "DELETE FROM league_avg_batting WHERE season = $season",
    f"""
    INSERT INTO league_avg_batting
    WITH t AS (
        SELECT season, league_id, any_value(sport_id) AS sport_id,
               sum(pa)::BIGINT AS pa, safe_div(sum(pa * age), sum(pa)) AS avg_age,
               sum(h)::BIGINT AS h, sum(ab)::BIGINT AS ab, sum(doubles)::BIGINT AS doubles, sum(triples)::BIGINT AS triples,
               sum(hr)::BIGINT AS hr, sum(bb)::BIGINT AS bb, sum(hbp)::BIGINT AS hbp, sum(sf)::BIGINT AS sf, sum(so)::BIGINT AS so
        FROM season_batting
        WHERE season = $season AND league_id IS NOT NULL
        GROUP BY season, league_id
    )
    SELECT season, sport_id, league_id, pa, avg_age, {_BATTING_RATES}
    FROM t
    """,
    "DELETE FROM league_avg_pitching WHERE season = $season",
    """
    INSERT INTO league_avg_pitching
    WITH t AS (
        SELECT season, league_id, any_value(sport_id) AS sport_id,
               sum(tbf)::BIGINT AS tbf, sum(outs)::BIGINT AS outs, safe_div(sum(tbf * age), sum(tbf)) AS avg_age,
               sum(h)::BIGINT AS h, sum(ab)::BIGINT AS ab, sum(hr)::BIGINT AS hr, sum(bb)::BIGINT AS bb, sum(hbp)::BIGINT AS hbp,
               sum(sf)::BIGINT AS sf, sum(so)::BIGINT AS so, sum(er)::BIGINT AS er
        FROM season_pitching
        WHERE season = $season AND league_id IS NOT NULL
        GROUP BY season, league_id
    )
    SELECT season, sport_id, league_id, tbf, outs, avg_age,
           safe_div(9 * er * 3, outs) AS era,
           -- FIP 定数: リーグ全体の FIP がリーグ ERA と等しくなるように決める
           safe_div(9 * er * 3, outs)
             - safe_div(3 * (13 * hr + 3 * (bb + hbp) - 2 * so), outs) AS fip_const,
           safe_div(3 * (bb + h), outs) AS whip,
           safe_div(h - hr, ab - so - hr + sf) AS babip,
           safe_div(so, tbf) AS k_pct,
           safe_div(bb, tbf) AS bb_pct,
           safe_div(9 * hr * 3, outs) AS hr9
    FROM t
    """,
]


def connect(path: Path | str = DEFAULT_DB_PATH) -> duckdb.DuckDBPyConnection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute(SCHEMA)
    con.execute(MIGRATIONS)
    return con


def _insert(con: duckdb.DuckDBPyConnection, table: str, cols: list[str], rows: list[dict]) -> None:
    """DataFrame 経由でまとめて INSERT する（executemany は1行ずつ処理するので数万行だと遅い）。"""
    if not rows:
        return
    df = pd.DataFrame([[r.get(c) for c in cols] for r in rows], columns=cols)
    con.register("_staging", df)
    try:
        con.execute(f"INSERT INTO {table} ({', '.join(cols)}) SELECT {', '.join(cols)} FROM _staging")
    finally:
        con.unregister("_staging")


def replace_season(
    con: duckdb.DuckDBPyConnection,
    season: int,
    *,
    teams: list[dict],
    batting: list[dict],
    pitching: list[dict],
    transactions: list[dict],
    transactions_range: tuple[str, str],
) -> None:
    """その年度のデータを入れ替える（再実行しても重複しない）。1つのトランザクションで行う。"""
    con.begin()
    try:
        con.execute("DELETE FROM teams WHERE season = ?", [season])
        con.execute("DELETE FROM season_batting WHERE season = ?", [season])
        con.execute("DELETE FROM season_pitching WHERE season = ?", [season])
        # 移籍記録の期間は前後の年度のバッチと重なる（例: 2025年10〜12月は 2025年分と 2026年分の両方）。
        # 期間内の全記録を消すと、今回の年度に成績がない選手の記録まで消えるので、
        # 今回書き込む選手（その年度に成績がある選手）の記録だけを入れ替える。
        player_ids = pd.DataFrame(
            {"player_id": sorted({r["player_id"] for r in batting + pitching})}, dtype="int64"
        )
        con.register("_season_players", player_ids)
        try:
            con.execute(
                """
                DELETE FROM transactions
                WHERE date BETWEEN ? AND ?
                  AND player_id IN (SELECT player_id FROM _season_players)
                """,
                list(transactions_range),
            )
        finally:
            con.unregister("_season_players")
        _insert(con, "teams", TEAM_COLS, teams)
        _insert(con, "season_batting", BATTING_COLS, batting)
        _insert(con, "season_pitching", PITCHING_COLS, pitching)
        _insert(con, "transactions", TRANSACTION_COLS, transactions)
        for sql in LEAGUE_AVG:
            con.execute(sql, {"season": season})
        con.commit()
    except Exception:
        con.rollback()
        raise


def upsert_players(con: duckdb.DuckDBPyConnection, players: list[dict]) -> None:
    """選手マスタは年度をまたいで共有するので、同じ ID は最新の内容で置き換える。"""
    if not players:
        return
    con.begin()
    try:
        ids = pd.DataFrame({"player_id": [p["player_id"] for p in players]})
        con.register("_ids", ids)
        try:
            con.execute("DELETE FROM players WHERE player_id IN (SELECT player_id FROM _ids)")
        finally:
            con.unregister("_ids")
        _insert(con, "players", PLAYER_COLS, players)
        con.commit()
    except Exception:
        con.rollback()
        raise


def create_views(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(VIEWS)
