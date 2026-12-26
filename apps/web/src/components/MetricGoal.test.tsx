import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { expect, it } from "vitest";
import type { MetricGoal, MetricGoalProgress } from "../api/types";
import { GoalField, GoalProgress } from "./MetricGoal";

const G: MetricGoalProgress = {
  metric: "revenue",
  unit: "EUR",
  period: "month",
  direction: "at_least",
  goal: 3000,
  since: "2026-12-01",
  until: "2027-01-01",
  data_until: "2026-12-20",
  so_far: 1500,
  expected: 2500,
  low: 2400,
  high: 2600,
  status: "behind",
};

it("says how far it is and what to expect", () => {
  const { container } = render(<GoalProgress g={G} />, { wrapper: MemoryRouter });
  expect(screen.getByTestId("goal-revenue")).toHaveTextContent(
    "At least 3,000 EUR each month behind2026-12-01 to 2026-12-31: 1,500 EUR so far, with data until 2026-12-20. Expected at the end: 2,500 EUR (2,400 to 2,600).",
  );
  expect(container.querySelector(".goal-so-far")).toHaveStyle({ width: "50%" });
  expect(container.querySelector(".goal-mark")).toHaveStyle({ left: "100%" });
});

it("sets and removes a goal", async () => {
  let last: MetricGoal | null = null;
  function Form() {
    const [g, set] = useState<MetricGoal | null>(null);
    last = g;
    return <GoalField value={g} onChange={set} />;
  }
  render(<Form />);
  const user = userEvent.setup();
  await user.selectOptions(screen.getByTestId("metric-goal-period"), "quarter");
  await user.selectOptions(screen.getByTestId("metric-goal-direction"), "at_most");
  await user.clear(screen.getByTestId("metric-goal-value"));
  await user.type(screen.getByTestId("metric-goal-value"), "12.5");
  expect(last).toEqual({ period: "quarter", direction: "at_most", value: 12.5 });
  await user.selectOptions(screen.getByTestId("metric-goal-period"), "");
  expect(last).toBeNull();
});
