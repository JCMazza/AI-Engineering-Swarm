/* ==========================================================================
   AI Software Factory — hand-drawn 16x16 pixel sprites + canvas renderer.
   Zero dependencies. Each sprite: 16 rows of 16 chars, per-sprite palette
   ('.' = transparent). Rendered at 4x into a 24x26-logical-pixel canvas so
   there is head-room for sparks / zzz / verdict overlays.
   ========================================================================== */
(function () {
  "use strict";

  var SCALE = 4;          // logical pixel -> device pixels
  var GRID_W = 24;        // logical canvas width  (sprite at x offset 4)
  var GRID_H = 26;        // logical canvas height (sprite at y offset 8)
  var OX = 4, OY = 8;

  /* ----------------------------------------------------------------------
     Sprite art. Palettes are per-sprite so every agent has its own colours.
     ---------------------------------------------------------------------- */
  var SPRITES = {

    /* Architect: grey hair, round glasses, white coat, blue blueprint. */
    spec_writer: {
      accent: "#2a6df4",
      palette: {
        h: "#c9c9d4", s: "#e8b88a", g: "#222a3a", w: "#f2f2f2",
        b: "#2a6df4", l: "#9fd0ff", p: "#3a3f4d", d: "#20242e"
      },
      grid: [
        "................",
        ".....hhhhhh.....",
        "....hhhhhhhh....",
        "....hssssssh....",
        "....sggssggs....",
        "....ssssssss....",
        ".....ssssss.....",
        "....wwwwwwww....",
        "...swwwwwwwws...",
        "...swbbbbbbws...",
        "...swbllllbws...",
        "...swbbbbbbws...",
        "....wwwwwwww....",
        "....pppppppp....",
        "....pp....pp....",
        "....dd....dd...."
      ]
    },

    /* Auditor: brown hair, amber vest, raised magnifying glass, clipboard. */
    spec_auditor: {
      accent: "#ffb000",
      palette: {
        h: "#6b4a2b", s: "#f0c8a0", e: "#1c1c28", v: "#e0a020",
        w: "#f5f0e0", c: "#8a5a30", m: "#c0e0f0", r: "#707890",
        p: "#4a3550", d: "#241a28"
      },
      grid: [
        "...........rrr..",
        ".....hhhh.rmmmr.",
        "....hhhhhhrmmmr.",
        "....hssssh.rrr..",
        "....sessse..c...",
        "....ssssss.c....",
        ".....ssss.sc....",
        "....vvvvvvvs....",
        "..ccsvvvvvv.....",
        "..cwsvvvvvv.....",
        "..cwsvvvvvv.....",
        "..ccsvvvvvv.....",
        "....vvvvvvv.....",
        "....pppppp......",
        "....pp..pp......",
        "....dd..dd......"
      ]
    },

    /* QA: black curly hair, lab coat, raised glowing test tube, checklist. */
    qa_engineer: {
      accent: "#39ff88",
      palette: {
        h: "#1c1c1c", s: "#8a5a3a", e: "#0e0e14", w: "#f0f4f8",
        t: "#39ff88", g: "#b8e0f0", b: "#3aa0ff", p: "#2a4a3a",
        d: "#15251d"
      },
      grid: [
        "............g.g.",
        ".....hhhh...gtg.",
        "....hhhhhh..gtg.",
        "....hssssh..gtg.",
        "....sessse..gtg.",
        "....ssssss..ggg.",
        ".....ssss..s....",
        "....wwwwwwws....",
        "...swwwwwww.....",
        "...swwbbwww.....",
        "...swwbbwww.....",
        "...swwwwwww.....",
        "....wwwwwww.....",
        "....pppppp......",
        "....pp..pp......",
        "....dd..dd......"
      ]
    },

    /* Coder: purple hoodie up, headphones, glowing eyes, keyboard. */
    coder: {
      accent: "#40ffd0",
      palette: {
        h: "#8a55f0", o: "#5a35b0", s: "#f5ddc0", e: "#40ffd0",
        p: "#282838", b: "#333344", w: "#cfd4ff", j: "#2a2a3a",
        d: "#191922"
      },
      grid: [
        "................",
        ".....hhhhhh.....",
        "....hhhhhhhh....",
        "...phossssohp...",
        "...phoesseohp...",
        "...phossssohp...",
        "....hossssoh....",
        "....hhhhhhhh....",
        "...shhhhhhhhs...",
        "...shhhhhhhhs...",
        "...shhoooohhs...",
        "....hhhhhhhh....",
        "..ssbbbbbbbbss..",
        "..bbwwwwwwwwbb..",
        "....jj....jj....",
        "....dd....dd...."
      ]
    },

    /* Test runner: a machine — antenna, amber eyes, chest gear, treads. */
    test_runner: {
      accent: "#ffaa00",
      palette: {
        a: "#ff5533", m: "#9aa0b0", M: "#5a6070", w: "#c8ccd8",
        e: "#ffaa00", g: "#3f4656", t: "#30343e"
      },
      grid: [
        ".......a........",
        ".......m........",
        "....mmmmmmmm....",
        "...mwwwwwwwwm...",
        "...mwewwwwewm...",
        "...mwwwwwwwwm...",
        "...mmMMMMMMmm...",
        "....mmmmmmmm....",
        "..MmmmggggmmmM..",
        "..MmmgwwwwgmmM..",
        "..MmmgwwwwgmmM..",
        "..MmmmggggmmmM..",
        "....mmmmmmmm....",
        "...tttttttttt...",
        "..tMtMtMtMtMtt..",
        "...tttttttttt..."
      ]
    },

    /* Judge: white curled wig, black robe, gold collar, raised gavel. */
    code_auditor: {
      accent: "#c8a040",
      palette: {
        w: "#e8e8f0", s: "#e0b090", e: "#20202a", r: "#26262e",
        c: "#c8a040", g: "#8a5a28", G: "#5e3a18", d: "#141418"
      },
      grid: [
        ".............GG.",
        "....wwwwww..GGGG",
        "...wwwwwwww.GGGG",
        "...wwssssww..gg.",
        "...wwsesesw..g..",
        "...wwssssww.sg..",
        "....wssssw..s...",
        "....rrrrrr.s....",
        "...rrccccrrs....",
        "..rrrccccrrr....",
        "..rrrrccrrrr....",
        "..rrrrrrrrrr....",
        "..rrrrrrrrrr....",
        "..rrrrrrrrrr....",
        "...rrrrrrrr.....",
        "....dd..dd......"
      ]
    },

    /* Security: navy full helmet, cyan visor, shield with gold lock. */
    security_agent: {
      accent: "#3ae0ff",
      palette: {
        n: "#2a3a5e", N: "#18233d", v: "#3ae0ff", C: "#1a80c0",
        c: "#40c8ff", l: "#ffd040", d: "#101828"
      },
      grid: [
        "................",
        ".....nnnnnn.....",
        "....nnnnnnnn....",
        "....nvvvvvvn....",
        "....nvvvvvvn....",
        "....nnnnnnnn....",
        ".....nnnnnn.....",
        ".CCCCCnnnnnn....",
        ".CcccCnnnnnn....",
        ".CclcCnnNNnn....",
        ".CclcCnnNNnn....",
        ".CcccCnnnnnn....",
        "..CCC.nnnnnn....",
        "......nn..nn....",
        "......nn..nn....",
        "......dd..dd...."
      ]
    },

    /* DevOps: yellow hard hat, hi-vis vest with stripe, wrench. */
    devops_agent: {
      accent: "#ffd020",
      palette: {
        y: "#ffd020", s: "#d09858", e: "#221a10", o: "#ff8020",
        R: "#e8f0f0", w: "#b8c0d0", p: "#3a4148", d: "#20252b"
      },
      grid: [
        "......yyyy......",
        "....yyyyyyyy....",
        "...yyyyyyyyyy...",
        "....ssssssss....",
        "....sesssess....",
        "....ssssssss....",
        ".....ssssssw.w..",
        "....oooooo.www..",
        "...sooRRoos.w...",
        "...sooRRoo.sw...",
        "....oooooo......",
        "....oooooo......",
        "....pppppp......",
        "....pp..pp......",
        "....pp..pp......",
        "....dd..dd......"
      ]
    },

    /* Docs: green robe, glasses, quill behind ear, open book with text. */
    docs_agent: {
      accent: "#f0e8d0",
      palette: {
        h: "#7a5a40", s: "#eec8a8", e: "#2a2a30", g: "#3a8a50",
        q: "#f0e8d0", w: "#f8f4e8", B: "#8a4a20", t: "#b8b0a0",
        d: "#1c3324"
      },
      grid: [
        "................",
        ".....hhhhh.q....",
        "....hhhhhhhq....",
        "....hssssshq....",
        "....seessee.....",
        "....sssssss.....",
        ".....sssss......",
        "....ggggggg.....",
        "...sgggggggs....",
        "..swwwwBwwwws...",
        "..swtwwBwwtws...",
        "..swtwwBwwtws...",
        "..BBBBBBBBBBB...",
        "....gggggg......",
        "....gggggg......",
        "....dd..dd......"
      ]
    },

    /* Station: file cabinet with green scan bar + folder drawers. */
    repo_reader: {
      accent: "#40ff80",
      palette: {
        m: "#5a6270", M: "#383e48", f: "#e8c860", F: "#c8a840",
        e: "#40ff80"
      },
      grid: [
        "................",
        "...MMMMMMMMMM...",
        "..MmmmmmmmmmmM..",
        "..MmeeeeeeeemM..",
        "..MmmmmmmmmmmM..",
        "..MMMMMMMMMMMM..",
        "..MmffffffffmM..",
        "..MmffFFffFFmM..",
        "..MmmmmmmmmmmM..",
        "..MMMMMMMMMMMM..",
        "..MmffffffffmM..",
        "..MmFFffFFffmM..",
        "..MmmmmmmmmmmM..",
        "..MMMMMMMMMMMM..",
        "...MM......MM...",
        "................"
      ]
    },

    /* Station: teal memory chip, silver pins, lightning bolt window. */
    spec_cache: {
      accent: "#ffe040",
      palette: {
        c: "#20a080", C: "#0e5648", p: "#c0c8d0", z: "#ffe040",
        w: "#80ffd0"
      },
      grid: [
        "................",
        "...p..p..p..p...",
        "...p..p..p..p...",
        "..CCCCCCCCCCCC..",
        "..CccccccccccC..",
        "..CccwwwwwwccC..",
        "..CcwwwzzwwwcC..",
        "..CcwwzzwwwwcC..",
        "..CcwwzzzwwwcC..",
        "..CcwwwwzzwwcC..",
        "..CcwwwzzwwwcC..",
        "..CccccccccccC..",
        "..CCCCCCCCCCCC..",
        "...p..p..p..p...",
        "...p..p..p..p...",
        "................"
      ]
    },

    /* Station: launch-ready rocket on a gantry, flame lit. */
    github_publisher: {
      accent: "#ff8020",
      palette: {
        w: "#e8ecf4", W: "#b8c0d0", n: "#2a90e0", f: "#ff8020",
        F: "#ffd040", t: "#6a7280"
      },
      grid: [
        ".......ww.......",
        "......wwww......",
        "......wnnw......",
        ".....wwnnww.....",
        ".....wwwwww.....",
        ".....wWnnWw.....",
        ".....wWnnWw.....",
        ".....wwwwww.....",
        "....wwwWWwww....",
        "...ww.wWWw.ww...",
        "..ww..wWWw..ww..",
        "..w...wwww...w..",
        "......fFFf......",
        ".....fFFFFf.....",
        "..tttttttttt....",
        "..tt.tt..tt.tt.."
      ]
    }
  };

  /* --------------------------------------------------------------------
     Normalise art (pad/trim to 16x16) so a stray char can never break us.
     -------------------------------------------------------------------- */
  var PAD = "................";
  Object.keys(SPRITES).forEach(function (name) {
    var g = SPRITES[name].grid;
    for (var i = 0; i < 16; i++) {
      g[i] = ((g[i] || "") + PAD).slice(0, 16);
    }
    g.length = 16;
  });

  /* Greyscale palettes (for the "skipped" state), computed once. */
  function toGray(hex) {
    var n = parseInt(hex.slice(1), 16);
    var r = (n >> 16) & 255, g = (n >> 8) & 255, b = n & 255;
    var y = Math.round(0.3 * r + 0.59 * g + 0.11 * b);
    y = Math.round(y * 0.55 + 40);            // lift so it stays visible
    var h = ("0" + y.toString(16)).slice(-2);
    return "#" + h + h + h;
  }
  Object.keys(SPRITES).forEach(function (name) {
    var sp = SPRITES[name];
    sp.gray = {};
    Object.keys(sp.palette).forEach(function (k) {
      sp.gray[k] = toGray(sp.palette[k]);
    });
  });

  /* -------------------------------------------------------------- drawing */
  function px(ctx, x, y, color) {
    ctx.fillStyle = color;
    ctx.fillRect(x * SCALE, y * SCALE, SCALE, SCALE);
  }

  function drawGrid(ctx, sprite, ox, oy, gray) {
    var pal = gray ? sprite.gray : sprite.palette;
    for (var r = 0; r < 16; r++) {
      var row = sprite.grid[r];
      for (var c = 0; c < 16; c++) {
        var ch = row[c];
        if (ch === ".") continue;
        var color = pal[ch];
        if (color) px(ctx, ox + c, oy + r, color);
      }
    }
  }

  /* green check overlay (top-right corner) */
  var CHECK = [
    [6, 0], [5, 1], [6, 1], [0, 2], [4, 2], [5, 2],
    [0, 3], [1, 3], [3, 3], [4, 3], [1, 4], [2, 4], [3, 4], [2, 5]
  ];
  function drawCheck(ctx) {
    for (var i = 0; i < CHECK.length; i++) {
      px(ctx, 16 + CHECK[i][0], 1 + CHECK[i][1], "#33ff66");
    }
  }

  /* red X overlay */
  var CROSS = [
    [0, 0], [4, 0], [1, 1], [3, 1], [2, 2], [1, 3], [3, 3], [0, 4], [4, 4]
  ];
  function drawCross(ctx) {
    for (var i = 0; i < CROSS.length; i++) {
      px(ctx, 17 + CROSS[i][0], 1 + CROSS[i][1], "#ff3355");
    }
  }

  /* zzz pixels for skipped agents — three ascending Zs, blinking */
  function drawZ(ctx, x, y, s, color) {
    var i;
    for (i = 0; i < s; i++) px(ctx, x + i, y, color);         // top bar
    for (i = 0; i < s; i++) px(ctx, x + i, y + s - 1, color); // bottom bar
    for (i = 1; i < s - 1; i++) px(ctx, x + s - 1 - i, y + i, color); // diag
  }
  function drawZzz(ctx, tick) {
    var on = Math.floor(tick / 4) % 2 === 0;
    drawZ(ctx, 6, 4, 2, "#7a8a80");
    if (on) drawZ(ctx, 10, 2, 3, "#9aa8a0");
    if (!on || tick % 8 < 6) drawZ(ctx, 15, 0, 2, "#7a8a80");
  }

  /* working sparks — deterministic pseudo-random from the frame clock */
  var SPARK_COLORS = ["#ffffff", "#ffe040", null]; /* null -> sprite accent */
  function drawSparks(ctx, sprite, tick) {
    for (var i = 0; i < 4; i++) {
      var seed = tick * 7 + i * 13;
      var x = 5 + ((seed * 5 + i * 3) % 15);
      var y = 1 + ((seed * 3 + i * 7) % 6);
      var col = SPARK_COLORS[(seed + i) % 3] || sprite.accent;
      if ((seed + i) % 4 !== 3) px(ctx, x, y, col);
    }
    /* little tool glint right above the head */
    if (tick % 2 === 0) px(ctx, 11 + (tick % 4), 6, sprite.accent);
  }

  /* --------------------------------------------------------------- public */
  /**
   * Draw an agent frame.
   * @param canvas   target <canvas> (sized GRID_W*SCALE x GRID_H*SCALE)
   * @param name     sprite key
   * @param state    idle | working | done | rejected | skipped | error
   * @param tick     global ~8fps frame counter
   * @param since    tick at which the state was entered
   */
  function draw(canvas, name, state, tick, since) {
    var sprite = SPRITES[name];
    if (!sprite || !canvas) return;
    var ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);

    var age = tick - (since || 0);
    var bob = 0;

    if (state === "working") {
      bob = (tick % 2) * 2;                       // fast bounce
    } else if (state === "idle" || state === "done") {
      bob = Math.floor(tick / 4) % 2;             // slow 2-frame bob
    }

    var gray = state === "skipped";
    drawGrid(ctx, sprite, OX, OY - bob, gray);

    if (state === "working") {
      drawSparks(ctx, sprite, tick);
    } else if (state === "done") {
      drawCheck(ctx);
    } else if (state === "skipped") {
      drawZzz(ctx, tick);
    } else if (state === "rejected" || state === "error") {
      /* red flash while fresh, then a steady red X */
      if (age < 10 && tick % 2 === 0) {
        ctx.fillStyle = "rgba(255,51,85,0.4)";
        ctx.fillRect(OX * SCALE, (OY - bob) * SCALE, 16 * SCALE, 16 * SCALE);
      }
      drawCross(ctx);
    }
  }

  /* Header logo: a tiny pixel factory with a chimney puff. */
  var LOGO = [
    "....cc..........",
    "....cc....ff....",
    "....cc..........",
    "..cccccc........",
    "..cccccc........",
    "..bbbbbbbbbbbb..",
    "..bwwbbwwbbwwb..",
    "..bwwbbwwbbwwb..",
    "..bbbbbbbbbbbb..",
    "..bbgbbgbbgbbb..",
    "..bbgbbgbbgbbb..",
    "..bbbbbbbbbbbb..",
    "..bybbybbybbyb..",
    "..bbbbbbbbbbbb..",
    ".rrrrrrrrrrrrrr.",
    ".rrrrrrrrrrrrrr."
  ];
  var LOGO_PAL = {
    c: "#8a93a6", f: "#c9cfda", b: "#1d4d2b", w: "#33ff66",
    g: "#2ee6ff", y: "#ffb000", r: "#12301c"
  };
  function drawLogo(canvas) {
    if (!canvas) return;
    var ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    var s = Math.floor(canvas.width / 16) || 1;
    for (var r = 0; r < 16; r++) {
      var row = (LOGO[r] + PAD).slice(0, 16);
      for (var c = 0; c < 16; c++) {
        var color = LOGO_PAL[row[c]];
        if (!color) continue;
        ctx.fillStyle = color;
        ctx.fillRect(c * s, r * s, s, s);
      }
    }
  }

  window.AVATARS = {
    names: Object.keys(SPRITES),
    canvasWidth: GRID_W * SCALE,
    canvasHeight: GRID_H * SCALE,
    draw: draw,
    drawLogo: drawLogo,
    accent: function (name) {
      return SPRITES[name] ? SPRITES[name].accent : "#33ff66";
    }
  };
})();
