"""DuckDB のスキーマ定義、書き込み、リーグ平均と指標ビューの作成。

テーブル（年度単位で入れ替える）:
    teams              年度ごとの球団（階層・リーグ・当時の名前）
    players            選手マスタ（最新の取得内容で上書き）
    season_batting     年度×選手×チームの打撃成績（rehab 列付き）
    season_pitching    年度×選手×チームの投球成績（rehab 列付き）
    transactions       移籍記録（階層と昇格・降格の判定付き）
    league_avg_batting / league_avg_pitching
                       年度×リーグの平均（season_* から計算。リハビリ出場も母集団に含める）
                       打撃の平均は野手だけ（primary_pos = 'P' の投手を除く。issue #4）。
                       打撃には wOBA の重みと1打席あたり得点も持つ（下の「wOBA と wRC+」）。
    plate_discipline   年度×選手×階層のスイング数と空振り数（全階層。計測が不完全なリーグは除く）
    statcast_season    年度×選手の Statcast 系の指標（MLB だけ）
    pitch_arsenal      年度×投手×球種の割合と球速（MLB だけ）

wOBA と wRC+（issue #10）:
    試合ごとのデータがないので、線形加重値はリーグ・年度ごとに BaseRuns から導く。
      A = H + BB + HBP − HR（走者）、B = m ×（1.4×塁打 − 0.6×H − 3×HR + 0.1×(BB + HBP)）（進塁）、
      C = AB − H + SF + SH（アウト）、D = HR、BsR = A×B/(B+C) + D
    m は、そのリーグの全打者（投手を含む）の BsR が実際の得点と一致するように決める。
    得点は投手成績の失点の合計を、打者側の打席数に合わせて換算したもの。
    各イベントの得点価値は BsR の偏微分で、アウトとの差を取る。BsR の偏微分は「絶対的な」価値なので、
    平均との差で測るよう、アウトの価値からリーグの得点 ÷ アウト数（アウト1つで失う得点機会）を引く。
    そのうえで FanGraphs と同じく、
    リーグの野手の wOBA が野手の出塁率と同じになるように尺度（woba_scale）を掛ける。故意四球は重み0。
      wRC+ = 100 ×（1 + wRAA ÷（リーグの1打席あたり得点 × wOBA の分母））
      wRAA = (wOBA − リーグ wOBA) ÷ woba_scale × wOBA の分母
    リーグの野手の平均がちょうど100になる。パークファクターの補正はしない。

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
    woba DOUBLE, woba_scale DOUBLE, r_pa DOUBLE,
    w_bb DOUBLE, w_hbp DOUBLE, w_1b DOUBLE, w_2b DOUBLE, w_3b DOUBLE, w_hr DOUBLE,
    PRIMARY KEY (season, league_id)
);

CREATE TABLE IF NOT EXISTS league_avg_pitching (
    season INTEGER, sport_id INTEGER, league_id INTEGER,
    tbf BIGINT, outs BIGINT, avg_age DOUBLE,
    era DOUBLE, fip_const DOUBLE, whip DOUBLE, babip DOUBLE,
    k_pct DOUBLE, bb_pct DOUBLE, hr9 DOUBLE,
    PRIMARY KEY (season, league_id)
);

-- grp は 'hitting' / 'pitching'
CREATE TABLE IF NOT EXISTS plate_discipline (
    season INTEGER NOT NULL, player_id INTEGER NOT NULL, grp VARCHAR NOT NULL,
    sport_id INTEGER NOT NULL, league_id INTEGER NOT NULL,
    volume INTEGER, swings INTEGER, whiffs INTEGER,
    PRIMARY KEY (season, player_id, grp, sport_id, league_id)
);

CREATE TABLE IF NOT EXISTS statcast_season (
    season INTEGER NOT NULL, player_id INTEGER NOT NULL, grp VARCHAR NOT NULL,
    bbe INTEGER, ev_avg DOUBLE, ev_max DOUBLE, barrel_pct DOUBLE,  -- この行は打者だけ
    xba DOUBLE, xslg DOUBLE, xwoba DOUBLE, xwobacon DOUBLE,
    PRIMARY KEY (season, player_id, grp)
);

CREATE TABLE IF NOT EXISTS pitch_arsenal (
    season INTEGER NOT NULL, player_id INTEGER NOT NULL, pitch_type VARCHAR NOT NULL,
    pitch_name VARCHAR, pitches INTEGER, pct DOUBLE, speed_avg DOUBLE,
    PRIMARY KEY (season, player_id, pitch_type)
);

CREATE OR REPLACE MACRO safe_div(a, b) AS CASE WHEN b > 0 THEN a::DOUBLE / b END;
-- BaseRuns の偏微分による、イベント1回の得点価値からアウト1回の得点価値を引いたもの。
-- a, b, c はリーグ合計の A, B, C。ea, eb, ed はそのイベント1回で増える A, B, D。
CREATE OR REPLACE MACRO bsr_run_value(a, b, c, ea, eb, ed) AS
    (ea * b * (b + c) + a * eb * c + a * b) / ((b + c) * (b + c)) + ed;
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
ALTER TABLE league_avg_batting ADD COLUMN IF NOT EXISTS woba DOUBLE;
ALTER TABLE league_avg_batting ADD COLUMN IF NOT EXISTS woba_scale DOUBLE;
ALTER TABLE league_avg_batting ADD COLUMN IF NOT EXISTS r_pa DOUBLE;
ALTER TABLE league_avg_batting ADD COLUMN IF NOT EXISTS w_bb DOUBLE;
ALTER TABLE league_avg_batting ADD COLUMN IF NOT EXISTS w_hbp DOUBLE;
ALTER TABLE league_avg_batting ADD COLUMN IF NOT EXISTS w_1b DOUBLE;
ALTER TABLE league_avg_batting ADD COLUMN IF NOT EXISTS w_2b DOUBLE;
ALTER TABLE league_avg_batting ADD COLUMN IF NOT EXISTS w_3b DOUBLE;
ALTER TABLE league_avg_batting ADD COLUMN IF NOT EXISTS w_hr DOUBLE;
"""
PLAYER_COLS = [
    "player_id", "name", "birth_date", "bats", "throws", "primary_pos", "draft_year", "mlb_debut", "active",
]
DISCIPLINE_COLS = ["season", "player_id", "grp", "sport_id", "league_id", "volume", "swings", "whiffs"]
STATCAST_COLS = [
    "season", "player_id", "grp", "bbe", "ev_avg", "ev_max", "barrel_pct", "xba", "xslg", "xwoba", "xwobacon",
]
ARSENAL_COLS = ["season", "player_id", "pitch_type", "pitch_name", "pitches", "pct", "speed_avg"]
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
CREATE OR REPLACE VIEW whiff_rates AS  -- 空振り率（空振り ÷ スイング）。年度×階層の合算（grain = 'level' の行）に付ける
SELECT season, player_id, sport_id, grp, safe_div(sum(whiffs), sum(swings)) AS whiff_pct
FROM plate_discipline GROUP BY ALL;

CREATE OR REPLACE VIEW batting_lines AS
WITH team_lines AS (
    SELECT b.*, 'team' AS grain, 1 AS num_teams,
           l.obp AS lg_obp, l.slg AS lg_slg, l.iso AS lg_iso,
           l.k_pct AS lg_k_pct, l.bb_pct AS lg_bb_pct, l.avg_age AS lg_age,
           l.woba AS lg_woba,
           -- wOBA の分子と分母。重みはそのチームが属するリーグのもの
           l.w_bb * (b.bb - b.ibb) + l.w_hbp * b.hbp + l.w_1b * (b.h - b.doubles - b.triples - b.hr)
             + l.w_2b * b.doubles + l.w_3b * b.triples + l.w_hr * b.hr          AS woba_num,
           (b.ab + b.bb - b.ibb + b.sf + b.hbp)                                  AS woba_den,
           safe_div(woba_num - l.woba * woba_den, l.woba_scale)                  AS wraa,
           l.r_pa * woba_den                                                     AS lg_runs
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
           safe_div(sum(pa * lg_age), sum(pa))    AS lg_age,
           -- 途中でリーグが変わる場合も、チームごとにそのリーグの重みで計算した値を足し合わせる
           sum(woba_num) AS woba_num, sum(woba_den)::BIGINT AS woba_den,
           sum(wraa) AS wraa, sum(lg_runs) AS lg_runs,
           safe_div(sum(woba_den * lg_woba), sum(woba_den)) AS lg_woba
    FROM team_lines
    GROUP BY season, player_id, sport_id
)
SELECT * FROM team_lines
UNION ALL BY NAME
SELECT * FROM level_lines;

CREATE OR REPLACE VIEW batting_stats AS
WITH r AS (SELECT *, {_BATTING_RATES} FROM batting_lines)
SELECT r.*, w.whiff_pct,
    age - lg_age                                         AS age_vs_lg,
    safe_div(woba_num, woba_den)                         AS woba,
    100 * (1 + safe_div(wraa, lg_runs))                  AS wrc_plus,
    100 * (safe_div(obp, lg_obp) + safe_div(slg, lg_slg) - 1) AS ops_plus,
    100 * safe_div(iso, lg_iso)                          AS iso_plus,
    100 * safe_div(k_pct, lg_k_pct)                      AS k_pct_plus,
    100 * safe_div(bb_pct, lg_bb_pct)                    AS bb_pct_plus
FROM r
LEFT JOIN whiff_rates w
       ON w.season = r.season AND w.player_id = r.player_id AND w.sport_id = r.sport_id
      AND w.grp = 'hitting' AND r.grain = 'level';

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
SELECT r.*, w.whiff_pct,
    k_pct - bb_pct                          AS k_bb_pct,
    age - lg_age                            AS age_vs_lg,
    100 * safe_div(era, lg_era)             AS era_minus,
    100 * safe_div(fip, lg_era)             AS fip_minus,  -- リーグ全体の FIP は ERA と一致するよう定数を決めている
    100 * safe_div(k_pct, lg_k_pct)         AS k_pct_plus,
    100 * safe_div(bb_pct, lg_bb_pct)       AS bb_pct_plus
FROM r
LEFT JOIN whiff_rates w
       ON w.season = r.season AND w.player_id = r.player_id AND w.sport_id = r.sport_id
      AND w.grp = 'pitching' AND r.grain = 'level';
"""

LEAGUE_AVG = [
    "DELETE FROM league_avg_batting WHERE season = $season",
    f"""
    INSERT INTO league_avg_batting BY NAME
    WITH b AS (
        SELECT b.*, coalesce(p.primary_pos = 'P', false) AS is_pitcher
        FROM season_batting b
        LEFT JOIN players p USING (player_id)
        WHERE b.season = $season AND b.league_id IS NOT NULL
    ),
    t AS (  -- 平均の母集団：野手（投手を除く）
        SELECT season, league_id, any_value(sport_id) AS sport_id,
               sum(pa)::BIGINT AS pa, safe_div(sum(pa * age), sum(pa)) AS avg_age,
               sum(h)::BIGINT AS h, sum(ab)::BIGINT AS ab, sum(doubles)::BIGINT AS doubles, sum(triples)::BIGINT AS triples,
               sum(hr)::BIGINT AS hr, sum(bb)::BIGINT AS bb, sum(ibb)::BIGINT AS ibb, sum(hbp)::BIGINT AS hbp,
               sum(sf)::BIGINT AS sf, sum(so)::BIGINT AS so
        FROM b WHERE NOT is_pitcher
        GROUP BY season, league_id
    ),
    runs AS (
        SELECT season, league_id, sum(r) AS r, sum(tbf) AS tbf, sum(outs) AS outs
        FROM season_pitching
        WHERE season = $season AND league_id IS NOT NULL
        GROUP BY season, league_id
    ),
    env AS (  -- 得点の環境：全打者（投手の打席も実際の得点に含まれるため）
        SELECT season, league_id,
               safe_div(any_value(r.r), any_value(r.tbf)) AS r_pa,
               safe_div(any_value(r.r), any_value(r.outs)) AS r_out,
               safe_div(any_value(r.r), any_value(r.tbf)) * sum(b.pa) AS runs,
               sum(b.h + b.bb + b.hbp - b.hr)::DOUBLE AS a,
               sum(1.4 * (b.h + b.doubles + 2 * b.triples + 3 * b.hr) - 0.6 * b.h - 3 * b.hr
                   + 0.1 * (b.bb + b.hbp))::DOUBLE AS b0,
               sum(b.ab - b.h + b.sf + b.sh)::DOUBLE AS c,
               sum(b.hr)::DOUBLE AS d
        FROM b JOIN runs r USING (season, league_id)
        GROUP BY season, league_id
    ),
    lw AS (  -- B の係数 m を、BsR = 実際の得点 になるように決める
        SELECT *, m * b0 AS bsr_b
        FROM (SELECT *, safe_div((runs - d) * c, b0 * (a - (runs - d))) AS m FROM env)
    ),
    rv AS (  -- 各イベントの得点価値（平均との差で測ったアウトとの差）。尺度を合わせる前
        -- BsR の偏微分は「絶対的な」価値で、アウトは −0.1 前後にしかならない。平均との差で測るには、
        -- アウト1つで失う得点機会（リーグの得点 ÷ アウト数）をアウトの価値から引く（= 各イベントに足す）。
        SELECT season, league_id, r_pa,
               bsr_run_value(a, bsr_b, c, 1, 0.1 * m, 0) + r_out AS rv_bb,
               bsr_run_value(a, bsr_b, c, 1, 0.1 * m, 0) + r_out AS rv_hbp,
               bsr_run_value(a, bsr_b, c, 1, 0.8 * m, 0) + r_out AS rv_1b,
               bsr_run_value(a, bsr_b, c, 1, 2.2 * m, 0) + r_out AS rv_2b,
               bsr_run_value(a, bsr_b, c, 1, 3.6 * m, 0) + r_out AS rv_3b,
               bsr_run_value(a, bsr_b, c, 0, 2.0 * m, 1) + r_out AS rv_hr
        FROM lw
    ),
    j AS (
        SELECT t.*, rv.* EXCLUDE (season, league_id), {_BATTING_RATES},
               safe_div(rv_bb * (bb - ibb) + rv_hbp * hbp + rv_1b * (h - doubles - triples - hr)
                        + rv_2b * doubles + rv_3b * triples + rv_hr * hr,
                        ab + bb - ibb + sf + hbp) AS raw_woba
        FROM t LEFT JOIN rv USING (season, league_id)
    )
    SELECT season, sport_id, league_id, pa, avg_age,
           avg, obp, slg, ops, iso, babip, k_pct, bb_pct, hr_pct,
           r_pa,
           safe_div(obp, raw_woba)          AS woba_scale,
           raw_woba * woba_scale            AS woba,  -- = 野手の出塁率
           rv_bb  * woba_scale AS w_bb,  rv_hbp * woba_scale AS w_hbp,
           rv_1b  * woba_scale AS w_1b,  rv_2b  * woba_scale AS w_2b,
           rv_3b  * woba_scale AS w_3b,  rv_hr  * woba_scale AS w_hr
    FROM j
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
    discipline: list[dict],
    statcast: list[dict],
    arsenal: list[dict],
) -> None:
    """その年度のデータを入れ替える（再実行しても重複しない）。1つのトランザクションで行う。"""
    con.begin()
    try:
        con.execute("DELETE FROM teams WHERE season = ?", [season])
        con.execute("DELETE FROM season_batting WHERE season = ?", [season])
        con.execute("DELETE FROM season_pitching WHERE season = ?", [season])
        for table in ("plate_discipline", "statcast_season", "pitch_arsenal"):
            con.execute(f"DELETE FROM {table} WHERE season = ?", [season])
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
        _insert(con, "plate_discipline", DISCIPLINE_COLS, discipline)
        _insert(con, "statcast_season", STATCAST_COLS, statcast)
        _insert(con, "pitch_arsenal", ARSENAL_COLS, arsenal)
        _update_league_avg(con, season)
        con.commit()
    except Exception:
        con.rollback()
        raise


def _update_league_avg(con: duckdb.DuckDBPyConnection, season: int) -> None:
    for sql in LEAGUE_AVG:
        con.execute(sql, {"season": season})


def rebuild_league_avg(con: duckdb.DuckDBPyConnection, season: int) -> None:
    """保存済みの成績からその年度のリーグ平均だけを作り直す（API には問い合わせない）。

    リーグ平均や wOBA の計算方法を変えたときに使う。選手マスタ（primary_pos）も使うので、
    選手マスタの更新後に呼ぶ。
    """
    con.begin()
    try:
        _update_league_avg(con, season)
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
