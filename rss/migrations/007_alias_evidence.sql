-- Schema 6 also accepted new searches submitted against retired aliases.
-- Keep those reports in history without using them for the surviving position.
INSERT OR IGNORE INTO search_evidence_dismissal (evidence_id, correction_id)
SELECT evidence.id, retired.correction_id
FROM position_correction AS retired
JOIN catalog_correction AS correction ON correction.id = retired.correction_id
JOIN search_evidence AS evidence ON evidence.position_id = retired.position_id
WHERE retired.duplicate_of IS NOT NULL AND retired.previous_duplicate_of IS NULL
    AND evidence.reported_at > correction.recorded_at;

-- Before schema 7, a correction could dismiss the survivor's evidence while
-- leaving the evidence of its then-current aliases untouched.
CREATE TEMP TABLE alias_evidence_cutoff AS
SELECT alias.position_id, root.sequence, root.correction_id, correction.recorded_at
FROM position_correction AS root
JOIN catalog_correction AS correction ON correction.id = root.correction_id
JOIN position_correction AS alias ON alias.duplicate_of = root.position_id
    AND alias.sequence < root.sequence
WHERE (
    correction.action = 'correct_properties'
    OR (correction.action IN ('relink_position', 'retire_duplicate') AND root.previous_ti_id <> root.ti_id)
)
AND NOT EXISTS (
    SELECT 1 FROM position_correction AS later
    WHERE later.position_id = alias.position_id
        AND later.sequence > alias.sequence AND later.sequence < root.sequence
);

INSERT OR IGNORE INTO candidate_link_dismissal (candidate_id, correction_id)
SELECT candidate.id, cutoff.correction_id
FROM alias_evidence_cutoff AS cutoff
JOIN candidate_link AS candidate ON candidate.position_id = cutoff.position_id
ORDER BY cutoff.sequence;

INSERT OR IGNORE INTO search_evidence_dismissal (evidence_id, correction_id)
SELECT evidence.id, cutoff.correction_id
FROM alias_evidence_cutoff AS cutoff
JOIN search_evidence AS evidence ON evidence.position_id = cutoff.position_id
WHERE evidence.reported_at <= cutoff.recorded_at
ORDER BY cutoff.sequence;

DROP TABLE alias_evidence_cutoff;
