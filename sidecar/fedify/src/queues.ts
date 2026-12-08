// Role-split SQLite message queues and legacy queue migration for the Fedify sidecar (FN3).

import type { DatabaseSync } from "node:sqlite";
import { type FederationQueueOptions, ParallelMessageQueue } from "@fedify/fedify";
import { SqliteMessageQueue } from "@fedify/sqlite";

export const LEGACY_QUEUE_TABLE = "fedify_message";
export const QUEUE_TABLES = {
  inbox: "fedify_msg_inbox",
  outbox: "fedify_msg_outbox",
  fanout: "fedify_msg_fanout",
  task: "fedify_msg_task",
} as const;
export const OUTBOX_QUEUE_WORKERS = 4;

export interface SidecarQueues {
  queues: FederationQueueOptions;
  depth(): Promise<number>;
}

type QueueRole = keyof typeof QUEUE_TABLES;

interface LegacyQueueRow {
  id: string;
  message: string;
  created: number;
  scheduled: number;
  ordering_key: string | null;
}

function classifyLegacyMessage(encoded: string): QueueRole {
  try {
    const parsed = JSON.parse(encoded) as { type?: unknown } | null;
    if (parsed !== null && typeof parsed === "object") {
      if (parsed.type === "inbox") return "inbox";
      if (parsed.type === "fanout") return "fanout";
      if (parsed.type === "task") return "task";
    }
  } catch {
    // Non-JSON legacy rows default to the outbox queue.
  }
  return "outbox";
}

// Moves any queued rows from the single legacy `fedify_message` table into the role-split tables and drops the legacy table.
export function migrateLegacyQueue(db: DatabaseSync, targets: Record<QueueRole, SqliteMessageQueue>): number {
  const exists = db.prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?").get(LEGACY_QUEUE_TABLE);
  if (exists === undefined) return 0;
  for (const queue of Object.values(targets)) queue.initialize();
  const rows = db.prepare(`SELECT id, message, created, scheduled, ordering_key FROM "${LEGACY_QUEUE_TABLE}"`).all() as unknown as LegacyQueueRow[];
  const inserts = {
    inbox: db.prepare(`INSERT OR IGNORE INTO "${QUEUE_TABLES.inbox}" (id, message, created, scheduled, ordering_key) VALUES (?, ?, ?, ?, ?)`),
    outbox: db.prepare(`INSERT OR IGNORE INTO "${QUEUE_TABLES.outbox}" (id, message, created, scheduled, ordering_key) VALUES (?, ?, ?, ?, ?)`),
    fanout: db.prepare(`INSERT OR IGNORE INTO "${QUEUE_TABLES.fanout}" (id, message, created, scheduled, ordering_key) VALUES (?, ?, ?, ?, ?)`),
    task: db.prepare(`INSERT OR IGNORE INTO "${QUEUE_TABLES.task}" (id, message, created, scheduled, ordering_key) VALUES (?, ?, ?, ?, ?)`),
  };
  db.exec("BEGIN IMMEDIATE;");
  try {
    for (const row of rows) {
      const role = classifyLegacyMessage(row.message);
      inserts[role].run(row.id, row.message, row.created, row.scheduled, row.ordering_key);
    }
    db.exec(`DROP TABLE IF EXISTS "${LEGACY_QUEUE_TABLE}";`);
    db.exec(`DROP TABLE IF EXISTS "${LEGACY_QUEUE_TABLE}_locks";`);
    db.exec("COMMIT;");
  } catch (error) {
    db.exec("ROLLBACK;");
    throw error;
  }
  return rows.length;
}

export function createSidecarQueues(db: DatabaseSync): SidecarQueues {
  const inbox = new SqliteMessageQueue(db, { tableName: QUEUE_TABLES.inbox });
  const outboxRaw = new SqliteMessageQueue(db, { tableName: QUEUE_TABLES.outbox });
  const fanout = new SqliteMessageQueue(db, { tableName: QUEUE_TABLES.fanout });
  const task = new SqliteMessageQueue(db, { tableName: QUEUE_TABLES.task });
  migrateLegacyQueue(db, { inbox, outbox: outboxRaw, fanout, task });
  const outbox = new ParallelMessageQueue(outboxRaw, OUTBOX_QUEUE_WORKERS);
  return {
    queues: { inbox, outbox, fanout, task },
    async depth(): Promise<number> {
      const depths = await Promise.all([inbox.getDepth(), outboxRaw.getDepth(), fanout.getDepth(), task.getDepth()]);
      return depths.reduce((sum, entry) => sum + entry.queued, 0);
    },
  };
}
