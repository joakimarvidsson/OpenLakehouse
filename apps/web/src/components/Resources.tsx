import type { Compute } from "../api/types";
import { fmtBytes, pct } from "../lib/format";
import { Meter } from "./ui";

export function ResourceMeters({ c }: { c: Compute }) {
  return (
    <div className="meters" data-testid="resource-meters">
      <Meter label={`CPU (${c.cpu_count} cores)`} value={c.cpu_percent ?? null} detail={c.load_avg?.length ? `load ${c.load_avg.map((l) => l.toFixed(2)).join(" / ")}` : undefined} />
      <Meter label="Memory" value={pct(c.mem_used, c.mem_total)} detail={`${fmtBytes(c.mem_used)} of ${fmtBytes(c.mem_total)}`} />
      <Meter label="Disk" value={pct(c.disk_used, c.disk_total)} detail={`${fmtBytes(c.disk_used)} of ${fmtBytes(c.disk_total)}`} />
    </div>
  );
}
