// The shapes of the countries for map widgets (ADR-0133): Natural Earth (public domain) from the package world-atlas, and
// the ISO codes that find a country. Both are loaded only when a map is shown. No ECharts import here, so vitest can test it.
import type { Cell, ChartSpec } from "../api/types";
import { aggregate, colIndex, label, toNumber, type Column } from "./charts";

type Point = [number, number];
type Ring = Point[];

export interface Topology {
  arcs: number[][][];
  transform: { scale: number[]; translate: number[] };
  objects: { countries: { geometries: { type: string; arcs?: unknown; id?: string; properties: { name: string } }[] } };
}

export interface Country {
  type: "Feature";
  properties: { name: string; title: string }; // ECharts finds a shape by its name: the ISO code of three letters
  geometry: { type: "MultiPolygon"; coordinates: Ring[][] };
}

export interface World {
  countries: Country[];
  /** From a code of two or three letters, or an English name, in lower case, to the code of three letters. */
  find: Map<string, string>;
}

const ANTARCTICA = "ATA";
/** What other offices write: Eurostat for Greece and the United Kingdom, the World Bank for Kosovo. */
const ALSO: [string, string][] = [
  ["el", "GRC"],
  ["uk", "GBR"],
  ["xk", "XKX"],
];

/** Russia and Fiji reach over the line where 180° east becomes 180° west. Their border goes on past it, instead of back around
 * the whole world. */
export function unwrap(ring: Ring): Ring {
  let turn = 0;
  const out = ring.map(([x, y], i): Point => {
    const step = i > 0 ? x - ring[i - 1]![0] : 0;
    if (Math.abs(step) > 180) turn -= 360 * Math.sign(step);
    return [x + turn, y];
  });
  const middle = out.reduce((sum, [x]) => sum + x, 0) / out.length;
  const back = middle > 180 ? -360 : middle < -180 ? 360 : 0;
  return back ? out.map(([x, y]): Point => [x + back, y]) : out;
}

/** Countries from the compact format TopoJSON, in which neighbours share their border and each point is a step from the last one. */
export function buildWorld(topology: Topology, iso: string[][]): World {
  const [sx, sy] = topology.transform.scale as Point;
  const [tx, ty] = topology.transform.translate as Point;
  const lines = topology.arcs.map((arc) => {
    let x = 0;
    let y = 0;
    return arc.map((step): Point => {
      x += step[0]!;
      y += step[1]!;
      return [x * sx + tx, y * sy + ty];
    });
  });
  const ring = (arcs: number[]): Ring =>
    unwrap(
      arcs.flatMap((a, i) => {
        const line = a < 0 ? [...lines[~a]!].reverse() : lines[a]!; // a negative number means the line backwards
        return i === 0 ? line : line.slice(1);
      }),
    );
  const byNumber = new Map(iso.map(([, three, number]) => [number, three!]));
  const find = new Map(iso.flatMap(([two, three]) => [[two!.toLowerCase(), three!] as const, [three!.toLowerCase(), three!] as const]));
  for (const [code, three] of ALSO) find.set(code, three);
  const countries: Country[] = [];
  for (const g of topology.objects.countries.geometries) {
    const title = g.properties.name;
    const code = (g.id && byNumber.get(g.id)) || (title === "Kosovo" ? "XKX" : title);
    if (code === ANTARCTICA || !g.arcs) continue;
    const polygons = ((g.type === "Polygon" ? [g.arcs] : g.arcs) as number[][][]).map((p) => p.map(ring));
    const known = countries.find((c) => c.properties.name === code);
    if (known) {
      // Two reefs have the code of Australia. They are a part of it.
      if (polygons.length > known.geometry.coordinates.length) known.properties.title = title;
      known.geometry.coordinates.push(...polygons);
    } else countries.push({ type: "Feature", properties: { name: code, title }, geometry: { type: "MultiPolygon", coordinates: polygons } });
    find.set(code.toLowerCase(), code);
    if (!find.has(title.toLowerCase())) find.set(title.toLowerCase(), code);
  }
  return { countries, find };
}

let loading: Promise<World> | null = null;

export function loadWorld(): Promise<World> {
  loading ??= Promise.all([import("world-atlas/countries-50m.json"), import("i18n-iso-countries/codes.json")])
    .then(([shapes, iso]) => buildWorld(shapes.default as unknown as Topology, iso.default as string[][]))
    .catch((e: unknown) => {
      loading = null; // the next map tries again
      throw e;
    });
  return loading;
}

export interface MapData {
  values: { name: string; title: string; value: number }[];
  /** What the column says that is no country on the map, such as "World". */
  unknown: string[];
}

export function mapData(spec: ChartSpec, columns: Column[], rows: Cell[][], world: World): MapData {
  const xi = colIndex(columns, spec.x);
  const yi = colIndex(columns, spec.y[0]);
  const titles = new Map(world.countries.map((c) => [c.properties.name, c.properties.title]));
  const found = new Map<string, (number | null)[]>();
  const unknown = new Set<string>();
  for (const r of rows) {
    const says = label(r[xi]);
    const code = world.find.get(says.trim().toLowerCase());
    if (!code || !titles.has(code)) unknown.add(says);
    else found.set(code, [...(found.get(code) ?? []), toNumber(r[yi])]);
  }
  const values = [...found].flatMap(([name, all]) => {
    const value = aggregate(all, spec.aggregation ?? "none");
    return value === null ? [] : [{ name, title: titles.get(name)!, value }];
  });
  return { values, unknown: [...unknown] };
}

const area = (r: Ring) => Math.abs(r.reduce((sum, [x, y], i) => sum + x * r[(i + 1) % r.length]![1] - r[(i + 1) % r.length]![0] * y, 0) / 2);

/** The part of the world to show: around the countries that have a value, each by its largest piece of land, so that an
 * island far away does not count. The whole world when that is most of it. Corners are top left and bottom right. */
export function bounds(world: World, codes: string[]): [Point, Point] {
  const wanted = new Set(codes);
  const points = world.countries
    .filter((c) => wanted.has(c.properties.name))
    .flatMap((c) => c.geometry.coordinates.map((p) => p[0]!).reduce((a, b) => (area(b) > area(a) ? b : a)));
  const whole: [Point, Point] = [
    [-180, 84],
    [190, -57],
  ];
  if (points.length === 0) return whole;
  let [west, east, south, north] = [180, -180, 90, -90];
  for (const [x, y] of points) {
    west = Math.min(west, x);
    east = Math.max(east, x);
    south = Math.min(south, y);
    north = Math.max(north, y);
  }
  if (east - west > 180) return whole;
  const edge = Math.max(2, 0.04 * Math.max(east - west, north - south));
  return [
    [Math.max(-180, west - edge), Math.min(84, north + edge)],
    [Math.min(190, east + edge), Math.max(-57, south - edge)],
  ];
}

// Blue from light to dark for an amount, and the other way round on a dark page, where dark means little.
const AMOUNT = ["#9dc8f7", "#519ced", "#2370cd", "#0e3d7e"];
const BELOW_ZERO = "#e34948";
const ABOVE_ZERO = "#2a78d6";

/** One colour for an amount. Two with gray between them when some values are below zero and some above. */
export function scale(values: number[], dark: boolean): { min: number; max: number; colors: string[] } {
  const min = Math.min(...values);
  const max = Math.max(...values);
  if (min < 0 && max > 0) {
    const far = Math.max(-min, max);
    return { min: -far, max: far, colors: [BELOW_ZERO, dark ? "#383838" : "#efefef", ABOVE_ZERO] };
  }
  return { min, max: max > min ? max : min + 1, colors: dark ? [...AMOUNT].reverse() : AMOUNT };
}
