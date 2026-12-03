CREATE TABLE ti_identifier (
    id TEXT NOT NULL PRIMARY KEY,
    ti_id TEXT NOT NULL REFERENCES trade_item (id),
    scheme TEXT NOT NULL CHECK (lower(scheme) = 'gtin'),
    raw_code TEXT NOT NULL,
    normalized_code TEXT NOT NULL CHECK (
        length(normalized_code) = 14 AND normalized_code NOT GLOB '*[^0-9]*'
    ),
    state TEXT NOT NULL CHECK (state IN ('confirmed', 'ended', 'erroneous')),
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    decided_at TEXT NOT NULL
) STRICT;

CREATE INDEX ti_identifier_ti ON ti_identifier (ti_id);
CREATE INDEX ti_identifier_history ON ti_identifier (normalized_code);
CREATE UNIQUE INDEX ti_identifier_confirmed ON ti_identifier (normalized_code) WHERE state = 'confirmed';

CREATE TABLE ti_identifier_correction (
    id TEXT NOT NULL PRIMARY KEY,
    old_identifier_id TEXT NOT NULL UNIQUE REFERENCES ti_identifier (id),
    new_identifier_id TEXT NOT NULL UNIQUE REFERENCES ti_identifier (id),
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    reason TEXT NOT NULL,
    actor TEXT NOT NULL CHECK (actor = 'S2'),
    decided_at TEXT NOT NULL,
    CHECK (old_identifier_id <> new_identifier_id)
) STRICT;

CREATE TABLE trade_item_retirement (
    id TEXT NOT NULL PRIMARY KEY,
    ti_id TEXT NOT NULL UNIQUE REFERENCES trade_item (id),
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    reason TEXT NOT NULL,
    actor TEXT NOT NULL CHECK (actor = 'S2'),
    decided_at TEXT NOT NULL
) STRICT;

CREATE TABLE assortment_decision (
    sequence INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    position_id TEXT NOT NULL REFERENCES assortment_position (id),
    action TEXT NOT NULL CHECK (action IN ('retire', 'dispute_identity')),
    state TEXT NOT NULL CHECK (state IN ('active', 'retired')),
    identity_state TEXT NOT NULL CHECK (identity_state IN ('confirmed', 'disputed')),
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    reason TEXT NOT NULL,
    actor TEXT NOT NULL CHECK (actor = 'S2'),
    decided_at TEXT NOT NULL,
    CHECK ((action = 'retire' AND state = 'retired') OR
        (action = 'dispute_identity' AND state = 'active' AND identity_state = 'disputed'))
) STRICT;

CREATE INDEX assortment_decision_position ON assortment_decision (position_id, sequence);

CREATE TABLE offer_relation (
    id TEXT NOT NULL PRIMARY KEY,
    left_offer_id TEXT NOT NULL REFERENCES offer (id),
    right_offer_id TEXT NOT NULL REFERENCES offer (id),
    relation TEXT NOT NULL CHECK (relation IN ('possible_duplicate', 'confirmed_same', 'distinct')),
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    reason TEXT NOT NULL,
    actor TEXT NOT NULL CHECK (actor = 'S2'),
    decided_at TEXT NOT NULL,
    supersedes_id TEXT UNIQUE REFERENCES offer_relation (id),
    CHECK (left_offer_id < right_offer_id),
    CHECK (supersedes_id IS NULL OR supersedes_id <> id)
) STRICT;

CREATE INDEX offer_relation_left_right ON offer_relation (left_offer_id, right_offer_id);
CREATE INDEX offer_relation_right ON offer_relation (right_offer_id);
