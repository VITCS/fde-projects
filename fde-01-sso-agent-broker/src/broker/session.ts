// Remembering the logged-in human between page loads (a browser cookie).
import type { Request, Response } from "express";
import { randomBytes } from "node:crypto";
import { sessions, type Session } from "./store.js";

const COOKIE = "broker_sid";

export function startSession(res: Response, s: Omit<Session, "id" | "createdAt">) {
  const id = randomBytes(32).toString("base64url"); // unguessable
  sessions.set(id, { ...s, id, createdAt: Date.now() });
  res.cookie(COOKIE, id, {
    httpOnly: true, // page JavaScript can't read it → XSS can't steal it
    sameSite: "lax", // other sites can't POST forms with it → blocks CSRF
    secure: process.env.NODE_ENV === "production", // HTTPS-only in prod
    maxAge: 8 * 60 * 60 * 1000,
  });
}

export function currentSession(req: Request): Session | undefined {
  const id = req.cookies?.[COOKIE];
  return id ? sessions.get(id) : undefined;
}

export function endSession(req: Request, res: Response) {
  const id = req.cookies?.[COOKIE];
  if (id) sessions.delete(id);
  res.clearCookie(COOKIE);
}

/** Used by automatic revocation: log a user out everywhere. */
export function endAllSessionsFor(userId: string) {
  for (const [id, s] of sessions) if (s.userId === userId) sessions.delete(id);
}
