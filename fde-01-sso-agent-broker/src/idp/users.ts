// The fake company directory (think: Okta / Entra ID / Google Workspace users).
// "groups" are what enterprise IT uses to decide who may do what.
export interface DirectoryUser {
  id: string;
  email: string;
  name: string;
  groups: string[];
  active: boolean; // false = deprovisioned (left the company, laptop stolen…)
}

export const directory: DirectoryUser[] = [
  {
    id: "u-alice",
    email: "alice@acme.test",
    name: "Alice Anand",
    groups: ["engineering", "calendar-power-users"],
    active: true,
  },
  {
    id: "u-bob",
    email: "bob@acme.test",
    name: "Bob Banerjee",
    groups: ["sales"],
    active: true,
  },
];

export const findUser = (id: string) => directory.find((u) => u.id === id);
