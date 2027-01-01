// Draws the maps of the patterns page and the outlook's base map into
// src/hazelst/render/templates/maps/. Run it only to change a map:
//
//   cd scripts/pattern_maps && npm ci && node build.mjs
//
// The colors and line styles are classes in render/static/page.css. The `mini` projection
// must match render/outlook.py, which draws each day's jet line on that base
// (tests/unit/test_outlook_page.py checks them against each other).
import fs from "node:fs";
import * as d3 from "d3";
import * as topo from "topojson-client";

const OUT = new URL("../../src/hazelst/render/templates/maps/", import.meta.url);
const J = (f) => JSON.parse(fs.readFileSync(new URL(`node_modules/${f}`, import.meta.url)));
const W110 = J("world-atlas/countries-110m.json");
const W50 = J("world-atlas/countries-50m.json");
const US = J("us-atlas/states-10m.json");
const r1 = (x) => Math.round(x * 10) / 10;
// path writer that drops points closer than `min` px
function pathOf(proj, geo, min = 0.8) {
  let s = "",
    lx,
    ly,
    sx,
    sy,
    n;
  const c = {
    beginPath() {},
    moveTo(x, y) {
      s += `M${r1(x)} ${r1(y)}`;
      lx = sx = x;
      ly = sy = y;
    },
    lineTo(x, y) {
      if (Math.hypot(x - lx, y - ly) < min) return;
      s += `L${r1(x)} ${r1(y)}`;
      lx = x;
      ly = y;
    },
    closePath() {
      s += "Z";
    },
    arc() {},
  };
  d3.geoPath(proj, c)(geo);
  return s.replace(/M[-\d. ]+Z/g, "").replace(/M[-\d. ]+L[-\d. ]+Z/g, "");
}
const L = d3.line().curve(d3.curveCatmullRom),
  LC = d3.line().curve(d3.curveCatmullRomClosed);
const fix = (s) => s.replace(/-?\d+\.\d+/g, (m) => r1(+m));
// ---------- bases
const mk = (rot, cen, scale, w, h, dy = 0) =>
  d3
    .geoConicConformal()
    .parallels([33, 60])
    .rotate(rot)
    .center([0, cen])
    .scale(scale)
    .translate([w / 2, h / 2 + dy])
    .clipExtent([
      [-6, -6],
      [w + 6, h + 6],
    ]);
const B = {
  na: { w: 360, h: 230, p: mk([100, 0], 47.5, 292, 360, 230) },
  atl: { w: 360, h: 230, p: mk([62, 0], 51, 258, 360, 230) },
  mini: { w: 170, h: 104, p: mk([100, 0], 47, 140, 170, 104) },
  ne: {
    w: 160,
    h: 128,
    p: d3
      .geoConicConformal()
      .parallels([38, 48])
      .rotate([73.6, 0])
      .center([0, 43.1])
      .scale(590)
      .translate([80, 64])
      .clipExtent([
        [-6, -6],
        [166, 134],
      ]),
  },
};
const land110 = topo.merge(W110, W110.objects.countries.geometries),
  states = topo.mesh(US, US.objects.states, (a, b) => a !== b);
const base = {};
for (const k of ["na", "atl", "mini"])
  base[k] =
    `<symbol id="b-${k}" viewBox="0 0 ${B[k].w} ${B[k].h}"><path class="land" d="${pathOf(B[k].p, land110, k == "mini" ? 1.2 : 0.8)}"/>${
      k == "mini"
        ? ""
        : `<path class="st" d="${pathOf(
            B[k].p,
            topo.mesh(W110, W110.objects.countries, (a, b) => a !== b),
            1,
          )}"/>`
    }</symbol>`;
const can = {
  type: "FeatureCollection",
  features: topo.feature(W50, W50.objects.countries).features.filter((f) => f.id === "124"),
};
const vt = topo
  .feature(US, US.objects.states)
  .features.find((f) => f.properties.name === "Vermont");
base.ne = `<symbol id="b-ne" viewBox="0 0 160 128"><path class="land" d="${pathOf(B.ne.p, can, 0.9)}"/><path class="land" d="${pathOf(B.ne.p, topo.feature(US, US.objects.nation), 0.9)}"/><path class="st" d="${pathOf(B.ne.p, states, 0.9)}"/></symbol>`;
base.ne += `<symbol id="b-vt" viewBox="0 0 160 128"><path class="vt" d="${pathOf(B.ne.p, vt, 0.6)}"/></symbol>`;
// ---------- drawing helpers
const D = (b, pts) => fix(L(pts.map((p) => B[b].p(p))));
const txt = (b, ll, s, c = "", a = "middle", dx = 0, dy = 0) => {
  const q = B[b].p(ll);
  return `<text x="${r1(q[0] + dx)}" y="${r1(q[1] + dy)}" text-anchor="${a}" class="${c}">${s}</text>`;
};
const letter = (b, ll, ch, sz) => {
  const q = B[b].p(ll);
  return `<text x="${r1(q[0])}" y="${r1(q[1] + sz * 0.36)}" text-anchor="middle" class="${ch == "L" ? "lo" : "hi"}" style="font-size:${sz}px">${ch}</text>`;
};
const dot = (b, name = true) => {
  const q = B[b].p([-72.7, 44]);
  return (
    `<circle cx="${r1(q[0])}" cy="${r1(q[1])}" r="${b == "mini" ? 2.8 : 4.5}" class="dot"/>` +
    (name ? `<text x="${r1(q[0] + 8)}" y="${r1(q[1] - 6)}" class="lab">Vermont</text>` : "")
  );
};
const jetFill = (b, pts) => {
  const { w, h } = B[b],
    q = pts.map((p) => B[b].p(p));
  const c = L(q).slice(1);
  return `<rect width="${w}" height="${h}" class="mild"/><path class="cold" d="${fix(`M-40 -40L${q[0][0]} -40L${c}L${q.at(-1)[0]} -40Z`)}"/>`;
};
const fig = (b, body, label, cls = "") =>
  `<svg class="map ${cls}" viewBox="0 0 ${B[b].w} ${B[b].h}" role="img" aria-label="${label}">${body}</svg>`;
const use = (b) => `<use href="#b-${b}" width="${B[b].w}" height="${B[b].h}"/>`;
const flow = (b, jet, extra, label, pre = [], post = []) =>
  fig(
    b,
    jetFill(b, [...pre, ...jet, ...post]) +
      use(b) +
      `<path class="jet" d="${D(b, jet)}" marker-end="url(#aj)"/>` +
      extra,
    label,
  );
const track = (b, pts) => `<path class="track" d="${D(b, pts)}" marker-end="url(#at)"/>`;
const wind = (b, pts) => `<path class="wind" d="${D(b, pts)}" marker-end="url(#aw)"/>`;
// ---------- big flow maps
const PP = [
  [-178, 40],
  [-160, 41],
  [-146, 43],
  [-135, 51],
  [-122, 58],
  [-109, 55.5],
  [-99, 47],
  [-90, 39],
  [-79, 34.8],
  [-67, 36.5],
  [-55, 44],
];
const PN = [
  [-178, 56],
  [-162, 57],
  [-148, 57],
  [-136, 51],
  [-126, 42],
  [-115, 35],
  [-104, 36.5],
  [-95, 43],
  [-86, 49.5],
  [-75, 53],
  [-61, 52.5],
];
const basics = flow(
  "na",
  PP,
  letter("na", [-119, 48], "H", 26) +
    txt("na", [-119, 48], "Ridge", "lab", undefined, 0, 24) +
    txt("na", [-85, 42], "Trough", "lab", undefined, -4, -10) +
    txt("na", [-100, 63], "Cold side", "cold-t") +
    txt("na", [-104, 30], "Mild side", "mild-t") +
    '<text x="8" y="118" class="jet-t">Jet stream</text>' +
    dot("na"),
  "Map: the jet stream rises over a ridge in the West and dips into a trough in the East",
  [],
  [
    [-47, 52],
    [-38, 58],
    [-25, 62],
  ],
);
const pnaP = flow(
  "na",
  PP,
  txt("na", [-118, 47], "Ridge", "lab") +
    txt("na", [-84, 39.5], "Trough", "lab") +
    track("na", [
      [-114, 53],
      [-101, 50],
      [-91, 46.5],
      [-82, 45],
      [-75.8, 44.4],
    ]) +
    txt("na", [-94, 51], "Clippers", "low-t", "start", 2, -4) +
    dot("na"),
  "Map: positive PNA. Ridge in the West, trough in the East, clippers track to Vermont",
  [],
  [
    [-47, 52],
    [-38, 58],
    [-25, 62],
  ],
);
const pnaN = flow(
  "na",
  PN,
  txt("na", [-114, 44], "Trough", "lab") +
    txt("na", [-84, 34], "Ridge", "lab") +
    track("na", [
      [-101, 38],
      [-94, 41.5],
      [-86, 45.5],
      [-77, 48],
      [-68, 50],
    ]) +
    txt("na", [-90, 40.5], "Storms", "low-t", "start", 4, 4) +
    dot("na"),
  "Map: negative PNA. Trough in the West, ridge in the East, storms pass west of Vermont",
  [],
  [
    [-48, 51],
    [-34, 50],
    [-22, 49],
  ],
);
const NN = [
  [-125, 50],
  [-112, 50],
  [-100, 46],
  [-90, 40],
  [-80, 34.5],
  [-70, 34.5],
  [-61, 38],
  [-50, 40.5],
  [-36, 40],
  [-20, 41],
  [-4, 42],
];
const NP = [
  [-125, 51],
  [-110, 50.5],
  [-95, 48],
  [-80, 46.5],
  [-66, 47.5],
  [-52, 51],
  [-38, 55.5],
  [-24, 59.5],
  [-8, 62.5],
];
const naoN = flow(
  "atl",
  NN,
  letter("atl", [-43, 66], "H", 28) +
    txt("atl", [-43, 66], "Block", "lab", undefined, 0, 24) +
    track("atl", [
      [-79, 32.8],
      [-74.5, 36.5],
      [-70, 40],
      [-66.5, 43.4],
    ]) +
    txt("atl", [-66.5, 43.4], "Coastal storms", "low-t", "start", 8, -8) +
    dot("atl", false) +
    txt("atl", [-72.7, 44], "Vermont", "lab", "end", -8, -2),
  "Map: negative NAO. High pressure blocks over Greenland and storms turn up the coast",
  [
    [-160, 50],
    [-142, 50],
  ],
  [
    [8, 43],
    [25, 44],
  ],
);
const naoP = flow(
  "atl",
  NP,
  letter("atl", [-32, 64], "L", 28) +
    letter("atl", [-32, 37], "H", 28) +
    track("atl", [
      [-92, 42],
      [-80, 43.6],
      [-66, 46],
      [-53, 49.4],
    ]) +
    txt("atl", [-56, 45], "Fast storms", "low-t", "start", 2, 6) +
    dot("atl", false) +
    txt("atl", [-72.7, 44], "Vermont", "lab", "middle", 0, 18),
  "Map: positive NAO. Low near Iceland, fast jet, storms race past",
  [
    [-160, 50],
    [-142, 51],
  ],
  [
    [6, 66],
    [20, 70],
  ],
);
// ---------- storm maps
const area = (cls, pts) => `<path class="${cls}" d="${fix(LC(pts.map((p) => B.ne.p(p))))}"/>`;
const rings = (ll, rs) => {
  const q = B.ne.p(ll);
  return rs.map((r) => `<circle cx="${r1(q[0])}" cy="${r1(q[1])}" r="${r}" class="iso"/>`).join("");
};
const storm = (under, over, label) =>
  fig(
    "ne",
    `<rect width="160" height="128" class="sea"/>` +
      use("ne") +
      under +
      `<use href="#b-vt" width="160" height="128"/>` +
      over,
    label,
    "ne",
  );
const S = [
  storm(
    area("snow", [
      [-85, 47.6],
      [-78, 47],
      [-70.5, 46.6],
      [-69.8, 44.6],
      [-73, 43.3],
      [-79, 44.4],
      [-85, 45.6],
    ]),
    track("ne", [
      [-84.5, 46.4],
      [-79, 45.6],
      [-73, 44.9],
      [-67.5, 45],
    ]) + letter("ne", [-77, 45.4], "L", 22),
    "Clipper track from the west",
  ),
  storm(
    area("snow", [
      [-77.5, 40.6],
      [-75.5, 43.5],
      [-72, 46],
      [-68.6, 46.6],
      [-69, 44.8],
      [-71.6, 42.8],
      [-74.5, 40.4],
    ]) +
      area("rain", [
        [-74.6, 38],
        [-71.5, 41.2],
        [-68, 43.2],
        [-65.6, 43.6],
        [-66.6, 41],
        [-71, 38],
      ]),
    rings([-69.6, 40.6], [13, 21]) +
      track("ne", [
        [-75.2, 36.8],
        [-72.8, 38.4],
        [-69.6, 40.6],
        [-66.4, 43.2],
      ]) +
      letter("ne", [-69.6, 40.6], "L", 24) +
      wind("ne", [
        [-65.4, 46.4],
        [-67.6, 45.2],
        [-69.8, 44],
      ]),
    "Nor’easter track up the coast",
  ),
  storm(
    area("snow", [
      [-73.6, 42.6],
      [-73, 45.4],
      [-69.4, 46.8],
      [-67.6, 45.4],
      [-69.6, 43.6],
      [-71.2, 42],
    ]) +
      area("snow lite", [
        [-83.4, 41.8],
        [-80, 43.6],
        [-76.6, 43.2],
        [-77.6, 41],
        [-81.4, 40],
      ]),
    track("ne", [
      [-84, 38.4],
      [-81.8, 39.6],
      [-79.6, 40.6],
    ]) +
      letter("ne", [-79.4, 40.9], "L", 15) +
      track("ne", [
        [-73.4, 38.8],
        [-70.8, 40.8],
        [-67.4, 43.2],
      ]) +
      letter("ne", [-70.6, 40.9], "L", 24),
    "One low fades inland as another forms on the coast",
  ),
  storm(
    area("snow", [
      [-85, 45.4],
      [-80, 48],
      [-74, 49.4],
      [-72, 48.8],
      [-77, 46.4],
      [-82, 43.8],
    ]) +
      area("rain", [
        [-79.4, 42.4],
        [-75.6, 45.2],
        [-71.4, 46.6],
        [-69, 45.4],
        [-70.6, 42.6],
        [-74.4, 40.8],
      ]),
    track("ne", [
      [-84, 42.2],
      [-79, 45],
      [-74.4, 46.8],
      [-69.4, 48.6],
    ]) +
      letter("ne", [-76.8, 46], "L", 24) +
      wind("ne", [
        [-73.6, 39.6],
        [-73, 41],
        [-72.6, 42.4],
      ]),
    "Low tracks northwest of Vermont with rain over Vermont",
  ),
  storm(
    area("snow", [
      [-82.6, 42.4],
      [-79, 45.4],
      [-75.4, 47.6],
      [-74.4, 46.6],
      [-77, 43.6],
      [-80, 41.2],
    ]) +
      area("rain", [
        [-75.4, 40.6],
        [-74.6, 43.4],
        [-72.8, 46],
        [-69, 46.6],
        [-67.8, 44.6],
        [-70.4, 41.4],
      ]),
    track("ne", [
      [-78.6, 37.8],
      [-76.4, 40.8],
      [-74.9, 43.6],
      [-72.6, 46.8],
    ]) + letter("ne", [-75.6, 42.2], "L", 24),
    "Low tracks inland, just west of Vermont",
  ),
  storm(
    area("snow", [
      [-82, 42.4],
      [-77.6, 44.8],
      [-72, 45.6],
      [-68.4, 45],
      [-68.8, 43.2],
      [-74, 42.5],
      [-80, 41.2],
    ]) +
      area("ice", [
        [-80, 41.2],
        [-74, 42.5],
        [-69.6, 43],
        [-70.4, 41.8],
        [-75, 41],
        [-79.6, 40.2],
      ]),
    [
      [-79, 37.6],
      [-75.6, 37.6],
      [-72.2, 37.9],
    ]
      .map((p) => wind("ne", [p, [p[0] + 0.9, p[1] + 1.7], [p[0] + 1.6, p[1] + 3.2]]))
      .join(""),
    "Warm air from the south spreads snow and ice north",
  ),
  storm(
    area("ice", [
      [-76.6, 43.4],
      [-75, 45.6],
      [-71.6, 46.2],
      [-68.8, 45.4],
      [-70, 43.6],
      [-73, 42.6],
    ]),
    letter("ne", [-72.4, 48], "H", 22) +
      wind("ne", [
        [-80.4, 38.6],
        [-78.8, 40.2],
        [-77.2, 41.8],
      ]),
    "Freezing rain over Vermont with cold high pressure to the north",
  ),
  storm(
    area("snow", [
      [-77.6, 43.75],
      [-75.6, 43.85],
      [-73.2, 43.25],
      [-72.7, 42.95],
      [-75.4, 43.25],
      [-77.6, 43.4],
    ]),
    wind("ne", [
      [-82.6, 44.9],
      [-81, 44.75],
      [-79.3, 44.5],
    ]),
    "A narrow snow band from Lake Ontario to southern Vermont",
  ),
];
const upslope = `<svg class="map ne" viewBox="0 0 160 128" role="img" aria-label="Northwest wind lifts over the Green Mountains and drops snow on the west side"><rect width="160" height="128" class="sea"/>
<path class="hill" d="M0 112C30 110 44 104 58 88S80 52 88 50S104 72 116 92S146 110 160 110V128H0Z"/>
<path class="snow" d="M30 40C24 28 40 18 52 24C58 12 82 12 88 24C102 20 112 34 102 43C96 50 40 52 30 40Z"/>
<g class="flk"><path d="M46 58v9M42 60.2l8 4.6M50 60.2l-8 4.6"/><path d="M62 62v9M58 64.2l8 4.6M66 64.2l-8 4.6"/><path d="M76 53v9M72 55.2l8 4.6M80 55.2l-8 4.6"/><path d="M34 74v9M30 76.2l8 4.6M38 76.2l-8 4.6"/><path d="M50 78v9M46 80.2l8 4.6M54 80.2l-8 4.6"/></g>
<path class="wind" d="M8 98C28 97 42 90 52 78" transform="translate(-4 -8)" marker-end="url(#aw)"/>
<text x="6" y="123" class="sm">West</text><text x="154" y="123" text-anchor="end" class="sm">East</text></svg>`;
S.push(upslope);
S.push(
  storm(
    area("snow", [
      [-77, 43.6],
      [-74.6, 46.8],
      [-70, 48],
      [-68.6, 46.6],
      [-70, 43.6],
      [-73.6, 42],
    ]),
    letter("ne", [-73.4, 37.8], "L", 12) +
      letter("ne", [-70.8, 40.2], "L", 18) +
      rings([-67.6, 43], [13, 18, 23, 28]) +
      letter("ne", [-67.6, 43], "L", 28) +
      wind("ne", [
        [-77.6, 45],
        [-76.8, 42.6],
        [-75, 40.8],
      ]),
    "A low deepening quickly as it moves up the coast",
  ),
);

// ---------- output
const FLOW = {
  "jet-stream": basics,
  "pna-positive": pnaP,
  "pna-negative": pnaN,
  "nao-negative": naoN,
  "nao-positive": naoP,
};
const SLUG = [
  "clipper",
  "noreaster",
  "redeveloping-low",
  "st-lawrence-low",
  "inland-runner",
  "overrunning",
  "ice-storm",
  "lake-effect",
  "upslope",
  "bomb-cyclone",
];
const write = (name, svg) => fs.writeFileSync(new URL(`${name}.svg`, OUT), svg + "\n");
for (const [k, v] of Object.entries(base))
  write(
    `base-${k}`,
    `<svg width="0" height="0" style="position:absolute" aria-hidden="true">${v}</svg>`,
  );
for (const [k, v] of Object.entries(FLOW)) write(k, v);
S.forEach((m, i) => write(SLUG[i], m));
