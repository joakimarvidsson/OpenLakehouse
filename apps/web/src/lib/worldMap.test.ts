import { describe, expect, it } from "vitest";
import type { ChartSpec } from "../api/types";
import { asOf, around, bounds, loadWorld, mapData, pointData, pointSize, scale } from "./worldMap";

const spec: ChartSpec = { type: "map", x: "country", y: ["n"], aggregation: "none" };
const columns = [
  { name: "country", type: "VARCHAR" },
  { name: "n", type: "DOUBLE" },
];

describe("the map of the world", async () => {
  const world = await loadWorld(); // the real shapes and codes

  it("has every country once, with closed borders", () => {
    const names = world.countries.map((c) => c.properties.name);
    expect(new Set(names).size).toBe(names.length);
    expect(names).toEqual(expect.arrayContaining(["SWE", "USA", "IND", "MLT", "SGP", "XKX"]));
    expect(names).not.toContain("ATA");
    expect(world.countries.find((c) => c.properties.name === "AUS")!.properties.title).toBe("Australia");
    for (const c of world.countries)
      for (const polygon of c.geometry.coordinates)
        for (const ring of polygon) {
          expect(ring[0]).toEqual(ring[ring.length - 1]);
          expect(ring.every(([x, y]) => Math.abs(x) <= 195 && Math.abs(y) <= 90.01)).toBe(true);
          expect(ring.every(([x], i) => i === 0 || Math.abs(x - ring[i - 1]![0]) < 30)).toBe(true); // no line around the world
        }
  });

  it("puts a country where it is", () => {
    const [[west, north], [east, south]] = bounds(world, ["SWE"]);
    expect([west, north, east, south].map(Math.round)).toEqual([9, 71, 26, 53]);
  });

  it("finds a country by its codes and its name, and says what it did not find", () => {
    const rows = [["SWE", 1], ["no", 2], ["France", 3], ["EL", 4], ["XKX", 5], ["World", 6], ["DEU", null], ["", 7]];
    const d = mapData(spec, columns, rows, world);
    expect(d.values.map((v) => [v.name, v.value])).toEqual([["SWE", 1], ["NOR", 2], ["FRA", 3], ["GRC", 4], ["XKX", 5]]);
    expect(d.values[1]!.title).toBe("Norway");
    expect(d.unknown).toEqual(["World", ""]);
  });

  it("adds up the rows of a country", () => {
    const rows = [["SE", 1], ["SWE", 2]];
    expect(mapData({ ...spec, aggregation: "sum" }, columns, rows, world).values).toEqual([{ name: "SWE", title: "Sweden", value: 3 }]);
  });

  it("shows the part of the world that has values", () => {
    const [[west, north], [east, south]] = bounds(world, ["FRA", "ESP", "NOR", "GRC"]); // without the islands far away
    expect(west).toBeGreaterThan(-15);
    expect(east).toBeLessThan(40);
    expect(south).toBeGreaterThan(30);
    expect(north).toBeLessThan(80);
    expect(bounds(world, ["USA", "AUS"])).toEqual([[-180, 84], [190, -57]]);
    expect(bounds(world, [])).toEqual([[-180, 84], [190, -57]]);
  });
});

describe("the map of the United States", async () => {
  const states = await loadWorld("us_states");
  const across = (code: string) => {
    const points = states.countries.find((c) => c.properties.name === code)!.geometry.coordinates.flat(2);
    return { x: points.reduce((s, p) => s + p[0], 0) / points.length, y: points.reduce((s, p) => s + p[1], 0) / points.length };
  };

  it("has the fifty states and the capital, the right way up", () => {
    const names = states.countries.map((c) => c.properties.name);
    expect(new Set(names).size).toBe(51);
    expect(names.every((n) => /^[A-Z]{2}$/.test(n))).toBe(true);
    expect(across("CA").x).toBeLessThan(across("NY").x);
    expect(across("ND").y).toBeGreaterThan(across("TX").y);
    const [[west, north], [east, south]] = bounds(states, ["CA"]); // always the whole country
    for (const [x, y] of states.countries.flatMap((c) => c.geometry.coordinates.flat(2))) {
      expect(x > west && x < east && y < north && y > south).toBe(true);
    }
  });

  it("reads CA as California, not Canada", () => {
    const rows = [["CA", 1], ["new york", 2], ["US-TX", 3], ["PR", 4], ["DE", 5]];
    const d = mapData(spec, columns, rows, states);
    expect(d.values.map((v) => [v.title, v.value])).toEqual([["California", 1], ["New York", 2], ["Texas", 3], ["Delaware", 5]]);
    expect(d.unknown).toEqual(["PR"]);
  });
});

describe("a map of points", async () => {
  const ground = await loadWorld("points");
  const cols = ["bank", "latitude", "longitude", "n"].map((name) => ({ name, type: name === "bank" ? "VARCHAR" : "DOUBLE" }));
  const point: ChartSpec = { ...spec, x: "bank", places: "points" };

  it("lies on countries, with states instead of one shape for the USA", () => {
    const names = ground.countries.map((c) => c.properties.name);
    expect(names).toEqual(expect.arrayContaining(["SWE", "CAN", "US-Texas", "US-Alaska"]));
    expect(names).not.toContain("USA");
    for (const c of ground.countries)
      for (const ring of c.geometry.coordinates.flat()) expect(ring.every(([x], i) => i === 0 || Math.abs(x - ring[i - 1]![0]) < 30)).toBe(true);
  });

  it("takes each row with a place and a value, the largest first", () => {
    const rows = [["A", 40.7, -74, 5], ["B", 34, -118.2, -9], ["C", null, 3, 1], ["D", 95, 3, 1], ["E", 30, -97, null]];
    const d = pointData(point, cols, rows)!;
    expect(d.points).toEqual([
      { name: "B", value: [-118.2, 34, -9] },
      { name: "A", value: [-74, 40.7, 5] },
    ]);
    expect(d.unknown).toBe(3);
    const [[west, north], [east, south]] = around(d.points);
    expect(west < -118.2 && east > -74 && north > 40.7 && south < 34).toBe(true);
    expect(east - west).toBeLessThan(55);
    expect(pointData(point, cols.slice(0, 2), rows)).toBeNull(); // no longitude
  });

  it("draws the area of a circle by the value", () => {
    expect(pointSize(100, 100) / pointSize(25, 100)).toBeCloseTo(2);
    expect(pointSize(0, 100)).toBe(5);
    expect(pointSize(0, 0)).toBe(8);
  });
});

describe("the colours of a map", () => {
  it("are one colour for an amount, and two around zero", () => {
    expect(scale([3, 8], false)).toMatchObject({ min: 3, max: 8 });
    expect(scale([3, 8], true).colors).toEqual([...scale([3, 8], false).colors].reverse());
    expect(scale([-2, 8], false)).toMatchObject({ min: -8, max: 8, colors: ["#e34948", "#efefef", "#2a78d6"] });
    expect(scale([58, 128], false, 100)).toMatchObject({ min: 58, max: 142, colors: ["#e34948", "#efefef", "#2a78d6"] });
    expect(scale([103, 128], false, 100)).toMatchObject({ min: 103, max: 128, colors: scale([3, 8], false).colors });
    expect(scale([5], false)).toMatchObject({ min: 5, max: 6 });
  });
});

describe("the map of counties", async () => {
  const counties = await loadWorld("us_counties");
  const columns = [{ name: "county_code", type: "VARCHAR" }, { name: "n", type: "DOUBLE" }];
  const spec = { type: "map", x: "county_code", y: ["n"], aggregation: "none", places: "us_counties" } as const;
  const drawn = (rows: [string, number][]) => {
    const { world, kind } = asOf(counties, rows.map((r) => r[0]));
    return { kind, names: new Set(world.countries.map((c) => c.properties.name)), data: mapData({ ...spec, y: ["n"] }, columns, rows, world) };
  };

  it("has each county once, by its code, with its state", () => {
    const { names } = drawn([]);
    expect(names.size).toBe(3142 - 9 + 11); // those of 2017, with nine regions for eight counties and two parts for one
    expect([...names].every((n) => /^\d{5}$/.test(n))).toBe(true);
    expect(drawn([["06041", 1]]).data.values).toEqual([{ name: "06041", title: "Marin, California", value: 1 }]);
    expect(drawn([["6041", 1]]).data.values[0]!.name).toBe("06041");
    expect(drawn([["99999", 1]]).data.unknown).toEqual(["99999"]);
  });

  it("shows the kind of counties that the rows have", () => {
    const today = drawn([["09110", 5], ["02063", 1]]);
    expect(today.kind).toBe("");
    expect(today.names.has("09001") || today.names.has("02261")).toBe(false);
    expect(today.data.values[0]!.title).toBe("Capitol, Connecticut");
    const before = drawn([["09001", 5], ["02063", 1]]);
    expect(before.kind).toBe("09");
    expect(before.names.has("09001") && !before.names.has("09110") && before.names.has("02063")).toBe(true);
    // Rows of both: the new ones, and the note names the others
    expect(drawn([["09110", 5], ["09001", 1]]).data.unknown).toEqual(["09001"]);
  });

  it("colours all parts of counties that are counted together", () => {
    const { data } = drawn([["51901", 7]]);
    expect(data.values.map((v) => [v.title, v.value])).toEqual([["Albemarle, Virginia", 7], ["Charlottesville, Virginia", 7]]);
    const names = new Set(counties.countries.map((c) => c.properties.name));
    expect([...counties.together!.values()].flat().filter((c) => !names.has(c))).toEqual([]);
  });

  it("draws the new regions of Connecticut where the old counties are", () => {
    const box = (test: RegExp) => {
      const points = counties.countries.filter((c) => test.test(c.properties.name)).flatMap((c) => c.geometry.coordinates.flat(2));
      return [Math.min(...points.map((p) => p[0])), Math.max(...points.map((p) => p[0])), Math.min(...points.map((p) => p[1])), Math.max(...points.map((p) => p[1]))];
    };
    const old = box(/^090/);
    box(/^091/).forEach((edge, i) => expect(Math.abs(edge - old[i]!)).toBeLessThan(0.5));
  });

  it("does not let a few extremes take all colours", () => {
    const many = Array.from({ length: 1000 }, (_, i) => i / 10);
    expect(scale([...many, 9999], false)).toMatchObject({ max: 98, cut: { min: true, max: true } });
    expect(scale([1, 2, 9999], false)).toMatchObject({ min: 1, max: 9999, cut: { min: false, max: false } });
  });
});
