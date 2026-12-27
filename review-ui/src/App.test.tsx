import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";

const fact = {
  fact_id: "f1",
  kind: "devices",
  source_key: "D9",
  revision: 1,
  reason: "late",
  batch_hash: "abcdef0123456789",
  happened_at: "2026-12-01T08:00:00Z",
  learned_at: "2026-12-01T12:00:00Z",
};
const review = (id: string, number: number) => ({
  id,
  decision_id: `d-${id}`,
  case_id: `case-${number}`,
  customer_id: "C1",
  detail: "",
  original: "cleared",
  control: ["cleared", "cleared", "cleared"],
  corrected: ["escalated", "escalated", "escalated"],
  opened_at: "2026-12-01T13:00:00Z",
});
const record = {
  outcome: "cleared",
  reason: "<img src=x onerror=alert(1)>",
  agent: "fraud-triage",
  agent_version: "1.1.0",
  decided_at: "2026-12-01T10:00:00Z",
  genuine: true,
  erased: false,
  receipt_ids: ["11111111-aaaa"],
  features: [
    { name: "new_device", status: "served", served: "false", causes: ["late or corrected data"], facts: [fact] },
    { name: "txn_count_24h", status: "missing", served: null, causes: [], facts: [] },
  ],
  passages: [
    { document: "fraud-policy", version: 1, section: "New phones", content: "Escalate them.", cited: true },
    { document: "secret", version: 1, section: "Hidden", content: null, cited: false },
  ],
};
const moments = [
  { at: "2026-12-01T09:00:00Z", decision: false, values: { new_device: "false", txn_count_24h: null }, facts: [{ ...fact, kind: "transactions" }] },
  { at: "2026-12-01T10:00:00Z", decision: true, values: { new_device: "false", txn_count_24h: null }, facts: [] },
  { at: "2026-12-01T12:00:00Z", decision: false, values: { new_device: "true", txn_count_24h: null }, facts: [fact] },
];

type Answer = [number, unknown];
let answers: Record<string, Answer>;
let sent: { path: string; init: RequestInit }[];

beforeEach(() => {
  sent = [];
  answers = {
    "/v1/reviews": [200, { reviews: [review("r1", 1), review("r2", 2)] }],
    "/v1/decisions/d-r1/explain": [200, { ...record, case_id: "case-1" }],
    "/v1/decisions/d-r2/explain": [200, { ...record, case_id: "case-2" }],
    "/v1/decisions/d-r1/timeline": [200, { moments }],
    "/v1/decisions/d-r2/timeline": [200, { moments }],
    "/v1/reviews/r1/resolve": [201, {}],
  };
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
    sent.push({ path, init });
    const [status, body] = answers[path] ?? [404, { title: "Not found" }];
    if (status === 0) throw new TypeError("network");
    return new Response(JSON.stringify(body), { status });
  });
  location.hash = "#token=abc";
});
afterEach(() => {
  cleanup();
  sessionStorage.clear();
});

const row = (name: string) => within(screen.getByRole("row", { name: new RegExp(name) }));

test("the token leaves the address and signs every request", async () => {
  render(<App />);
  await screen.findByRole("heading", { name: "case-1 was cleared" });
  expect(location.hash).toBe("");
  expect(new Headers(sent[0]?.init.headers).get("Authorization")).toBe("Bearer abc");
});

test("moving the slider shows when the facts began to differ", async () => {
  render(<App />);
  const slider = await screen.findByRole("slider");
  expect(row("New phone").getByText("Yes")).toBeTruthy();
  expect(row("New phone").getByText("Differs")).toBeTruthy();
  expect(row("Payments").getAllByText("Unknown")).toHaveLength(2);
  fireEvent.change(slider, { target: { value: "1" } });
  expect(slider.getAttribute("aria-valuetext")).toContain("The agent decided");
  expect(row("New phone").queryByText("Differs")).toBeNull();
});

test("text from records is shown as text, and hidden policy stays hidden", async () => {
  const { container } = render(<App />);
  await screen.findByText(/onerror/);
  expect(container.querySelector("img")).toBeNull();
  expect(screen.getByText("You may not read this document.")).toBeTruthy();
});

test("a case can be reopened, and the next one opens", async () => {
  const user = userEvent.setup();
  render(<App />);
  await user.type(await screen.findByLabelText("Your name"), "Asha");
  await user.click(screen.getByRole("button", { name: "Reopen the case" }));
  expect(screen.getByRole("alert").textContent).toBe("Enter your name and a reason.");
  await user.type(screen.getByLabelText("Reason"), "A new phone");
  await user.click(screen.getByRole("button", { name: "Reopen the case" }));
  await screen.findByRole("heading", { name: "case-2 was cleared" });
  expect(screen.getByRole("status").textContent).toBe("case-1: case reopened");
  const post = sent.find((one) => one.init.method === "POST");
  expect(JSON.parse(String(post?.init.body))).toEqual({
    resolution: "reopened",
    by: "Asha",
    reason: "A new phone",
  });
});

test("pressing again after a lost answer sends the same key", async () => {
  const user = userEvent.setup();
  render(<App />);
  await user.type(await screen.findByLabelText("Your name"), "Asha");
  await user.type(screen.getByLabelText("Reason"), "Fine");
  answers["/v1/reviews/r1/resolve"] = [0, {}];
  await user.click(screen.getByRole("button", { name: "Keep the decision" }));
  await screen.findByText(/cannot be reached/);
  answers["/v1/reviews/r1/resolve"] = [201, {}];
  await user.click(screen.getByRole("button", { name: "Keep the decision" }));
  await screen.findByRole("heading", { name: "case-2 was cleared" });
  const keys = sent
    .filter((one) => one.init.method === "POST")
    .map((one) => new Headers(one.init.headers).get("Idempotency-Key"));
  expect(keys).toHaveLength(2);
  expect(new Set(keys).size).toBe(1);
});

test("an ended sign-in asks for a new one", async () => {
  answers["/v1/reviews"] = [401, { title: "The access token is not valid" }];
  render(<App />);
  await screen.findByRole("heading", { name: "Sign in to review" });
  expect(screen.getByRole("alert").textContent).toContain("Sign in again");
  expect(sessionStorage.length).toBe(0);
});

test("an empty list says so", async () => {
  answers["/v1/reviews"] = [200, { reviews: [] }];
  render(<App />);
  await waitFor(() => screen.getByRole("heading", { name: "Nothing to review" }));
});

test("a changed record carries a warning", async () => {
  answers["/v1/decisions/d-r1/explain"] = [200, { ...record, case_id: "case-1", genuine: false }];
  render(<App />);
  expect((await screen.findByRole("alert")).textContent).toContain("do not rely on it");
});
