import type { Explanation, Moment } from "./api";
import { countOf, factName, factValue, moment } from "./format";

export function describe(found: Moment): string {
  if (found.decision) return "The agent decided";
  const kinds = new Map<string, number>();
  for (const fact of found.facts) kinds.set(fact.kind, (kinds.get(fact.kind) ?? 0) + 1);
  const arrived = [...kinds].map(([kind, count]) => countOf(kind, count)).join(" and ");
  return `${arrived} arrived`;
}

interface Props {
  record: Explanation;
  moments: Moment[];
  step: number;
  onStep: (step: number) => void;
}

export function Timeline({ record, moments, step, onStep }: Props) {
  const shown = moments[step];
  if (!shown) return null;
  const last = moments.length - 1;
  const decided = moments.findIndex((found) => found.decision);
  const place = (index: number) => `${last === 0 ? 0 : (index / last) * 100}%`;
  const changed = record.features.filter((f) => f.served !== (shown.values[f.name] ?? null)).length;

  return (
    <section aria-labelledby="then-and-now">
      <h3 id="then-and-now">What the agent knew, and what was true</h3>
      <div className="slider">
        <div className="track" aria-hidden="true">
          <span className="after" style={{ left: place(decided) }} />
          {moments.map((found, index) => (
            <i key={index} className={found.decision ? "decision" : ""} style={{ left: place(index) }} />
          ))}
        </div>
        <input
          id="moment"
          type="range"
          min={0}
          max={last}
          value={step}
          aria-label="Moment in time"
          aria-valuetext={`${moment(shown.at)}: ${describe(shown)}`}
          onChange={(event) => onStep(Number(event.target.value))}
        />
      </div>
      <p className="now" aria-live="polite">
        <strong>{moment(shown.at)}</strong> {describe(shown)}
        {step > decided && <em> after the decision</em>}
      </p>
      <table>
        <thead>
          <tr>
            <th scope="col">Fact</th>
            <th scope="col">The agent was given</th>
            <th scope="col">On record at this moment</th>
          </tr>
        </thead>
        <tbody>
          {record.features.map((feature) => {
            const value = shown.values[feature.name] ?? null;
            const differs = value !== feature.served;
            return (
              <tr key={feature.name} className={differs ? "differs" : ""}>
                <th scope="row">{factName(feature.name)}</th>
                <td>{factValue(feature.served)}</td>
                <td>
                  {factValue(value)}
                  {differs && <span className="tag">Differs</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="quiet">
        {changed === 0
          ? "At this moment the records agree with what the agent was given."
          : `At this moment ${changed} of ${record.features.length} facts ${changed === 1 ? "differs" : "differ"} from what the agent was given.`}
      </p>
    </section>
  );
}
