import { type FormEvent, useEffect, useRef, useState } from "react";
import type { Api, Explanation, Moment, Resolution, Review } from "./api";
import { factName, moment } from "./format";
import { Timeline } from "./Timeline";

interface Props {
  api: Api;
  review: Review;
  onResolved: (resolution: Resolution) => void;
  onError: (error: unknown) => string;
}

export function Case({ api, review, onResolved, onError }: Props) {
  const [record, setRecord] = useState<Explanation>();
  const [moments, setMoments] = useState<Moment[]>([]);
  const [step, setStep] = useState(0);
  const [problem, setProblem] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    let current = true;
    Promise.all([api.explain(review.decision_id), api.timeline(review.decision_id)])
      .then(([found, times]) => {
        if (!current) return;
        setRecord(found);
        setMoments(times);
        setStep(times.length - 1);
        heading.current?.focus();
      })
      .catch((error: unknown) => {
        if (current) setProblem(onError(error));
      });
    return () => {
      current = false;
    };
  }, [api, review.decision_id, onError]);

  if (problem) return <p role="alert">{problem}</p>;
  if (!record) return <p className="quiet">Loading {review.case_id}…</p>;

  return (
    <article>
      <h2 ref={heading} tabIndex={-1}>
        {record.case_id} was {record.outcome}
      </h2>
      <p className="lead">
        {record.agent} {record.agent_version} decided this on {moment(record.decided_at)}. Its reason:
        “{record.reason}”
      </p>
      {!record.genuine && (
        <p role="alert">
          This record no longer matches its signature, so do not rely on it. Run{" "}
          <code>capsule verify</code> to see what was changed.
        </p>
      )}
      {record.erased && (
        <p className="note">
          This customer’s personal data was erased, so the decision cannot be fully explained.
        </p>
      )}
      <Timeline record={record} moments={moments} step={step} onStep={setStep} />
      <Replay review={review} />
      <Lineage record={record} />
      <Policy record={record} />
      <Resolve api={api} review={review} onResolved={onResolved} onError={onError} />
    </article>
  );
}

function Replay({ review }: { review: Review }) {
  const row = (label: string, results: string[], className = "") => (
    <div className={`runs ${className}`}>
      <dt>{label}</dt>
      <dd>
        {results.map((result, index) => (
          <span key={index}>{result}</span>
        ))}
      </dd>
    </div>
  );
  return (
    <section aria-labelledby="replay">
      <h3 id="replay">What the agent says now</h3>
      <dl>
        {row("At the time", [review.original])}
        {row("Again, same facts", review.control)}
        {row("Again, corrected facts", review.corrected, "corrected")}
      </dl>
    </section>
  );
}

function Lineage({ record }: { record: Explanation }) {
  const changed = record.features.filter((feature) => feature.facts.length > 0);
  if (changed.length === 0) return null;
  return (
    <section aria-labelledby="lineage">
      <h3 id="lineage">Where the difference came from</h3>
      {changed.map((feature) => (
        <div key={feature.name}>
          {feature.facts.map((fact) => (
            <ol className="path" key={fact.fact_id}>
              <li>
                <b>Batch</b>
                <code title={fact.batch_hash}>{fact.batch_hash.slice(0, 12)}</code>
              </li>
              <li>
                <b>
                  {fact.kind} {fact.source_key}, version {fact.revision}
                </b>
                happened {moment(fact.happened_at)}, arrived {moment(fact.learned_at)}
              </li>
              <li>
                <b>{factName(feature.name)}</b>
                {feature.causes.join(", ")}
              </li>
              <li>
                <b>Receipt</b>
                <code title={record.receipt_ids.join(", ")}>
                  {record.receipt_ids.map((id) => id.slice(0, 8)).join(", ")}
                </code>
              </li>
            </ol>
          ))}
        </div>
      ))}
    </section>
  );
}

function Policy({ record }: { record: Explanation }) {
  if (record.passages.length === 0) return null;
  return (
    <section aria-labelledby="policy">
      <h3 id="policy">Policy shown to the agent</h3>
      {record.passages.map((passage) => (
        <details key={`${passage.document}/${passage.version}/${passage.section}`} open={passage.cited}>
          <summary>
            {passage.section}
            <span className="quiet">
              {" "}
              {passage.document}, version {passage.version}
              {passage.cited && ", cited"}
            </span>
          </summary>
          <p>{passage.content ?? "You may not read this document."}</p>
        </details>
      ))}
    </section>
  );
}

function Resolve({ api, review, onResolved, onError }: Props) {
  const [by, setBy] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  // Kept for the whole form, so pressing twice after a lost answer cannot record two outcomes.
  const keys = useRef<Record<string, string>>({});

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const button = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null;
    const resolution: Resolution = button?.value === "accepted" ? "accepted" : "reopened";
    const body = { resolution, by: by.trim(), reason: reason.trim() };
    if (!body.by || !body.reason) {
      setProblem("Enter your name and a reason.");
      return;
    }
    const asked = JSON.stringify(body);
    const key = (keys.current[asked] ??= crypto.randomUUID());
    setBusy(true);
    setProblem("");
    try {
      await api.resolve(review.id, body, key);
      onResolved(resolution);
    } catch (error) {
      setProblem(onError(error));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={send} aria-labelledby="resolve">
      <h3 id="resolve">Your decision</h3>
      <label htmlFor="by">Your name</label>
      <input
        id="by"
        autoComplete="name"
        maxLength={200}
        value={by}
        onChange={(event) => setBy(event.target.value)}
      />
      <label htmlFor="reason">Reason</label>
      <textarea
        id="reason"
        rows={3}
        maxLength={2000}
        value={reason}
        onChange={(event) => setReason(event.target.value)}
      />
      {problem && <p role="alert">{problem}</p>}
      <div className="buttons">
        <button value="reopened" disabled={busy}>
          Reopen the case
        </button>
        <button value="accepted" className="second" disabled={busy}>
          Keep the decision
        </button>
      </div>
      <p className="quiet">Your answer is signed and kept. The original decision stays as it was.</p>
    </form>
  );
}
