import { useSyncExternalStore } from "react";

type RevisionKnowledge = {
  maximum: number | null;
  rejected: number | null;
};

let knowledge: RevisionKnowledge = { maximum: null, rejected: null };
let epoch = 0;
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
  epoch += 1;
  update({ maximum: nextMaximum, rejected: Math.max(expectedRevision, rejected ?? expectedRevision) });
}

export function readEpoch(): number {
  return epoch;
}

export function isCurrentRevision(revision: number, { maximum, rejected }: RevisionKnowledge): boolean {
  return (maximum === null || revision >= maximum) && (rejected === null || revision > rejected);
}

export function isCurrentRead(revision: number, startedAt: number): boolean {
  return startedAt === epoch && isCurrentRevision(revision, knowledge);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useRevision(): RevisionKnowledge {
  return useSyncExternalStore(subscribe, () => knowledge);
}
