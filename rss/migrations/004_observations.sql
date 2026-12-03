CREATE TABLE observation_resolution (
    id TEXT NOT NULL PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES observation_event (id),
    selected_report_id TEXT REFERENCES observation_report (id),
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    reason TEXT NOT NULL,
    actor TEXT NOT NULL CHECK (actor = 'S2'),
    decided_at TEXT NOT NULL,
    supersedes_id TEXT UNIQUE REFERENCES observation_resolution (id)
) STRICT;

CREATE INDEX observation_resolution_event ON observation_resolution (event_id);

CREATE TABLE resolution_report (
    resolution_id TEXT NOT NULL REFERENCES observation_resolution (id),
    report_id TEXT NOT NULL REFERENCES observation_report (id),
    PRIMARY KEY (resolution_id, report_id)
) STRICT;

CREATE INDEX resolution_report_report ON resolution_report (report_id);

CREATE TABLE search_evidence (
    id TEXT NOT NULL PRIMARY KEY,
    position_id TEXT NOT NULL REFERENCES assortment_position (id),
    source TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    reported_at TEXT NOT NULL
) STRICT;

CREATE INDEX search_evidence_position_source ON search_evidence (position_id, source);

CREATE TABLE candidate_link (
    id TEXT NOT NULL PRIMARY KEY,
    position_id TEXT NOT NULL REFERENCES assortment_position (id),
    offer_id TEXT NOT NULL REFERENCES offer (id),
    scope TEXT NOT NULL CHECK (json_valid(scope)),
    evidence TEXT NOT NULL CHECK (json_valid(evidence))
) STRICT;

CREATE INDEX candidate_link_position ON candidate_link (position_id);
CREATE INDEX candidate_link_offer ON candidate_link (offer_id);
