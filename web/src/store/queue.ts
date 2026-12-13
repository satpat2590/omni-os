// Check-ins survive being offline. Each one gets its request id before anything is sent and is
// saved first, so a retry — after a lost connection, a closed tab or a crash — reuses the same id
// and the bridge returns the original receipt instead of counting it twice.
import { ApiError, api, type CompletionReceipt, type Connection, newRequestId, Offline } from "../api/client";
import { queueStore } from "./db";

export interface QueuedCheckIn {
  requestId: string;
  taskId: number;
  taskTitle: string;
  notes: string;
  quality?: number;
  queuedAt: string;
  /** When the activity happened. Set when queued; a record queued before this field existed
   *  falls back to `queuedAt`, so an older offline check-in still lands on its original day. */
  occurredAt?: string;
  attempts: number;
  lastError?: string;
}

export type CheckInResult = { status: "sent"; receipt: CompletionReceipt } | { status: "queued" };

function send(conn: Connection, item: QueuedCheckIn) {
  const body = {
    notes: item.notes,
    ...(item.quality === undefined ? {} : { quality: item.quality }),
    occurred_at: item.occurredAt ?? item.queuedAt,
  };
  return api.completeTask(conn, item.taskId, body, item.requestId);
}

function shouldSignInAgain(conn: Connection, error: unknown) {
  return conn.auth === "passkey" && error instanceof ApiError && error.status === 401;
}

export async function checkIn(
  conn: Connection,
  task: { id: number; title: string },
  notes: string,
  quality?: number,
): Promise<CheckInResult> {
  const now = new Date().toISOString();
  const item: QueuedCheckIn = {
    requestId: newRequestId(),
    taskId: task.id,
    taskTitle: task.title,
    notes,
    quality,
    queuedAt: now,
    occurredAt: now,
    attempts: 0,
  };
  await queueStore.put(item);
  try {
    const receipt = await send(conn, item);
    await queueStore.delete(item.requestId);
    return { status: "sent", receipt };
  } catch (error) {
    if (shouldSignInAgain(conn, error)) throw error; // keep the saved check-in for the same connection
    if (error instanceof Offline || (error instanceof ApiError && error.transient)) {
      await queueStore.put({ ...item, attempts: 1, lastError: (error as Error).message });
      return { status: "queued" };
    }
    await queueStore.delete(item.requestId); // refused for good (403, 404, 409…): don't retry it
    throw error;
  }
}

export async function pending(): Promise<QueuedCheckIn[]> {
  const items = await queueStore.all<QueuedCheckIn>();
  return items.sort((a, b) => a.queuedAt.localeCompare(b.queuedAt));
}

export interface ReplayResult {
  sent: number;
  refused: { item: QueuedCheckIn; error: string }[];
  remaining: number;
}

let running: Promise<ReplayResult> | null = null;

/** Send what is queued, oldest first, each with its own request id. One replay runs at a time. */
export function replay(conn: Connection): Promise<ReplayResult> {
  if (!running) {
    running = replayOnce(conn).finally(() => {
      running = null;
    });
  }
  return running;
}

async function replayOnce(conn: Connection): Promise<ReplayResult> {
  const result: ReplayResult = { sent: 0, refused: [], remaining: 0 };
  const items = await pending();
  for (const [index, item] of items.entries()) {
    try {
      await send(conn, item);
      await queueStore.delete(item.requestId);
      result.sent += 1;
    } catch (error) {
      if (shouldSignInAgain(conn, error)) throw error;
      if (error instanceof Offline) {
        result.remaining = items.length - index;
        return result;
      }
      if (error instanceof ApiError && error.transient) {
        await queueStore.put({ ...item, attempts: item.attempts + 1, lastError: error.message });
        result.remaining += 1;
        continue;
      }
      await queueStore.delete(item.requestId);
      result.refused.push({ item, error: (error as Error).message });
    }
  }
  return result;
}
