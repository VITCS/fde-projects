// "Sign in with Acme SSO" via SAML 2.0 (HTTP-POST binding).
// Many large enterprises still only offer SAML, so a real broker must speak both.
import { Router } from "express";
import { randomBytes } from "node:crypto";
import { DOMParser } from "@xmldom/xmldom";
import { SignedXml } from "xml-crypto";
import { SAML_IDP_ENTITY_ID, SAML_IDP_SSO_URL, SAML_SP_ENTITY_ID } from "../config.js";
import { audit } from "../shared/audit.js";
import { loadKey } from "../shared/keys.js";
import { startSession } from "./session.js";
import { markSeenOnce } from "./store.js";

const SAML_NS = "urn:oasis:names:tc:SAML:2.0:assertion";
const DSIG_NS = "http://www.w3.org/2000/09/xmldsig#";
const CLOCK_SKEW_MS = 30_000;

export interface SamlUser {
  assertionId: string; notOnOrAfter: number;
  uid: string; email: string; name: string; groups: string[];
}

/**
 * Verify a base64 SAMLResponse and return the user inside it.
 * The #1 SAML bug in the wild is "XML Signature Wrapping": the attacker leaves
 * the signed assertion in place and adds a second, fake one. We defend by
 * (a) demanding exactly one Assertion and one Signature and
 * (b) reading user data ONLY from the bytes the signature actually covers.
 */
export function verifySamlResponse(
  samlResponseB64: string,
  opts = { idpPublicPem: "", issuer: SAML_IDP_ENTITY_ID, audience: SAML_SP_ENTITY_ID },
): SamlUser {
  const xml = Buffer.from(samlResponseB64, "base64").toString("utf8");
  const doc = new DOMParser().parseFromString(xml, "text/xml");
  const signatures = doc.getElementsByTagNameNS(DSIG_NS, "Signature");
  const assertions = doc.getElementsByTagNameNS(SAML_NS, "Assertion");
  if (signatures.length !== 1 || assertions.length !== 1) {
    throw new Error("Expected exactly one signed Assertion");
  }

  const verifier = new SignedXml({ publicCert: opts.idpPublicPem || loadKey("idp").publicPem });
  // xmldom's Node type and the DOM lib's Node type differ only on paper.
  verifier.loadSignature(signatures[0] as unknown as Node);
  if (!verifier.checkSignature(xml)) throw new Error("Bad SAML signature");

  const signed = verifier.getSignedReferences();
  if (signed.length !== 1) throw new Error("Signature must cover exactly the Assertion");
  const assertion = new DOMParser().parseFromString(signed[0], "text/xml").documentElement;
  if (!assertion || assertion.localName !== "Assertion" || assertion.namespaceURI !== SAML_NS) {
    throw new Error("Signed element is not an Assertion");
  }

  const first = (tag: string) => assertion.getElementsByTagNameNS(SAML_NS, tag)[0];
  if (first("Issuer")?.textContent !== opts.issuer) throw new Error("Wrong issuer");
  if (first("Audience")?.textContent !== opts.audience) throw new Error("Assertion not meant for us");

  const conditions = first("Conditions");
  const notBefore = Date.parse(conditions?.getAttribute("NotBefore") ?? "");
  const notOnOrAfter = Date.parse(conditions?.getAttribute("NotOnOrAfter") ?? "");
  const now = Date.now();
  if (!(notBefore - CLOCK_SKEW_MS <= now && now < notOnOrAfter + CLOCK_SKEW_MS)) {
    throw new Error("Assertion expired or not yet valid");
  }

  const attrs: Record<string, string[]> = {};
  const attrNodes = assertion.getElementsByTagNameNS(SAML_NS, "Attribute");
  for (let i = 0; i < attrNodes.length; i++) {
    const a = attrNodes[i];
    const values = a.getElementsByTagNameNS(SAML_NS, "AttributeValue");
    attrs[a.getAttribute("Name") ?? ""] = Array.from({ length: values.length }, (_, j) => values[j].textContent ?? "");
  }
  if (!attrs.uid?.[0]) throw new Error("Assertion has no uid attribute");

  return {
    assertionId: assertion.getAttribute("ID") ?? "",
    notOnOrAfter,
    uid: attrs.uid[0],
    email: first("NameID")?.textContent ?? "",
    name: attrs.name?.[0] ?? "",
    groups: attrs.groups ?? [],
  };
}

export const samlLogin = Router();

samlLogin.get("/login/saml", (_req, res) => {
  const relay = randomBytes(16).toString("base64url"); // like OIDC's `state`
  // The IdP POSTs back to us from ITS site. Browsers only attach cookies to such a
  // cross-site POST when SameSite=None + Secure (HTTPS). On localhost both services
  // count as the same site, so "lax" works for the demo.
  const prod = process.env.NODE_ENV === "production";
  res.cookie("saml_relay", relay, { httpOnly: true, sameSite: prod ? "none" : "lax", secure: prod, maxAge: 5 * 60_000 });
  res.redirect(`${SAML_IDP_SSO_URL}?RelayState=${relay}`);
});

// ACS = Assertion Consumer Service: where the IdP's auto-submitting form lands.
samlLogin.post("/saml/acs", (req, res) => {
  const { SAMLResponse, RelayState } = req.body as Record<string, string>;
  if (!RelayState || RelayState !== req.cookies.saml_relay) {
    return res.status(400).send("Unexpected SAML response (RelayState mismatch). Start again.");
  }
  res.clearCookie("saml_relay");
  let user: SamlUser;
  try {
    user = verifySamlResponse(SAMLResponse);
  } catch (e) {
    audit({ service: "broker", action: "login.saml_rejected", actor: "unknown", detail: { error: (e as Error).message } });
    return res.status(401).send(`SAML rejected: ${(e as Error).message}`);
  }
  // A captured assertion can't be posted a second time.
  if (!markSeenOnce(`saml:${user.assertionId}`, user.notOnOrAfter + CLOCK_SKEW_MS)) {
    return res.status(401).send("SAML assertion replay detected");
  }
  startSession(res, { userId: user.uid, email: user.email, name: user.name, groups: user.groups, via: "saml" });
  audit({ service: "broker", action: "login.saml", actor: user.uid });
  res.redirect("/");
});
