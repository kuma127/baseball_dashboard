"""MLB Stats API (statsapi.mlb.com) の取得と整形。

調査で確認した仕様:
- yearByYear 成績は leagueListId=mlb_milb で MLB とマイナー全階層を1回で取得できる
  (sportIds=1,11,... を並べても MLB しか返らない)。
- 返ってくる行には次の3種類がある。保存するのは「チーム別の行」だけにし、合算は後で計算する。
    * チーム別の行: team あり
    * 同じ階層の複数球団の合算行: team なし, numTeams あり, sport あり
    * マイナー全体の合算行: team なし, sport なし
- 投球回は "77.1" 形式なので、計算にはアウト数 (outs) を使う。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

BASE_URL = "https://statsapi.mlb.com/api/v1"
USER_AGENT = "baseball-dashboard/0.1"

# sport_id → 階層ラベル。2021年のマイナー再編をまたいでも sport_id 基準で統一できる。
LEVELS: dict[int, str] = {
    1: "MLB",
    11: "AAA",
    12: "AA",
    13: "A+",
    14: "A",
    15: "A-",  # Short-Season A。2020年まで
    16: "Rk",
}
LEVEL_ORDER = {sid: i for i, sid in enumerate([16, 15, 14, 13, 12, 11, 1])}  # 低い順

# API の sport_id → LEVELS の sport_id。2019〜2020年の Pioneer League と Appalachian League は
# Rookie Advanced (5442) という別の ID で返る（2018年以前は 16）。年度間で揃え、同じ年の Rk を
# 1つに合算できるよう 16 として扱う。
SPORT_ID_ALIASES = {5442: 16}

# 取り込まないリーグ。メキシカンリーグ (125) は2020年まで AAA 扱いで返るが、MLB の傘下ではない。
# parentOrgId はコミッショナー事務局の ID が入っているので、親球団の有無では見分けられない。
EXCLUDED_LEAGUES = {125}

# マイナーのシーズンが中止になった年度（球団一覧は返るが、成績はない）
MINORS_CANCELLED_SEASONS = {2020}


def canonical_sport_id(row: dict) -> int | None:
    """API の応答（球団や成績の行）の sport_id を LEVELS のものに揃える。対象外なら None。"""
    if row.get("league", {}).get("id") in EXCLUDED_LEAGUES:
        return None
    sport_id = row.get("sport", {}).get("id")
    sport_id = SPORT_ID_ALIASES.get(sport_id, sport_id)
    return sport_id if sport_id in LEVELS else None


# ---------------------------------------------------------------- リクエスト間隔の制御
#
# 利用規約（http://gdx.mlb.com/components/copyright.txt）では「個人的・非商用・大量取得でない利用」
# のみ許可されている。公表された回数制限はないが、負荷をかけないよう全リクエストの間隔を空ける。
# スレッドから同時に呼ばれても、プロセス全体で min_interval 秒に1回までにする。

DEFAULT_MIN_INTERVAL = 1.0  # 秒
MAX_RETRY_WAIT = 60.0  # 秒

_min_interval = DEFAULT_MIN_INTERVAL
_throttle_lock = threading.Lock()
_last_request_at = 0.0


def set_min_interval(seconds: float) -> None:
    """リクエストの最小間隔（秒）を変える。"""
    global _min_interval
    _min_interval = max(0.0, seconds)


def _wait_turn() -> None:
    global _last_request_at
    with _throttle_lock:
        wait = _last_request_at + _min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.monotonic()


def get_json(path: str, params: dict[str, Any] | None = None, retries: int = 4) -> dict:
    """GET してJSONを返す。失敗時は待ち時間を延ばしながら再試行する（2, 4, 8秒…）。

    429（リクエスト過多）や 503 で Retry-After が返ってきた場合は、その秒数だけ待つ。
    404 などのクライアントエラーは再試行しても結果が変わらないので、すぐに例外を投げる。
    """
    url = f"{BASE_URL}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(retries):
        _wait_turn()
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                return json.load(res)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == retries - 1:
                raise
            retry_after = e.headers.get("Retry-After", "")
            wait = float(retry_after) if retry_after.isdigit() else 2 ** (attempt + 1)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == retries - 1:
                raise
            wait = 2 ** (attempt + 1)
        time.sleep(min(wait, MAX_RETRY_WAIT))
    raise AssertionError("unreachable")


# ---------------------------------------------------------------- 取得


def search_players(name: str) -> list[dict]:
    return get_json("/people/search", {"names": name}).get("people", [])


def fetch_person(player_id: int) -> dict:
    return get_json(f"/people/{player_id}")["people"][0]


def fetch_year_by_year(player_id: int, group: str) -> list[dict]:
    """group は "hitting" か "pitching"。生の splits を返す。"""
    data = get_json(
        f"/people/{player_id}/stats",
        {"stats": "yearByYear", "group": group, "leagueListId": "mlb_milb"},
    )
    return data["stats"][0]["splits"] if data.get("stats") else []


def fetch_transactions(player_id: int) -> list[dict]:
    return get_json("/transactions", {"playerId": player_id}).get("transactions", [])


def fetch_teams(season: int) -> list[dict]:
    """その年度の MLB とマイナー各階層の球団一覧。球団名と階層は年度ごとに変わりうる。"""
    sport_ids = ",".join(str(s) for s in [*LEVELS, *SPORT_ID_ALIASES])
    return get_json("/teams", {"sportIds": sport_ids, "season": season}).get("teams", [])


def normalize_teams(teams: list[dict]) -> dict[int, dict]:
    """team_id → {name, sport_id, level, league_id, league, parent_org_id, abbreviation, location, venue, division}"""
    out = {}
    for t in teams:
        sport_id = canonical_sport_id(t)
        if sport_id is None:
            continue
        out[t["id"]] = {
            "name": t["name"],
            "sport_id": sport_id,
            "level": LEVELS[sport_id],
            "league_id": t.get("league", {}).get("id"),
            "league": t.get("league", {}).get("name"),
            "parent_org_id": t.get("parentOrgId", t["id"] if sport_id == 1 else None),
            "abbreviation": t.get("abbreviation"),
            "location": t.get("locationName"),
            "venue": t.get("venue", {}).get("name"),
            "division": t.get("division", {}).get("name"),
        }
    return out


STATS_GROUPS = ("hitting", "pitching")
PEOPLE_BATCH = 100  # /people で1回に指定する人数


def fetch_sport_team_stats(sport_id: int, season: int) -> dict[str, list[dict]]:
    """その階層の全選手のチーム別成績。{"hitting": 生の splits, "pitching": 生の splits} を返す。

    /stats を sportId で呼ぶと1回で全員分が取れるが、複数球団に所属した選手は合算の1行
    （チームは1つだけ）になる。その選手だけ /people の stats で取り直し、チーム別の行に置き換える。
    チームごとに /stats?teamId= を呼ぶ方法と、2019年の全階層で同じ結果になることを確認済み（issue #7）。
    sport_id は API 側の ID（5442 を含む）。
    """
    out: dict[str, list[dict]] = {g: [] for g in STATS_GROUPS}
    multi: set[tuple[str, int]] = set()  # 複数球団に所属した (group, player_id)
    for group in STATS_GROUPS:
        data = get_json(
            "/stats",
            {
                "stats": "season", "group": group, "sportId": sport_id, "season": season,
                "playerPool": "ALL", "limit": 10000,
            },
        )
        stats = data["stats"][0] if data.get("stats") else {"splits": []}
        splits = stats["splits"]
        if len(splits) != stats.get("totalSplits", len(splits)):
            raise RuntimeError(f"成績が途中で切れている（sport {sport_id} {group}: {len(splits)}/{stats['totalSplits']}）")
        for sp in splits:
            if sp.get("numTeams", 1) > 1:
                multi.add((group, sp["player"]["id"]))
            else:
                out[group].append(sp)

    found: set[tuple[str, int]] = set()
    ids = sorted({pid for _, pid in multi})
    for i in range(0, len(ids), PEOPLE_BATCH):
        hydrate = f"stats(group=[{','.join(STATS_GROUPS)}],type=[season],season={season},sportId={sport_id})"
        data = get_json(
            "/people", {"personIds": ",".join(map(str, ids[i : i + PEOPLE_BATCH])), "hydrate": hydrate}
        )
        for person in data.get("people", []):
            for st in person.get("stats", []):
                key = (st["group"]["displayName"], person["id"])
                if key not in multi:
                    continue  # 打撃と投球の片方だけ複数球団の選手。1球団の側は上で取得済み
                rows = [sp | {"player": {"id": person["id"]}} for sp in st["splits"] if "team" in sp]
                if rows:
                    out[key[0]] += rows
                    found.add(key)
    if multi - found:
        raise RuntimeError(f"チーム別の成績が取れなかった選手がいる（sport {sport_id}）: {sorted(multi - found)[:5]}")
    return out


def _fetch_all_splits(stats: str, group: str, sport_id: int, season: int, **extra: Any) -> list[dict]:
    """/stats で全選手分の splits を1回で取る。"""
    data = get_json(
        "/stats",
        {
            "stats": stats, "group": group, "sportId": sport_id, "season": season,
            "playerPool": "ALL", "limit": 10000, "gameType": "R",
        }
        | extra,
    )
    return data["stats"][0]["splits"] if data.get("stats") else []


def fetch_discipline(sport_id: int, season: int) -> dict[str, list[dict]]:
    """その階層の全選手のスイング数と空振り数（seasonAdvanced）。複数球団の選手は合算の1行。"""
    return {g: _fetch_all_splits("seasonAdvanced", g, sport_id, season) for g in STATS_GROUPS}


# Statcast 系の指標は MLB だけ取る（issue #9）。マイナーの sport_id を指定しても値は返るが、
# metricAverages は指定を無視して MLB の値を返し、expectedStatistics は実際の打率より .25 ほど低い無効な値になる。
STATCAST_SPORT_ID = 1


def fetch_statcast(season: int) -> dict[str, dict[str, list[dict]]]:
    """MLB の全選手の期待値（xwOBA など）、打球速度、バレル。{group: {種類: splits}}

    打球速度とバレルは打者だけ取る。投手の打球速度にはファウルも含まれ、Savant より平均 6.5 mph 低い。
    投手のバレルは、一括でも選手単位でも API がエラー (500) を返す。
    """
    sid = STATCAST_SPORT_ID
    return {
        g: {
            "expected": _fetch_all_splits("expectedStatistics", g, sid, season),
        }
        | {
            m: _fetch_all_splits("metricAverages", g, sid, season, metrics=m)
            for m in (("launchSpeed", "barreledBall") if g == "hitting" else ())
        }
        for g in STATS_GROUPS
    }


def fetch_pitch_arsenals(player_ids: list[int], season: int) -> list[dict]:
    """MLB の投手の球種ごとの割合と球速。/people の応答（stats 付き）を返す。"""
    hydrate = f"stats(group=[pitching],type=[pitchArsenal],season={season},sportId={STATCAST_SPORT_ID},gameType=R)"
    out = []
    for i in range(0, len(player_ids), PEOPLE_BATCH):
        ids = ",".join(map(str, player_ids[i : i + PEOPLE_BATCH]))
        out += get_json("/people", {"personIds": ids, "hydrate": hydrate}).get("people", [])
    return out


def fetch_sport_players(sport_id: int, season: int) -> list[dict]:
    """その年度にその階層に登録された選手の一覧（選手マスタ用）。"""
    return get_json(f"/sports/{sport_id}/players", {"season": season}).get("people", [])


def fetch_people(player_ids: list[int]) -> list[dict]:
    """選手情報をまとめて取得する（1回あたり最大100人程度にする）。"""
    ids = ",".join(str(i) for i in player_ids)
    return get_json("/people", {"personIds": ids}).get("people", [])


def fetch_transactions_range(start_date: str, end_date: str) -> list[dict]:
    """期間内の全移籍記録（日付は YYYY-MM-DD）。1日あたり数百件あるので月単位で呼ぶ。"""
    data = get_json("/transactions", {"startDate": start_date, "endDate": end_date})
    return data.get("transactions", [])


# ---------------------------------------------------------------- 整形


def normalize_person(p: dict) -> dict:
    return {
        "player_id": p["id"],
        "name": p["fullName"],
        "birth_date": p.get("birthDate"),
        "bats": p.get("batSide", {}).get("code"),
        "throws": p.get("pitchHand", {}).get("code"),
        "primary_pos": p.get("primaryPosition", {}).get("abbreviation"),
        "draft_year": p.get("draftYear"),
        "mlb_debut": p.get("mlbDebutDate"),
        "active": p.get("active"),
    }


def _team_rows(splits: list[dict]) -> list[dict]:
    """チーム別の行だけを残し、対象の階層 (LEVELS) に絞る。"""
    rows = []
    for sp in splits:
        if "team" not in sp or canonical_sport_id(sp) is None:
            continue
        rows.append(sp)
    return rows


def _base(sp: dict) -> dict:
    sport_id = canonical_sport_id(sp)
    return {
        "season": int(sp["season"]),
        "sport_id": sport_id,
        "level": LEVELS[sport_id],
        "league_id": sp.get("league", {}).get("id"),
        "league": sp.get("league", {}).get("name"),
        "team_id": sp["team"]["id"],
        "team": sp["team"]["name"],
        "player_id": sp.get("player", {}).get("id"),
        "age": sp["stat"].get("age"),
    }


def normalize_batting(splits: list[dict]) -> list[dict]:
    out = []
    for sp in _team_rows(splits):
        s = sp["stat"]
        out.append(
            _base(sp)
            | {
                "g": s.get("gamesPlayed", 0),
                "pa": s.get("plateAppearances", 0),
                "ab": s.get("atBats", 0),
                "h": s.get("hits", 0),
                "doubles": s.get("doubles", 0),
                "triples": s.get("triples", 0),
                "hr": s.get("homeRuns", 0),
                "bb": s.get("baseOnBalls", 0),
                "ibb": s.get("intentionalWalks", 0),
                "hbp": s.get("hitByPitch", 0),
                "so": s.get("strikeOuts", 0),
                "sf": s.get("sacFlies", 0),
                "sh": s.get("sacBunts", 0),
                "sb": s.get("stolenBases", 0),
                "cs": s.get("caughtStealing", 0),
            }
        )
    return out


def normalize_pitching(splits: list[dict]) -> list[dict]:
    out = []
    for sp in _team_rows(splits):
        s = sp["stat"]
        out.append(
            _base(sp)
            | {
                "g": s.get("gamesPitched", 0),
                "gs": s.get("gamesStarted", 0),
                "outs": s.get("outs", 0),
                "tbf": s.get("battersFaced", 0),
                "ab": s.get("atBats", 0),
                "sf": s.get("sacFlies", 0),
                "h": s.get("hits", 0),
                "hr": s.get("homeRuns", 0),
                "bb": s.get("baseOnBalls", 0),
                "ibb": s.get("intentionalWalks", 0),
                "hbp": s.get("hitBatsmen", 0),
                "so": s.get("strikeOuts", 0),
                "er": s.get("earnedRuns", 0),
                "r": s.get("runs", 0),
            }
        )
    return out


# 1打席あたりのスイング数がこれより少ないリーグは、全球を計測していないとみなす。計測済みのリーグは 1.5〜1.9、
# 2019年のコンプレックスリーグ（AZL・GCL・DSL）は 1.1〜1.3 で、空振り率も45%前後と不自然に高い。
MIN_SWINGS_PER_PA = 1.4


def normalize_discipline(raw: dict[str, list[dict]], season: int) -> list[dict]:
    """fetch_discipline の結果を整形する。計測が不完全なリーグの行は除く。"""
    out = []
    for group, splits in raw.items():
        volume = "plateAppearances" if group == "hitting" else "battersFaced"
        rows = [
            {
                "season": season,
                "player_id": sp["player"]["id"],
                "grp": group,
                "sport_id": canonical_sport_id(sp),
                "league_id": sp.get("league", {}).get("id") or 0,
                "volume": sp["stat"].get(volume, 0),
                "swings": sp["stat"].get("totalSwings", 0),
                "whiffs": sp["stat"].get("swingAndMisses", 0),
            }
            for sp in splits
            if canonical_sport_id(sp) is not None
        ]
        totals: dict[int, list[int]] = {}
        for r in rows:
            t = totals.setdefault(r["league_id"], [0, 0])
            t[0] += r["swings"]
            t[1] += r["volume"]
        out += [r for r in rows if totals[r["league_id"]][0] >= MIN_SWINGS_PER_PA * totals[r["league_id"]][1] > 0]
    return out


def _to_float(value: Any) -> float | None:
    """".312" のような文字列を数値にする。値がないとき（".---" など）は None。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def normalize_statcast(raw: dict[str, dict[str, list[dict]]], season: int) -> list[dict]:
    out = []
    for group, kinds in raw.items():
        rows: dict[int, dict] = {}

        def row(sp: dict) -> dict:
            pid = sp["player"]["id"]
            return rows.setdefault(pid, {"season": season, "player_id": pid, "grp": group})

        for sp in kinds["expected"]:
            s = sp["stat"]
            row(sp).update(
                xba=_to_float(s.get("avg")), xslg=_to_float(s.get("slg")),
                xwoba=_to_float(s.get("woba")), xwobacon=_to_float(s.get("wobaCon")),
            )
        for sp in kinds.get("launchSpeed", []):
            m = sp["stat"]["metric"]
            row(sp).update(bbe=sp.get("numOccurrences"), ev_avg=m.get("averageValue"), ev_max=m.get("maxValue"))
        for sp in kinds.get("barreledBall", []):  # 打球のうちバレルの割合。小数2桁（1%単位）に丸めた値で返る
            row(sp).update(barrel_pct=sp["stat"]["metric"].get("averageValue"))
        out += rows.values()
    return out


def normalize_pitch_arsenals(people: list[dict], season: int) -> list[dict]:
    return [
        {
            "season": season,
            "player_id": p["id"],
            "pitch_type": sp["stat"]["type"]["code"],
            "pitch_name": sp["stat"]["type"].get("description"),
            "pitches": sp["stat"].get("count"),
            "pct": sp["stat"].get("percentage"),
            "speed_avg": sp["stat"].get("averageSpeed"),
        }
        for p in people
        for st in p.get("stats", [])
        for sp in st["splits"]
    ]


# ルール5ドラフトの指名は、2024年から R5 / R5M で記録される。それより前は、ドラフト当日の別の種別コードで
# 記録されている（説明文も "claimed off waivers" や "drafted"）ので、日付とコードで見分ける（issue #16）。
# 当日の CLW は50〜80人で、ほかの日は数人まで。例外は2015年の Edgar Olmos（本物のウェーバー）だけ確認している。
RULE5_DRAFT_DAYS = {
    "2015-12-10": "CLW",
    "2016-12-08": "CLW",
    "2017-12-14": "CLW",
    "2018-12-13": "CLW",
    "2019-12-12": "CLW",
    "2020-12-10": "CLW",
    "2021-12-08": "CLW",  # ロックアウトのため、マイナーフェーズだけ
    "2022-12-07": "CLW",
    "2023-12-06": "DR",
}


def classify_transaction(t: dict) -> str:
    """グラフに出すイベントの種類を判定する。対象外は "other"。"""
    code = t.get("typeCode")
    desc = t.get("description", "").lower()
    if "rehab assignment" in desc:
        return "rehab"
    if "injured list" in desc:
        return "il_activated" if "activated" in desc else "il_placed"
    if code in ("R5", "R5M") or RULE5_DRAFT_DAYS.get(t.get("date")) == code:  # ルール5ドラフト（R5M はマイナーフェーズ）
        return "rule5"
    if code == "TR":
        return "trade"
    if code in ("SE", "CU"):  # 契約選出 / 再昇格 → MLB 昇格
        return "call_up"
    if code == "OPT":
        return "optioned"
    if code == "ASG" and t.get("toTeam") and "invited" not in desc:
        # 球団への割り当て（キャンプ招待は除く）。アマチュアのチームも含まれるので、
        # 昇格・降格の判定とアマチュアの除外は bbdash.career で球団の階層を見て行う。
        return "assigned"
    # 契約 / FA 契約 / ドラフト / 独立リーグ等からの獲得（PUR・ACQ・OBT・CP。ACQ 以降は2026年から使われている）
    if code in ("SGN", "SFA", "DR", "PUR", "ACQ", "OBT", "CP"):
        return "signed"
    # --- 所属先が変わるもの（2025年の全記録を集計して追加）
    if code == "OUT":  # 40人枠から外してマイナーへ（ほぼ MLB → AAA）。実質的な降格
        return "outrighted"
    if code == "CLW":  # ウェーバーで他球団が獲得
        return "claimed"
    if code == "RTN":  # ルール5で獲得した選手の元球団への返却
        return "returned"
    # --- 所属先は変わらないが、イベントとして表示するもの
    if code == "DES":  # DFA（designated for assignment）
        return "dfa"
    if code == "REL":
        return "released"
    if code == "DFA":  # コード名に反して、中身は「FA を選択（elected free agency）」
        return "free_agent"
    if code == "RET":
        return "retired"
    # NUM（背番号変更）、SU（出場停止）、LON（海外リーグへのレンタル）、DEC（死去）、DEI（出場資格なし）、
    # IL 以外の SC（ステータス変更）などは対象外
    return "other"


def normalize_transactions(transactions: list[dict]) -> list[dict]:
    """同じ日・同じイベント・同じ移動元と移動先の重複記録は1件にまとめる（説明文の表記揺れは無視）。

    ルール5の指名には、同じ指名が移動元なしでも記録されていることがある（2020年など）。移動元のある記録を残す。
    """
    out = []
    seen = set()
    rule5_with_from = {
        (t.get("person", {}).get("id"), t.get("date"), t.get("toTeam", {}).get("id"))
        for t in transactions
        if t.get("fromTeam", {}).get("id") and classify_transaction(t) == "rule5"
    }
    for t in transactions:
        key = (
            t.get("person", {}).get("id"),
            t.get("date"),
            classify_transaction(t),
            t.get("fromTeam", {}).get("id"),
            t.get("toTeam", {}).get("id"),
        )
        if key[2] == "other":  # 分類対象外は説明文まで見て、別の記録を潰さないようにする
            key += (t.get("description"),)
        if key in seen:
            continue
        if key[2] == "rule5" and key[3] is None and (key[0], key[1], key[4]) in rule5_with_from:
            continue
        seen.add(key)
        out.append(
            {
                "transaction_id": t.get("id"),
                "player_id": t.get("person", {}).get("id"),
                "date": t.get("date"),
                "type_code": t.get("typeCode"),
                "event": classify_transaction(t),
                "from_team_id": t.get("fromTeam", {}).get("id"),
                "from_team": t.get("fromTeam", {}).get("name"),
                "to_team_id": t.get("toTeam", {}).get("id"),
                "to_team": t.get("toTeam", {}).get("name"),
                "description": t.get("description"),
            }
        )
    return sorted(out, key=lambda r: r["date"] or "")
