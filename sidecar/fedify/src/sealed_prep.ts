/**
 * Sealed preparation guardrails for future Fedify sidecar redesign work.
 *
 * This module provides shared types and fail-closed guards for sealed preparatory scaffolds. It does not activate any route, federation behavior, or sidecar hook.
 */

export const BASELINE_COMMIT = "e4aa3d10";
export const BASELINE_FEDIFY_VERSION = "2.4.6";
export const BASELINE_CONTRACT_VERSION = "1.42";

export interface SealedFeatureSpec {
  readonly featureId: string;
  readonly itemNumber: number;
  readonly title: string;
  readonly designDocs: readonly string[];
  readonly currentCodeAnchors: readonly string[];
  readonly redesignRequiredReasons: readonly string[];
  readonly sealed: true;
}

export class SealedPreparationError extends Error {
  readonly featureId: string;
  readonly operation: string;
  readonly redesignReasons: readonly string[];

  constructor(featureId: string, operation: string, redesignReasons: readonly string[]) {
    const reasons = Object.freeze([...redesignReasons]);
    const firstReason = reasons[0] ?? "Unspecified redesign blocker.";
    super(
      `${featureId}::${operation}: SEALED PREPARATION ONLY: redesign against the current codebase is required before unsealing. First reason: ${firstReason}`,
    );
    this.name = "SealedPreparationError";
    this.featureId = featureId;
    this.operation = operation;
    this.redesignReasons = reasons;
  }
}

export function requireUnsealed(spec: SealedFeatureSpec, operation: string): never {
  throw new SealedPreparationError(spec.featureId, operation, spec.redesignRequiredReasons);
}
