import { previewRestore } from "./backup";
import { applyChange, type StudyData, type StudyStore } from "./study";

async function readBundle() {
  const response = await fetch("/offline-bank.json", { cache: "no-store" });
  if (!response.ok) throw new Error("无法读取安装包中的题库");
  return response.text();
}

export async function installBundledBank(store: StudyStore, local: StudyData, checksum: string, read = readBundle) {
  if (!/^[0-9a-f]{64}$/.test(checksum)) throw new Error("内置题库编号无效");
  if (local.bankVersion === checksum) return local;
  const { change } = previewRestore(await read(), local, checksum);
  // Save the marker in the same transaction as the questions, so an interrupted install retries.
  change.bankVersion = checksum;
  if (!local.bankVersion && !local.questions.length && !local.users?.other.round &&
      !local.users?.other.attempts.length) change.showExamples = false;
  await store.commit(change);
  return applyChange(local, change);
}
