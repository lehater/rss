CREATE TABLE metadata (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    data_revision INTEGER NOT NULL CHECK (data_revision >= 0)
) STRICT;

INSERT INTO metadata (singleton, data_revision) VALUES (1, 0);

CREATE TABLE product (
    id TEXT NOT NULL PRIMARY KEY,
    profile_id TEXT NOT NULL CHECK (profile_id = 'synthetic_fastener'),
    profile_version INTEGER NOT NULL CHECK (profile_version = 1),
    verified_properties TEXT NOT NULL CHECK (json_valid(verified_properties)),
    manufacturer TEXT NOT NULL,
    mpn TEXT NOT NULL,
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    created_at TEXT NOT NULL,
    UNIQUE (manufacturer, mpn)
) STRICT;

CREATE TABLE trade_item (
    id TEXT NOT NULL PRIMARY KEY,
    product_id TEXT NOT NULL REFERENCES product (id),
    verified_form TEXT NOT NULL CHECK (json_valid(verified_form)),
    content_quantity TEXT NOT NULL,
    unit TEXT NOT NULL,
    package_form TEXT NOT NULL,
    UNIQUE (product_id, content_quantity, unit, package_form)
) STRICT;

CREATE TABLE catalog_change (
    id TEXT NOT NULL PRIMARY KEY,
    product_id TEXT NOT NULL REFERENCES product (id),
    ti_id TEXT NOT NULL REFERENCES trade_item (id),
    action TEXT NOT NULL CHECK (action IN ('new_product_and_ti', 'new_ti')),
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    actor TEXT NOT NULL CHECK (actor = 'S2'),
    recorded_at TEXT NOT NULL
) STRICT;

CREATE INDEX catalog_change_product ON catalog_change (product_id);
CREATE INDEX catalog_change_ti ON catalog_change (ti_id);

CREATE TABLE assortment_position (
    id TEXT NOT NULL PRIMARY KEY,
    ti_id TEXT NOT NULL UNIQUE REFERENCES trade_item (id),
    sku TEXT UNIQUE,
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    reason TEXT NOT NULL,
    actor TEXT NOT NULL CHECK (actor = 'S2'),
    decided_at TEXT NOT NULL
) STRICT;

CREATE TABLE external_item (
    id TEXT NOT NULL PRIMARY KEY,
    source TEXT NOT NULL,
    key_scope TEXT,
    external_key TEXT,
    identity_evidence TEXT NOT NULL CHECK (json_valid(identity_evidence)),
    CHECK (external_key IS NULL OR key_scope IS NOT NULL),
    UNIQUE (source, key_scope, external_key)
) STRICT;

CREATE TABLE offer (
    id TEXT NOT NULL PRIMARY KEY,
    external_item_id TEXT NOT NULL REFERENCES external_item (id),
    seller_scope TEXT NOT NULL,
    offer_key_scope TEXT,
    external_offer_key TEXT,
    variant_evidence TEXT NOT NULL CHECK (json_valid(variant_evidence)),
    CHECK (external_offer_key IS NULL OR offer_key_scope IS NOT NULL),
    UNIQUE (external_item_id, seller_scope, offer_key_scope, external_offer_key)
) STRICT;

CREATE TABLE observation_event (
    id TEXT NOT NULL PRIMARY KEY,
    offer_id TEXT REFERENCES offer (id),
    position_id TEXT REFERENCES assortment_position (id),
    stable_event_key TEXT,
    CHECK ((offer_id IS NULL) <> (position_id IS NULL))
) STRICT;

CREATE INDEX event_offer ON observation_event (offer_id);
CREATE INDEX event_position ON observation_event (position_id);
CREATE UNIQUE INDEX event_offer_key ON observation_event (offer_id, stable_event_key)
    WHERE offer_id IS NOT NULL AND stable_event_key IS NOT NULL;
CREATE UNIQUE INDEX event_position_key ON observation_event (position_id, stable_event_key)
    WHERE position_id IS NOT NULL AND stable_event_key IS NOT NULL;

CREATE TABLE observation_report (
    id TEXT NOT NULL PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES observation_event (id),
    reported_at TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload))
) STRICT;

CREATE INDEX report_event ON observation_report (event_id);

CREATE TABLE identity_decision (
    id TEXT NOT NULL PRIMARY KEY,
    offer_id TEXT NOT NULL REFERENCES offer (id),
    ti_id TEXT NOT NULL REFERENCES trade_item (id),
    state TEXT NOT NULL CHECK (state = 'confirmed'),
    scope_evidence TEXT NOT NULL CHECK (json_valid(scope_evidence)),
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    actor TEXT NOT NULL CHECK (actor = 'S2'),
    reason TEXT NOT NULL,
    decided_at TEXT NOT NULL
) STRICT;

CREATE INDEX decision_offer ON identity_decision (offer_id);
CREATE INDEX decision_ti ON identity_decision (ti_id);

CREATE TABLE decision_event (
    decision_id TEXT NOT NULL REFERENCES identity_decision (id),
    event_id TEXT NOT NULL UNIQUE REFERENCES observation_event (id),
    PRIMARY KEY (decision_id, event_id)
) STRICT;
