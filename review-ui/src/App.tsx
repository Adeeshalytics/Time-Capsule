import { type FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import { Api, ApiError, type Resolution, type Review, saveToken, takeToken } from "./api";
import { Case } from "./Case";

export function App() {
  const [token, setToken] = useState(takeToken);
  const [notice, setNotice] = useState("");

  const signOut = useCallback((why = "") => {
    saveToken(null);
    setToken(null);
    setNotice(why);
  }, []);

  if (!token) {
    return (
      <SignIn
        notice={notice}
        onToken={(given) => {
          saveToken(given);
          setToken(given);
        }}
      />
    );
  }
  return <Reviews token={token} onSignOut={signOut} />;
}

function SignIn({ notice, onToken }: { notice: string; onToken: (token: string) => void }) {
  const [given, setGiven] = useState("");
  return (
    <main className="sign-in">
      <h1>Sign in to review</h1>
      {notice && <p role="alert">{notice}</p>}
      <p>
        Run <code>capsule review open</code> to come here signed in, or paste an access token.
      </p>
      <form
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          if (given.trim()) onToken(given.trim());
        }}
      >
        <label htmlFor="token">Access token</label>
        <input
          id="token"
          type="password"
          autoComplete="off"
          value={given}
          onChange={(event) => setGiven(event.target.value)}
        />
        <button>Sign in</button>
      </form>
    </main>
  );
}

function Reviews({ token, onSignOut }: { token: string; onSignOut: (why?: string) => void }) {
  const api = useMemo(() => new Api(token), [token]);
  const [reviews, setReviews] = useState<Review[]>();
  const [chosen, setChosen] = useState<string>();
  const [problem, setProblem] = useState("");
  const [done, setDone] = useState("");

  const explainError = useCallback(
    (error: unknown): string => {
      if (error instanceof ApiError && error.status === 401) {
        onSignOut("Your sign-in has ended. Sign in again.");
      }
      return error instanceof Error ? error.message : String(error);
    },
    [onSignOut],
  );

  const load = useCallback(() => {
    setProblem("");
    api
      .reviews()
      .then((found) => {
        setReviews(found);
        setChosen((now) => (found.some((one) => one.id === now) ? now : found[0]?.id));
      })
      .catch((error: unknown) => setProblem(explainError(error)));
  }, [api, explainError]);
  useEffect(load, [load]);

  const review = reviews?.find((one) => one.id === chosen);

  function resolved(resolution: Resolution) {
    if (!reviews || !review) return;
    const index = reviews.indexOf(review);
    const left = reviews.filter((one) => one !== review);
    setReviews(left);
    setChosen(left[Math.min(index, left.length - 1)]?.id);
    setDone(`${review.case_id}: ${resolution === "accepted" ? "decision kept" : "case reopened"}`);
  }

  return (
    <>
      <header>
        <h1>Decisions in question</h1>
        <p role="status">{done}</p>
        <button className="plain" onClick={load}>
          Refresh
        </button>
        <button className="plain" onClick={() => onSignOut()}>
          Sign out
        </button>
      </header>
      <main>
        {problem && <p role="alert">{problem}</p>}
        {!problem && !reviews && <p className="quiet">Loading…</p>}
        {reviews?.length === 0 && (
          <div className="empty">
            <h2>Nothing to review</h2>
            <p>Decisions appear here when a replay with corrected facts gives another answer.</p>
          </div>
        )}
        {reviews && reviews.length > 0 && (
          <div className="desk">
            <nav aria-label="Decisions in question">
              <p className="quiet">
                {reviews.length === 100 ? "The oldest 100" : `${reviews.length} waiting`}
              </p>
              <ul>
                {reviews.map((one) => (
                  <li key={one.id}>
                    <button
                      aria-current={one.id === chosen ? "true" : undefined}
                      onClick={() => setChosen(one.id)}
                    >
                      <strong>{one.case_id}</strong>
                      <span>
                        {one.original} → {[...new Set(one.corrected)].join(" or ")}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            </nav>
            {review && (
              <Case
                key={review.id}
                api={api}
                review={review}
                onResolved={resolved}
                onError={explainError}
              />
            )}
          </div>
        )}
      </main>
    </>
  );
}
