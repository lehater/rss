import { useSyncExternalStore } from "react";

type RevisionKnowledge = {
  maximum: number | null;
  rejected: number | null;
  generation: number;
};

let knowledge: RevisionKnowledge = { maximum: null, rejected: null, generation: 0 };
const listeners = new Set<() => void>();

function update(next: RevisionKnowledge): void {
  knowledge = next;
  listeners.forEach((listener) => listener());
}

export function observeRevision(revision: number): void {
  if (knowledge.maximum !== null && revision <= knowledge.maximum) return;
  update({ ...knowledge, maximum: revision });
}

export function rejectRevision(expectedRevision: number, currentRevision?: number): void {
  const { maximum, rejected } = knowledge;
  const nextMaximum = currentRevision === undefined ? maximum
    : maximum === null ? currentRevision : Math.max(maximum, currentRevision);
  update({
    maximum: nextMaximum,
    rejected: Math.max(expectedRevision, rejected ?? expectedRevision),
    generation: knowledge.generation + 1,
  });
}

export function invalidateReads(): void {
  update({ ...knowledge, generation: knowledge.generation + 1 });
}

export function readGeneration(): number {
  return knowledge.generation;
}

export function isCurrentSnapshot(
  snapshot: { revision: number; generation: number },
  { maximum, rejected, generation }: RevisionKnowledge,
): boolean {
  return snapshot.generation === generation &&
    (maximum === null || snapshot.revision >= maximum) &&
    (rejected === null || snapshot.revision > rejected);
}

export function isCurrentRead(revision: number, generation: number): boolean {
  return isCurrentSnapshot({ revision, generation }, knowledge);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useRevision(): RevisionKnowledge {
  return useSyncExternalStore(subscribe, () => knowledge);
}
