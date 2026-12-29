import { Capacitor } from "@capacitor/core";
import { browserStore } from "./browser";
import { sqliteStore } from "./sqlite";
import type { StudyStore } from "../study";

export async function openStore(): Promise<StudyStore> {
  if (!Capacitor.isNativePlatform()) return browserStore();

  // A native database error must remain visible. Falling back to a second,
  // empty browser database would make the user's saved progress disappear.
  const { CapacitorSQLite, SQLiteConnection } = await import("@capacitor-community/sqlite");
  const sqlite = new SQLiteConnection(CapacitorSQLite);
  const name = "deeptutor";
  await sqlite.checkConnectionsConsistency();
  const db = await sqlite.createConnection(name, false, "no-encryption", 1, false);
  await db.open();
  const { nativePhotos } = await import("./nativePhotos");
  return sqliteStore(db, nativePhotos);
}
