const { createCanvas, Path2D, loadImage } = require("@napi-rs/canvas");
const { join } = require("node:path");
const { readFileSync, writeFileSync, mkdirSync } = require("node:fs");
const root = join(__dirname, "../..");
const output = join(root, ".local/starcat-hd");
const { sin, cos, PI, min, max, abs } = Math,
  TAU = PI * 2,
  rad = PI / 180;
const ink = "#242054",
  lilac = "#8373d2",
  skin = "#fff1e6",
  line = "#72384b",
  gold = "#ffdb94";
const paths = new Map();
let ctx, atlas, stage;
function path(d) {
  if (!paths.has(d)) paths.set(d, new Path2D(d));
  return paths.get(d);
}
function draw(d, fill, outline = ink, width = 3) {
  let shape = typeof d === "string" ? path(d) : d;
  if (fill) {
    ctx.fillStyle = fill;
    ctx.fill(shape);
  }
  if (outline) {
    ctx.strokeStyle = outline;
    ctx.lineWidth = width;
    ctx.stroke(shape);
  }
}
function oval(x, y, w, h, color, stroke = null, thick = 3) {
  let p = new Path2D();
  p.ellipse(x, y, w, h, 0, 0, TAU);
  draw(p, color, stroke, thick);
}
function G(x, y, u, v, ...colors) {
  let g = ctx.createLinearGradient(x, y, u, v);
  colors.forEach((c, i) => g.addColorStop(i / (colors.length - 1), c));
  return g;
}
function V(y, y2, ...colors) {
  return G(0, y, 0, y2, ...colors);
}
function group(x, y, degrees, render, sx = 1, sy = 1) {
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(degrees * rad);
  ctx.scale(sx, sy);
  render();
  ctx.restore();
}
function joint(x, y, degrees, render) {
  group(x, y, degrees, () => {
    ctx.translate(-x, -y);
    render();
  });
}
function uv(image, d, outline = ink, w = 3) {
  ctx.save();
  ctx.clip(path(d));
  ctx.drawImage(image, 0, 0, 1024, 1024);
  ctx.restore();
  if (outline) draw(d, null, outline, w);
}
function star(x, y, r, a = 0, fill = null) {
  if (r < 0.3) return;
  group(
    x,
    y,
    a,
    () => {
      draw(
        "M0 -28 Q4 -4 24 0 Q4 4 0 28 Q-4 4 -24 0 Q-4 -4 0 -28Z",
        fill || V(-25, 25, "#fff3bf", "#f7b8ff", "#9cf4ff", "#9778ea"),
        fill ? null : "#6f4350",
        2.6,
      );
      if (!fill) {
        draw("M0 -23L0 0L20 0L3 4L0 24L-2 2L-18 0L-4 -4Z", "#fff9df", null);
      }
    },
    r / 28,
    r / 28,
  );
}
function smooth(t) {
  t = min(1, max(0, t));
  return t * t * (3 - 2 * t);
}
function pulse(t, c, w) {
  return smooth(1 - abs(t - c) / w);
}
function eye(side, s) {
  const open = side === 1 ? s.right : s.left;
  // Orbital lid, iris, pupil and corneal reflections move independently.
  group(side === 1 ? 580 : 441, 432, side * s.brow, () => {
    let mirror = -side;
    group(
      0,
      0,
      0,
      () => {
        draw("M-35 -71Q-10 -87 25 -77", null, "#52467e", 4);
        if (open < 0.1) {
          draw(
            "M-45 6 Q-8 -28 36 4 Q-7 -15 -38 17 L-55 5 L-43 5 L-48 -3Z",
            "#391733",
            "#391733",
            3,
          );
          return;
        }
        let top = 10 - 42 * open,
          b = 9 + 23 * open;
        let rim = new Path2D(
          `M-47 ${top + 26} Q-38 ${top - 15} 3 ${top} Q30 ${top + 3} 35 ${top + 22} Q38 ${b} 0 ${b} Q-41 ${b + 4} -47 ${top + 26}Z`,
        );
        ctx.save();
        ctx.clip(rim);
        ctx.fillStyle = V(top, b, "#a48bb5", "#fffaff", "#fffbff");
        ctx.fillRect(-58, -45, 112, 93);
        group(mirror * s.gx, s.gy, 0, () => {
          const pink = side === -1;
          oval(
            0,
            2,
            26,
            32,
            pink
              ? V(-27, 33, "#250e34", "#812053", "#fb5896", "#ffc7dd")
              : V(-28, 32, "#361333", "#914311", "#ffc338", "#fff4a5"),
            "#4e1733",
            2.5,
          );
          oval(0, 1, 7, 12, "#44142c");
          oval(0, 25, 15, 10, pink ? "#ffe0f3" : "#fff9b9");
          oval(4, -13, 6.6, 6.6, "#ffffff");
          oval(-16, -9, 2.4, 2.4, "#fff4e6");
          oval(21, 14, 4, 2.3, "white");
          star(-14, 11, 5, 10, "#fffbde");
        });
        ctx.restore();
        draw(
          new Path2D(
            `M-42 ${top + 26} L-61 ${top + 4} Q-46 ${top + 7} -43 ${top - 7} L-38 ${top - 3} L-36 ${top - 15} Q-34 ${top - 6} -21 ${top - 9} Q15 ${top - 15} 35 ${top + 17} Q14 ${top + 1} -6 ${top + 5} Q-35 ${top + 6} -38 ${top + 29}Z`,
          ),
          V(top - 9, top + 26, "#230e2e", "#61192a"),
          "#31102a",
          2,
        );
        draw(
          new Path2D(`M-25 ${b - 3} Q-13 ${b + 3} 11 ${b}`),
          null,
          "#bc655e",
          2,
        );
      },
      mirror,
      1,
    );
  });
}
function face(s) {
  draw(
    "M348 282Q507 188 675 293L654 431Q641 522 510 522Q380 522 362 433Z",
    V(306, 510, "#ecafb0", "#ffe5d6", "#fff8ee", "#fff7ed"),
    line,
  );
  for (let i of [-1, 1]) {
    group(511 + i * 86, 476, 0, () => {
      let glow = ctx.createRadialGradient(0, 0, 3, 0, 0, 40);
      glow.addColorStop(0, "#ff9a9999");
      glow.addColorStop(1, "#ff9a9900");
      oval(0, 0, 40, 36, glow);
      for (let j = -2; j < 3; j++)
        draw(new Path2D(`M${j * 7} -6l-5 10`), null, "#ee888788", 2);
    });
    eye(i, s);
  }
  group(510, 484, 0, () => {
    if (s.mouth > 0.13) {
      group(
        0,
        0,
        0,
        () => {
          draw(
            "M-20 -7 Q0 -12 20 -7 C25 22 -21 28 -20 -7Z",
            V(-7, 16, "#af4a53", "#ff968f", "#ffcaaa"),
            line,
            2.3,
          );
          draw("M-14 -7Q0 -11 14 -7 Q3 -3 -14 -7Z", "white", null);
        },
        1,
        s.mouth,
      );
    } else
      draw(
        s.worry ? "M-13 6Q0 -6 13 6" : "M-16 0Q-8 8 0 2 Q7 8 16 0",
        null,
        "#873e44",
        3,
      );
  });
}
function head(s) {
  // Local pivot at the neck. The two ears have separate joints behind the fringe.
  for (const side of [-1, 1]) {
    let l = side < 0;
    joint(l ? 363 : 661, 261, side * s.ear + (l ? s.flick : 0), () => {
      uv(
        atlas,
        l
          ? "M312 272Q289 222 300 142Q306 138 345 158Q411 172 448 199L373 297Z"
          : "M574 204Q609 181 649 167L722 136Q735 200 712 274L666 306Z",
      );
    });
    joint(l ? 310 : 708, 315, side * s.tuft, () => {
      uv(
        atlas,
        l
          ? "M312 259C255 249 205 340 297 363L247 383L263 401L282 390L273 437L290 452L352 338Z"
          : "M714 253C768 241 800 333 732 358L780 378L765 400L740 384L754 443L730 431L674 318Z",
      );
    });
  }
  oval(512, 339, 193, 167, V(193, 495, "#757ee5", "#3c3a8c"), ink);
  face(s);
  // Textured fringe and temples from the supplied model sheet.
  uv(
    atlas,
    "M319 346 Q328 235 430 188Q461 172 501 175Q542 153 594 185Q702 220 701 377Q707 504 604 505L626 477L606 481Q637 449 634 404L603 379L604 397L569 315Q576 384 540 415L549 383L526 416L534 428Q508 431 480 394L487 419Q445 373 451 312L412 389L399 404L386 423Q391 459 419 481L397 477L419 504Q322 502 319 415Z",
    "#393164",
    2,
  );
  // Independently suspended side ribbons, crystal chains and cowlick.
  joint(506, 182, s.tuft * 2, () =>
    uv(atlas, "M503 185 C432 96 586 80 592 152 C568 83 479 122 508 181Z"),
  );
  for (const side of [-1, 1]) {
    let l = side < 0;
    joint(l ? 359 : 668, 479, side * s.tuft, () => {
      uv(
        atlas,
        l
          ? "M349 468Q353 487 395 508C449 554 365 582 370 551C393 571 416 531 375 531Q351 529 349 468Z"
          : "M674 469Q661 491 624 507C572 549 652 584 655 553C633 568 607 541 646 531Q672 529 674 469Z",
        "#302868",
        2,
      );
    });
    uv(
      atlas,
      l
        ? "M298 278L321 269L346 236L349 270L374 289L343 294L331 334L324 311L304 332L313 299Z"
        : "M635 288L660 272L655 239L682 269L708 265L696 291L710 302L694 305L693 332L675 309Z",
      "#553456",
      2,
    );
    group(l ? 329 : 691, 322, s.tuft * 1.7 + side * -9, () => {
      draw("M0 0L0 96", null, gold, 2);
      draw(
        "M0 3L13 33L0 56L-13 33Z",
        V(3, 55, "#e7faff", "#90efff", "#a560de"),
        ink,
        2,
      );
      star(0, 80, 12);
      star(0, 99, 10);
    });
  }
}

function backHair(s) {
  // Successive curls follow the shoulder motion with a phase delay.
  oval(510, 529, 199, 252, V(314, 784, "#393686", "#5a52b6", "#b48af6"), ink);
  for (let i of [-1, 1]) {
    group(
      511,
      330,
      s.flow * 0.45 + i * s.breath,
      () => {
        const shadow = V(60, 450, "#394597", "#7566d9", "#986fe4", "#d092fc");
        const shine = V(75, 420, "#586ed9", "#7d86f1", "#c897f7", "#ffb2fa");
        draw(
          "M114 24C254 65 190 175 273 256C368 346 289 463 199 412C239 454 163 494 132 451C174 465 176 416 132 381C50 301 159 183 114 24Z",
          shadow,
        );
        draw(
          "M159 93C170 220 264 216 261 322 C257 236 169 245 159 93Z",
          "#ac97fc",
          null,
        );
        draw(
          "M176 298Q197 373 175 416Q204 449 216 400Q248 429 270 391Q214 408 176 298Z",
          "#e9a1ff",
          null,
        );
        draw(
          "M139 179C123 272 190 312 151 391C203 331 141 267 139 179Z",
          "#c095ed",
          null,
        );
        group(197, 170, -s.flow * 0.9 - i * s.tuft * 0.5, () => {
          const shine = V(
            -114,
            210,
            "#3c54bc",
            "#6b78ed",
            "#9580f0",
            "#e493ff",
            "#b170ee",
          );
          draw("M0 -139 C-4 -45 133 -50 68 20C119 -49 -19 -39 -5 -155Z", shine);
          draw(
            "M-18 -127 C-3 6 174 -10 103 91 C157 10 -19 33 -18 -127Z",
            shine,
          );
          draw(
            "M-32 -102C-41 41 137 64 85 172C151 25 -46 68 -32 -102Z",
            "#afa0ff",
            ink,
            2,
          );
          draw(
            "M-20 -66C17 47 183 86 139 171 C118 209 57 197 49 177C77 198 131 188 113 155C90 124 86 165 113 196 C133 230 98 275 75 246C128 251 69 207 42 197 Q-63 155 -20 -66Z",
            shine,
          );
          draw(
            "M-26 -57C-6 26 102 44 88 129C79 191 17 207 7 178C25 196 60 173 32 145C-48 63 -58 16 -26 -57Z",
            shine,
          );
          draw(
            "M-29 30C-25 67 72 134 19 183C71 155 30 113 -6 86Z",
            "#8964d3",
            null,
          );
          draw("M19 36Q65 77 62 111Q49 78 19 36Z", "#fff0ff66", null);

          draw(
            "M-8 -5Q52 42 66 71Q51 31 -8 -5M72 110Q84 149 61 174Q90 154 72 110M93 54Q138 89 143 143Q147 78 93 54",
            "#ffe7ff88",
            null,
          );
          draw(
            "M-17 52Q-10 79 4 96L9 79L16 112L24 106Q50 163 17 170Q49 162 -17 52Z",
            "#f4bcff9c",
            null,
          );
          draw(
            "M-38 63Q-6 127 -4 157Q-13 104 -38 63M-5 -56Q-6 0 38 39Q-16 11 -5 -56Z",
            "#5137997a",
            null,
          );
          group(85, 232, s.tuft * 2, () => {
            draw("M0 0V43", null, ink);
            star(0, 38, 32);
          });
        });
      },
      i,
      1,
    );
  }
}
function tail(s) {
  group(586, 720, s.tail, () => {
    draw(
      "M0 6Q67 -35 118 1L100 -16Q172 22 208 -7L192 12Q269 15 278 98L258 73C286 134 223 202 158 187L174 176Q86 190 74 149Q128 174 136 124Q138 92 68 87Q5 94 0 6Z",
      G(
        100,
        -16,
        178,
        174,
        "#5359bc",
        "#739af3",
        "#9377ec",
        "#e095ff",
        "#ae65e1",
      ),
      ink,
      4,
    );
    draw(
      "M114 25Q231 6 249 76L215 47L220 62L185 39L188 56Z",
      "#b6e0ff88",
      null,
    );
    draw(
      "M104 165Q164 166 187 110L179 139L213 109Q181 163 104 165Z",
      "#ebafff",
      null,
    );
    draw("M197 173Q229 151 236 119Q235 158 197 173Z", "#9172d6", null);
    draw(
      "M133 47Q178 43 206 74L203 61L235 93Q194 66 133 47Z",
      "#cab9ff99",
      null,
    );
  });
}
function lower(s) {
  for (let i of [-1, 1]) {
    joint(i < 0 ? 462 : 552, 724, i * s.kick + s.swing, () => {
      uv(
        atlas,
        i < 0
          ? "M426 729Q430 777 437 810L425 825L431 852L418 851L418 877L434 871Q430 922 503 900Q510 883 495 856L499 819L495 812L501 735Z"
          : "M518 730L538 827L547 844Q542 915 602 897Q620 890 616 857L630 855L624 823L604 825L600 806L589 800L585 730Z",
        "#603351",
        2.5,
      );
    });
  }
}
function costume(s) {
  for (const i of [-1, 1]) {
    group(
      511,
      637,
      s.tuft * 1.6 - i * 6,
      () => {
        draw(
          "M32 -11Q164 -45 146 -16L127 17L172 60Q127 56 87 32L55 13Z",
          V(-42, 65, "#9487df", "#332461", "#17153e"),
        );
        draw(
          "M70 3L214 126L185 187L58 44Z",
          G(75, 30, 198, 156, "#201442", "#323471", "#45377b"),
          ink,
          4,
        );
        draw("M79 33L199 132L181 171M154 116L165 150L191 134", null, gold, 2);
        star(170, 138, 10);
        group(183, 175, s.tuft * 1.4, () => star(0, 24, 35));
      },
      i,
      1,
    );
  }
  // Collar and skirt use distinct UV islands, so the hips remain grounded.
  uv(
    stage,
    "M450 530L469 517L549 514L567 533L577 595L563 644L597 666L644 718Q629 749 609 742Q592 767 554 755Q519 770 492 752Q454 763 429 742L402 742L377 717L419 686L455 642L443 603Z",
    ink,
    2.5,
  );
  draw("M450 528L464 520Q456 585 452 634L426 632Z", "#2a204f", null);
}
function hand(open) {
  if (open) {
    draw(
      "M-19 -2Q-31 -25 -19 -45L-14 -59Q-7 -65 -7 -52L-8 -40L3 -67Q10 -74 12 -64L7 -39L22 -56Q33 -60 30 -48L15 -25Q31 -42 36 -34Q39 -28 22 -10L14 4Z",
      V(-70, 4, "#fffaf2", "#ffece2", "#ffccbe"),
      line,
    );
    draw(
      "M-19 -5 Q-35 -15 -34 -32 Q-29 -40 -23 -32L-9 -21",
      V(-30, 0, skin, "#ffccb1"),
      line,
      2,
    );
  } else {
    draw(
      "M-18 4Q-34 -22 -21 -34Q-15 -48 -2 -42Q10 -46 17 -36Q31 -32 23 -16L15 4Z",
      V(-40, 0, skin, "#ffd4c5"),
      line,
    );
    draw(
      "M-16 -30L-5 -24M-9 -36L1 -31M0 -37L9 -32M-6 -16Q-4 -30 17 -22",
      null,
      "#b76b66",
      2,
    );
  }
}
function arm(i, x, y, angle, open, sitting = false) {
  // Two-link inverse kinematics from shoulder to a world-space wrist target.
  const sx = 510 + i * 66,
    sy = 553,
    dx = x - sx,
    dy = y - sy;
  const length = Math.hypot(dx, dy),
    bend = Math.sqrt(max(0, 86 ** 2 - length ** 2 / 4));
  const lift = smooth((60 - dy) / 111);
  let ex = sx + dx * 0.46 + i * (bend * 0.67 + 9),
    ey = sy + dy * 0.48 + min(50, bend * 0.61) - lift * 20;
  if (i === -1 && sitting) {
    ex = 385;
    ey = 614;
  }
  group(sx, sy, Math.atan2(ey - sy, ex - sx) / rad - 90, () => {
    let l = Math.hypot(ex - sx, ey - sy);
    draw(
      new Path2D(`M-24 5 Q-23 -39 19 -18 Q29 -12 23 ${l} L-20 ${l}Z`),
      G(-24, 0, 20, 0, "#faa090", skin, "#ffe0cd"),
      line,
    );
    group(0, l * 0.38, 0, () => {
      draw(
        "M-35 22L-34 -8Q-24 -22 -10 -8Q-4 -26 9 -10Q24 -22 34 -5L32 24Z",
        V(-15, 24, "white", "#beb8e9"),
      );
      draw(
        "M-36 4Q0 -6 36 4L34 47Q17 60 -27 56Q-43 37 -36 4Z",
        G(-36, 4, 36, 4, "#282050", "#514884", "#161439"),
      );
      star(5, 2, 18);
      draw("M-30 16L-28 38M26 6L24 36", null, "#9088dd", 2);
    });
  });
  group(ex, ey, Math.atan2(y - ey, x - ex) / rad + 90, () => {
    let l = Math.hypot(x - ex, y - ey);
    group(
      0,
      0,
      0,
      () => {
        draw(
          "M-30 8Q-11 42 28 22Q45 -28 53 -87L-54 -87Q-44 -6 -30 8Z",
          G(
            -52,
            0,
            46,
            0,
            "#1e1a3e",
            "#403768",
            "#373766",
            "#20214b",
            "#151437",
          ),
        );
        draw(
          "M-33 6Q-18 -6 -13 -44Q-10 -3 16 20Q-2 30 -33 6Z",
          "#8378bb66",
          null,
        );
        draw("M26 13Q16 -8 20 -41L35 -24Z", "#18143488", null);
        draw(
          "M-50 -77Q-30 -64 -23 -47Q0 -72 23 -47Q30 -64 48 -77",
          null,
          gold,
          3,
        );
        draw(
          "M-52 -85Q-41 -111 -21 -94Q-8 -107 7 -94Q28 -110 37 -93Q56 -86 51 -72Q29 -55 17 -62Q-4 -53 -16 -61Q-34 -56 -52 -85Z",
          V(-103, -61, "#c5bee8", "#fff", "#d4d4f7"),
        );
        draw("M-27 -88L-16 -65M18 -87L13 -70", null, "#a99bcf", 2);
      },
      0.93,
      max(0.32, l / 86),
    );
  });
  group(x, y, angle, () => hand(open), i, 1);
}

const clips = {
  idle: 144,
  thinking: 105,
  working: 108,
  sleep: 126,
  happy: 90,
  cheer: 80,
  touch: 72,
  wink: 66,
  warning: 72,
  drag: 72,
  quota: 78,
  landing: 24,
};
function pose(key, t) {
  let p = t * TAU;
  const wave = (n = 1, phase = 0) => sin(n * p + phase);
  const a = smooth(t / 0.19) * smooth((1 - t) / 0.18);
  let blink = max(pulse(t, 0.345, 0.037), pulse(t, 0.787, 0.034));
  const s = {
    key,
    t,
    p,
    a,
    x: 4 * wave(),
    y: -4 * wave(),
    lean: 1.5 * wave(),
    turn: 2 * wave(1, -1),
    rise: 0,
    breath: wave(),
    flow: 5 * wave(1, -1),
    tuft: 3 * wave(2, -0.4),
    tail: 16 * wave(1, 0.6) - 13,
    ear: 3 * wave(2, 0.2),
    flick: 12 * (pulse(t, 0.22, 0.05) - 0.6 * pulse(t, 0.28, 0.045)),
    gx: 4 * (smooth((t - 0.16) * 16) - smooth((t - 0.54) * 15)),
    gy: 0,
    brow: 0,
    left: 1 - blink,
    right: 1 - blink,
    mouth: 0.54 + 0.14 * wave(2),
    worry: false,
    lx: 447,
    ly: 615 + 5 * wave(1, -1),
    la: 24,
    rx: 684 + 7 * wave(1, -0.7),
    ry: 671 + 5 * wave(1, -0.4),
    ra: 134,
    kick: 0,
    swing: 0,
    open: true,
  };
  if (key === "idle") {
    s.left = s.right = 1 - max(blink, pulse(t, 0.403, 0.026));
    s.gx -= 5 * (smooth((t - 0.58) * 16) - smooth((t - 0.93) * 15));
  }
  if (key === "thinking") {
    s.turn = 7 + 4 * wave();
    s.gx = 7 * wave(1, 0.3);
    s.gy = -6;
    s.mouth = 0.04;
    s.lx = 483;
    s.ly = 543;
    s.la = 8;
    s.ear = -4 + 5 * wave(2);
    s.rx = 609;
    s.ry = 648;
    s.ra = -54;
    s.open = false;
  }
  if (key === "working") {
    s.turn = -3 + 2 * wave(2);
    s.y = 5 + 3 * wave(4);
    s.gy = 5;
    s.gx = -6 + 4 * wave(3);
    s.mouth = 0;
    s.lx = 405 + 9 * wave(3);
    s.ly = 686 + 11 * wave(8);
    s.la = 167;
    s.rx = 558 + 15 * wave(3);
    s.ry = 683 - 13 * wave(8, 0.4);
    s.ra = 199;
    s.ear = -2 + 5 * wave(3);
  }
  if (key === "sleep") {
    s.turn = 12 + 2 * wave();
    s.y = 18 - 6 * wave();
    s.ear = 11 + 4 * wave();
    s.left = s.right = 0;
    s.mouth = 0;
    s.tail = -11 + 7 * wave();
    s.tuft = 1.5 * wave();
    s.lx = 444;
    s.ly = 639;
    s.la = 60;
    s.rx = 593;
    s.ry = 635;
    s.ra = -52;
    s.open = false;
  }
  if (key === "drag") {
    s.swing = 17 * wave();
    s.kick = 10 * wave(2) - 11;
    s.turn = -6 * wave();
    s.lean = -5 * wave();
    s.rise = -31 + 7 * wave(2);
    s.flow = 12 * wave(1, -1);
    s.gy = 7;
    s.ear = 14;
    s.mouth = 0.86;
    s.lx = 365;
    s.ly = 683 + 10 * wave();
    s.la = 193;
    s.rx = 663;
    s.ry = 682 - 10 * wave();
    s.ra = 161;
  }
  if (key === "landing") {
    s.rise = -31 * (1 - smooth(t / 0.26)) - 16 * pulse(t, 0.58, 0.23);
    s.y += 18 * pulse(t, 0.34, 0.23);
    s.ear = 19 * pulse(t, 0.37, 0.2);
    s.flow = 11 * wave();
    s.left = s.right = 1 - pulse(t, 0.34, 0.15);
  }
  if (key === "warning") {
    s.x = 7 * wave(4);
    s.ear = 13 + 4 * wave(3);
    s.turn = 4 * wave(2);
    s.brow = -10;
    s.mouth = 0;
    s.worry = true;
    s.ly = s.ry = 582 - 9 * wave(4);
    s.lx = 400;
    s.rx = 615;
    s.la = 0;
    s.ra = 0;
    s.open = false;
  }
  if (["happy", "cheer", "touch", "wink", "quota"].includes(key)) {
    function to(name, v) {
      s[name] += (v - s[name]) * a;
    }
    if (key === "happy" || key === "cheer") {
      to("turn", -7 + 6 * wave(2));
      to("lean", 5 * wave(2));
      to("rise", -22 * (1 - cos(p * 3)));
      to("kick", 6 * (1 - cos(p * 3)));
      to("lx", 411);
      to("ly", 583 + 7 * wave(3));
      to("la", 20);
      to("rx", 686 + 30 * wave(3));
      to("ry", 473 + 24 * wave(3));
      to("ra", 42 + 27 * wave(3));
      if (key === "cheer") {
        s.open = a < 0.35;
        to("lx", 345 + 30 * wave(3));
        to("ly", 492 - 39 * wave(3));
        to("ry", 492 + 39 * wave(3));
      }
      to("mouth", 0.7 + 0.47 * wave(6));
      to("right", 0);
      to("left", key === "cheer" ? 0 : 1);
      to("flow", 10 * wave(2, -1));
      to("tail", -18 + 18 * wave(2));
    } else if (key === "quota") {
      to("gx", -2);
      to("gy", 9);
      to("y", 8);
      to("turn", -5);
      to("lx", 443);
      to("ly", 612);
      to("la", 24);
      to("rx", 572);
      to("ry", 605 + 6 * wave(5));
      to("ra", -32);
      s.open = a < 0.4;
      to("mouth", 0);
    } else {
      to("turn", key === "touch" ? 8 + 5 * wave(2) : -10);
      to("rise", -10 + 9 * wave(3));
      to("left", key === "touch" ? 0 : 1);
      to("right", 0);
      to("mouth", 0.88);
      to("lx", 399);
      to("ly", 513 + 10 * wave(3));
      to("la", 5);
      to("rx", 627);
      to("ry", 513 + 10 * wave(3, 0.6));
      to("ra", -5);
      s.open = a < 0.4;
      to("ear", 12 + 6 * wave(2));
      to("tail", -26 + 19 * wave(2));
    }
  }
  return s;
}
function render(c, key, t, mix = 1) {
  ctx = c.getContext("2d");
  ctx.setTransform(c.width / 1024, 0, 0, c.height / 1024, 0, 0);
  ctx.clearRect(0, 0, 1024, 1024);
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  let s = pose(key, t);
  s.sit = key === "working" || key === "sleep" ? 1 : 0;
  s.rise += s.sit * 48;
  s.tail -= s.sit * 14;
  if (mix < 1) {
    const base = pose("idle", 0);
    for (const k of Object.keys(s))
      if (
        typeof s[k] === "number" &&
        typeof base[k] === "number" &&
        k !== "t" &&
        k !== "p"
      )
        s[k] = base[k] + (s[k] - base[k]) * mix;
    s.sit *= mix;
  }
  s.mix = mix;
  group(
    511,
    511 + s.rise,
    0,
    () => {
      ctx.translate(-511, -488);
      backHair(s);
      tail(s);
      if (s.sit > 0.55) {
        for (const side of [-1, 1]) {
          group(
            510,
            749,
            -side * 6,
            () => {
              draw(
                "M3 -16Q102 -48 165 41L150 99Q82 119 39 115Q-7 116 3 -16Z",
                V(38, 111, "#f3b8b4", "#fff2e4", "#ffe3d8"),
                line,
              );
              draw(
                "M117 29Q136 8 151 35Q169 18 180 39L181 93L157 97Q142 117 121 96Q134 49 117 29Z",
                V(21, 107, "#b6b4dd", "#fff", "#dfdcff"),
              );
              draw(
                "M161 32C199 -19 243 53 221 86Q202 119 169 98Z",
                V(29, 106, "#796fbb", "#252151", "#393587"),
                ink,
                5,
              );
              oval(179, 66, 12, 25, "#fffdff", ink);
              star(159, 31, 19);
              draw("M69 39Q105 24 125 44", null, "#d38588", 2);
            },
            side,
            1,
          );
        }
      } else lower(s);
      group(511 + s.x, 712 + s.y * 0.38, s.lean, () => {
        ctx.translate(-511, -712);
        costume(s);
        group(511, 509 + s.y, s.turn, () => {
          ctx.translate(-511, -509);
          head(s);
        });
        if (s.key === "working")
          group(
            490,
            775,
            0,
            () => {
              ctx.translate(-490, -775);
              keyboard(s);
            },
            s.mix,
            s.mix,
          );
        arm(-1, s.lx, s.ly, s.la, false, s.key === "working" && s.mix > 0.8);
        arm(1, s.rx, s.ry, s.ra, s.open);
        group(
          506,
          736,
          0,
          () => {
            ctx.translate(-506, -736);
            props(s);
          },
          s.mix,
          s.mix,
        );
      });
      effects(s);
    },
    1.051,
    1.051,
  );
}

function kitten(s, sleep) {
  const nod = sin(2 * s.p - 0.4);
  const color = V(-120, 100, "#25234c", "#545398", "#353369");
  oval(0, 40, 70, 68, color, ink, 4);
  for (let i of [-1, 1]) {
    group(49 * i, 87, -i * 20, () => {
      oval(0, 0, 26, 28, "#635da5", ink, 4);
      oval(0, 6, 12, 11, "#f6a9c8");
      for (let a of [-1, 0, 1]) oval(10 * a, -9 + 3 * abs(a), 4, 5, "#ffb3c7");
    });
  }
  group(0, -48 + nod * 4, nod * 3, () => {
    draw(
      "M-81 -28L-84 -94Q-80 -107 -41 -68Q1 -79 43 -68Q93 -110 88 -89L82 -20C117 82 -117 82 -81 -28Z",
      V(-90, 62, "#282549", "#514e87", "#3d366c"),
      ink,
      4,
    );
    for (let i of [-1, 1]) {
      group(
        0,
        0,
        0,
        () => {
          draw("M55 -59L79 -83L74 -43Z", "#e891af", null);
          if (sleep || (s.t > 0.63 && s.t < 0.68))
            draw("M27 -7Q39 5 50 -7", null, "#181336", 5);
          else {
            oval(39, -6, 10, 15, "#17132d");
            oval(42, -12, 4, 4, "#fff");
            oval(38, 2, 6, 5, "#9c629f");
          }
          oval(57, 9, 10, 5, "#f192be99");
          draw("M70 3L103 -4M69 12L98 18", null, "#ffeef9", 2.5);
        },
        i,
        1,
      );
    }
    draw("M-12 13Q-8 19 0 12Q7 18 12 13", null, "#211836", 3);
    oval(0, 6, 4, 3, "#f7afae");
    star(0, -37, 19, 0, "#ffe398");
  });
}
function keyboard(s) {
  // Stationary keyboard deck under two independent sets of fingers.
  group(468, 718, 6, () => {
    draw("M-168 -49L94 -49L153 26L151 39L-122 54L-174 8Z", "#aaa0c7", ink, 5);
    draw(
      "M-168 -49L94 -49L153 26L-120 43Z",
      V(-60, 40, "#beb5da", "#eae4ff"),
      ink,
    );
    for (let row = 0; row < 4; row++)
      for (let col = 0; col < 10; col++) {
        const light = (row + col * 4 + Math.floor(s.t * 20)) % 11 === 0;
        ctx.fillStyle = light ? "#a77bea" : "#625681";
        ctx.fillRect(-98 + col * 20 + row * 6, -38 + row * 14, 17, 11);
      }
  });
}
function props(s) {
  const { p, a, key } = s;
  if (key === "working") {
    group(431, 720, 6, () => {
      draw(
        "M-168 42L-220 -126Q-225 -145 -207 -146L24 -146Q41 -145 43 -128L86 42Q89 55 72 55L-155 55Z",
        G(-180, -146, 44, 55, "#fff3ff", "#cbc0e5", "#a699c9"),
        ink,
        4,
      );
      draw("M-211 -138L17 -138Q33 -139 34 -127L77 43", null, "#fff8ff", 4);
      group(-66, -43, 0, () => kitten(s, false), 0.27, 0.27);
    });
    group(718, 697, 5, () => kitten(s, false), 0.78, 0.78);
    ctx.save();
    ctx.globalAlpha = 0.45 + 0.4 * sin(p * 4);
    draw("M300 636L308 664M290 650L319 649", null, "white", 4);
    ctx.restore();
  }
  if (key === "sleep") {
    group(529, 625, 4 * sin(p), () => kitten(s, true), 1.06, 1.06);
    for (let i of [-1, 1])
      group(530 + i * 78, 647 - 4 * sin(p), -i * 53, () => hand(false), i, 1);
  }
  if (key === "quota" && a > 0) {
    group(
      509,
      610 + 7 * sin(2 * p),
      7 * sin(2 * p),
      () => {
        draw(
          "M-42 -69Q-57 -69 -57 -52L-57 52Q-57 70 -42 70H42Q56 70 56 52V-52Q56 -69 40 -69Z",
          G(-60, -68, 55, 65, "#adcaff", "#a576f1", "#4647aa"),
          ink,
          5,
        );
        oval(-31, -44, 11, 11, "#151135", "#cccaff");
        star(0, 6, 30, 0, "#fff5a9");
        draw(
          "M-54 -14Q-72 -31 -75 -11L-70 18Q-56 34 -47 18Z M53 0Q68 -16 73 -4L67 25Q51 45 44 25Z",
          skin,
          line,
        );
      },
      a,
      a,
    );
  }
  if (key === "happy" && a > 0) {
    group(
      s.lx + 5,
      s.ly + 16,
      33 + 7 * sin(3 * p),
      () => {
        draw(
          "M-16 -66L-10 40Q0 49 10 40L16 -66Z",
          G(-16, 0, 16, 0, "#6650ad", "#e6ceff", "#5c51a1"),
        );
        oval(
          0,
          -85,
          34,
          35,
          V(-120, -49, "#fff2fc", "#c6a1f9", "#7158a5"),
          ink,
          4,
        );
        draw(
          "M-31 -79H31M-30 -90H30M-26 -101H26M-20 -111L5 -58M-5 -117L20 -64M-21 -61L4 -116M-5 -54L20 -108",
          null,
          "#6052a688",
          2,
        );
        draw("M-28 -67L28 -67V-59H-28Z", gold, ink, 2);
        star(0, -42, 19);
        draw("M-21 -9Q5 -15 8 -6Q10 0 -4 0Q11 4 4 10L-21 11Z", skin, line, 2);
      },
      a,
      a,
    );
  }
  if (key === "cheer" && a > 0) {
    for (let side of [-1, 1]) {
      group(
        side === 1 ? s.rx : s.lx,
        side === 1 ? s.ry : s.ly,
        side * (31 + 18 * sin(3 * p)),
        () => {
          draw("M-8 26H8L11 -92H-11Z", V(-89, 26, "#e3c9ff", "#6132d8"), ink);
          star(0, -109, 55, 0, side === 1 ? "#fd94e8" : "#92e4ff");
          star(0, -109, 37, 0, "#fff9e4");
        },
        a,
        a,
      );
    }
  }
}
function effects(s) {
  let { key, t, p } = s;
  for (let j = 0; j < 4; j++) {
    const u = (t + j * 0.25) % 1,
      k = sin(PI * u) ** 2,
      i = j % 2 ? 1 : -1;
    let x = 512 + i * (317 + 42 * sin(2 * PI * u + j * 2)),
      y = 506 - 297 * u;
    ctx.save();
    ctx.globalAlpha = k * s.mix;
    if (key === "touch" || key === "wink") {
      group(
        x,
        y,
        15 * i,
        () =>
          draw(
            "M0 20C-55 -18 -16 -40 0 -16C16 -40 55 -18 0 20Z",
            "#ff78ac",
            "#ffdfed",
            4,
          ),
        k,
        k,
      );
    } else if (key === "working" || key === "thinking") {
      if (j < 3)
        oval(806 + j * 39, 216 - 11 * sin(p + j), 11, 11, "#fcdaff", lilac, 3);
    } else if (key === "sleep") {
      group(
        852 + 27 * sin(u * TAU),
        400 - 264 * u,
        8,
        () => draw("M-18 -18H18L-18 18H18", null, "#7878de", 10),
        k,
        k,
      );
    } else if (key === "happy") {
      group(x + i * 46, y, -15, () => {
        oval(-9, 0, 16, 12, "#ed7abf");
        draw("M3 0V-53L27 -42", null, "#ed7abf", 7);
      });
    } else if (key === "warning") {
      if (j === 0)
        group(
          836,
          247,
          15 + 9 * sin(p * 3),
          () => {
            draw("M-10 -42H10L4 10H-4Z", "#ff8053", "#82284f");
            oval(0, 29, 8, 8, "#ff8053", "#82284f");
          },
          1.35,
          1.35,
        );
    } else if (key !== "drag") {
      star(
        x,
        y,
        (key === "idle" ? 11 : 26) * k,
        0,
        i === 1 ? "#ffd879" : "#e6a0ff",
      );
    }
    ctx.restore();
  }
}

// WebP container with full-canvas, source-replace frames. Timestamp differences
// (33,34,33 ms) keep the frame clock phase-locked to 30 Hz over long loops.
const size = process.argv[2] === "demo" ? 336 : 720,
  fps = 30;
function chunk(tag, data) {
  const buf = Buffer.alloc(8 + data.length + (data.length % 2));
  buf.write(tag);
  buf.writeUInt32LE(data.length, 4);
  data.copy(buf, 8);
  return buf;
}
function encode(canvas, count, paint) {
  const header = Buffer.alloc(10);
  header[0] = 0x12;
  header.writeUIntLE(size - 1, 4, 3);
  header.writeUIntLE(size - 1, 7, 3);
  let chunks = [chunk("VP8X", header), chunk("ANIM", Buffer.alloc(6))];
  for (let i = 0; i < count; i++) {
    paint(i);
    const frame = Buffer.alloc(16);
    frame.writeUIntLE(size - 1, 6, 3);
    frame.writeUIntLE(size - 1, 9, 3);
    frame.writeUIntLE(
      Math.round(((i + 1) * 1000) / fps) - Math.round((i * 1000) / fps),
      12,
      3,
    );
    frame[15] = 2;
    const data = [frame],
      raw = canvas.toBuffer("image/webp", 94);
    for (let p = 12; p < raw.length; ) {
      const tag = raw.toString("ascii", p, p + 4),
        len = raw.readUInt32LE(p + 4);
      const end = p + 8 + len + (len % 2);
      if (["ALPH", "VP8 ", "VP8L"].includes(tag))
        data.push(raw.subarray(p, end));
      p = end;
    }
    chunks.push(chunk("ANMF", Buffer.concat(data)));
  }
  return chunk("RIFF", Buffer.concat([Buffer.from("WEBP"), ...chunks]));
}
const sustained = { working: 11, sleep: 14, thinking: 8, warning: 7, drag: 5 };
async function main() {
  mkdirSync(output, { recursive: true });
  atlas = await loadImage(join(root, "i2v_pipeline/keyframes/01_idle.jpg"));
  stage = await loadImage(join(root, "i2v_pipeline/keyframes/04_happy.jpg"));
  let canvas = createCanvas(size, size);
  if (["demo", "reel"].includes(process.argv[2])) {
    mkdirSync(join(root, "dist"), { recursive: true });
    const timeline = [];
    for (const id of ["idle", "wink", "working", "happy", "sleep"]) {
      const n = sustained[id] || 0;
      for (let j = 1; j <= n; j++) timeline.push([id, 0, smooth(j / (n + 1))]);
      for (let j = 0; j < clips[id]; j++) timeline.push([id, j / clips[id], 1]);
      for (let j = n; j >= 1; j--) timeline.push([id, 0, smooth(j / (n + 1))]);
    }
    if (process.argv[2] === "reel") {
      const { spawn } = require("node:child_process");
      const { once } = require("node:events");
      const movie = spawn(
        process.env.FFMPEG || "ffmpeg",
        [
          "-loglevel",
          "error",
          "-y",
          "-f",
          "rawvideo",
          "-pix_fmt",
          "rgba",
          "-s",
          "720x720",
          "-r",
          "30",
          "-i",
          "pipe:0",
          "-an",
          "-c:v",
          "libx264",
          "-pix_fmt",
          "yuv420p",
          "-crf",
          "15",
          "-movflags",
          "+faststart",
          join(root, "dist/StarCat-720p.mp4"),
        ],
        { windowsHide: true, stdio: ["pipe", "ignore", "inherit"] },
      );
      const closed = once(movie, "close");
      for (const step of timeline) {
        render(canvas, ...step);
        ctx.save();
        ctx.globalCompositeOperation = "destination-over";
        ctx.fillStyle = V(0, 1024, "#eff2ff", "#fcfbff", "#eeeaff");
        ctx.fillRect(0, 0, 1024, 1024);
        ctx.restore();
        if (!movie.stdin.write(canvas.data())) await once(movie.stdin, "drain");
      }
      movie.stdin.end();
      if ((await closed)[0] !== 0) throw Error("MP4 export failed");
      return;
    }
    writeFileSync(
      join(root, "dist/StarCat-motion.webp"),
      encode(canvas, timeline.length, (i) => render(canvas, ...timeline[i])),
    );
    return;
  }
  if (process.argv[2] === "build") {
    const manifest = JSON.parse(readFileSync(join(__dirname, "model.json")));
    const { spawnSync } = require("node:child_process");
    for (const entry of manifest.clips) {
      const id = entry.id;
      entry.frames = clips[id];
      entry.fps = fps;
      const n = sustained[id];
      if (n) {
        entry.enter = id + "-in.webp";
        if (id !== "drag") entry.leave = id + "-out.webp";
      }
    }
    if (process.argv[3]) {
      let id = process.argv[3],
        n = sustained[id],
        entry = manifest.clips.find((c) => c.id === id);
      let data = encode(canvas, clips[id], (i) =>
        render(canvas, id, i / clips[id]),
      );
      writeFileSync(join(output, entry.file), data);
      for (const prop of ["enter", "leave"])
        if (entry[prop]) {
          writeFileSync(
            join(output, entry[prop]),
            encode(canvas, n, (i) => {
              const step = (i + 1) / (n + 1);
              render(canvas, id, 0, smooth(prop === "enter" ? step : 1 - step));
            }),
          );
        }
      console.log(id, clips[id], data.length);
      return;
    }
    // Keep each worker's native raster buffers and encoder lifetime bounded.
    for (const id of Object.keys(clips)) {
      const result = spawnSync(process.execPath, [__filename, "build", id], {
        stdio: "inherit",
        windowsHide: true,
      });
      if (result.status !== 0) throw Error("encode " + id);
    }
    writeFileSync(
      join(output, "manifest.json"),
      JSON.stringify(manifest, null, 2),
    );
    return;
  }
  for (const key of process.argv.slice(2)) {
    render(canvas, key, 0.245);
    writeFileSync(join(output, key + ".png"), canvas.toBuffer("image/png"));
  }
}
main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
