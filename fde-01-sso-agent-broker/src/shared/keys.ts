// Creating, saving and loading the cryptographic keys every service uses.
//
// Three key pairs exist in this project:
//   idp     (RS256) – the company login server signs ID tokens, SAML assertions
//                     and security events with it.
//   broker  (ES256) – the broker signs the 5-minute agent tokens with it.
//   agent-calendar-assistant (ES256) – the AI agent proves "I am really the
//                     calendar assistant" with it.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { randomUUID } from "node:crypto";
import { exportJWK, exportPKCS8, exportSPKI, generateKeyPair, importJWK, type JWK } from "jose";
import { KEYS_DIR } from "../config.js";

export type KeyName = "idp" | "broker" | "agent-calendar-assistant";

const ALGS: Record<KeyName, "RS256" | "ES256"> = {
  idp: "RS256",
  broker: "ES256",
  "agent-calendar-assistant": "ES256",
};

export interface StoredKey {
  kid: string; // "key id" – lets verifiers pick the right key during rotation
  alg: "RS256" | "ES256";
  privateJwk: JWK;
  publicJwk: JWK;
  privatePem: string; // PEM copies: the SAML library wants this format
  publicPem: string;
}

const file = (name: KeyName, dir = KEYS_DIR) => path.join(dir, `${name}.json`);

/** Make any missing key pairs. Safe to run again: existing keys are kept. */
export async function ensureKeys(dir = KEYS_DIR): Promise<KeyName[]> {
  mkdirSync(dir, { recursive: true });
  const created: KeyName[] = [];
  for (const name of Object.keys(ALGS) as KeyName[]) {
    if (existsSync(file(name, dir))) continue;
    const alg = ALGS[name];
    const { privateKey, publicKey } = await generateKeyPair(alg, { extractable: true });
    const kid = `${name}-${randomUUID().slice(0, 8)}`;
    const stored: StoredKey = {
      kid,
      alg,
      privateJwk: { ...(await exportJWK(privateKey)), kid, alg, use: "sig" },
      publicJwk: { ...(await exportJWK(publicKey)), kid, alg, use: "sig" },
      privatePem: await exportPKCS8(privateKey),
      publicPem: await exportSPKI(publicKey),
    };
    // mode 0o600 = only your user account may read the private key file
    writeFileSync(file(name, dir), JSON.stringify(stored, null, 2), { mode: 0o600 });
    created.push(name);
  }
  return created;
}

const cache = new Map<string, StoredKey>();

export function loadKey(name: KeyName): StoredKey {
  const f = file(name);
  if (!cache.has(f)) {
    if (!existsSync(f)) throw new Error(`Missing key ${f}. Run "npm run setup" first.`);
    cache.set(f, JSON.parse(readFileSync(f, "utf8")));
  }
  return cache.get(f)!;
}

/** Turn the stored JWK into a key object that jose can sign with. */
export async function privateKeyFor(name: KeyName) {
  const k = loadKey(name);
  return importJWK(k.privateJwk, k.alg);
}

export async function publicKeyFor(name: KeyName) {
  const k = loadKey(name);
  return importJWK(k.publicJwk, k.alg);
}
