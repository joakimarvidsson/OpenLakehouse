import { describe, expect, it } from "vitest";
import type { ChartSpec } from "../api/types";
import { around, bounds, loadWorld, mapData, pointData, pointSize, scale } from "./worldMap";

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
    expect(scale([-2, 8], false)).toEqual({ min: -8, max: 8, colors: ["#e34948", "#efefef", "#2a78d6"] });
    expect(scale([5], false)).toMatchObject({ min: 5, max: 6 });
  });
});
