// Typed inbox listeners, per-inbox idempotency, request report recording, and outbound error capture (FN3/FN4/FN6).

import type { Context, FederationBuilder, InboxContext, InboxRequestReport } from "@fedify/fedify";
import { Accept, Activity, Add, Announce, Block, Create, Delete, Flag, Follow, Like, Move, QuoteRequest, Reject, Remove, Undo, Update } from "@fedify/fedify/vocab";
import { SERVER_ACTOR_ID } from "./internal_api.ts";

export interface InboxBuilderDeps {
  onActivity: (ctx: InboxContext<void>, activity: Activity) => Promise<void>;
  onRequestFinished: (ctx: { request: Request }, report: InboxRequestReport) => Promise<void>;
  onError: (_ctx: Context<void>, error: Error) => void;
}

export function registerInbox(builder: FederationBuilder<void>, deps: InboxBuilderDeps): void {
  builder
    .setInboxListeners("/ap/actors/{identifier}/inbox", "/ap/inbox")
    .on(Follow, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Undo, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Accept, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Reject, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Create, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Update, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Delete, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Like, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Announce, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(QuoteRequest, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Flag, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Block, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Move, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Add, (ctx, activity) => deps.onActivity(ctx, activity))
    .on(Remove, (ctx, activity) => deps.onActivity(ctx, activity))
    .withIdempotency("per-inbox")
    // Fetches of remote documents for the shared inbox use the server actor key.
    .setSharedKeyDispatcher(() => ({ identifier: SERVER_ACTOR_ID }))
    .onRequestFinished((ctx, report) => deps.onRequestFinished(ctx, report))
    .onError((ctx, error) => deps.onError(ctx, error));
}
