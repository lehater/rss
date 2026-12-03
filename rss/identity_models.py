from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import models as m


class Subject(m.Model):
    kind: Literal["item", "offer"]
    id: m.ID


class EventScope(m.Model):
    kind: Literal["events"]
    event_ids: Annotated[list[m.ID], Field(min_length=1, max_length=64)]
    evidence: m.Evidence

    @model_validator(mode="after")
    def unique_events(self):
        if len(set(self.event_ids)) != len(self.event_ids):
            raise ValueError("Scope event IDs must be unique")
        return self


class VariantSignature(m.Model):
    key: m.ID
    evidence: m.Evidence


class VariantInterval(m.Model):
    kind: Literal["variant_interval"]
    variant_signature: VariantSignature
    effective_from: m.Timestamp | m.Unbounded
    effective_to: m.Timestamp | m.Unbounded
    evidence: m.Evidence

    @model_validator(mode="after")
    def ordered_bounds(self):
        if (
            isinstance(self.effective_from, str)
            and isinstance(self.effective_to, str)
            and datetime.fromisoformat(self.effective_from) >= datetime.fromisoformat(self.effective_to)
        ):
            raise ValueError("The half-open interval must have a positive extent")
        return self


class FullMask(m.Model):
    kind: Literal["all"]


class UnknownScope(m.Model):
    kind: Literal["unknown"]


DecisionScope = Annotated[EventScope | VariantInterval, Field(discriminator="kind")]
ScopeMask = Annotated[EventScope | VariantInterval | FullMask, Field(discriminator="kind")]
ExternalScope = Annotated[EventScope | VariantInterval | UnknownScope, Field(discriminator="kind")]
State = Literal["candidate", "confirmed", "rejected", "disputed", "ended"]


class DecisionReplacement(m.Model):
    decision_id: m.ID
    mask: ScopeMask


class IdentityInput(m.Model):
    expected_revision: m.Revision
    subject: Subject
    state: State
    ti_id: m.ID | None = None
    scope: DecisionScope
    evidence: m.Evidence
    reason: m.Text
    replaces: list[DecisionReplacement] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def positive_states_need_target(self):
        if self.state in ("candidate", "confirmed") and self.ti_id is None:
            raise ValueError("A candidate or confirmation requires ti_id")
        return self


class IdentityRead(m.Model):
    decision_id: m.ID
    subject: Subject
    state: State
    ti_id: m.ID | None
    scope: DecisionScope
    evidence: m.Evidence
    reason: m.Text
    replaces: list[DecisionReplacement] = Field(default_factory=list)
    replaced_by: list[DecisionReplacement] = Field(default_factory=list)
    actor: Literal["S2"]
    decided_at: m.Timestamp


class IdentityWrite(m.Model):
    decision_id: m.ID


class ExternalIdentityReport(m.Model):
    observed_at: m.Value[m.Timestamp] = Field(default_factory=m.Unspecified)
    variant_properties: m.VariantProperties = Field(default_factory=m.VariantProperties)
    claimed_identifiers: list[m.Identifier] = Field(default_factory=list, max_length=32)
    scope: ExternalScope = Field(default_factory=lambda: UnknownScope(kind="unknown"))
    evidence: m.Evidence


class ExternalIdentityInput(m.Model):
    subject: Subject
    report: ExternalIdentityReport


class ExternalIdentityWrite(m.Model):
    report_id: m.ID
    outcome: Literal["new", "repeated", "conflict"]
    issues: list[str] = Field(default_factory=list)


class ReportDismissal(m.Model):
    report_id: m.ID
    mask: ScopeMask


class VariantChange(m.Model):
    kind: Literal["replaced", "disputed", "retracted"]
    affected_offer_id: m.ID
    old_variant_signature: m.Value[VariantSignature] = Field(default_factory=m.Unspecified)
    effective_at: m.Value[m.Timestamp] = Field(default_factory=m.Unspecified)
    successor_signature: m.Value[VariantSignature] = Field(default_factory=m.Unspecified)
    supersedes_id: m.ID | None = None
    evidence: m.Evidence

    @model_validator(mode="after")
    def check_change_shape(self):
        if self.kind == "replaced" and (
            m.value_of(self.old_variant_signature) is None or m.value_of(self.effective_at) is None
        ):
            raise ValueError("A replacement requires a known old variant and effective moment")
        if self.kind == "retracted" and self.supersedes_id is None:
            raise ValueError("A retraction requires supersedes_id")
        return self


class ExternalIdentityCorrectionInput(m.Model):
    expected_revision: m.Revision
    subject: Subject
    dismiss: list[ReportDismissal] = Field(default_factory=list, max_length=64)
    replacement: ExternalIdentityReport | None = None
    variant_change: VariantChange | None = None
    evidence: m.Evidence
    reason: m.Text

    @model_validator(mode="after")
    def has_action(self):
        if not (self.dismiss or self.replacement or self.variant_change):
            raise ValueError("An external identity correction requires at least one action")
        return self


class ExternalIdentityCorrectionWrite(m.Model):
    resolution_id: m.ID
    replacement_report_id: m.ID | None = None


class ExternalIdentityReportRead(m.Model):
    report_id: m.ID
    subject: Subject
    report: ExternalIdentityReport
    reported_at: m.Timestamp


class ExternalIdentityResolutionRead(m.Model):
    resolution_id: m.ID
    subject: Subject
    dismiss: list[ReportDismissal]
    replacement_report_id: m.ID | None
    variant_change: VariantChange | None
    evidence: m.Evidence
    reason: m.Text
    actor: Literal["S2"]
    decided_at: m.Timestamp


class ExternalIdentityRead(m.Model):
    reports: list[ExternalIdentityReportRead]
    resolutions: list[ExternalIdentityResolutionRead]
