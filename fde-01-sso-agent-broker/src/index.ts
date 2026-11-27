// Starts all three services in one process so `npm run dev` is all you need.
// In production each would be its own deployment.
import { API_URL, BROKER_URL, IDP_URL, port } from "./config.js";
import { loadKey } from "./shared/keys.js";
import { createIdpApp } from "./idp/server.js";
import { createBrokerApp } from "./broker/server.js";
import { createResourceApp } from "./resource/server.js";

loadKey("broker"); // fail fast with a friendly message if setup wasn't run

createIdpApp().listen(port(IDP_URL), () => console.log(`🏢 Mock IdP (OIDC + SAML) → ${IDP_URL}`));
createBrokerApp().listen(port(BROKER_URL), () => console.log(`🔐 Delegation broker     → ${BROKER_URL}`));
createResourceApp().listen(port(API_URL), () => console.log(`📅 Calendar API          → ${API_URL}`));
