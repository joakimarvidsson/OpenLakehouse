// The shapes of the countries for map widgets (ADR-0133): Natural Earth (public domain) from the package world-atlas, and
// the ISO codes that find a country. States of the USA (ADR-0142) come from the Census Bureau (public domain) in the package
// us-atlas, and so do its counties (ADR-0192). All are loaded only when a map is shown. No ECharts import here, so vitest can test it.
import type { Cell, ChartSpec } from "../api/types";
import { aggregate, colIndex, label, toNumber, type Column } from "./charts";

type Point = [number, number];
type Ring = Point[];

interface Shape {
  type: string;
  arcs?: unknown;
  id?: string;
  properties: { name: string };
}

interface Topology<Name extends string> {
  arcs: number[][][];
  transform: { scale: number[]; translate: number[] };
  objects: Record<Name, { geometries: Shape[] }>;
}

export interface Country {
  type: "Feature";
  properties: { name: string; title: string }; // ECharts finds a shape by its name: the ISO code of three letters, or a state's of two
  geometry: { type: "MultiPolygon"; coordinates: Ring[][] };
}

export interface World {
  countries: Country[];
  /** From a code of two or three letters, or an English name, in lower case, to the code of three letters. */
  find: Map<string, string>;
  /** The corners to show whatever has a value, top left and bottom right. Without them, the map shows the part with values. */
  fixed?: [Point, Point];
  /** Areas that a source counts together, and the shapes that they are made of. */
  together?: Map<string, string[]>;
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

/** Reads the compact format TopoJSON, in which neighbours share their border and each point is a step from the last one. */
function reader(topology: Topology<string>): (shape: Shape) => Ring[][] {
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
    arcs.flatMap((a, i) => {
      const line = a < 0 ? [...lines[~a]!].reverse() : lines[a]!; // a negative number means the line backwards
      return i === 0 ? line : line.slice(1);
    });
  return (s) => ((s.type === "Polygon" ? [s.arcs] : s.arcs) as number[][][]).map((p) => p.map(ring));
}

export function buildWorld(topology: Topology<"countries">, iso: string[][]): World {
  const read = reader(topology);
  const byNumber = new Map(iso.map(([, three, number]) => [number, three!]));
  const find = new Map(iso.flatMap(([two, three]) => [[two!.toLowerCase(), three!] as const, [three!.toLowerCase(), three!] as const]));
  for (const [code, three] of ALSO) find.set(code, three);
  const countries: Country[] = [];
  for (const g of topology.objects.countries.geometries) {
    const title = g.properties.name;
    const code = (g.id && byNumber.get(g.id)) || (title === "Kosovo" ? "XKX" : title);
    if (code === ANTARCTICA || !g.arcs) continue;
    const polygons = read(g).map((p) => p.map(unwrap));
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

/** The two letters of each state, by the number that the Census Bureau gives it. */
const STATES =
  "01AL 02AK 04AZ 05AR 06CA 08CO 09CT 10DE 11DC 12FL 13GA 15HI 16ID 17IL 18IN 19IA 20KS 21KY 22LA 23ME 24MD 25MA 26MI 27MN 28MS 29MO " +
  "30MT 31NE 32NV 33NH 34NJ 35NM 36NY 37NC 38ND 39OH 40OK 41OR 42PA 44RI 45SC 46SD 47TN 48TX 49UT 50VT 51VA 53WA 54WV 55WI 56WY";

/** The countries with the states of the USA in place of one shape, for a map of points (ADR-0145): in a large country, a
 * point says little without them. */
export function buildGround(world: World, topology: Topology<"states">): World {
  const read = reader(topology);
  const states = topology.objects.states.geometries.map(
    (g): Country => ({
      type: "Feature",
      properties: { name: `US-${g.properties.name}`, title: g.properties.name },
      geometry: { type: "MultiPolygon", coordinates: read(g).map((p) => p.map(unwrap)) },
    }),
  );
  return { countries: [...world.countries.filter((c) => c.properties.name !== "USA"), ...states], find: world.find };
}

/** The corners of the flat map of the USA. */
const US: [Point, Point] = [
  [-60, -10],
  [960, -610],
];

/** States of the USA. The shapes are drawn flat already, with Alaska and Hawaii below the others, and y counts downwards. */
export function buildStates(topology: Topology<"states">): World {
  const read = reader(topology);
  const byNumber = new Map(STATES.split(" ").map((s) => [s.slice(0, 2), s.slice(2)]));
  const find = new Map<string, string>();
  const countries = topology.objects.states.geometries.map((g): Country => {
    const { name: title } = g.properties;
    const name = byNumber.get(g.id ?? "") ?? title;
    for (const says of [name, title, `US-${name}`]) find.set(says.toLowerCase(), name);
    const coordinates = read(g).map((p) => p.map((r) => r.map(([x, y]): Point => [x, -y])));
    return { type: "Feature", properties: { name, title }, geometry: { type: "MultiPolygon", coordinates } };
  });
  return { countries, find, fixed: US };
}

/** Counties that the Bureau of Economic Analysis counts together: most cities in Virginia belong to no county, and it adds them to
 * the county around them. */
const TOGETHER =
  "15901:15009,15005 51901:51003,51540 51903:51005,51580 51907:51015,51790,51820 51911:51031,51680 51913:51035,51640 " +
  "51918:51053,51570,51730 51919:51059,51600,51610 51921:51069,51840 51923:51081,51595 51929:51089,51690 51931:51095,51830 " +
  "51933:51121,51750 51939:51143,51590 51941:51149,51670 51942:51153,51683,51685 51944:51161,51775 51945:51163,51530,51678 " +
  "51947:51165,51660 51949:51175,51620 51951:51177,51630 51953:51191,51520 51955:51195,51720 51958:51199,51735";

export interface NewCounty {
  id: string;
  name: string;
  rings: number[][][];
}

/** Counties of the USA by their code of five digits, the old and the new ones of states whose counties changed. */
export function buildCounties(topology: Topology<"counties" | "states">, added: NewCounty[]): World {
  const read = reader(topology);
  const states = new Map(topology.objects.states.geometries.map((g) => [g.id, g.properties.name]));
  const county = (id: string, title: string, polygons: Ring[][]): Country => ({
    type: "Feature",
    properties: { name: id, title: `${title}, ${states.get(id.slice(0, 2)) ?? ""}` },
    geometry: { type: "MultiPolygon", coordinates: polygons.map((p) => p.map((r) => r.map(([x, y]): Point => [x, -y]))) },
  });
  const countries = [
    ...topology.objects.counties.geometries
      .filter((g) => g.arcs && states.has(g.id!.slice(0, 2)) && Number(g.id!.slice(0, 2)) <= 56) // without the territories, which the flat map has no place for
      .map((g) => county(g.id!, g.properties.name, read(g))),
    ...added.map((c) => county(c.id, c.name, c.rings.map((r) => [r as Ring]))),
  ];
  const find = new Map(countries.map((c) => [c.properties.name, c.properties.name]));
  for (const c of countries) if (/^0/.test(c.properties.name)) find.set(c.properties.name.slice(1), c.properties.name); // a number has lost its zero
  const together = new Map(TOGETHER.split(" ").map((t) => [t.slice(0, 5), t.slice(6).split(",")]));
  return { countries, find, together, fixed: US };
}

/** Counties that were replaced: those of Connecticut by nine regions in 2022, one in Alaska by two in 2019. Sources change to
 * the new ones in different years, so the map shows the kind that the rows have. */
const REPLACED = /^(02261|0900\d|0901[1-5])$/;
const REPLACING = /^(0206[36]|091[1-9]0)$/;

/** The map with one kind of counties in each state, and a name for it. */
export function asOf(world: World, says: string[]): { world: World; kind: string } {
  const codes = says.map((s) => world.find.get(s.trim()) ?? "");
  const old = ["02", "09"].filter((s) => codes.some((c) => c.startsWith(s) && REPLACED.test(c)) && !codes.some((c) => c.startsWith(s) && REPLACING.test(c)));
  const countries = world.countries.filter(({ properties: { name } }) => !(old.includes(name.slice(0, 2)) ? REPLACING : REPLACED).test(name));
  return { world: { ...world, countries }, kind: old.join("-") };
}

export type Places = NonNullable<ChartSpec["places"]>;

const LOAD: Record<Places, () => Promise<World>> = {
  countries: () =>
    Promise.all([import("world-atlas/countries-50m.json"), import("i18n-iso-countries/codes.json")]).then(([shapes, iso]) =>
      buildWorld(shapes.default as unknown as Topology<"countries">, iso.default as string[][]),
    ),
  points: () =>
    Promise.all([loadWorld(), import("us-atlas/states-10m.json")]).then(([world, shapes]) =>
      buildGround(world, shapes.default as unknown as Topology<"states">),
    ),
  us_states: () => import("us-atlas/states-albers-10m.json").then((shapes) => buildStates(shapes.default as unknown as Topology<"states">)),
  us_counties: () =>
    Promise.all([import("us-atlas/counties-albers-10m.json"), import("./newCounties.json")]).then(([shapes, added]) =>
      buildCounties(shapes.default as unknown as Topology<"counties" | "states">, added.default),
    ),
};
const loading: Partial<Record<Places, Promise<World>>> = {};

export function loadWorld(places: Places = "countries"): Promise<World> {
  return (loading[places] ??= LOAD[places]().catch((e: unknown) => {
    delete loading[places]; // the next map tries again
    throw e;
  }));
}

export interface MapData {
  values: { name: string; title: string; value: number }[];
  /** What the column says that is no place on the map, such as "World". */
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
    const shapes = (world.together?.get(says.trim()) ?? (code ? [code] : [])).filter((c) => titles.has(c));
    if (!shapes.length) unknown.add(says);
    for (const c of shapes) found.set(c, [...(found.get(c) ?? []), toNumber(r[yi])]);
  }
  const values = [...found].flatMap(([name, all]) => {
    const value = aggregate(all, spec.aggregation ?? "none");
    return value === null ? [] : [{ name, title: titles.get(name)!, value }];
  });
  return { values, unknown: [...unknown] };
}

const area = (r: Ring) => Math.abs(r.reduce((sum, [x, y], i) => sum + x * r[(i + 1) % r.length]![1] - r[(i + 1) % r.length]![0] * y, 0) / 2);

export interface PointData {
  points: { name: string; value: [number, number, number] }[]; // east, north and what the circle says
  /** How many rows have no place or no value. */
  unknown: number;
}

const isLatitude = (c: Column) => /^(.*_)?lat(itude)?$/i.test(c.name);
const isLongitude = (c: Column) => /^(.*_)?(lon|lng|longitude)$/i.test(c.name);

/** One circle for each row with a latitude and a longitude, the largest first, so that small ones lie on top. */
export function pointData(spec: ChartSpec, columns: Column[], rows: Cell[][]): PointData | null {
  const at = [columns.findIndex(isLongitude), columns.findIndex(isLatitude)] as const;
  if (at[0] < 0 || at[1] < 0) return null;
  const xi = colIndex(columns, spec.x);
  const yi = colIndex(columns, spec.y[0]);
  const points = rows.flatMap((r) => {
    const [east, north, value] = [toNumber(r[at[0]]), toNumber(r[at[1]]), toNumber(r[yi])];
    if (east === null || north === null || value === null || Math.abs(east) > 180 || Math.abs(north) > 90) return [];
    return [{ name: label(r[xi]), value: [east, north, value] as [number, number, number] }];
  });
  points.sort((a, b) => Math.abs(b.value[2]) - Math.abs(a.value[2]));
  return { points, unknown: rows.length - points.length };
}

/** Across a circle, in pixels. Its area grows with the value, and the smallest can still be seen and pointed at. */
export function pointSize(value: number, largest: number): number {
  return largest > 0 ? Math.max(5, 30 * Math.sqrt(Math.abs(value) / largest)) : 8;
}

/** The part of the world around the points. */
export function around(points: PointData["points"]): [Point, Point] {
  return corners(points.map((p): Point => [p.value[0], p.value[1]]));
}

/** The part of the world to show: around the countries that have a value, each by its largest piece of land, so that an
 * island far away does not count. The whole world when that is most of it. Corners are top left and bottom right. */
export function bounds(world: World, codes: string[]): [Point, Point] {
  if (world.fixed) return world.fixed;
  const wanted = new Set(codes);
  const points = world.countries
    .filter((c) => wanted.has(c.properties.name))
    .flatMap((c) => c.geometry.coordinates.map((p) => p[0]!).reduce((a, b) => (area(b) > area(a) ? b : a)));
  return corners(points);
}

function corners(points: Point[]): [Point, Point] {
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

const MANY = 200;

/** One colour for an amount. Two with gray between them when some values are below the middle and some above. Among many places, the
 * few that are far from all others get the last colour, or they would leave one pale colour for the rest: `cut` says at
 * which end that is so. */
export function scale(values: number[], dark: boolean, middle = 0): { min: number; max: number; colors: string[]; cut: { min: boolean; max: boolean } } {
  const sorted = [...values].sort((a, b) => a - b);
  const beyond = values.length > MANY ? Math.floor(values.length / 50) : 0;
  const [least, most] = [sorted[0]!, sorted[sorted.length - 1]!];
  let [min, max] = [sorted[beyond]!, sorted[sorted.length - 1 - beyond]!];
  if (min === max) [min, max] = [least, most];
  const colors = min < middle && max > middle ? [BELOW_ZERO, dark ? "#383838" : "#efefef", ABOVE_ZERO] : dark ? [...AMOUNT].reverse() : AMOUNT;
  if (min < middle && max > middle) {
    const far = Math.max(middle - min, max - middle);
    [min, max] = [middle - far, middle + far];
  } else if (max === min) max = min + 1;
  return { min, max, colors, cut: { min: least < min, max: most > max } };
}
