import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MlAnswer, MlInputs, MlModel } from "../api/types";
import { AskModel, canBeAsked, fmtAnswer, fmtChange } from "./AskModel";

const INPUTS: MlInputs = {
  model: "loans_that_fail",
  version: 2,
  predicts: "the chance that is_charged_off is true",
  yes_no: true,
  how_good: "It put the right one first in 68% of pairs.",
  inputs: [
    { name: "state_code", kind: "text", values: ["GU", "VI"] },
    { name: "amount_usd", kind: "number", low: 5000, typical: 50000, high: 900000 },
    { name: "is_franchise", kind: "yes_no" },
  ],
};
const ANSWER: MlAnswer = {
  model: "loans_that_fail",
  version: 2,
  predicts: INPUTS.predicts,
  yes_no: true,
  answer: 0.234,
  usual: 0.18,
  low: 0.11,
  high: 0.41,
  effects: [
    { input: "amount_usd", value: "50,000", change: 0.06 },
    { input: "state_code", value: "GU", change: -0.012 },
  ],
  not_given: ["is_franchise"],
  how_good: INPUTS.how_good,
  notes: ["amount_usd is outside what the model has seen"],
  summary: "",
};
const model = (name: string, tags: Record<string, string>, params: Record<string, string>) =>
  ({ name, versions: [{ version: 2, tags, params }] }) as unknown as MlModel;
const LOANS = model("loans_that_fail", { "olh.target": "is_charged_off" }, { features: "state_code,amount_usd" });

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function show(answer: () => Response) {
  const calls = vi.fn(async (url: string, _init?: RequestInit) => (String(url).endsWith("/inputs") ? json(INPUTS) : answer()));
  vi.stubGlobal("fetch", calls);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AskModel models={[model("other", {}, {}), LOANS]} />
    </QueryClientProvider>,
  );
  return calls;
}

describe("AskModel", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows the chance of each label for a model that chooses one", async () => {
    const chances = [
      { label: "off road", chance: 0.61 },
      { label: "pedestrian", chance: 0.39 },
    ];
    show(() => json({ ...ANSWER, label: "off road", chances, answer: 0.61, predicts: "the chance that kind is off road" }));
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("ask-amount_usd"), "50000");
    await user.click(screen.getByTestId("ask-run"));
    const table = await screen.findByTestId("ask-chances");
    expect(table).toHaveTextContent("off road61.0%");
    expect(table).toHaveTextContent("pedestrian39.0%");
    expect(screen.getByTestId("ask-answer")).toHaveTextContent("61.0% is the chance that kind is off road");
  });

  it("sends only what is known and shows what moved the answer", async () => {
    const calls = show(() => json(ANSWER));
    const user = userEvent.setup();
    const run = await screen.findByTestId("ask-run");
    expect(run).toBeDisabled();
    await user.type(screen.getByTestId("ask-amount_usd"), "50000");
    await user.type(screen.getByTestId("ask-state_code"), "GU");
    await user.click(run);
    const answer = await screen.findByTestId("ask-answer");
    expect(answer).toHaveTextContent("23.4% is the chance that is_charged_off is true. Usual is 18.0%.");
    expect(answer).toHaveTextContent("it is 11.0% to 41.0%");
    expect(answer).toHaveTextContent("outside what the model has seen");
    const effects = screen.getAllByTestId("ask-effect");
    expect(effects[0]).toHaveTextContent("+6.0 points");
    expect(effects[1]).toHaveTextContent("-1.2 points");
    const [url, init] = calls.mock.calls.at(-1)!;
    expect(url).toContain("/ml/models/loans_that_fail/ask");
    expect(JSON.parse(String(init?.body))).toEqual({ case: { amount_usd: "50000", state_code: "GU" } });
  });

  it("says why a case cannot be answered", async () => {
    show(() => json({ detail: "loans_that_fail has never seen state_code 'Atlantis'" }, 422));
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("ask-state_code"), "Atlantis");
    await user.click(screen.getByTestId("ask-run"));
    expect(await screen.findByTestId("ask-error")).toHaveTextContent("never seen state_code");
  });

  it("knows which models can be asked, and how to write their answers", () => {
    expect(canBeAsked(LOANS)).toBe(true);
    expect(canBeAsked(model("other", {}, {}))).toBe(false);
    expect([fmtAnswer(0.5, true), fmtAnswer(1234.567, false), fmtChange(2, false)]).toEqual(["50.0%", "1,235", "+2"]);
  });
});
