-- The shared trade market (docs/superpowers/specs/2026-11-30-shared-trade-market-design.md). Filled by the crawler
-- (rebuild/crawler.py) and the laptop backfill; read by the site Worker's /api/. No names or user ids are stored:
-- league ids stay inside the database and never leave the API.

-- One league-season. family is market.family_key of its format; root is the seed-side lineage it was found through.
CREATE TABLE league_season (
  lid TEXT PRIMARY KEY,
  season INTEGER NOT NULL,
  status TEXT NOT NULL,
  prev TEXT,
  root TEXT,
  family TEXT NOT NULL,
  dynasty INTEGER NOT NULL,
  best_ball INTEGER NOT NULL,
  superflex INTEGER NOT NULL,
  teams INTEGER NOT NULL,
  label TEXT NOT NULL,
  read_at TEXT NOT NULL
);
CREATE INDEX league_season_family ON league_season (family);

-- One completed trade (tid is Sleeper's transaction id). priced: 1 once its pieces carry values from its week.
CREATE TABLE trade (
  tid TEXT PRIMARY KEY,
  lid TEXT NOT NULL,
  season INTEGER NOT NULL,
  week INTEGER NOT NULL,
  created INTEGER NOT NULL,
  priced INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX trade_created ON trade (created);
CREATE INDEX trade_lid ON trade (lid);

-- What a side (roster id) received. kind 'p' (player pid) or 'pk' (pick_season, pick_round); src sent it.
CREATE TABLE piece (
  tid TEXT NOT NULL,
  side TEXT NOT NULL,
  idx INTEGER NOT NULL,
  src TEXT,
  kind TEXT NOT NULL,
  pid TEXT,
  pick_season INTEGER,
  pick_round INTEGER,
  value_then INTEGER,
  PRIMARY KEY (tid, side, idx)
);
CREATE INDEX piece_pid ON piece (pid);

CREATE TABLE side (
  tid TEXT NOT NULL,
  side TEXT NOT NULL,
  faab INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (tid, side)
);

-- One priced (trade, received player): what his side gave over what it got, at the trade week's values.
CREATE TABLE player_price (
  tid TEXT NOT NULL,
  pid TEXT NOT NULL,
  ratio REAL NOT NULL,
  created INTEGER NOT NULL,
  PRIMARY KEY (tid, pid)
);
CREATE INDEX player_price_pid ON player_price (pid);

-- Today's values, rewritten daily: players in both columns, future picks at the mid slot.
CREATE TABLE player (
  pid TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  pos TEXT NOT NULL,
  sf INTEGER NOT NULL,
  oneqb INTEGER NOT NULL
);
CREATE TABLE pick_value (
  season INTEGER NOT NULL,
  round INTEGER NOT NULL,
  teams INTEGER NOT NULL,
  superflex INTEGER NOT NULL,
  value INTEGER NOT NULL,
  PRIMARY KEY (season, round, teams, superflex)
);

-- Weighted median ratio per player, per format family and for 'all'; rewritten daily.
CREATE TABLE market_list (
  family TEXT NOT NULL,
  pid TEXT NOT NULL,
  ratio REAL NOT NULL,
  n INTEGER NOT NULL,
  asof TEXT NOT NULL,
  PRIMARY KEY (family, pid)
);

-- The crawler's own notes: discovery pools, when phases last ran.
CREATE TABLE kv (
  k TEXT PRIMARY KEY,
  v TEXT NOT NULL,
  at TEXT NOT NULL
);
