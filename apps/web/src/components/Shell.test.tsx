import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { WaitingRequests } from "./Shell";

afterEach(() => vi.unstubAllGlobals());

function show(count: number) {
  const f = vi.fn(async () => new Response(JSON.stringify({ count }), { headers: { "Content-Type": "application/json" } }));
  vi.stubGlobal("fetch", f);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <WaitingRequests />
    </QueryClientProvider>,
  );
  return f;
}

describe("The number of waiting requests in the menu", () => {
  it("says how many there are", async () => {
    show(2);
    expect(await screen.findByText("2 requests from connected apps to review")).toBeInTheDocument();
    expect(screen.getByTestId("nav-waiting")).toHaveTextContent(/^2/);
  });

  it("is not there without any", async () => {
    const f = show(0);
    await waitFor(() => expect(f).toHaveBeenCalled());
    expect(screen.queryByTestId("nav-waiting")).not.toBeInTheDocument();
  });
});
