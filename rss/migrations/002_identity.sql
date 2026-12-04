CREATE TABLE scoped_identity_decision (
    id TEXT NOT NULL PRIMARY KEY,
    external_item_id TEXT REFERENCES external_item (id),
    offer_id TEXT REFERENCES offer (id),
    ti_id TEXT REFERENCES trade_item (id),
    state TEXT NOT NULL CHECK (state IN ('candidate', 'confirmed', 'rejected', 'disputed', 'ended')),
    scope TEXT NOT NULL CHECK (json_valid(scope)),
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    actor TEXT NOT NULL CHECK (actor = 'S2'),
    reason TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    CHECK ((external_item_id IS NOT NULL) <> (offer_id IS NOT NULL)),
    CHECK (state NOT IN ('candidate', 'confirmed') OR ti_id IS NOT NULL)
) STRICT;

CREATE INDEX scoped_decision_item ON scoped_identity_decision (external_item_id);
CREATE INDEX scoped_decision_offer ON scoped_identity_decision (offer_id);
CREATE INDEX scoped_decision_ti ON scoped_identity_decision (ti_id);

CREATE TABLE identity_decision_mask (
    new_id TEXT NOT NULL REFERENCES scoped_identity_decision (id),
    old_id TEXT REFERENCES scoped_identity_decision (id),
    legacy_id TEXT REFERENCES identity_decision (id),
    mask TEXT NOT NULL CHECK (json_valid(mask)),
    CHECK ((old_id IS NOT NULL) <> (legacy_id IS NOT NULL)),
    CHECK (new_id <> old_id)
) STRICT;

CREATE INDEX identity_mask_new ON identity_decision_mask (new_id);
CREATE INDEX identity_mask_old ON identity_decision_mask (old_id);
CREATE INDEX identity_mask_legacy ON identity_decision_mask (legacy_id);

CREATE TABLE external_identity_report (
    id TEXT NOT NULL PRIMARY KEY,
    external_item_id TEXT REFERENCES external_item (id),
    offer_id TEXT REFERENCES offer (id),
    reported_at TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    CHECK ((external_item_id IS NOT NULL) <> (offer_id IS NOT NULL))
) STRICT;

CREATE INDEX external_identity_report_item ON external_identity_report (external_item_id);
CREATE INDEX external_identity_report_offer ON external_identity_report (offer_id);

CREATE TABLE external_identity_resolution (
    id TEXT NOT NULL PRIMARY KEY,
    external_item_id TEXT REFERENCES external_item (id),
    offer_id TEXT REFERENCES offer (id),
    replacement_report_id TEXT REFERENCES external_identity_report (id),
    variant_change TEXT CHECK (json_valid(variant_change)),
    supersedes_id TEXT REFERENCES external_identity_resolution (id),
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    actor TEXT NOT NULL CHECK (actor = 'S2'),
    reason TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    CHECK ((external_item_id IS NOT NULL) <> (offer_id IS NOT NULL)),
    CHECK (variant_change IS NULL OR offer_id IS NOT NULL),
    CHECK (supersedes_id IS NULL OR (supersedes_id <> id AND variant_change IS NOT NULL))
) STRICT;

CREATE INDEX external_identity_resolution_item ON external_identity_resolution (external_item_id);
CREATE INDEX external_identity_resolution_offer ON external_identity_resolution (offer_id);
CREATE INDEX external_identity_resolution_replacement ON external_identity_resolution (replacement_report_id);
CREATE INDEX external_identity_resolution_supersedes ON external_identity_resolution (supersedes_id);

CREATE TABLE external_report_dismissal (
    resolution_id TEXT NOT NULL REFERENCES external_identity_resolution (id),
    report_id TEXT NOT NULL REFERENCES external_identity_report (id),
    mask TEXT NOT NULL CHECK (json_valid(mask)),
    PRIMARY KEY (resolution_id, report_id, mask)
) STRICT;

CREATE INDEX external_dismissal_report ON external_report_dismissal (report_id);
