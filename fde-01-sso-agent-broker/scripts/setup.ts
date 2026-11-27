// npm run setup
// 1. Creates .env from .env.example with fresh random secrets.
// 2. Generates the three signing key pairs into .keys/.
import { copyFileSync, existsSync, readFileSync, writeFileSync } from "node:fs";
import { randomBytes } from "node:crypto";

if (!existsSync(".env")) {
  copyFileSync(".env.example", ".env");
  const filled = readFileSync(".env", "utf8").replaceAll(
    "change-me",
    () => randomBytes(24).toString("base64url"), // a new secret for each line
  );
  writeFileSync(".env", filled, { mode: 0o600 });
  console.log("✔ created .env with random secrets");
} else {
  console.log("• .env already exists, leaving it alone");
}

// Import after .env exists so config.ts picks up KEYS_DIR from it.
const { ensureKeys } = await import("../src/shared/keys.js");
const { KEYS_DIR } = await import("../src/config.js");
const created = await ensureKeys();
console.log(
  created.length
    ? `✔ generated keys: ${created.join(", ")} → ${KEYS_DIR}`
    : `• keys already exist in ${KEYS_DIR}`,
);
console.log('\nNext: run "npm run dev" and open http://localhost:4001');
