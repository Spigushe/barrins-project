"""Local, personal report: the most-played 1-mana creatures whose color
identity fits inside W/B/R/G (no blue), all-time and inside aggro clusters.

Not part of the scheduled Karn Tablets job (nothing is pushed to
barrins_api, nothing is exposed as an API contract) -- a manual analysis
tool, run by hand. Read-only: only SELECT queries, never writes.

Two rankings, same card pool (mana value 1, front face is a creature,
color identity a subset of {W, B, R, G} -- colorless included unless
--exclude-colorless):

1. All time, normalized by each deck's date. For every month, a card's play
   rate is (eligible decks playing it) / (eligible decks), where a deck is
   eligible for a card when it is dated on/after the card became available
   (first printing in a real release set -- see RELEASE_SET_TYPES; first
   sighting in a deck only when no release date is known) and its
   commanders' color identity covers the card's. Plays dated before
   availability (inconsistent deck dates) are ignored and counted in the
   report. The score is the average of those monthly rates over the months
   where the card had at least --min-eligible eligible decks. Busy months
   don't outweigh quiet ones and recent cards aren't penalized for missing
   years they didn't exist in.

2. Inside clusters identified as aggro. Karn Tablets' clusters
   (kt_run_archetypes) carry no aggro/midrange/control label and don't
   store which decks they contain, so:
   - a cluster is "aggro" when its representative mainboard has a
     count-weighted average nonland mana value <= --max-avg-mv and at
     least --min-creatures creatures (thresholds printed with every
     cluster's metrics in aggro_clusters.csv, to calibrate them);
   - its member decks are approximated as the decks dated inside the run's
     window whose command zone is contained in the archetype's commanders
     (a representative sideboard is an aggregate and may list several).
   Only the latest run per window_label of --window-kind is used. The same
   monthly normalization is then applied to that deck subset.

Usage (from the repo root, PowerShell):
    $env:REPORT_DATABASE_URL = "postgresql://<user>:<pwd>@<host>:5432/<db>"
    uv run --project apps/karn_tablets python `
        apps/karn_tablets/scripts/one_drop_report.py --top 30

DB URL: REPORT_DATABASE_URL, else KARN_TABLETS_DATABASE_URL_RO from
apps/karn_tablets/.env. The credential needs SELECT on bs_*, mj_cards and
mj_sets; the aggro section also needs SELECT on kt_* (Karn Tablets' own RO
credential is scoped to bs_*/mj_cards only) and is skipped with a warning
without it. mj_cards.legalities (current ban flag) is optional.

Output: scripts/outputs/one-drops-<date>/ (git-ignored) unless --out is
given -- report.md, all_time.csv, aggro.csv, aggro_clusters.csv.
"""

import argparse
import datetime as dt
import os
import sys
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from karn_tablets.extract import DUEL_COMMANDER_FORMAT, _with_sync_driver

APP_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_ROOT = Path(__file__).resolve().parent / "outputs"

COLOR_BITS = {"W": 1, "U": 2, "B": 4, "R": 8, "G": 16}
#: W/B/R/G -- the card's color identity must fit inside this mask.
ALLOWED_MASK = COLOR_BITS["W"] | COLOR_BITS["B"] | COLOR_BITS["R"] | COLOR_BITS["G"]
#: Set types whose release date is when a card actually became playable.
#: Excludes umbrella sets carrying one fixed date for years of printings
#: (Secret Lair is `box`, The List is `masters`, Store Championships and
#: Magic Online Promos are `promo`), plus funny/token/alchemy sets.
#: `masters` is reprint-only anyway. Online-only sets are excluded too.
RELEASE_SET_TYPES = [
    "expansion",
    "core",
    "draft_innovation",
    "commander",
    "starter",
    "duel_deck",
    "from_the_vault",
    "premium_deck",
    "spellbook",
    "arsenal",
    "planechase",
    "archenemy",
    "eternal",
]


# ─── Data access ──────────────────────────────────────────────────────────────


class DB:
    def __init__(self, url: str) -> None:
        self.engine = create_engine(_with_sync_driver(url), pool_pre_ping=True)

    def q(self, sql: str, params: dict | None = None) -> pd.DataFrame:
        with self.engine.connect() as conn:
            return pd.read_sql_query(text(sql), conn, params=params or {})


def load_candidates(db: DB) -> tuple[pd.DataFrame, str | None]:
    """Every 1-mana card whose front face is a creature, one row per name.

    `aliases` also carries the front face name, since a decklist may name a
    multi-face card by its front face only.
    """
    base = """
        SELECT DISTINCT ON (c.name) c.name AS card_name, c.face_name,
               c.type_line, c.color_identity{legal}
        FROM mj_cards c
        WHERE c.mana_value = 1
          AND (c.side IS NULL OR c.side = 'a')
          AND c.type_line LIKE '%Creature%'
        ORDER BY c.name, c.id
    """
    note = None
    try:
        df = db.q(base.format(legal=", c.legalities->>'duel' AS duel_legality"))
    except SQLAlchemyError as exc:
        note = f"statut banlist indisponible ({type(exc).__name__})"
        df = db.q(base.format(legal=""))
        df["duel_legality"] = None
    df["mask"] = df["color_identity"].apply(ci_mask)
    df["banned"] = df["duel_legality"].fillna("").str.lower() == "banned"
    return df, note


def load_card_meta(db: DB, names: list[str]) -> pd.DataFrame:
    """Front-face type line, mana value and color identity for raw decklist
    names, matched on `mj_cards.name` first, then on `face_name`.
    """
    if not names:
        return pd.DataFrame(
            columns=["card_name", "type_line", "mana_value", "color_identity"]
        )
    return db.q(
        """
        WITH q AS (SELECT DISTINCT unnest(CAST(:names AS text[])) AS n),
        m AS (
            SELECT q.n, 0 AS pri, c.id, c.side, c.type_line, c.mana_value,
                   c.color_identity
            FROM q JOIN mj_cards c ON c.name = q.n
            UNION ALL
            SELECT q.n, 1 AS pri, c.id, c.side, c.type_line, c.mana_value,
                   c.color_identity
            FROM q JOIN mj_cards c ON c.face_name = q.n
        )
        SELECT DISTINCT ON (n) n AS card_name, type_line, mana_value,
               color_identity
        FROM m
        ORDER BY n, pri, (side IS NULL OR side = 'a') DESC, id
        """,
        {"names": names},
    )


def load_release_dates(db: DB, names: list[str]) -> pd.Series:
    df = db.q(
        """
        SELECT c.name AS card_name, MIN(s.release_date) AS released
        FROM mj_cards c JOIN mj_sets s ON s.code = c.set_code
        WHERE c.name = ANY(CAST(:names AS text[]))
          AND s.type = ANY(CAST(:types AS text[]))
          AND NOT s.is_online_only
        GROUP BY c.name
        """,
        {"names": names, "types": RELEASE_SET_TYPES},
    )
    return pd.to_datetime(df.set_index("card_name")["released"])


def load_decks(db: DB, date_from: dt.date, date_to: dt.date) -> pd.DataFrame:
    """Every Duel Commander deck in range with its sorted command zone."""
    df = db.q(
        """
        SELECT d.id::text AS deck_id, d.date,
               COALESCE(
                   array_agg(dc.card_name ORDER BY dc.card_name)
                       FILTER (WHERE dc.card_name IS NOT NULL),
                   '{}'
               ) AS commanders
        FROM bs_decks d
        JOIN bs_tournaments t ON t.id = d.tournament_id
        LEFT JOIN bs_deck_cards dc
               ON dc.deck_id = d.id AND dc.board = 'sideboard'
        WHERE t.format = :format AND d.date BETWEEN :date_from AND :date_to
        GROUP BY d.id, d.date
        """,
        {"format": DUEL_COMMANDER_FORMAT, "date_from": date_from, "date_to": date_to},
    )
    df["date"] = pd.to_datetime(df["date"])
    df["commanders"] = df["commanders"].apply(lambda c: tuple(sorted(c)))
    return df


def load_plays(db: DB, names: list[str]) -> pd.DataFrame:
    """Mainboard rows naming one of `names`, all formats (filtered by the
    caller against the Duel Commander deck set).
    """
    return db.q(
        """
        SELECT DISTINCT dc.deck_id::text AS deck_id, dc.card_name
        FROM bs_deck_cards dc
        WHERE dc.board = 'mainboard'
          AND dc.card_name = ANY(CAST(:names AS text[]))
        """,
        {"names": names},
    )


def load_aggro_inputs(db: DB, window_kind: str) -> tuple[pd.DataFrame, str | None]:
    """Latest run per window_label of `window_kind`, one row per cluster."""
    try:
        df = db.q(
            """
            WITH runs AS (
                SELECT DISTINCT ON (r.window_label) r.id, r.window_label,
                       r.window_date_from, r.window_date_to, r.generated_at,
                       r.algorithm, r.pipeline_version, r.total_decks
                FROM kt_clustering_runs r
                WHERE r.format = :format AND r.window_kind::text = :kind
                ORDER BY r.window_label, r.generated_at DESC
            )
            SELECT runs.window_label, runs.window_date_from,
                   runs.window_date_to, runs.generated_at, runs.algorithm,
                   runs.pipeline_version, runs.total_decks,
                   ra.cluster_id, ra.deck_count, ra.share,
                   ra.representative_mainboard,
                   a.name AS archetype, a.commanders
            FROM runs
            JOIN kt_run_archetypes ra ON ra.run_id = runs.id
            JOIN kt_archetypes a ON a.id = ra.archetype_id
            ORDER BY runs.window_date_from, ra.deck_count DESC
            """,
            {"format": DUEL_COMMANDER_FORMAT, "kind": window_kind},
        )
    except SQLAlchemyError as exc:
        return pd.DataFrame(), f"tables kt_* illisibles ({type(exc).__name__})"
    if df.empty:
        return df, f"aucun run Karn Tablets pour window_kind={window_kind}"
    return df, None


# ─── Pure helpers ─────────────────────────────────────────────────────────────


def ci_mask(ci: object) -> int | None:
    """Color identity (list of letters) -> bitmask; None when unknown."""
    if ci is None or (isinstance(ci, float) and pd.isna(ci)):
        return None
    mask = 0
    for c in ci if isinstance(ci, list | tuple) else str(ci):
        mask |= COLOR_BITS.get(str(c), 0)
    return mask


def ci_label(mask: int) -> str:
    return "".join(c for c, b in COLOR_BITS.items() if mask & b) or "C"


def is_land(type_line: object) -> bool:
    return isinstance(type_line, str) and "Land" in type_line.split("//")[0]


def is_creature(type_line: object) -> bool:
    return isinstance(type_line, str) and "Creature" in type_line.split("//")[0]


def deck_masks(decks: pd.DataFrame, meta: pd.DataFrame) -> pd.Series:
    """Union of the commanders' color identities; None when the command
    zone is empty or one commander can't be resolved (partial identity
    would understate eligibility).
    """
    masks = meta.set_index("card_name")["color_identity"].apply(ci_mask).to_dict()

    def one(cmds: tuple[str, ...]) -> int | None:
        if not cmds or any(masks.get(c) is None for c in cmds):
            return None
        out = 0
        for c in cmds:
            out |= masks[c]
        return out

    return decks["commanders"].apply(one)


def monthly_rates(
    decks: pd.DataFrame,
    plays: pd.DataFrame,
    cards: pd.DataFrame,
    min_eligible: int,
) -> pd.DataFrame:
    """Per card: average monthly play rate among eligible decks.

    `decks`: deck_id, date, month, mask (int). `plays`: deck_id, card_name
    (canonical). `cards`: card_name, mask, available (Timestamp).
    """
    grid = decks.groupby(["date", "month", "mask"], as_index=False).agg(
        n=("deck_id", "size")
    )
    played = plays.merge(decks[["deck_id", "date", "month", "mask"]], on="deck_id")
    rows = []
    for card in cards.to_dict("records"):
        name, cmask, avail = card["card_name"], int(card["mask"]), card["available"]

        def eligible(df: pd.DataFrame, cmask: int = cmask, avail=avail) -> pd.Series:
            return (df["date"] >= avail) & ((df["mask"] & cmask) == cmask)

        e_m = grid[eligible(grid)].groupby("month")["n"].sum()
        mine = played[played["card_name"] == name]
        p_m = mine[eligible(mine)].groupby("month").size()
        p_m = p_m.reindex(e_m.index, fill_value=0)
        kept = e_m >= min_eligible
        rates = p_m[kept] / e_m[kept]
        rows.append(
            {
                "card_name": name,
                "avg_monthly_rate": rates.mean() if len(rates) else float("nan"),
                "months": int(kept.sum()),
                "peak_rate": rates.max() if len(rates) else float("nan"),
                "pooled_rate": p_m.sum() / e_m.sum() if e_m.sum() else float("nan"),
                "decks_playing": int(p_m.sum()),
                "eligible_decks": int(e_m.sum()),
                "first_played": mine["date"].min(),
                "last_played": mine["date"].max(),
            }
        )
    return pd.DataFrame(rows)


def cluster_metrics(
    clusters: pd.DataFrame, meta: pd.DataFrame, max_avg_mv: float, min_creatures: int
) -> pd.DataFrame:
    by_name = meta.set_index("card_name")
    out = []
    for row in clusters.to_dict("records"):
        nonland = mv_sum = mv_qty = creatures = one_drops = 0
        for name, qty in (row["representative_mainboard"] or {}).items():
            if name not in by_name.index:
                continue
            tl, mv = by_name.at[name, "type_line"], by_name.at[name, "mana_value"]
            if is_land(tl):
                continue
            nonland += qty
            if pd.notna(mv):
                mv_sum += qty * float(mv)
                mv_qty += qty
            if is_creature(tl):
                creatures += qty
                one_drops += qty if mv == 1 else 0
        avg_mv = mv_sum / mv_qty if mv_qty else float("nan")
        out.append(
            {
                "nonland": nonland,
                "avg_mv": avg_mv,
                "creatures": creatures,
                "creature_1_drops": one_drops,
                "is_aggro": bool(
                    mv_qty and avg_mv <= max_avg_mv and creatures >= min_creatures
                ),
            }
        )
    return pd.concat([clusters.reset_index(drop=True), pd.DataFrame(out)], axis=1)


def aggro_deck_ids(decks: pd.DataFrame, clusters: pd.DataFrame) -> pd.DataFrame:
    """Matches each aggro cluster to the decks of its window whose command
    zone is contained in the archetype's commanders. Subset, not equality:
    a representative sideboard is an aggregate and may list several
    commanders of a mixed cluster (e.g. three unrelated generals), none of
    which any single deck plays all together. Returns the clusters with a
    `matched_decks` count and the matched deck ids (one list per cluster).
    """
    clusters = clusters.copy()
    matched: list[list[str]] = []
    for row in clusters.to_dict("records"):
        key = frozenset(row["commanders"] or [])
        if not row["is_aggro"] or not key:
            matched.append([])
            continue
        frm = pd.Timestamp(row["window_date_from"])
        to = pd.Timestamp(row["window_date_to"])
        sel = decks[
            (decks["date"] >= frm)
            & (decks["date"] <= to)
            & decks["commanders"].apply(lambda c, k=key: bool(c) and set(c) <= k)
        ]
        matched.append(sel["deck_id"].tolist())
    clusters["matched_deck_ids"] = matched
    clusters["matched_decks"] = [len(m) for m in matched]
    return clusters


def md_table(df: pd.DataFrame) -> str:
    if df.empty:
        return "Aucune donnée."
    cols = list(df.columns)
    lines = [
        "| " + " | ".join(cols) + " |",
        "| " + " | ".join("---" for _ in cols) + " |",
    ]
    for _, row in df.iterrows():
        lines.append(
            "| "
            + " | ".join(
                "—" if pd.isna(v) else str(v).replace("|", "/") for v in row.tolist()
            )
            + " |"
        )
    return "\n".join(lines)


def ranking_view(ranked: pd.DataFrame, top: int) -> pd.DataFrame:
    view = ranked.head(top).copy()
    view.insert(0, "#", range(1, len(view) + 1))
    view["avg_monthly_rate"] = (view["avg_monthly_rate"] * 100).map("{:.1f} %".format)
    view["pooled_rate"] = (view["pooled_rate"] * 100).map("{:.1f} %".format)
    view["available"] = view["available"].dt.date
    view["banned"] = view["banned"].map({True: "oui", False: ""})
    return view[
        [
            "#",
            "card_name",
            "ci",
            "avg_monthly_rate",
            "months",
            "pooled_rate",
            "decks_playing",
            "available",
            "banned",
        ]
    ].rename(
        columns={
            "card_name": "Carte",
            "ci": "Identité",
            "avg_monthly_rate": "Taux mensuel moyen",
            "months": "Mois",
            "pooled_rate": "Taux global",
            "decks_playing": "Decks",
            "available": "Disponible",
            "banned": "Bannie",
        }
    )


def rank(rates: pd.DataFrame, cards: pd.DataFrame, min_months: int) -> pd.DataFrame:
    df = rates.merge(cards[["card_name", "ci", "available", "banned"]], on="card_name")
    df = df[(df["months"] >= min_months) & (df["decks_playing"] > 0)]
    return df.sort_values(
        ["avg_monthly_rate", "decks_playing"], ascending=False
    ).reset_index(drop=True)


# ─── Main ─────────────────────────────────────────────────────────────────────


def build_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Créatures à 1 mana en W/B/R/G les plus jouées (global, aggro)."
    )
    p.add_argument(
        "--date-from", type=dt.date.fromisoformat, default=dt.date(1990, 1, 1)
    )
    p.add_argument("--date-to", type=dt.date.fromisoformat, default=dt.date.today())
    p.add_argument("--top", type=int, default=30, help="lignes par classement")
    p.add_argument(
        "--min-eligible",
        type=int,
        default=20,
        help="decks éligibles minimum pour qu'un mois compte (classement global)",
    )
    p.add_argument(
        "--min-eligible-aggro",
        type=int,
        default=5,
        help="idem, pour le classement aggro",
    )
    p.add_argument(
        "--min-months",
        type=int,
        default=3,
        help="mois retenus minimum pour être classé",
    )
    p.add_argument("--exclude-colorless", action="store_true")
    p.add_argument(
        "--window-kind",
        choices=["banlist_period", "rolling_30d"],
        default="banlist_period",
        help="runs Karn Tablets utilisés pour les clusters",
    )
    p.add_argument("--max-avg-mv", type=float, default=2.4)
    p.add_argument("--min-creatures", type=int, default=22)
    p.add_argument("--out", help="dossier de sortie")
    return p.parse_args()


def main() -> None:
    load_dotenv(APP_ROOT / ".env")
    a = build_args()
    url = os.environ.get("REPORT_DATABASE_URL") or os.environ.get(
        "KARN_TABLETS_DATABASE_URL_RO"
    )
    if not url:
        sys.exit("REPORT_DATABASE_URL (ou KARN_TABLETS_DATABASE_URL_RO) non défini.")
    db = DB(url)
    print(f"> Base : {db.engine.url.host}/{db.engine.url.database}")
    notes: list[str] = []

    # Card pool
    cands, note = load_candidates(db)
    notes += [note] if note else []
    cands = cands[cands["mask"].notna()]
    cands = cands[(cands["mask"].astype(int) & ~ALLOWED_MASK) == 0]
    if a.exclude_colorless:
        cands = cands[cands["mask"].astype(int) != 0]
    cands["mask"] = cands["mask"].astype(int)
    cands["ci"] = cands["mask"].apply(ci_label)
    alias = dict(zip(cands["card_name"], cands["card_name"], strict=True))
    for name, face in zip(cands["card_name"], cands["face_name"], strict=True):
        if isinstance(face, str) and face not in alias:
            alias[face] = name
    print(f"> {len(cands)} créatures à 1 mana en W/B/R/G")

    # Decks and their color identity
    decks = load_decks(db, a.date_from, a.date_to)
    if decks.empty:
        sys.exit(
            f"Aucun deck {DUEL_COMMANDER_FORMAT} entre {a.date_from} et {a.date_to}."
        )
    commander_names = sorted({c for cmds in decks["commanders"] for c in cmds})
    decks["mask"] = deck_masks(decks, load_card_meta(db, commander_names))
    unknown = int(decks["mask"].isna().sum())
    decks = decks[decks["mask"].notna()].copy()
    decks["mask"] = decks["mask"].astype(int)
    decks["month"] = decks["date"].dt.to_period("M").dt.to_timestamp()
    print(f"> {len(decks)} decks ({unknown} écartés : identité du commandant inconnue)")

    # Plays, canonicalized, restricted to the Duel Commander deck set
    plays = load_plays(db, sorted(alias))
    plays["card_name"] = plays["card_name"].map(alias)
    plays = plays[plays["deck_id"].isin(decks["deck_id"])].drop_duplicates()

    # Availability: first real printing. First sighting in a deck is only a
    # fallback when no release date is known -- some bs_decks rows carry
    # dates that predate the cards they list (e.g. 2002-dated decks), and
    # trusting them would count years of 0 % before a card existed. Plays
    # dated before availability are left out (never eligible) and counted.
    cards = cands[cands["card_name"].isin(plays["card_name"])].copy()
    released = load_release_dates(db, cards["card_name"].tolist())
    dated_plays = plays.merge(decks[["deck_id", "date"]], on="deck_id")
    first_seen = dated_plays.groupby("card_name")["date"].min()
    cards["available"] = (
        cards["card_name"].map(released).fillna(cards["card_name"].map(first_seen))
    )
    early = dated_plays["date"] < dated_plays["card_name"].map(
        cards.set_index("card_name")["available"]
    )
    if early.any():
        notes.append(
            f"{int(early.sum())} apparition(s) ignorée(s) car datée(s) avant la "
            f"sortie de la carte ({dated_plays.loc[early, 'deck_id'].nunique()} "
            "deck(s) aux dates incohérentes)."
        )

    print("> Classement global…")
    all_time = rank(
        monthly_rates(decks, plays, cards, a.min_eligible), cards, a.min_months
    )

    print("> Clusters aggro…")
    clusters, note = load_aggro_inputs(db, a.window_kind)
    aggro = pd.DataFrame()
    aggro_ids: set[str] = set()
    if note:
        notes.append(note)
    else:
        names = sorted(
            {n for m in clusters["representative_mainboard"] for n in (m or {})}
        )
        clusters = cluster_metrics(
            clusters, load_card_meta(db, names), a.max_avg_mv, a.min_creatures
        )
        clusters = aggro_deck_ids(decks, clusters)
        aggro_ids = {d for ids in clusters["matched_deck_ids"] for d in ids}
        aggro_decks = decks[decks["deck_id"].isin(aggro_ids)]
        aggro = rank(
            monthly_rates(
                aggro_decks,
                plays[plays["deck_id"].isin(aggro_ids)],
                cards,
                a.min_eligible_aggro,
            ),
            cards,
            a.min_months,
        )
        aggro = aggro.merge(
            all_time[["card_name", "avg_monthly_rate"]].rename(
                columns={"avg_monthly_rate": "all_time_rate"}
            ),
            on="card_name",
            how="left",
        )

    out = Path(a.out) if a.out else DEFAULT_OUTPUT_ROOT / f"one-drops-{dt.date.today()}"
    out.mkdir(parents=True, exist_ok=True)
    all_time.to_csv(out / "all_time.csv", index=False)
    if not clusters.empty:
        clusters.drop(columns=["matched_deck_ids", "representative_mainboard"]).to_csv(
            out / "aggro_clusters.csv", index=False
        )
        aggro.to_csv(out / "aggro.csv", index=False)

    # Report
    md = [
        "# Créatures à 1 mana en W/B/R/G — Duel Commander",
        f"Généré le {dt.date.today()}, decks du {decks['date'].min().date()} "
        f"au {decks['date'].max().date()} : {len(decks)} decks sur "
        f"{decks['month'].nunique()} mois. Pool : {len(cands)} créatures "
        f"({'incolores exclues' if a.exclude_colorless else 'incolores incluses'}), "
        f"{len(cards)} jouées au moins une fois.",
        "## Méthode",
        "- Un deck est éligible pour une carte s'il est daté après sa "
        "disponibilité (première impression dans un vrai set de sortie, hors "
        "Secret Lair, The List et promos, "
        "ou première apparition en deck si la date de sortie est inconnue) et "
        "si l'identité de ses commandants couvre celle de la carte.",
        "- Taux mensuel = decks éligibles qui la jouent / decks éligibles, "
        "pour chaque mois ayant au moins "
        f"{a.min_eligible} decks éligibles ({a.min_eligible_aggro} pour "
        "l'aggro). Le score est la moyenne de ces taux mensuels ; une carte "
        f"doit compter au moins {a.min_months} mois pour être classée.",
        "- Taux global = même ratio, tous mois confondus (non normalisé), "
        "donné pour comparaison. « Bannie » est le statut actuel.",
    ]
    if unknown:
        md.append(f"- {unknown} deck(s) écarté(s) : commandant absent ou inconnu.")
    md += [f"> {n}" for n in notes]
    md += [
        "## Classement global (normalisé par date)",
        md_table(ranking_view(all_time, a.top)),
    ]

    md.append("## Clusters aggro")
    if clusters.empty:
        md.append("Section ignorée : " + "; ".join(notes))
    else:
        flagged = clusters[clusters["is_aggro"]]
        md.append(
            f"Runs `{a.window_kind}` (dernier run par fenêtre) : "
            f"{clusters['window_label'].nunique()} fenêtres, {len(clusters)} "
            f"clusters, dont {len(flagged)} aggro (CMC moyen hors terrains ≤ "
            f"{a.max_avg_mv}, ≥ {a.min_creatures} créatures dans la liste "
            f"représentative). {len(aggro_ids)} decks rattachés par commandants "
            f"(inclusion), pour {int(flagged['deck_count'].sum())} decks dans ces "
            "clusters."
        )
        view = flagged[
            [
                "window_label",
                "archetype",
                "deck_count",
                "matched_decks",
                "avg_mv",
                "creatures",
                "creature_1_drops",
            ]
        ].copy()
        view["avg_mv"] = view["avg_mv"].map("{:.2f}".format)
        md.append(
            md_table(
                view.rename(
                    columns={
                        "window_label": "Fenêtre",
                        "archetype": "Archétype",
                        "deck_count": "Decks cluster",
                        "matched_decks": "Decks rattachés",
                        "avg_mv": "CMC moyen",
                        "creatures": "Créatures",
                        "creature_1_drops": "Créatures à 1",
                    }
                )
            )
        )
        md.append("## Classement dans les clusters aggro (normalisé par date)")
        view = ranking_view(aggro, a.top)
        view["Taux global (tous decks)"] = (
            (aggro.head(a.top)["all_time_rate"] * 100)
            .map(lambda v: "—" if pd.isna(v) else f"{v:.1f} %")
            .to_numpy()
        )
        md.append(md_table(view))

    report = out / "report.md"
    report.write_text("\n\n".join(md) + "\n", encoding="utf-8")
    print(f"OK Rapport : {report.resolve()}")
    print(f"  Fichiers : {', '.join(sorted(f.name for f in out.iterdir()))}")


if __name__ == "__main__":
    main()
