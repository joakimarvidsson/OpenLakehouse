import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ResultTable } from "./ResultTable";

const columns = [
  { name: "id", type: "BIGINT" },
  { name: "name", type: "VARCHAR" },
  { name: "attrs", type: "STRUCT" },
];

describe("ResultTable", () => {
  it("renders headers with types, values, NULLs and JSON cells", () => {
    render(
      <ResultTable
        columns={columns}
        rows={[
          [1, "alpha", { k: 1 }],
          [2, null, null],
        ]}
      />,
    );
    const table = screen.getByTestId("results-table");
    const headers = within(table).getAllByRole("columnheader");
    expect(headers.map((h) => h.textContent)).toEqual(["#", "idBIGINT", "nameVARCHAR", "attrsSTRUCT"]);
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(within(rows[1]!).getByText("alpha")).toBeInTheDocument();
    expect(within(rows[1]!).getByText('{"k":1}')).toBeInTheDocument();
    const nulls = within(rows[2]!).getAllByText("NULL");
    expect(nulls).toHaveLength(2);
    expect(nulls[0]).toHaveClass("null");
    // numeric columns are right-aligned
    const cells = within(rows[1]!).getAllByRole("cell");
    expect(cells[1]).toHaveTextContent("1");
    expect(cells[1]).toHaveClass("num");
    expect(cells[2]).not.toHaveClass("num");
  });

  it("shows an empty-row message", () => {
    render(<ResultTable columns={columns} rows={[]} />);
    expect(screen.getByText("No rows")).toBeInTheDocument();
  });

  it("caps rendering at maxRows and says so", () => {
    const rows = Array.from({ length: 25 }, (_, i) => [i, `n${i}`, null]);
    render(<ResultTable columns={columns} rows={rows} maxRows={10} />);
    expect(screen.getByTestId("results-capped")).toHaveTextContent("Showing the first 10 of 25 rows");
    expect(within(screen.getByTestId("results-table")).getAllByRole("row")).toHaveLength(11);
  });
});
