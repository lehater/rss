CREATE TABLE product_duplicate (
    product_id TEXT NOT NULL PRIMARY KEY REFERENCES product (id),
    surviving_product_id TEXT NOT NULL REFERENCES product (id),
    CHECK (product_id <> surviving_product_id)
) STRICT;

CREATE TABLE trade_item_duplicate (
    ti_id TEXT NOT NULL PRIMARY KEY REFERENCES trade_item (id),
    surviving_ti_id TEXT NOT NULL REFERENCES trade_item (id),
    CHECK (ti_id <> surviving_ti_id)
) STRICT;

CREATE TABLE catalog_correction (
    id TEXT NOT NULL PRIMARY KEY,
    action TEXT NOT NULL CHECK (action IN (
        'correct_properties', 'retire_duplicate', 'retire_position_duplicate',
        'relink_position', 'resolve_position_identity'
    )),
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    reason TEXT NOT NULL,
    actor TEXT NOT NULL CHECK (actor = 'S2'),
    recorded_at TEXT NOT NULL
) STRICT;

CREATE TABLE product_correction (
    correction_id TEXT NOT NULL REFERENCES catalog_correction (id),
    product_id TEXT NOT NULL REFERENCES product (id),
    surviving_product_id TEXT REFERENCES product (id),
    before_properties TEXT NOT NULL CHECK (json_valid(before_properties)),
    after_properties TEXT CHECK (json_valid(after_properties)),
    PRIMARY KEY (correction_id, product_id)
) STRICT;

CREATE TABLE trade_item_correction (
    correction_id TEXT NOT NULL REFERENCES catalog_correction (id),
    ti_id TEXT NOT NULL REFERENCES trade_item (id),
    surviving_ti_id TEXT REFERENCES trade_item (id),
    retirement_id TEXT REFERENCES trade_item_retirement (id),
    before_form TEXT NOT NULL CHECK (json_valid(before_form)),
    after_form TEXT CHECK (json_valid(after_form)),
    PRIMARY KEY (correction_id, ti_id)
) STRICT;

CREATE TABLE position_correction (
    sequence INTEGER PRIMARY KEY,
    correction_id TEXT NOT NULL REFERENCES catalog_correction (id),
    position_id TEXT NOT NULL REFERENCES assortment_position (id),
    previous_ti_id TEXT NOT NULL REFERENCES trade_item (id),
    ti_id TEXT NOT NULL REFERENCES trade_item (id),
    previous_state TEXT NOT NULL CHECK (previous_state IN ('active', 'retired')),
    state TEXT NOT NULL CHECK (state IN ('active', 'retired')),
    previous_identity_state TEXT NOT NULL CHECK (previous_identity_state IN ('confirmed', 'disputed')),
    identity_state TEXT NOT NULL CHECK (identity_state IN ('confirmed', 'disputed')),
    previous_duplicate_of TEXT REFERENCES assortment_position (id),
    duplicate_of TEXT REFERENCES assortment_position (id),
    assortment_sequence INTEGER NOT NULL,
    UNIQUE (correction_id, position_id),
    CHECK (duplicate_of IS NULL OR (state = 'retired' AND duplicate_of <> position_id))
) STRICT;

CREATE INDEX position_correction_position ON position_correction (position_id, sequence);

CREATE VIEW current_position_correction AS
    SELECT current.* FROM position_correction AS current
    WHERE NOT EXISTS (
        SELECT 1 FROM position_correction AS later
        WHERE later.position_id = current.position_id AND later.sequence > current.sequence
    );

CREATE TABLE catalog_correction_decision (
    correction_id TEXT NOT NULL REFERENCES catalog_correction (id),
    decision_id TEXT NOT NULL REFERENCES scoped_identity_decision (id),
    PRIMARY KEY (correction_id, decision_id)
) STRICT;

CREATE TABLE search_evidence_dismissal (
    evidence_id TEXT NOT NULL PRIMARY KEY REFERENCES search_evidence (id),
    correction_id TEXT NOT NULL REFERENCES catalog_correction (id)
) STRICT;

CREATE TABLE candidate_link_dismissal (
    candidate_id TEXT NOT NULL PRIMARY KEY REFERENCES candidate_link (id),
    correction_id TEXT NOT NULL REFERENCES catalog_correction (id)
) STRICT;
