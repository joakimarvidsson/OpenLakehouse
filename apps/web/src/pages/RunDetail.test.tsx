import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import { Explanation } from "./RunDetail";

const E = { text: "The source was down (503).", model: "bonsai-2:9b", same_as: null, created_at: "2026-12-22T07:01:00Z" };

describe("Explanation of a failed run", () => {
  it("names the model that wrote it and says that it can be wrong", () => {
    render(<Explanation e={E} />, { wrapper: MemoryRouter });
    expect(screen.getByTestId("run-explanation")).toHaveTextContent("The source was down (503).");
    expect(screen.getByText(/Written by bonsai-2:9b.*It can be wrong/)).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("links to the run it was written for when the same error came back", () => {
    render(<Explanation e={{ ...E, same_as: "r0" }} />, { wrapper: MemoryRouter });
    expect(screen.getByRole("link", { name: "an earlier run" })).toHaveAttribute("href", "/pipelines/runs/r0");
  });
});
