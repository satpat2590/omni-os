// Check-ins survive being offline. Each one gets its request id before anything is sent and is
// saved first, so a retry — after a lost connection, a closed tab or a crash — reuses the same id
// and the bridge returns the original receipt instead of counting it twice.
import { ApiError, api, type CompletionReceipt, type Connection, newRequestId, Offline } from "../api/client";
import { adoptUnscoped, hostScope, queueStore } from "./db";

export interface QueuedCheckIn {
  requestId: string;
  /** The host it is for (`hostScope`). A record queued before this field existed has none, and the
   *  first host to read the queue adopts it, as every host would have before. */
  scope?: string;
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

function shouldSignInAgain(conn: Connection, error: unknown) {
  return conn.auth === "passkey" && error instanceof ApiError && error.status === 401;
}

function send(conn: Connection, item: QueuedCheckIn) {
  const body = {
    notes: item.notes,
    ...(item.quality === undefined ? {} : { quality: item.quality }),
    occurred_at: item.occurredAt ?? item.queuedAt,
  };
  return api.completeTask(conn, item.taskId, body, item.requestId);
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
    scope: hostScope(conn),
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

/** This host's check-ins waiting to be sent, oldest first. Another host's are left where they are. */
export async function pending(conn: Pick<Connection, "bridge" | "username">): Promise<QueuedCheckIn[]> {
  const scope = hostScope(conn);
  await adoptUnscoped(scope);
  const mine = (await queueStore.all<QueuedCheckIn>()).filter((item) => item.scope === scope);
  return mine.sort((a, b) => a.queuedAt.localeCompare(b.queuedAt));
}

export interface ReplayResult {
  sent: number;
  refused: { item: QueuedCheckIn; error: string }[];
  remaining: number;
}

const running = new Map<string, Promise<ReplayResult>>();

/** Send this host's queue, oldest first, each with its own request id. One replay per host at a time. */
export function replay(conn: Connection): Promise<ReplayResult> {
  const scope = hostScope(conn);
  let current = running.get(scope);
  if (!current) {
    current = replayOnce(conn).finally(() => {
      running.delete(scope);
    });
    running.set(scope, current);
  }
  return current;
}

async function replayOnce(conn: Connection): Promise<ReplayResult> {
  const result: ReplayResult = { sent: 0, refused: [], remaining: 0 };
  const items = await pending(conn);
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
