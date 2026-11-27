// Building a signed SAML assertion — the XML "passport" older enterprise
// systems use instead of OIDC's JSON ID token.
import { randomUUID } from "node:crypto";
import { SignedXml } from "xml-crypto";
import { esc } from "../shared/html.js";
import type { DirectoryUser } from "./users.js";

export const SAML_ALGS = {
  c14n: "http://www.w3.org/2001/10/xml-exc-c14n#",
  rsaSha256: "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256",
  sha256: "http://www.w3.org/2001/04/xmlenc#sha256",
  enveloped: "http://www.w3.org/2000/09/xmldsig#enveloped-signature",
};

interface BuildArgs {
  user: DirectoryUser;
  issuer: string; // the IdP's entity ID
  audience: string; // the SP (broker) entity ID it is meant for
  acsUrl: string; // where the browser will POST it
  privatePem: string;
  lifetimeSeconds?: number;
}

/** Returns the SAMLResponse XML with a signed <Assertion> inside. */
export function buildSignedSamlResponse(a: BuildArgs): string {
  const now = new Date();
  const later = new Date(now.getTime() + (a.lifetimeSeconds ?? 300) * 1000);
  const iso = (d: Date) => d.toISOString();
  const assertionId = `_${randomUUID()}`;

  const attributes = [
    ["uid", [a.user.id]], // immutable id: emails can change, ids must not
    ["email", [a.user.email]],
    ["name", [a.user.name]],
    ["groups", a.user.groups],
  ] as const;

  const xml =
    `<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ` +
    `ID="_${randomUUID()}" Version="2.0" IssueInstant="${iso(now)}" Destination="${esc(a.acsUrl)}">` +
    `<saml:Issuer>${esc(a.issuer)}</saml:Issuer>` +
    `<samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>` +
    `<saml:Assertion ID="${assertionId}" Version="2.0" IssueInstant="${iso(now)}">` +
    `<saml:Issuer>${esc(a.issuer)}</saml:Issuer>` +
    `<saml:Subject><saml:NameID Format="urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress">${esc(a.user.email)}</saml:NameID>` +
    `<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">` +
    `<saml:SubjectConfirmationData NotOnOrAfter="${iso(later)}" Recipient="${esc(a.acsUrl)}"/></saml:SubjectConfirmation></saml:Subject>` +
    `<saml:Conditions NotBefore="${iso(now)}" NotOnOrAfter="${iso(later)}">` +
    `<saml:AudienceRestriction><saml:Audience>${esc(a.audience)}</saml:Audience></saml:AudienceRestriction></saml:Conditions>` +
    `<saml:AuthnStatement AuthnInstant="${iso(now)}" SessionIndex="${assertionId}">` +
    `<saml:AuthnContext><saml:AuthnContextClassRef>urn:oasis:names:tc:SAML:2.0:ac:classes:PasswordProtectedTransport</saml:AuthnContextClassRef></saml:AuthnContext></saml:AuthnStatement>` +
    `<saml:AttributeStatement>` +
    attributes
      .map(
        ([name, values]) =>
          `<saml:Attribute Name="${name}">` +
          values.map((v) => `<saml:AttributeValue>${esc(v)}</saml:AttributeValue>`).join("") +
          `</saml:Attribute>`,
      )
      .join("") +
    `</saml:AttributeStatement></saml:Assertion></samlp:Response>`;

  // Sign ONLY the <Assertion>. The signature goes inside it, right after its <Issuer>.
  const sig = new SignedXml({
    privateKey: a.privatePem,
    canonicalizationAlgorithm: SAML_ALGS.c14n,
    signatureAlgorithm: SAML_ALGS.rsaSha256,
  });
  sig.addReference({
    xpath: "//*[local-name(.)='Assertion']",
    digestAlgorithm: SAML_ALGS.sha256,
    transforms: [SAML_ALGS.enveloped, SAML_ALGS.c14n],
  });
  sig.computeSignature(xml, {
    location: { reference: "//*[local-name(.)='Assertion']/*[local-name(.)='Issuer']", action: "after" },
  });
  return sig.getSignedXml();
}
