export interface Review {
  id: string;
  decision_id: string;
  case_id: string;
  customer_id: string;
  detail: string;
  original: string;
  control: string[];
  corrected: string[];
  opened_at: string;
}

export interface Fact {
  fact_id: string;
  kind: string;
  source_key: string;
  revision: number;
  reason: string;
  batch_hash: string;
  happened_at: string;
  learned_at: string;
}

export interface Feature {
  name: string;
  status: string;
  served: string | null;
  causes: string[];
  facts: Fact[];
}

export interface Passage {
  document: string;
  version: number;
  section: string;
  content: string | null;
  cited: boolean;
}

export interface Explanation {
  decision_id: string;
  case_id: string;
  outcome: string;
  reason: string;
  agent: string;
  agent_version: string;
  decided_at: string;
  genuine: boolean;
  erased: boolean;
  receipt_ids: string[];
  features: Feature[];
  passages: Passage[];
}

export interface Moment {
  at: string;
  decision: boolean;
  values: Record<string, string | null>;
  facts: Fact[];
}

export type Resolution = "accepted" | "reopened";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

const TOKEN = "time-capsule-token";

/** Take the token out of the address, so it is not left in the history or copied with the link. */
export function takeToken(): string | null {
  const given = new URLSearchParams(location.hash.slice(1)).get("token");
  if (given) {
    sessionStorage.setItem(TOKEN, given);
    history.replaceState(null, "", location.pathname);
  }
  return sessionStorage.getItem(TOKEN);
}

export function saveToken(token: string | null): void {
  if (token) sessionStorage.setItem(TOKEN, token);
  else sessionStorage.removeItem(TOKEN);
}

export class Api {
  constructor(private readonly token: string) {}

  async reviews(): Promise<Review[]> {
    return (await this.call<{ reviews: Review[] }>("/v1/reviews")).reviews;
  }

  explain(decision: string): Promise<Explanation> {
    return this.call(`/v1/decisions/${encodeURIComponent(decision)}/explain`);
  }

  async timeline(decision: string): Promise<Moment[]> {
    const path = `/v1/decisions/${encodeURIComponent(decision)}/timeline`;
    return (await this.call<{ moments: Moment[] }>(path)).moments;
  }

  async resolve(
    review: string,
    body: { resolution: Resolution; by: string; reason: string },
    key: string,
  ): Promise<void> {
    await this.call(`/v1/reviews/${encodeURIComponent(review)}/resolve`, {
      method: "POST",
      body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", "Idempotency-Key": key },
    });
  }

  private async call<T>(path: string, init: RequestInit = {}): Promise<T> {
    let response: Response;
    try {
      response = await fetch(path, {
        ...init,
        headers: { ...init.headers, Authorization: `Bearer ${this.token}` },
      });
    } catch {
      throw new ApiError(0, "The server cannot be reached. Check that it is running.");
    }
    if (!response.ok) {
      const problem = (await response.json().catch(() => ({}))) as { title?: string };
      throw new ApiError(response.status, problem.title ?? `The server answered ${response.status}`);
    }
    return (await response.json()) as T;
  }
}
