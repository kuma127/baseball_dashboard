"""画面から使う DuckDB のクエリ。結果は pandas.DataFrame で返す。

接続は読み取り専用で開く（バッチの実行中でも画面を使えるようにするため、呼び出しごとに開いて閉じる）。
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from bbdash.db import DEFAULT_DB_PATH
from bbdash.statsapi import LEVEL_ORDER, LEVELS


def level_rank_sql(col: str) -> str:
    """階層の高さ（大きいほど上。Rk=0 … MLB が最大）を求める SQL 式。col は sport_id の列。"""
    whens = " ".join(f"WHEN {sid} THEN {rank}" for sid, rank in LEVEL_ORDER.items())
    return f"CASE {col} {whens} END"


def level_name_sql(col: str) -> str:
    """level_rank_sql の値を階層ラベルに戻す SQL 式。"""
    whens = " ".join(f"WHEN {rank} THEN '{LEVELS[sid]}'" for sid, rank in LEVEL_ORDER.items())
    return f"CASE {col} {whens} END"


def _query(sql: str, params: list | None = None, db_path: Path = DEFAULT_DB_PATH) -> pd.DataFrame:
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        return con.execute(sql, params or []).df()
    finally:
        con.close()


def db_exists(db_path: Path = DEFAULT_DB_PATH) -> bool:
    return Path(db_path).exists()


def seasons(db_path: Path = DEFAULT_DB_PATH) -> list[int]:
    df = _query("SELECT DISTINCT season FROM teams ORDER BY season", db_path=db_path)
    return df["season"].tolist()


def search_players(text: str, limit: int = 100, db_path: Path = DEFAULT_DB_PATH) -> pd.DataFrame:
    """名前の部分一致で選手を探す。アクセント記号は無視する（"acuna" で "Acuña" に当たる）。

    返す列: player_id, name, primary_pos, bats, throws, birth_date,
            latest_season, latest_level, latest_team, top_level, first_season, last_season
    最新の所属は、最新年度でリハビリ以外の出場のうち最も高い階層。
    """
    sql = f"""
    WITH lines AS (
        SELECT player_id, season, sport_id, level, team_id, pa AS volume, rehab FROM season_batting
        UNION ALL
        SELECT player_id, season, sport_id, level, team_id, tbf AS volume, rehab FROM season_pitching
    ),
    ranked AS (
        SELECT l.*, {level_rank_sql('l.sport_id')} AS level_rank, t.name AS team,
               row_number() OVER (
                   PARTITION BY l.player_id
                   ORDER BY l.season DESC, (l.rehab IS NULL) DESC, {level_rank_sql('l.sport_id')} DESC, l.volume DESC
               ) AS rn
        FROM lines l
        LEFT JOIN teams t ON t.season = l.season AND t.team_id = l.team_id
    ),
    summary AS (
        SELECT player_id,
               min(season) AS first_season,
               max(season) AS last_season,
               max(level_rank) FILTER (WHERE rehab IS NULL) AS top_rank
        FROM ranked GROUP BY player_id
    )
    SELECT p.player_id, p.name, p.primary_pos, p.bats, p.throws, p.birth_date,
           r.season AS latest_season, r.level AS latest_level, r.team AS latest_team,
           {level_name_sql('s.top_rank')} AS top_level,
           s.first_season, s.last_season
    FROM players p
    JOIN ranked r ON r.player_id = p.player_id AND r.rn = 1
    JOIN summary s ON s.player_id = p.player_id
    WHERE strip_accents(lower(p.name)) LIKE '%' || strip_accents(lower(?)) || '%'
    ORDER BY s.top_rank DESC, s.last_season DESC, p.name
    LIMIT {int(limit)}
    """
    return _query(sql, [text.strip()], db_path=db_path)


def player(player_id: int, db_path: Path = DEFAULT_DB_PATH) -> dict | None:
    df = _query("SELECT * FROM players WHERE player_id = ?", [player_id], db_path=db_path)
    return None if df.empty else df.iloc[0].to_dict()


def batting(player_id: int, db_path: Path = DEFAULT_DB_PATH) -> pd.DataFrame:
    """batting_stats の行（チーム別と階層合算の両方）に球団名とリーグ名を付けたもの。"""
    return _stats("batting_stats", player_id, db_path)


def pitching(player_id: int, db_path: Path = DEFAULT_DB_PATH) -> pd.DataFrame:
    return _stats("pitching_stats", player_id, db_path)


def _stats(view: str, player_id: int, db_path: Path) -> pd.DataFrame:
    sql = f"""
    SELECT s.*, {level_rank_sql('s.sport_id')} AS level_rank,
           t.name AS team,
           lg.league
    FROM {view} s
    LEFT JOIN teams t ON t.season = s.season AND t.team_id = s.team_id
    LEFT JOIN (SELECT DISTINCT season, league_id, league FROM teams) lg
           ON lg.season = s.season AND lg.league_id = s.league_id
    WHERE s.player_id = ?
    ORDER BY s.season, level_rank, s.grain DESC, s.team_id
    """
    return _query(sql, [player_id], db_path=db_path)


def transactions(player_id: int, db_path: Path = DEFAULT_DB_PATH) -> pd.DataFrame:
    """軌跡に関わる移籍記録（other 以外）。"""
    sql = """
    SELECT date, event, type_code, from_team, from_level, to_team, to_level, description
    FROM transactions
    WHERE player_id = ? AND event <> 'other'
    ORDER BY date, transaction_id
    """
    return _query(sql, [player_id], db_path=db_path)


# Statcast の指標と、MLB 平均を出すときの重み（statcast_season と成績の列）
_STATCAST_WEIGHTS = {
    "ev_avg": "bbe", "barrel_pct": "bbe", "xwobacon": "(ab - so)",
    "xba": "ab", "xslg": "ab", "xwoba": "volume", "whiff_pct": "volume",
}


def statcast(player_id: int, group: str, db_path: Path = DEFAULT_DB_PATH) -> pd.DataFrame:
    """MLB での年度別 Statcast 指標。group は "hitting" か "pitching"。

    MLB 平均（lg_ の付く列）は打球数や打数で加重した平均。打撃は投手を除く（リーグ平均と同じ。issue #4）。
    avg は実際の打率（投手は被打率）。取り込み前の DB では空の DataFrame を返す。
    """
    view, volume = ("batting_stats", "pa") if group == "hitting" else ("pitching_stats", "tbf")
    avgs = ",\n               ".join(
        f"sum({c} * {w}) FILTER ({c} IS NOT NULL) / nullif(sum({w}) FILTER ({c} IS NOT NULL), 0) AS lg_{c}"
        for c, w in _STATCAST_WEIGHTS.items()
    )
    sql = f"""
    WITH m AS (
        SELECT c.*, s.{volume} AS volume, s.ab, s.so, s.whiff_pct, safe_div(s.h, s.ab) AS avg,
               {"s.slg" if group == "hitting" else "NULL::DOUBLE"} AS slg,
               p.primary_pos
        FROM statcast_season c
        JOIN {view} s ON s.season = c.season AND s.player_id = c.player_id AND s.sport_id = 1 AND s.grain = 'level'
        LEFT JOIN players p ON p.player_id = c.player_id
        WHERE c.grp = ?
    ),
    lg AS (
        SELECT season,
               {avgs}
        FROM m WHERE {"primary_pos IS DISTINCT FROM 'P'" if group == "hitting" else "true"}
        GROUP BY season
    )
    SELECT m.*, lg.* EXCLUDE (season) FROM m JOIN lg USING (season)
    WHERE m.player_id = ? ORDER BY m.season
    """
    try:
        return _query(sql, [group, player_id], db_path=db_path)
    except (duckdb.CatalogException, duckdb.BinderException):
        return pd.DataFrame()


def pitch_mix(player_id: int, db_path: Path = DEFAULT_DB_PATH) -> pd.DataFrame:
    """MLB での年度別の球種（割合の多い順）。取り込み前の DB では空の DataFrame を返す。"""
    sql = "SELECT * FROM pitch_arsenal WHERE player_id = ? ORDER BY season, pct DESC"
    try:
        return _query(sql, [player_id], db_path=db_path)
    except duckdb.CatalogException:
        return pd.DataFrame()


def affiliates(season: int, db_path: Path = DEFAULT_DB_PATH) -> pd.DataFrame:
    """その年度の全球団（MLB を含む）と、親球団（MLB 球団）の情報。

    返す列: team_id, name, sport_id, level, level_rank, league, location, venue, abbreviation,
            parent_id, parent, parent_abbr, parent_league, parent_division
    MLB 球団は自分自身が親球団になる。
    """
    sql = f"""
    SELECT t.team_id, t.name, t.sport_id, t.level, {level_rank_sql('t.sport_id')} AS level_rank,
           t.league, t.location, t.venue, t.abbreviation,
           p.team_id AS parent_id, p.name AS parent, p.abbreviation AS parent_abbr,
           p.league AS parent_league, p.division AS parent_division
    FROM teams t
    LEFT JOIN teams p ON p.season = t.season AND p.team_id = t.parent_org_id
    WHERE t.season = ?
    ORDER BY p.name, level_rank DESC, t.name
    """
    return _query(sql, [season], db_path=db_path)


def affiliate_changes(season: int, db_path: Path = DEFAULT_DB_PATH) -> pd.DataFrame | None:
    """前年度から親球団・階層・球団名が変わったマイナー球団と、増えた・なくなった球団。

    前年度の球団一覧が DB にないときは None を返す。
    返す列: team_id, name_prev, name, level_prev, level, parent_prev, parent, change
    """
    has_prev = _query("SELECT count(*) AS n FROM teams WHERE season = ?", [season - 1], db_path=db_path)
    if int(has_prev["n"].iloc[0]) == 0:
        return None
    sql = """
    WITH cur AS (
        SELECT t.team_id, t.name, t.level, t.sport_id, p.name AS parent
        FROM teams t LEFT JOIN teams p ON p.season = t.season AND p.team_id = t.parent_org_id
        WHERE t.season = ? AND t.sport_id <> 1
    ),
    prev AS (
        SELECT t.team_id, t.name, t.level, t.sport_id, p.name AS parent
        FROM teams t LEFT JOIN teams p ON p.season = t.season AND p.team_id = t.parent_org_id
        WHERE t.season = ? AND t.sport_id <> 1
    )
    SELECT coalesce(c.team_id, p.team_id) AS team_id,
           p.name AS name_prev, c.name,
           p.level AS level_prev, c.level,
           p.parent AS parent_prev, c.parent,
           CASE WHEN p.team_id IS NULL THEN 'new'
                WHEN c.team_id IS NULL THEN 'removed'
                ELSE 'changed' END AS change
    FROM cur c FULL OUTER JOIN prev p ON p.team_id = c.team_id
    WHERE p.team_id IS NULL OR c.team_id IS NULL
       OR c.parent IS DISTINCT FROM p.parent
       OR c.level IS DISTINCT FROM p.level
       OR c.name IS DISTINCT FROM p.name
    ORDER BY change, coalesce(c.parent, p.parent), coalesce(c.name, p.name)
    """
    return _query(sql, [season, season - 1], db_path=db_path)
