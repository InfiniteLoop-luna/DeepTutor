import { pbkdf2Async } from "@noble/hashes/pbkdf2.js";
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex, hexToBytes } from "@noble/hashes/utils.js";
import { applyChange, currentUser, selectUser, type Learner, type StudyData, type StudyStore } from "./study";

const salt = hexToBytes("07383b24ddca994f4c9acee80472c44a");
const iterations = 600_000;
const verifier = "633f4ceefb0732f89ca1750502e2165b89bceec85cec24816d8d1ae794b512d4";

async function checkPassword(password: string) {
  if (!password || password.length > 128) return false;
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) {
    // Some WebViews and local previews don't expose Web Crypto.
    const result = await pbkdf2Async(sha256, password, salt, { c: iterations, dkLen: 32 });
    return bytesToHex(result) === verifier;
  }
  const key = await subtle.importKey("raw", new TextEncoder().encode(password), "PBKDF2", false, ["deriveBits"]);
  const result = await subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt, iterations }, key, 256);
  return bytesToHex(new Uint8Array(result)) === verifier;
}

export async function signIn(store: StudyStore, data: StudyData, learner: Learner, password = "") {
  // The last selection only identifies the owner of saved progress. Always
  // verify the admin password, including on first launch and after a restart.
  if (learner !== "zmx" && (learner !== "admin" || !await checkPassword(password))) return null;
  if (currentUser(data) === learner) return data;
  const change = selectUser(data, learner);
  await store.commit(change);
  return applyChange(data, change);
}
