"""Deck detail queries backing the Tolaria News BFF.

Joins `bs_deck_cards` (T2, raw `card_name` strings) against `mj_cards`
(S8's MTGJSON import) to surface real card data -- `cmc`/`type_line`/
`scryfall_id`/`color_identity` -- instead of bare strings. Reuses
`app.services.scripture.card_resolver`'s name normalization (the same
logic T3's ingestion route already validates scraped names against) so
this doesn't re-implement accent/Unicode folding a second time.

Commander derivation: confirmed against real fixtures (both MTGO and
MTGTop8) that for Duel Commander tournaments, the `sideboard` board of
`bs_deck_cards` holds exactly the commander(s) -- 1 card solo, 2 for a
partner pair -- since Commander has no traditional sideboard zone.
"""

import heapq
import itertools
import uuid
from collections.abc import Sequence
from datetime import date as date_type
from datetime import timedelta
from typing import Literal

from dc_calendar.windowing import (
    all_time_periods,
    banlist_period_window,
    rolling_30d_window,
)
from sqlalchemy import and_, case, distinct, exists, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.models.mtgjson import Card
from app.models.scripture import BSDeck, BSDeckBoard, BSDeckCard, BSSource, BSTournament
from app.schemas.responses_tolaria_news import (
    CommanderRef,
    CommanderTrendPoint,
    CommanderTrendSeries,
    CommanderTrendsResponse,
    DeckCardOut,
    DeckCardTypeGroup,
    DeckDetail,
    DeckListItem,
    Page,
    StapleRow,
    StaplesResponse,
    TrendWindowMode,
    WindowOut,
)
from app.services.decklist_sort import categorize, decklist_sort_key, group_by_category
from app.services.scripture.card_resolver import resolve_card_name
from app.services.tolaria_news.pagination import decode_cursor, encode_cursor

_TOP_TRENDING_COMMANDERS = 10
_BUCKET_DAYS = 7

#: Staples rows are capped to one deck's worth -- a long window's full
#: mainboard pool can run into hundreds of unique names once 1-of tech
#: cards are included; 60 keeps the table to what's actually "staple"
#: without an unbounded response.
_TOP_STAPLES = 60

#: `list_staples` loads `mj_cards` rows for this many candidate names per
#: round trip, so the ORM rows held at once stay bounded whatever the
#: window or the caller's thresholds (see `_staple_rows`).
_STAPLES_RESOLVE_BATCH = 200

#: Names per `IN (...)` list when resolving canonical names to whole-card
#: names -- two bind parameters each, well under asyncpg's 32767 cap.
_NAME_LOOKUP_BATCH = 1000

#: A card only counts as a "staple" if played in at least this fraction of
#: the pooled decks -- below this it's just a played card, not a defining
#: trend of the metagame. Applied on top of `_TOP_STAPLES`'s cap. Real
#: pooled data (real dev-DB spot check, 2026-08-16) tops out well under
#: the 75% this was originally set to -- 65% is a floor real windows can
#: actually clear. Exposed as `list_staples`/the route's default
#: `min_percentage` rather than hardcoded, so retuning this again doesn't
#: need a deploy -- a query param override is enough.
DEFAULT_STAPLE_MIN_PERCENTAGE = 65.0

#: If `min_percentage` leaves zero rows for a window, `list_staples`
#: retries once at this lower floor before giving up -- a softer bar for
#: thinner/more diverse metagame snapshots, rather than surfacing nothing
#: at all. Same query-param-overridable posture as
#: `DEFAULT_STAPLE_MIN_PERCENTAGE`.
DEFAULT_STAPLE_FALLBACK_MIN_PERCENTAGE = 45.0

#: Below this window span, every tournament in range is pooled -- a
#: narrow window is a small enough sample on its own. At or above it,
#: `_STAPLES_MTGTOP8_MIN_PLAYERS`/MTGO-source gating kicks in instead (see
#: `list_staples`), so a long/all-time window's pool doesn't include every
#: small local event ever recorded.
_STAPLES_POOL_WINDOW_MAX_DAYS = 65

#: MTGTop8-sourced tournaments need more players than this to qualify for
#: the pool once the window is `_STAPLES_POOL_WINDOW_MAX_DAYS` or wider.
#: MTGO-sourced tournaments have no such gate (any player count, including
#: leagues' `players == 0`) -- see `list_staples`.
_STAPLES_MTGTOP8_MIN_PLAYERS = 80

#: Mirrors `barrins_scripture.schemas.formats.Formats.DUEL_COMMANDER`
#: (the exact string that source stores into `bs_tournaments.format`).
#: Not imported cross-app on purpose -- `barrins_api` doesn't depend on
#: `barrins_scripture`'s package, only on the string it writes.
DUEL_COMMANDER_FORMAT = "Duel Commander"

#: Default lower bound applied to every date-filtered Tolaria News query
#: (`list_decks`, `list_tournaments`, `list_staples`, `all_time` trends)
#: whenever the caller doesn't supply an explicit `date_from` -- the first
#: MTGO Duel Commander events predate this only with noise too sparse to
#: be representative of the current meta. An explicit caller-supplied
#: `date_from` (e.g. the frontend's "custom range" preset) always
#: overrides this, even when it's earlier.
EARLIEST_RELEVANT_DATE = date_type(2015, 11, 1)

_DEFAULT_LIMIT = 20
_MAX_LIMIT = 50

TournamentSizeBucket = Literal["leagues", "small", "medium", "large", "major"]


def exclude_mtgtop8_mtgo_mirrors() -> ColumnElement[bool]:
    """True when a `BSTournament` is *not* an MTGTop8 mirror of a native
    MTGO event -- MTGTop8 sometimes lists an MTGO event under its own
    tournament entry (name contains "MTGO"); the decks are already
    counted via the native `mtgo`-sourced tournament, so listing or
    aggregating both would double up the same decks. Applied
    unconditionally (not a user-toggleable filter) everywhere tournaments
    or their decks are listed or aggregated: `list_decks`,
    `list_commanders`, `list_trending_commanders`, `list_staples` (this
    module) and `tournaments.list_tournaments`."""
    return ~and_(
        BSTournament.source == BSSource.mtgtop8,
        BSTournament.name.ilike("%MTGO%"),
    )


def size_bucket_condition(bucket: TournamentSizeBucket) -> ColumnElement[bool]:
    """SQL condition for one `TournamentSizeBucket` -- both `list_decks`'s
    and (cross-module) `tournaments.list_tournaments`'s `sizes` filters OR
    one or more of these together. Numeric buckets start at `players >=
    1` (not `>= 0`) so a non-league tournament that happens to report
    `players == 0` (an ingestion anomaly, not a real "0 players" event)
    doesn't silently land in `small`, and so leagues never double-match a
    numeric bucket."""
    if bucket == "leagues":
        return and_(
            BSTournament.source == BSSource.mtgo,
            BSTournament.players == 0,
            BSTournament.name.contains("League"),
        )
    if bucket == "small":
        return and_(BSTournament.players >= 1, BSTournament.players <= 16)
    if bucket == "medium":
        return and_(BSTournament.players >= 17, BSTournament.players <= 63)
    if bucket == "large":
        return and_(BSTournament.players >= 64, BSTournament.players <= 99)
    return BSTournament.players >= 100  # "major"


async def resolved_cards(
    session: AsyncSession, card_rows: Sequence[BSDeckCard]
) -> dict[uuid.UUID, Card | None]:
    """`{bs_deck_cards.id: matching mj_cards row or None}` for every row.

    One resolver pass (per-name, cached) + one batched `mj_cards` query,
    not N+1 queries per card line. When a name resolves to a printing
    that exists more than once (multiple sets), an arbitrary matching
    printing is used -- `cmc`/`type_line`/`color_identity` are the same
    across printings, `scryfall_id` isn't (picks *a* printing's image,
    not necessarily the newest); acceptable for v1, not guaranteed
    "preferred art".

    Exported (not module-private) -- `app.services.tolaria_news.tournaments`
    reuses this for the tournament deck list's commander column, rather
    than re-implementing the same resolve-then-batch-join.
    """
    canonical_by_card_id: dict[uuid.UUID, str] = {}
    for card in card_rows:
        canonical = await resolve_card_name(session, card.card_name)
        if canonical is not None:
            canonical_by_card_id[card.id] = canonical

    names = set(canonical_by_card_id.values())
    if not names:
        return dict.fromkeys(c.id for c in card_rows)

    matches = (
        (
            await session.execute(
                select(Card).where(or_(Card.name.in_(names), Card.face_name.in_(names)))
            )
        )
        .scalars()
        .all()
    )
    card_by_name: dict[str, Card] = {}
    for match in matches:
        card_by_name.setdefault(match.name, match)
        if match.face_name:
            card_by_name.setdefault(match.face_name, match)

    return {
        card.id: card_by_name.get(canonical_by_card_id.get(card.id, ""))
        for card in card_rows
    }


def commander_ref(name: str, match: Card | None) -> CommanderRef:
    """Builds one `CommanderRef` from a raw sideboard card name and its
    resolved `mj_cards` match (`None` if resolution failed) -- shared by
    `get_deck`, `list_trending_commanders`, and (cross-module)
    `app.services.tolaria_news.tournaments.list_decks`'s commander column,
    so this fallback shape is defined once."""
    return CommanderRef(
        name=match.name if match is not None else name,
        scryfall_id=match.scryfall_id if match is not None else None,
        color_identity=match.color_identity if match is not None else [],
        mana_cost=match.mana_cost if match is not None else None,
        text=match.text if match is not None else None,
        keywords=match.keywords if match is not None else [],
    )


def _as_deck_card_out(card: BSDeckCard, resolved: Card | None) -> DeckCardOut:
    return DeckCardOut(
        name=resolved.name if resolved is not None else card.card_name,
        qty=card.count,
        cmc=resolved.mana_value if resolved is not None else None,
        type_line=resolved.type_line if resolved is not None else None,
        scryfall_id=resolved.scryfall_id if resolved is not None else None,
        mana_cost=resolved.mana_cost if resolved is not None else None,
        text=resolved.text if resolved is not None else None,
        keywords=resolved.keywords if resolved is not None else [],
    )


async def get_deck(session: AsyncSession, deck_id: uuid.UUID) -> DeckDetail | None:
    deck = await session.get(BSDeck, deck_id)
    if deck is None:
        return None
    tournament = await session.get(BSTournament, deck.tournament_id)
    assert (
        tournament is not None
    )  # FK guarantees this (bs_decks.tournament_id NOT NULL)

    card_rows = (
        (await session.execute(select(BSDeckCard).where(BSDeckCard.deck_id == deck_id)))
        .scalars()
        .all()
    )
    resolved = await resolved_cards(session, card_rows)

    sorted_mainboard = sorted(
        (
            _as_deck_card_out(c, resolved[c.id])
            for c in card_rows
            if c.board == BSDeckBoard.mainboard
        ),
        key=lambda c: decklist_sort_key(c.type_line, c.cmc, c.name),
    )
    mainboard = [
        DeckCardTypeGroup(category=category, count=len(group), cards=group)
        for category, group in group_by_category(
            sorted_mainboard, lambda c: c.type_line
        )
    ]

    commanders: list[CommanderRef] = []
    if tournament.format == DUEL_COMMANDER_FORMAT:
        for c in card_rows:
            if c.board != BSDeckBoard.sideboard:
                continue
            commanders.append(commander_ref(c.card_name, resolved[c.id]))

    return DeckDetail(
        id=deck.id,
        tournament_id=deck.tournament_id,
        date=deck.date,
        player=deck.player,
        result=deck.result,
        anchor_uri=deck.anchor_uri,
        notes=deck.notes,
        commanders=commanders,
        mainboard=mainboard,
    )


def _sideboard_card_exists(*extra: ColumnElement[bool]) -> ColumnElement[bool]:
    """`EXISTS` probe over the current deck's sideboard rows (the
    commander slot for Duel Commander -- see the module docstring's
    "Commander derivation" note), correlated against the outer `BSDeck`.
    Shared shape for the `commander` and `colors` filters below.

    `.correlate(BSDeck)` pins auto-correlation to exactly that table --
    required once a caller's outer query *also* selects from
    `BSDeckCard` (`list_staples`' mainboard queries do, filtering
    `BSDeckCard` against `BSDeck`): without it, SQLAlchemy's default
    auto-correlation matches the inner `BSDeckCard` against the outer
    one too and strips it from this EXISTS's own FROM, leaving it with
    none at all."""
    return exists(
        select(BSDeckCard.id)
        .where(
            BSDeckCard.deck_id == BSDeck.id,
            BSDeckCard.board == BSDeckBoard.sideboard,
            *extra,
        )
        .correlate(BSDeck)
    )


def _sideboard_card_joined_to_mj_cards(
    *extra: ColumnElement[bool],
) -> ColumnElement[bool]:
    """Same as `_sideboard_card_exists`, joined to `mj_cards` for a
    `Card.color_identity` predicate. Safe as a plain equality join (no
    `card_resolver` call needed here): `bs_deck_cards.card_name` is
    already canonicalized against `mj_cards.name`/`face_name` at ingest
    time (`app/services/scripture/ingester.py::_replace_deck_cards` runs
    every card, mainboard and sideboard, through `resolve_card_name`
    before storing it -- a name that doesn't resolve is skipped, never
    stored). So a stored `card_name` is guaranteed to equal some
    `Card.name`/`Card.face_name` exactly, unless `mj_cards` was
    re-imported and renamed that exact card since -- an accepted, rare
    edge case (that row just won't match, same "acceptable for v1"
    posture as `get_deck`'s own resolution)."""
    return exists(
        select(BSDeckCard.id)
        .join(
            Card,
            or_(
                Card.name == BSDeckCard.card_name,
                Card.face_name == BSDeckCard.card_name,
            ),
        )
        .where(
            BSDeckCard.deck_id == BSDeck.id,
            BSDeckCard.board == BSDeckBoard.sideboard,
            *extra,
        )
    )


async def list_decks(
    session: AsyncSession,
    *,
    player: str | None,
    source: BSSource | None,
    commander: str | None,
    colors: frozenset[str] | None,
    sizes: frozenset[TournamentSizeBucket] | None,
    date_from: date_type | None,
    date_to: date_type | None,
    cursor: str | None,
    limit: int,
) -> tuple[list[DeckListItem], Page]:
    """Global, cross-tournament decklist index (`GET /decks`).

    Restricted to Duel Commander tournaments server-side -- this app's
    sole scope (`apps/tolaria_news/README.md`), same reasoning as
    `TournamentListPage` fixing `format` client-side rather than exposing
    it as a filter.

    `colors` (color identity) is matched exactly -- the union of every
    sideboard card's `color_identity` must equal `colors` precisely, not
    "contains" or "any of". Expressed as two conditions, both plain SQL
    (see `_sideboard_card_joined_to_mj_cards`'s docstring for why no
    Python-side resolution is needed):

    - no sideboard card's identity has a color outside `colors` (this
      alone guarantees the *union* has no extra color too, since a union
      of subsets of `colors` is itself a subset of `colors`);
    - every color in `colors` is covered by at least one sideboard card
      (one `EXISTS` per selected color rather than an aggregate --
      `colors` is at most 5 elements, and this correctly captures a
      partner pair's *combined* identity without needing to aggregate
      across their up-to-2 rows).

    `sizes` is additive -- a deck matches if its tournament falls into
    *any* selected `TournamentSizeBucket` (see `size_bucket_condition`).
    """
    limit = min(limit, _MAX_LIMIT) if limit else _DEFAULT_LIMIT
    stmt = (
        select(BSDeck, BSTournament.name, BSTournament.source)
        .join(BSTournament, BSDeck.tournament_id == BSTournament.id)
        .where(
            BSTournament.format == DUEL_COMMANDER_FORMAT,
            exclude_mtgtop8_mtgo_mirrors(),
        )
        .order_by(BSDeck.date.desc(), BSDeck.id.desc())
    )
    if player is not None:
        stmt = stmt.where(BSDeck.player.ilike(f"%{player}%"))
    if source is not None:
        stmt = stmt.where(BSTournament.source == source)
    if commander is not None:
        stmt = stmt.where(_sideboard_card_exists(BSDeckCard.card_name == commander))
    if sizes:
        stmt = stmt.where(or_(*(size_bucket_condition(b) for b in sizes)))
    if colors:
        color_list = list(colors)
        stmt = stmt.where(
            ~_sideboard_card_joined_to_mj_cards(
                ~Card.color_identity.contained_by(color_list)
            ),
            and_(
                *(
                    _sideboard_card_joined_to_mj_cards(
                        Card.color_identity.contains([color])
                    )
                    for color in color_list
                )
            ),
        )
    # No explicit date_from -> default to EARLIEST_RELEVANT_DATE rather than
    # leaving the lower bound open; an explicit date_from (even one earlier
    # than the floor) always overrides it.
    stmt = stmt.where(BSDeck.date >= (date_from or EARLIEST_RELEVANT_DATE))
    if date_to is not None:
        stmt = stmt.where(BSDeck.date <= date_to)
    if cursor is not None:
        cursor_date, cursor_id = decode_cursor(cursor)
        stmt = stmt.where(
            tuple_(BSDeck.date, BSDeck.id)
            < (date_type.fromisoformat(cursor_date), uuid.UUID(cursor_id))
        )
    rows = (await session.execute(stmt.limit(limit + 1))).all()

    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = (
        encode_cursor(rows[-1][0].date.isoformat(), str(rows[-1][0].id))
        if has_more and rows
        else None
    )
    return (
        [
            DeckListItem(
                id=deck.id,
                tournament_id=deck.tournament_id,
                date=deck.date,
                player=deck.player,
                result=deck.result,
                anchor_uri=deck.anchor_uri,
                tournament_name=tournament_name,
                tournament_source=tournament_source,
            )
            for deck, tournament_name, tournament_source in rows
        ],
        Page(next_cursor=next_cursor, limit=limit),
    )


async def list_commanders(session: AsyncSession) -> list[str]:
    """Distinct commander names across all Duel Commander tournaments --
    backs the `/decklists` commander dropdown. Already-canonical values
    (see `_sideboard_card_joined_to_mj_cards`'s docstring): no
    accent-variant near-duplicates, and every returned name is directly
    usable as-is for `list_decks`'s `commander` filter. Small (bounded by
    the legal commander pool, not deck count) and deliberately not
    cursor-paginated -- a dropdown doesn't need it."""
    stmt = (
        select(BSDeckCard.card_name)
        .distinct()
        .join(BSDeck, BSDeckCard.deck_id == BSDeck.id)
        .join(BSTournament, BSDeck.tournament_id == BSTournament.id)
        .where(
            BSDeckCard.board == BSDeckBoard.sideboard,
            BSTournament.format == DUEL_COMMANDER_FORMAT,
            exclude_mtgtop8_mtgo_mirrors(),
        )
        .order_by(BSDeckCard.card_name.asc())
    )
    return list((await session.execute(stmt)).scalars().all())


def _weekly_buckets(
    date_from: date_type, date_to: date_type
) -> list[tuple[date_type, date_type]]:
    """Non-overlapping `_BUCKET_DAYS`-wide buckets spanning
    `[date_from, date_to]`, oldest first. The final bucket may be shorter
    than a full week if the span isn't an exact multiple of one -- the
    same "shared intervals, trailing partial one allowed" shape a rolling
    30-day window naturally produces (31 inclusive days -> 4 full weeks
    plus a 3-day tail)."""
    buckets: list[tuple[date_type, date_type]] = []
    cursor = date_from
    while cursor <= date_to:
        bucket_end = min(cursor + timedelta(days=_BUCKET_DAYS - 1), date_to)
        buckets.append((cursor, bucket_end))
        cursor = bucket_end + timedelta(days=1)
    return buckets


#: Above this span, a custom window buckets by banlist period instead of
#: by week (see `_resolve_trend_window`'s `custom` branch) -- roughly 3x
#: a banlist period's own ~60-day span, comfortably separating "a custom
#: range shaped like banlist_period/rolling_30d" from "a custom range
#: shaped like all_time".
_CUSTOM_WEEKLY_BUCKET_MAX_DAYS = 180


async def _resolve_trend_window(
    session: AsyncSession,
    *,
    mode: TrendWindowMode,
    period_offset: int,
    date_from: date_type | None,
    date_to: date_type | None,
) -> tuple[WindowOut, list[tuple[date_type, date_type]]]:
    """Resolves the outer date range for `mode` (walking `period_offset`
    banlist periods into the past when `mode` is `banlist_period`) and the
    equal-length sub-buckets the trend line plots one point per.

    `all_time`'s buckets are the historical banlist periods themselves
    (`dc_calendar.all_time_periods`), not weekly slices -- weekly buckets
    across an open-ended, potentially years-long span would produce an
    unreadable number of points; one point per banlist era is the natural
    granularity "all time" implies. `custom` picks between the two
    strategies by span (see `_CUSTOM_WEEKLY_BUCKET_MAX_DAYS`), since a
    caller-supplied range can be either shape.
    """
    today = date_type.today()

    if mode == "custom":
        assert date_from is not None  # the route 400s otherwise
        resolved_to = date_to or today
        buckets = (
            _weekly_buckets(date_from, resolved_to)
            if (resolved_to - date_from).days <= _CUSTOM_WEEKLY_BUCKET_MAX_DAYS
            else [
                (p.date_from, p.date_to)
                for p in all_time_periods(date_from, resolved_to)
            ]
        )
        return (
            WindowOut(
                kind=mode,
                label=f"custom:{date_from.isoformat()}_{resolved_to.isoformat()}",
                date_from=date_from,
                date_to=resolved_to,
            ),
            buckets,
        )

    if mode == "rolling_30d":
        window = rolling_30d_window(today)
        return (
            WindowOut(
                kind=mode,
                label=window.label,
                date_from=window.date_from,
                date_to=window.date_to,
            ),
            _weekly_buckets(window.date_from, window.date_to),
        )

    if mode == "banlist_period":
        window = banlist_period_window(today)
        for _ in range(period_offset):
            window = banlist_period_window(window.date_from - timedelta(days=1))
        return (
            WindowOut(
                kind=mode,
                label=window.label,
                date_from=window.date_from,
                date_to=window.date_to,
            ),
            _weekly_buckets(window.date_from, window.date_to),
        )

    # all_time
    earliest = (
        await session.execute(
            select(func.min(BSTournament.date)).where(
                BSTournament.format == DUEL_COMMANDER_FORMAT
            )
        )
    ).scalar_one()
    if earliest is None:
        return (
            WindowOut(
                kind=mode, label="all_time:empty", date_from=today, date_to=today
            ),
            [],
        )
    # Never plot further back than EARLIEST_RELEVANT_DATE even if older
    # data exists -- same floor list_decks/list_tournaments/list_staples
    # apply by default.
    earliest = max(earliest, EARLIEST_RELEVANT_DATE)
    periods = all_time_periods(earliest, today)
    return (
        WindowOut(
            kind=mode,
            label=f"all_time:{earliest.isoformat()}_{today.isoformat()}",
            date_from=earliest,
            date_to=today,
        ),
        [(p.date_from, p.date_to) for p in periods],
    )


async def list_trending_commanders(
    session: AsyncSession,
    *,
    mode: TrendWindowMode,
    period_offset: int,
    date_from: date_type | None = None,
    date_to: date_type | None = None,
) -> CommanderTrendsResponse:
    """Top `_TOP_TRENDING_COMMANDERS` commanders (solo or partner pairs) by
    deck count in `mode`'s window, each with a per-bucket play-count trend.

    Partner pairs are grouped by the sorted tuple of their resolved
    commander names, so a pair groups identically regardless of which
    card `bs_deck_cards` happened to store first.

    `date_from`/`date_to` only apply to `mode=custom` (see the route's
    validation -- `date_from` is required in that case).
    """
    window_out, buckets = await _resolve_trend_window(
        session,
        mode=mode,
        period_offset=period_offset,
        date_from=date_from,
        date_to=date_to,
    )
    if not buckets:
        return CommanderTrendsResponse(window=window_out, series=[])
    date_from, date_to = buckets[0][0], buckets[-1][1]

    rows = (
        await session.execute(
            select(BSDeckCard.card_name, BSDeck.id, BSDeck.date)
            .join(BSDeck, BSDeckCard.deck_id == BSDeck.id)
            .join(BSTournament, BSDeck.tournament_id == BSTournament.id)
            .where(
                BSDeckCard.board == BSDeckBoard.sideboard,
                BSTournament.format == DUEL_COMMANDER_FORMAT,
                exclude_mtgtop8_mtgo_mirrors(),
                BSDeck.date >= date_from,
                BSDeck.date <= date_to,
            )
        )
    ).all()
    if not rows:
        return CommanderTrendsResponse(window=window_out, series=[])

    canonical_by_name: dict[str, str] = {}
    for name in {row[0] for row in rows}:
        canonical = await resolve_card_name(session, name)
        if canonical is not None:
            canonical_by_name[name] = canonical

    names_by_deck: dict[uuid.UUID, set[str]] = {}
    date_by_deck: dict[uuid.UUID, date_type] = {}
    for card_name, deck_id, deck_date in rows:
        canonical = canonical_by_name.get(card_name)
        if canonical is None:
            continue
        names_by_deck.setdefault(deck_id, set()).add(canonical)
        date_by_deck[deck_id] = deck_date

    total_counts: dict[tuple[str, ...], int] = {}
    bucket_counts: dict[tuple[str, ...], list[int]] = {}
    for deck_id, names in names_by_deck.items():
        if not names:
            continue
        key = tuple(sorted(names))
        deck_date = date_by_deck[deck_id]
        total_counts[key] = total_counts.get(key, 0) + 1
        counts = bucket_counts.setdefault(key, [0] * len(buckets))
        for i, (bucket_from, bucket_to) in enumerate(buckets):
            if bucket_from <= deck_date <= bucket_to:
                counts[i] += 1
                break

    top_keys = sorted(total_counts, key=lambda k: total_counts[k], reverse=True)[
        :_TOP_TRENDING_COMMANDERS
    ]

    all_names = {name for key in top_keys for name in key}
    matches = (
        (
            await session.execute(
                select(Card).where(
                    or_(Card.name.in_(all_names), Card.face_name.in_(all_names))
                )
            )
        )
        .scalars()
        .all()
    )
    card_by_name: dict[str, Card] = {}
    for match in matches:
        card_by_name.setdefault(match.name, match)
        if match.face_name:
            card_by_name.setdefault(match.face_name, match)

    series = [
        CommanderTrendSeries(
            commanders=[commander_ref(name, card_by_name.get(name)) for name in key],
            total_deck_count=total_counts[key],
            points=[
                CommanderTrendPoint(
                    date_from=bucket_from,
                    date_to=bucket_to,
                    deck_count=bucket_counts[key][i] or None,
                )
                for i, (bucket_from, bucket_to) in enumerate(buckets)
            ],
        )
        for key in top_keys
    ]
    return CommanderTrendsResponse(window=window_out, series=series)


def _staple_percentage(deck_count: int, decks_considered: int) -> float:
    return round(deck_count / decks_considered * 100, 1)


def _staple_row(
    name: str, match: Card | None, deck_count: int, decks_considered: int
) -> StapleRow:
    return StapleRow(
        name=match.name if match is not None else name,
        cmc=match.mana_value if match is not None else None,
        type_line=match.type_line if match is not None else None,
        scryfall_id=match.scryfall_id if match is not None else None,
        mana_cost=match.mana_cost if match is not None else None,
        text=match.text if match is not None else None,
        keywords=match.keywords if match is not None else [],
        deck_count=deck_count,
        percentage=_staple_percentage(deck_count, decks_considered),
    )


async def _whole_card_names(
    session: AsyncSession, canonical_names: set[str]
) -> dict[str, str]:
    """`{canonical name: mj_cards.name}` for every `resolve_card_name`
    result that `mj_cards` holds. A canonical name can be one face's name
    ("Fire"); staples count the whole card ("Fire // Ice"), the same key
    `resolved_cards`' `match.name` gives. Columns only, and chunked so no
    `IN (...)` list nears asyncpg's bind-parameter cap."""
    whole: dict[str, str] = {}
    for chunk in itertools.batched(
        sorted(canonical_names), _NAME_LOOKUP_BATCH, strict=False
    ):
        wanted = set(chunk)
        rows = (
            await session.execute(
                select(Card.name, Card.face_name)
                .where(or_(Card.name.in_(wanted), Card.face_name.in_(wanted)))
                .distinct()
            )
        ).all()
        for name, _ in rows:
            if name in wanted:
                whole.setdefault(name, name)
        for name, face_name in rows:
            if face_name in wanted:
                whole.setdefault(face_name, name)
    return whole


async def _cards_by_name(
    session: AsyncSession, names: Sequence[str]
) -> dict[str, Card]:
    """One `mj_cards` row per name (an arbitrary printing, same as
    `resolved_cards`: `type_line`/`cmc` don't vary across printings)."""
    matches = (
        (await session.execute(select(Card).where(Card.name.in_(names))))
        .scalars()
        .all()
    )
    by_name: dict[str, Card] = {}
    for match in matches:
        by_name.setdefault(match.name, match)
    return by_name


async def _merged_deck_counts(
    session: AsyncSession,
    raw_names_by_name: dict[str, list[str]],
    pooled_mainboard_lines: Sequence[ColumnElement[bool]],
) -> dict[str, int]:
    """Distinct pooled decks per staple name, for names spelled more than
    one way in `bs_deck_cards`. Summing each spelling's count would count
    twice a deck listing two spellings of the same card, so the spellings
    are mapped back to their name in SQL and counted together."""
    if not raw_names_by_name:
        return {}
    name_by_raw = {
        raw: name for name, raws in raw_names_by_name.items() for raw in raws
    }
    keyed = (
        select(
            case(name_by_raw, value=BSDeckCard.card_name).label("staple_name"),
            BSDeckCard.deck_id,
        )
        .where(*pooled_mainboard_lines, BSDeckCard.card_name.in_(name_by_raw))
        .subquery()
    )
    rows = await session.execute(
        select(keyed.c.staple_name, func.count(distinct(keyed.c.deck_id))).group_by(
            keyed.c.staple_name
        )
    )
    return dict(rows.tuples().all())


async def _staple_rows(
    session: AsyncSession,
    pooled_mainboard_lines: Sequence[ColumnElement[bool]],
    *,
    deck_count: int,
    floor: float,
) -> list[StapleRow]:
    """Every staple row at or above `floor` percent that can still make
    `list_staples`' top `_TOP_STAPLES`, sorted (-deck_count, name).

    Bounded memory whatever the window: Postgres returns one row per
    distinct raw card name (never one per card line), and `mj_cards` rows
    are only loaded for candidates, `_STAPLES_RESOLVE_BATCH` names at a
    time. Candidates are walked by an upper bound of their deck count
    (summed over their spellings); the walk stops once `_TOP_STAPLES` rows
    beat the next candidate's upper bound, since no later row can enter
    the top or change which floor `list_staples` applies."""
    raw_counts = (
        await session.execute(
            select(BSDeckCard.card_name, func.count(distinct(BSDeckCard.deck_id)))
            .where(*pooled_mainboard_lines)
            .group_by(BSDeckCard.card_name)
        )
    ).tuples()
    deck_count_by_raw = dict(raw_counts.all())

    canonical_by_raw: dict[str, str] = {}
    for raw in deck_count_by_raw:
        canonical = await resolve_card_name(session, raw)
        if canonical is not None:
            canonical_by_raw[raw] = canonical
    whole_name_by_canonical = await _whole_card_names(
        session, set(canonical_by_raw.values())
    )

    # Unresolved names keep their raw spelling as their name, as before.
    raw_names_by_name: dict[str, list[str]] = {}
    for raw in deck_count_by_raw:
        canonical = canonical_by_raw.get(raw)
        name = whole_name_by_canonical.get(canonical, raw) if canonical else raw
        raw_names_by_name.setdefault(name, []).append(raw)

    candidates = sorted(
        (
            (
                name,
                min(deck_count, sum(deck_count_by_raw[raw] for raw in raws)),
            )
            for name, raws in raw_names_by_name.items()
        ),
        key=lambda candidate: (-candidate[1], candidate[0]),
    )
    candidates = [
        (name, upper)
        for name, upper in candidates
        if _staple_percentage(upper, deck_count) >= floor
    ]

    rows: list[StapleRow] = []
    for start in range(0, len(candidates), _STAPLES_RESOLVE_BATCH):
        batch = candidates[start : start + _STAPLES_RESOLVE_BATCH]
        if (
            len(rows) >= _TOP_STAPLES
            and heapq.nlargest(_TOP_STAPLES, (row.deck_count for row in rows))[-1]
            > batch[0][1]
        ):
            break

        match_by_name = await _cards_by_name(session, [name for name, _ in batch])
        kept = [
            (name, upper)
            for name, upper in batch
            if name not in match_by_name
            or categorize(match_by_name[name].type_line) != "land"
        ]
        merged = await _merged_deck_counts(
            session,
            {
                name: raw_names_by_name[name]
                for name, _ in kept
                if len(raw_names_by_name[name]) > 1
            },
            pooled_mainboard_lines,
        )
        for name, upper in kept:
            exact = merged.get(name, upper)
            if _staple_percentage(exact, deck_count) >= floor:
                rows.append(
                    _staple_row(name, match_by_name.get(name), exact, deck_count)
                )

    return sorted(rows, key=lambda row: (-row.deck_count, row.name))


async def list_staples(
    session: AsyncSession,
    *,
    date_from: date_type | None = None,
    date_to: date_type | None = None,
    commander: str | None = None,
    min_percentage: float = DEFAULT_STAPLE_MIN_PERCENTAGE,
    fallback_min_percentage: float = DEFAULT_STAPLE_FALLBACK_MIN_PERCENTAGE,
) -> StaplesResponse:
    """Mainboard card frequency (`GET /decks/staples`) pooled across every
    qualifying Duel Commander tournament in `[date_from, date_to]` -- a
    metagame-wide "staples" view, not scoped to a single tournament (unless
    `commander` narrows it -- see below).

    `date_from`/`date_to` default to `EARLIEST_RELEVANT_DATE`/today when
    omitted, same floor `list_decks`/`list_tournaments` apply -- an
    explicit `date_from` always overrides it, even one earlier than the
    floor.

    `min_percentage`/`fallback_min_percentage` default to values tuned
    against real pooled data, but are caller-overridable (via the route's
    own query params) so retuning them again doesn't need a deploy.

    Qualifying tournaments:
    - if the window spans fewer than `_STAPLES_POOL_WINDOW_MAX_DAYS` days,
      every tournament dated in the window (a narrow window doesn't need
      further gating -- the pool stays small on its own);
    - otherwise, only "major" tournaments: MTGTop8 tournaments with more
      than `_STAPLES_MTGTOP8_MIN_PLAYERS` players, or any MTGO-sourced
      tournament (leagues and other MTGO event types alike) -- keeps a
      long/all-time window's pool from including every small local event
      ever recorded.
    - Always excluded (`exclude_mtgtop8_mtgo_mirrors`): MTGTop8
      tournaments whose name contains "MTGO" -- MTGTop8 mirrors some
      MTGO events under its own listing, and the underlying decks are
      already counted via the native `mtgo`-sourced tournament, so
      counting both would double-count the same decks.

    `commander`, when given, restricts the pooled decks to those piloting
    it (same sideboard-derived match `list_decks`'s own `commander` filter
    uses) -- the tournament-pooling rule above is unchanged, only the
    deck-level frequency count narrows.

    Sideboard rows are excluded entirely (see this module's docstring:
    for Duel Commander that's the commander, already covered by the
    commander-trend chips). Lands are excluded too -- near-ubiquitous by
    deck-building necessity, not by strategic choice; a card that can't be
    resolved against `mj_cards` can't be classified as a land, so it's
    kept rather than silently dropped.

    Card frequency is counted in Postgres (one row per distinct card name)
    and only candidate names are resolved against `mj_cards` -- see
    `_staple_rows`. The pre-2026-12-20 version loaded every pooled
    mainboard line as an ORM object; an unfiltered all-time call held
    several GB and got the production API OOM-killed.
    """
    resolved_date_from = date_from or EARLIEST_RELEVANT_DATE
    resolved_date_to = date_to or date_type.today()
    span_days = (resolved_date_to - resolved_date_from).days

    tournament_ids_stmt = select(BSTournament.id).where(
        BSTournament.format == DUEL_COMMANDER_FORMAT,
        BSTournament.date >= resolved_date_from,
        BSTournament.date <= resolved_date_to,
        exclude_mtgtop8_mtgo_mirrors(),
    )
    if span_days >= _STAPLES_POOL_WINDOW_MAX_DAYS:
        tournament_ids_stmt = tournament_ids_stmt.where(
            or_(
                and_(
                    BSTournament.source == BSSource.mtgtop8,
                    BSTournament.players > _STAPLES_MTGTOP8_MIN_PLAYERS,
                ),
                BSTournament.source == BSSource.mtgo,
            )
        )
    tournaments_considered = (
        await session.execute(
            select(func.count()).select_from(tournament_ids_stmt.subquery())
        )
    ).scalar_one()

    if tournaments_considered == 0:
        return StaplesResponse(
            date_from=resolved_date_from,
            date_to=resolved_date_to,
            commander=commander,
            tournaments_considered=0,
            decks_considered=0,
            min_percentage=min_percentage,
            rows=[],
        )

    # The tournament filter stays a subquery (`IN (SELECT ...)`), never a
    # Python list of ids: an all-time window holds enough MTGO leagues to
    # blow asyncpg's 32767 bind-parameter cap.
    pooled_deck: list[ColumnElement[bool]] = [
        BSDeck.tournament_id.in_(tournament_ids_stmt)
    ]
    if commander is not None:
        pooled_deck.append(_sideboard_card_exists(BSDeckCard.card_name == commander))

    # func.count(BSDeck.id), not the columnless func.count() +
    # select_from(BSDeck) the pre-`commander`-filter version used --
    # anchoring BSDeck.id in the SELECT list is required once a
    # `commander`-filter EXISTS correlated to BSDeck is added,
    # otherwise SQLAlchemy auto-correlates BSDeck out of its own FROM.
    deck_count = (
        await session.execute(select(func.count(BSDeck.id)).where(*pooled_deck))
    ).scalar_one()
    if deck_count == 0:
        return StaplesResponse(
            date_from=resolved_date_from,
            date_to=resolved_date_to,
            commander=commander,
            tournaments_considered=tournaments_considered,
            decks_considered=0,
            min_percentage=min_percentage,
            rows=[],
        )

    pooled_mainboard_lines: list[ColumnElement[bool]] = [
        BSDeckCard.deck_id == BSDeck.id,
        BSDeckCard.board == BSDeckBoard.mainboard,
        *pooled_deck,
    ]
    sorted_rows = await _staple_rows(
        session,
        pooled_mainboard_lines,
        deck_count=deck_count,
        floor=min(min_percentage, fallback_min_percentage),
    )

    applied_min_percentage = min_percentage
    rows = [row for row in sorted_rows if row.percentage >= applied_min_percentage][
        :_TOP_STAPLES
    ]
    if not rows:
        # The primary floor left nothing -- retry once at the softer
        # fallback rather than surfacing an empty table outright.
        applied_min_percentage = fallback_min_percentage
        rows = [row for row in sorted_rows if row.percentage >= applied_min_percentage][
            :_TOP_STAPLES
        ]

    return StaplesResponse(
        date_from=resolved_date_from,
        date_to=resolved_date_to,
        commander=commander,
        tournaments_considered=tournaments_considered,
        decks_considered=deck_count,
        min_percentage=applied_min_percentage,
        rows=rows,
    )
