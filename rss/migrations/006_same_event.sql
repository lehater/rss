CREATE TABLE observation_event_link (
    id TEXT NOT NULL PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES observation_event (id),
    same_event_as TEXT NOT NULL REFERENCES observation_event (id),
    evidence TEXT NOT NULL CHECK (json_valid(evidence)),
    reason TEXT NOT NULL,
    actor TEXT NOT NULL CHECK (actor = 'S2'),
    decided_at TEXT NOT NULL,
    CHECK (event_id <> same_event_as),
    UNIQUE (event_id, same_event_as)
) STRICT;

CREATE INDEX observation_event_link_peer ON observation_event_link (same_event_as);
