// How many signed receipts one store can write. See run.sh.
import http from "k6/http";
import { check } from "k6";
import { randomBytes } from "k6/crypto";

const callers = [1, 8, 32];
const seconds = 12;

export const options = {
  scenarios: Object.fromEntries(
    callers.map((vus, i) => [
      `callers_${vus}`,
      { executor: "constant-vus", vus, duration: `${seconds}s`, startTime: `${i * (seconds + 2)}s` },
    ]),
  ),
  thresholds: {
    checks: ["rate==1"],
    ...Object.fromEntries(
      callers.flatMap((n) => [
        [`http_req_duration{scenario:callers_${n}}`, ["p(95)<10000"]],
        [`http_reqs{scenario:callers_${n}}`, ["count>0"]],
      ]),
    ),
  },
  summaryTrendStats: ["med", "p(95)", "p(99)"],
};

export default function () {
  const customer = `C${String(1 + Math.floor(Math.random() * 90)).padStart(4, "0")}`;
  const answer = http.post(
    `${__ENV.API}/v1/context`,
    JSON.stringify({ case_id: `load-${__VU}-${__ITER}`, step: "load", customer_id: customer }),
    {
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${__ENV.TOKEN}`,
        "Idempotency-Key": Array.from(new Uint8Array(randomBytes(16)), (b) => b.toString(16)).join("-"),
      },
    },
  );
  check(answer, { "got a receipt": (r) => r.status === 201 });
}

export function handleSummary(data) {
  const lines = callers.map((n) => {
    const time = data.metrics[`http_req_duration{scenario:callers_${n}}`].values;
    const count = data.metrics[`http_reqs{scenario:callers_${n}}`].values.count;
    const show = (ms) => `${ms.toFixed(0)} ms`.padStart(8);
    return `${String(n).padStart(7)}  ${(count / seconds).toFixed(0).padStart(10)}  ${show(time.med)}  ${show(time["p(95)"])}`;
  });
  const failed = data.metrics.checks.values.fails;
  return { stdout: ["callers  per second    median       p95", ...lines, `${failed} failed`, ""].join("\n") };
}
