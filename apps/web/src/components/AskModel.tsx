// Asks a trained model about one case of which only some things are known (ADR-0180).
import { useMutation, useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { MlAnswer, MlInput, MlModel } from "../api/types";
import { Icon } from "./Icon";
import { QueryView } from "./ui";

const num = (v: number) => v.toLocaleString(undefined, { maximumSignificantDigits: 4 });

export function fmtAnswer(v: number, yesNo: boolean): string {
  return yesNo ? `${(v * 100).toFixed(1)}%` : num(v);
}

export function fmtChange(v: number, yesNo: boolean): string {
  const sign = v > 0 ? "+" : "";
  return yesNo ? `${sign}${(v * 100).toFixed(1)} points` : `${sign}${num(v)}`;
}

/** Models that were trained on a table of the lakehouse, which can be asked about one row of it. */
export function canBeAsked(m: MlModel): boolean {
  return m.versions.some((v) => v.tags["olh.target"] && v.params.features);
}

function Field({ input, value, onChange }: { input: MlInput; value: string; onChange: (v: string) => void }) {
  const id = `ask-${input.name}`;
  return (
    <label className="field">
      <span className="mono">{input.name}</span>
      {input.kind === "yes_no" ? (
        <select value={value} onChange={(e) => onChange(e.target.value)} data-testid={id}>
          <option value="">not known</option>
          <option value="yes">yes</option>
          <option value="no">no</option>
        </select>
      ) : (
        <input
          value={value}
          onChange={(e) => onChange(e.target.value)}
          inputMode={input.kind === "number" ? "decimal" : undefined}
          list={input.values ? `${id}-values` : undefined}
          placeholder={input.typical === undefined ? "not known" : `often ${num(input.typical)}`}
          title={input.low === undefined || input.high === undefined ? undefined : `Mostly ${num(input.low)} to ${num(input.high)}`}
          data-testid={id}
        />
      )}
      {input.values && (
        <datalist id={`${id}-values`}>
          {input.values.map((v) => (
            <option key={v} value={v} />
          ))}
        </datalist>
      )}
    </label>
  );
}

function Answer({ r }: { r: MlAnswer }) {
  const say = (v: number) => fmtAnswer(v, r.yes_no);
  const largest = Math.max(...r.effects.map((e) => Math.abs(e.change)), 0) || 1;
  return (
    <div className="stack" data-testid="ask-answer">
      {r.label && r.chances && (
        <table className="list" data-testid="ask-chances">
          <thead>
            <tr>
              <th scope="col">Answer</th>
              <th scope="col" className="num">
                Chance
              </th>
              <th aria-hidden="true" style={{ width: "50%" }} />
            </tr>
          </thead>
          <tbody>
            {r.chances.slice(0, 5).map((c) => (
              <tr key={c.label}>
                <td>{c.label === r.label ? <strong>{c.label}</strong> : c.label}</td>
                <td className="num">{fmtAnswer(c.chance, true)}</td>
                <td aria-hidden="true">
                  <div className="change-bar" style={{ width: `${c.chance * 100}%` }} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p>
        <strong>{say(r.answer)}</strong> is {r.predicts}. Usual is {say(r.usual)}.
        {r.low !== null && r.high !== null && (
          <>
            {" "}
            Depending on what is not known, it is {say(r.low)} to {say(r.high)}.
          </>
        )}
      </p>
      <div className="table-wrap">
        <table className="list">
          <thead>
            <tr>
              <th scope="col">Given</th>
              <th scope="col">Value</th>
              <th scope="col" className="num">
                Changed the answer by
              </th>
              <th aria-hidden="true" style={{ width: "30%" }} />
            </tr>
          </thead>
          <tbody>
            {r.effects.map((e) => (
              <tr key={e.input} data-testid="ask-effect">
                <td className="mono">{e.input}</td>
                <td>{e.value}</td>
                <td className="num">{fmtChange(e.change, r.yes_no)}</td>
                <td aria-hidden="true">
                  <div className={`change-bar${e.change < 0 ? " down" : ""}`} style={{ width: `${(Math.abs(e.change) / largest) * 100}%` }} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="muted small">
        {r.how_good} {r.notes.map((n) => `Note: ${n}. `).join("")}
        It tells what went with the answer in the past, not what causes it.
      </p>
    </div>
  );
}

function AskForm({ model }: { model: string }) {
  const q = useQuery({ queryKey: ["ml-inputs", model], queryFn: () => api.mlInputs(model), retry: false, staleTime: 60_000 });
  const [given, setGiven] = useState<Record<string, string>>({});
  const ask = useMutation({ mutationFn: (known: Record<string, string>) => api.mlAsk(model, known) });
  const known = Object.fromEntries(Object.entries(given).filter(([, v]) => v.trim() !== ""));
  const submit = (e: FormEvent) => {
    e.preventDefault();
    ask.mutate(known);
  };
  return (
    <QueryView q={q}>
      {(m) => (
        <form className="form" onSubmit={submit} data-testid="ask-form">
          <p className="small">
            {m.model} version {m.version} tells {m.predicts}.
          </p>
          <div className="row-wrap">
            {m.inputs.map((i) => (
              <Field key={i.name} input={i} value={given[i.name] ?? ""} onChange={(v) => setGiven((g) => ({ ...g, [i.name]: v }))} />
            ))}
          </div>
          <div>
            <button type="submit" className="btn btn-primary" disabled={Object.keys(known).length === 0 || ask.isPending} data-testid="ask-run">
              <Icon name="play" /> {ask.isPending ? "Asking…" : "Ask"}
            </button>
          </div>
          {ask.isError && (
            <div className="err" role="alert" data-testid="ask-error">
              {errorMessage(ask.error)}
            </div>
          )}
          {ask.data && <Answer r={ask.data} />}
        </form>
      )}
    </QueryView>
  );
}

export function AskModel({ models }: { models: MlModel[] }) {
  const names = models.filter(canBeAsked).map((m) => m.name);
  const [model, setModel] = useState(names[0] ?? "");
  return (
    <div className="stack">
      <label className="field">
        <span>Model</span>
        <select value={model} onChange={(e) => setModel(e.target.value)} data-testid="ask-model">
          {names.map((n) => (
            <option key={n}>{n}</option>
          ))}
        </select>
      </label>
      {model && <AskForm key={model} model={model} />}
    </div>
  );
}
