const NAMES: Record<string, string> = {
  avg_amount_30d: "Average payment over 30 days",
  countries_7d: "Countries paid from in 7 days",
  new_device: "New phone",
  txn_count_24h: "Payments in 24 hours",
};

export function factName(name: string): string {
  const plain = name.replaceAll("_", " ");
  return NAMES[name] ?? plain.charAt(0).toUpperCase() + plain.slice(1);
}

export function factValue(value: string | null | undefined): string {
  if (value === null || value === undefined) return "Unknown";
  if (value === "true") return "Yes";
  if (value === "false") return "No";
  return value;
}

const MOMENT = new Intl.DateTimeFormat(undefined, {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

export function moment(value: string): string {
  return MOMENT.format(new Date(value));
}

const KINDS: Record<string, [string, string]> = {
  customers: ["customer record", "customer records"],
  devices: ["phone record", "phone records"],
  transactions: ["payment", "payments"],
};

export function countOf(kind: string, count: number): string {
  const [one, many] = KINDS[kind] ?? [`${kind} record`, `${kind} records`];
  return `${count} ${count === 1 ? one : many}`;
}
