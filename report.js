/* Sea State Explorer - one page A4 PDF summary via pdf-lib (vendored, lazy loaded).
   Vector redraw of the two charts + map snapshot + table + disclaimer + CTA.
   In demo mode the page carries a diagonal DEMONSTRATION DATA watermark. */
(function () {
  "use strict";

  var PAGE_W = 595.28, PAGE_H = 841.89, M = 40;

  var COL = {
    ink: [0.043, 0.043, 0.043],
    ink2: [0.322, 0.318, 0.306],
    muted: [0.537, 0.529, 0.506],
    grid: [0.882, 0.878, 0.851],
    baseline: [0.765, 0.761, 0.718],
    navy: [0.078, 0.188, 0.29],
    series: [0.165, 0.471, 0.839],
    dim: [0.765, 0.761, 0.718],
    wm: [0.91, 0.91, 0.91]
  };

  function ensurePdfLib(src) {
    if (window.PDFLib) return Promise.resolve(window.PDFLib);
    return new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      var u = src || "vendor/pdf-lib.min.js";
      s.src = window.TM_BUILD ? u + (u.indexOf("?") < 0 ? "?" : "&") + "v=" + window.TM_BUILD : u;
      s.onload = function () { resolve(window.PDFLib); };
      s.onerror = function () { reject(new Error("Could not load the PDF library.")); };
      document.head.appendChild(s);
    });
  }

  function rgb(P, c) { return P.rgb(c[0], c[1], c[2]); }

  function wrapText(font, text, size, width) {
    var words = String(text).split(/\s+/), lines = [], line = "";
    var i, tryLine;
    for (i = 0; i < words.length; i++) {
      tryLine = line ? line + " " + words[i] : words[i];
      if (font.widthOfTextAtSize(tryLine, size) > width && line) {
        lines.push(line);
        line = words[i];
      } else {
        line = tryLine;
      }
    }
    if (line) lines.push(line);
    return lines;
  }

  function drawWrapped(page, font, text, x, y, size, width, leading, color) {
    var lines = wrapText(font, text, size, width), i;
    for (i = 0; i < lines.length; i++) {
      page.drawText(lines[i], { x: x, y: y - i * leading, size: size, font: font, color: color });
    }
    return y - lines.length * leading;
  }

  /* ---- vector curve chart ---- */
  function drawCurvePdf(P, page, fonts, x0, y0, w, h, spec) {
    var ml = 30, mr = 6, mt = 10, mb = 26;
    var iw = w - ml - mr, ih = h - mt - mb;
    var xMax = spec.thresholds[spec.thresholds.length - 1];
    function X(v) { return x0 + ml + (v / xMax) * iw; }
    function Y(p) { return y0 + mb + (p / 100) * ih; }
    var g, i;
    for (g = 0; g <= 100; g += 25) {
      page.drawLine({ start: { x: x0 + ml, y: Y(g) }, end: { x: x0 + ml + iw, y: Y(g) },
        thickness: 0.5, color: rgb(P, g === 0 ? COL.baseline : COL.grid) });
      page.drawText(g + "%", { x: x0 + ml - 4 - fonts.reg.widthOfTextAtSize(g + "%", 6.5), y: Y(g) - 2.2,
        size: 6.5, font: fonts.reg, color: rgb(P, COL.muted) });
    }
    for (g = 2; g <= xMax; g += 2) {
      page.drawLine({ start: { x: X(g), y: Y(0) }, end: { x: X(g), y: Y(100) },
        thickness: 0.5, color: rgb(P, COL.grid) });
    }
    for (g = 0; g <= xMax; g += 2) {
      page.drawText(String(g), { x: X(g) - fonts.reg.widthOfTextAtSize(String(g), 6.5) / 2, y: y0 + mb - 10,
        size: 6.5, font: fonts.reg, color: rgb(P, COL.muted) });
    }
    page.drawText("Significant wave height Hs (m)", {
      x: x0 + ml + iw / 2 - fonts.reg.widthOfTextAtSize("Significant wave height Hs (m)", 7) / 2,
      y: y0 + 2, size: 7, font: fonts.reg, color: rgb(P, COL.ink2) });

    if (spec.limit && spec.limit <= xMax) {
      page.drawLine({ start: { x: X(spec.limit), y: Y(0) }, end: { x: X(spec.limit), y: Y(100) },
        thickness: 0.7, color: rgb(P, COL.ink2), dashArray: [3, 2] });
      page.drawText("limit " + spec.limit + " m", { x: X(spec.limit) + 3, y: Y(100) - 7,
        size: 6.5, font: fonts.reg, color: rgb(P, COL.ink2) });
    }

    var pts = window.TMCharts.curvePoints(spec.thresholds, spec.p);
    for (i = 1; i < pts.length; i++) {
      page.drawLine({
        start: { x: X(pts[i - 1][0]), y: Y(pts[i - 1][1]) },
        end: { x: X(pts[i][0]), y: Y(pts[i][1]) },
        thickness: 1.4, color: rgb(P, COL.series)
      });
    }
    for (i = 1; i < pts.length; i++) {
      page.drawCircle({ x: X(pts[i][0]), y: Y(pts[i][1]), size: 1.9, color: rgb(P, COL.series),
        borderColor: rgb(P, [0.988, 0.988, 0.984]), borderWidth: 0.8 });
    }
  }

  /* ---- vector monthly bars ---- */
  function drawBarsPdf(P, page, fonts, x0, y0, w, h, spec) {
    var ml = 28, mr = 4, mt = 12, mb = 26;
    var iw = w - ml - mr, ih = h - mt - mb;
    var vmax = 0, i;
    for (i = 0; i < 12; i++) if (spec.values[i] !== null && spec.values[i] > vmax) vmax = spec.values[i];
    /* spec.unit defaults to "%" because most of these charts are percentages,
       but weather-window spell counts and cyclone storm-days are not, and
       labelling a count as a percentage is just wrong. When a unit is given
       the scale is chosen from the data instead of the percentage ladder. */
    var unit = spec.unit === undefined ? "%" : spec.unit;
    var caps = unit === "%" ? [4, 8, 12, 20, 40, 60, 80, 100]
                            : [1, 2, 4, 8, 12, 16, 20, 40, 60, 80, 100];
    if (spec.max) caps = [2, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128];
    var niceMax = caps[caps.length - 1];
    var target = spec.max ? Math.max(spec.max, vmax) : vmax * 1.06;
    for (i = 0; i < caps.length; i++) { if (target <= caps[i]) { niceMax = caps[i]; break; } }
    function Y(p) { return y0 + mb + (p / niceMax) * ih; }
    var g, lbl;
    for (g = 0; g <= 4; g++) {
      var gv = niceMax * g / 4;
      page.drawLine({ start: { x: x0 + ml, y: Y(gv) }, end: { x: x0 + ml + iw, y: Y(gv) },
        thickness: 0.5, color: rgb(P, g === 0 ? COL.baseline : COL.grid) });
      lbl = (gv % 1 ? (gv * 10 % 1 ? gv.toFixed(2) : gv.toFixed(1)) : String(Math.round(gv))) + unit;
      page.drawText(lbl, { x: x0 + ml - 4 - fonts.reg.widthOfTextAtSize(lbl, 6.5), y: Y(gv) - 2.2,
        size: 6.5, font: fonts.reg, color: rgb(P, COL.muted) });
    }
    var slot = iw / 12, barW = Math.min(11, slot * 0.62);
    for (i = 0; i < 12; i++) {
      var cx = x0 + ml + slot * (i + 0.5);
      var v = spec.values[i];
      if (v !== null) {
        page.drawRectangle({ x: cx - barW / 2, y: Y(0), width: barW, height: Math.max(0.4, (v / niceMax) * ih),
          color: rgb(P, spec.selected[i] ? COL.series : COL.dim) });
        if (spec.labels) {
          var vl = v >= 10 ? String(Math.round(v)) : (Math.round(v * 10) / 10).toString();
          page.drawText(vl, { x: cx - fonts.reg.widthOfTextAtSize(vl, 6.5) / 2,
            y: Y(0) + (v / niceMax) * ih + 2.5, size: 6.5, font: fonts.reg, color: rgb(P, COL.ink2) });
        }
      }
      var mchar = spec.monthNames[i][0];
      page.drawText(mchar, { x: cx - fonts.reg.widthOfTextAtSize(mchar, 6.5) / 2, y: y0 + mb - 10,
        size: 6.5, font: fonts.reg, color: rgb(P, spec.selected[i] ? COL.ink2 : COL.muted) });
    }
    page.drawText("Calendar month", {
      x: x0 + ml + iw / 2 - fonts.reg.widthOfTextAtSize("Calendar month", 7) / 2,
      y: y0 + 2, size: 7, font: fonts.reg, color: rgb(P, COL.ink2) });
  }

  function monthListLabel(state) {
    if (state.months.length === 12) return "All year (Jan to Dec)";
    return state.months.map(function (m) { return state.monthNames[m]; }).join(", ");
  }

  function loadLogo(doc, src) {
    /* Optional: a missing or unreadable file leaves the header on the text
       wordmark it used before, rather than failing the whole PDF. */
    if (!src) return Promise.resolve(null);
    return fetch(src).then(function (r) {
      if (!r.ok) throw new Error("logo HTTP " + r.status);
      return r.arrayBuffer();
    }).then(function (buf) {
      return doc.embedPng(buf);
    }).catch(function () { return null; });
  }


  /* ---------- helpers for the continuation pages ----------------------- */

  /* Every page after the first gets the same slim header and a page number,
     so a printed report still reads in order if the staple comes out. The
     footer rule and page count are stamped at the end, once the total is
     known. */
  /* Links back to thrustm.com carry UTM tags so Wix analytics can tell
     which part of the tool sent the visit (Ben, 23 Oct 26). A PDF opened
     from disk sends no referrer, so the tag is the only way PDF visits show. */
  function tmUtm(base, content, medium) {
    if (/^https?:\/\/[^\/]+$/.test(base)) base += "/";
    return base + (base.indexOf("?") < 0 ? "?" : "&") + "utm_source=seastate&utm_medium=" +
      (medium || "referral") + "&utm_campaign=sea_state_explorer&utm_content=" + content;
  }

  /* clickable area on a PDF page (pdf-lib has no high-level link call) */
  function addLink(P, doc, page, x, y, w, h, url) {
    var ctx = doc.context;
    var a = ctx.obj({ Type: "Annot", Subtype: "Link", Rect: [x, y, x + w, y + h], Border: [0, 0, 0],
      A: { Type: "Action", S: "URI", URI: P.PDFString.of(url) } });
    page.node.addAnnot(ctx.register(a));
  }

  function addPage(doc, P, fonts, logo, title, sub) {
    var page = doc.addPage([PAGE_W, PAGE_H]);
    if (logo) {
      var h = 15;
      page.drawImage(logo, { x: M, y: PAGE_H - M - 16, width: logo.width * (h / logo.height), height: h });
    }
    var tw = fonts.bold.widthOfTextAtSize(title, 11);
    page.drawText(title, { x: PAGE_W - M - tw, y: PAGE_H - M - 8, size: 11, font: fonts.bold, color: rgb(P, COL.ink) });
    if (sub) {
      var sw = fonts.reg.widthOfTextAtSize(sub, 8);
      page.drawText(sub, { x: PAGE_W - M - sw, y: PAGE_H - M - 19, size: 8, font: fonts.reg, color: rgb(P, COL.muted) });
    }
    page.drawLine({ start: { x: M, y: PAGE_H - M - 26 }, end: { x: PAGE_W - M, y: PAGE_H - M - 26 },
                    thickness: 0.8, color: rgb(P, COL.navy) });
    return page;
  }

  /* Current and tide as tables, matching the web panel. Numbers are right
     aligned in fixed columns; a speed cell prints m/s with knots after it,
     a text cell runs left from the first value column. */
  function curSpeed(v) {
    if (v === null || v === undefined) return "n/a";
    if (typeof v === "string") return v;
    return window.TMData.fmtSpeed(v, "cur");
  }

  function drawCurTable(P, page, fonts, y, tb) {
    var n = tb.cols.length - 1, labW = n > 2 ? 110 : 170, colW = n > 2 ? 85 : 120;
    var right = [], c, r, s, w;
    for (c = 0; c < n; c++) right.push(M + labW + colW * (c + 1));
    var x1 = right[n - 1];
    page.drawText(tb.caption, { x: M, y: y, size: 7.8, font: fonts.bold, color: rgb(P, COL.ink) });
    y -= 11;
    for (c = 0; c < n; c++) {
      s = tb.cols[c + 1];
      w = fonts.bold.widthOfTextAtSize(s, 7);
      page.drawText(s, { x: right[c] - w, y: y, size: 7, font: fonts.bold, color: rgb(P, COL.muted) });
    }
    if (tb.cols[0]) page.drawText(tb.cols[0], { x: M, y: y, size: 7, font: fonts.bold, color: rgb(P, COL.muted) });
    y -= 4;
    page.drawLine({ start: { x: M, y: y }, end: { x: x1, y: y }, thickness: 0.5, color: rgb(P, COL.grid) });
    y -= 9;
    for (r = 0; r < tb.rows.length; r++) {
      var row = tb.rows[r];
      page.drawText(String(row[0]), { x: M, y: y, size: 7.8, font: fonts.reg, color: rgb(P, COL.ink) });
      for (c = 1; c < row.length; c++) {
        if (typeof row[c] === "string" && row[c] !== "" && row[c + 1] === "") {
          page.drawText(row[c], { x: M + labW + 12, y: y, size: 7.8, font: fonts.reg, color: rgb(P, COL.ink2) });
          c++;
          continue;
        }
        s = curSpeed(row[c]);
        if (s === "") continue;
        w = fonts.reg.widthOfTextAtSize(s, 7.8);
        page.drawText(s, { x: right[c - 1] - w, y: y, size: 7.8, font: fonts.reg, color: rgb(P, COL.ink) });
      }
      y -= 4;
      page.drawLine({ start: { x: M, y: y }, end: { x: x1, y: y }, thickness: 0.3, color: rgb(P, COL.grid) });
      y -= 9;
    }
    return y - 6;
  }

  function drawCurFacts(P, page, fonts, y, facts) {
    var i, lw = 0;
    for (i = 0; i < facts.length; i++) lw = Math.max(lw, fonts.bold.widthOfTextAtSize(facts[i][0], 7.8));
    for (i = 0; i < facts.length; i++) {
      page.drawText(facts[i][0], { x: M, y: y, size: 7.8, font: fonts.bold, color: rgb(P, COL.ink) });
      y = drawWrapped(page, fonts.reg, facts[i][1], M + lw + 12, y, 7.8, PAGE_W - 2 * M - lw - 12, 10, rgb(P, COL.ink)) - 2;
    }
    return y - 8;
  }

  function sectionHead(P, page, fonts, x, y, text) {
    page.drawText(text.toUpperCase(), { x: x, y: y, size: 7.5, font: fonts.bold, color: rgb(P, COL.muted) });
    return y - 13;
  }

  /* A compass rose. The sector count comes from the data (12 sectors of 30
     degrees today), each petal drawn as a hatched triangle because pdf-lib
     has no arc primitive and a wedge is indistinguishable from one at this
     size. Null sectors are skipped rather than drawn as zero. */
  function drawRosePdf(P, page, fonts, cx, cy, r, rose) {
    var i, k, maxv = 0;
    for (i = 0; i < rose.length; i++) if (rose[i] > maxv) maxv = rose[i];
    if (maxv <= 0) return;
    /* two reference rings so the petals can be read as percentages */
    for (k = 1; k <= 2; k++) {
      var rr = r * k / 2, seg = [], a;
      for (a = 0; a <= 360; a += 12) {
        seg.push({ x: cx + rr * Math.sin(a * Math.PI / 180), y: cy + rr * Math.cos(a * Math.PI / 180) });
      }
      for (i = 1; i < seg.length; i++) {
        page.drawLine({ start: seg[i - 1], end: seg[i], thickness: 0.3, color: rgb(P, COL.baseline) });
      }
    }
    var n = rose.length, half = Math.PI / n;
    for (i = 0; i < n; i++) {
      if (!rose[i]) continue;
      /* sector i holds directions [360i/n, 360(i+1)/n): centre the petal on
         the sector centre so it matches the on-screen SVG rose (was drawn on
         the sector START, 15 deg anticlockwise of the data) */
      var ang = ((i + 0.5) / n) * 2 * Math.PI;  /* 0 = north, clockwise */
      var len = r * (rose[i] / maxv);
      var p0 = { x: cx, y: cy };
      var p1 = { x: cx + len * Math.sin(ang - half), y: cy + len * Math.cos(ang - half) };
      var p2 = { x: cx + len * Math.sin(ang + half), y: cy + len * Math.cos(ang + half) };
      page.drawLine({ start: p0, end: p1, thickness: 0.6, color: rgb(P, COL.series) });
      page.drawLine({ start: p1, end: p2, thickness: 0.6, color: rgb(P, COL.series) });
      page.drawLine({ start: p2, end: p0, thickness: 0.6, color: rgb(P, COL.series) });
      /* fill by hatching: no polygon primitive, and a hollow petal reads as
         an outline drawing rather than a chart */
      var t;
      for (t = 0.08; t < 1; t += 0.08) {
        page.drawLine({
          start: { x: p0.x + (p1.x - p0.x) * t, y: p0.y + (p1.y - p0.y) * t },
          end: { x: p0.x + (p2.x - p0.x) * t, y: p0.y + (p2.y - p0.y) * t },
          thickness: 0.7, color: rgb(P, COL.series)
        });
      }
    }
    var lbl = [["N", 0, r + 7], ["E", r + 6, 0], ["S", 0, -(r + 9)], ["W", -(r + 8), 0]];
    for (i = 0; i < lbl.length; i++) {
      page.drawText(lbl[i][0], { x: cx + lbl[i][1] - 2, y: cy + lbl[i][2] - 2, size: 6.5,
        font: fonts.reg, color: rgb(P, COL.muted) });
    }
    page.drawText(Math.round(maxv) + "%", { x: cx + 2, y: cy + r - 6, size: 5.5,
      font: fonts.reg, color: rgb(P, COL.muted) });
  }

  /* The Hs x Tp scatter, drawn as the table it is. Values in parts per
     thousand, zeros as dots, heat behind occupied cells. Returns the y it
     finished at. */
  function drawScatterPdf(P, page, fonts, x0, yTop, w, sc) {
    var hsNb = sc.hs.nb, tpNb = sc.tp.nb, r, c;
    var pml = [], vmax = 0;
    for (r = 0; r < hsNb; r++) {
      pml.push([]);
      for (c = 0; c < tpNb; c++) {
        var v = 1000 * sc.grid[r][c] / sc.total;
        pml[r].push(v);
        if (v > vmax) vmax = v;
      }
    }
    var labW = 46, totW = 24, colW = (w - labW - totW) / tpNb;
    var rowH = 10.6, y = yTop;

    function cellTxt(v, count) {
      if (count === 0) return "\u00b7";
      return v >= 1 ? String(Math.round(v)) : "<1";
    }
    function put(txt, cx, cw, bold, col) {
      var f = bold ? fonts.bold : fonts.reg;
      page.drawText(txt, { x: cx + cw - 3 - f.widthOfTextAtSize(txt, 6.3),
        y: y - 8, size: 6.3, font: f, color: rgb(P, col) });
    }

    /* header row */
    put("Hs \\ Tp", x0, labW, true, COL.ink2);
    for (c = 0; c < tpNb; c++) {
      put(c === tpNb - 1 ? (sc.tp.t0 + c) + "+" : String(sc.tp.t0 + c), x0 + labW + c * colW, colW, true, COL.ink2);
    }
    put("all", x0 + labW + tpNb * colW, totW, true, COL.ink2);
    y -= rowH;
    page.drawLine({ start: { x: x0, y: y - 1 }, end: { x: x0 + w, y: y - 1 },
      thickness: 0.5, color: rgb(P, COL.baseline) });

    for (r = sc.top; r >= 0; r--) {
      var rowSum = 0;
      for (c = 0; c < tpNb; c++) {
        var vv = pml[r][c];
        rowSum += vv;
        if (sc.grid[r][c] > 0) {
          page.drawRectangle({ x: x0 + labW + c * colW, y: y - rowH + 1.5,
            width: colW, height: rowH - 0.5,
            color: rgb(P, [0.22, 0.53, 0.9]),
            opacity: Math.min(0.5, Math.pow(vv / vmax, 0.5) * 0.5) });
        }
        put(cellTxt(vv, sc.grid[r][c]), x0 + labW + c * colW, colW, false,
            sc.grid[r][c] ? COL.ink : COL.dim);
      }
      var lab = r === hsNb - 1
        ? (sc.hs.h0 + r * sc.hs.step).toFixed(1) + "+"
        : (sc.hs.h0 + r * sc.hs.step).toFixed(1) + "-" + (sc.hs.h0 + (r + 1) * sc.hs.step).toFixed(1);
      put(lab, x0, labW, true, COL.ink2);
      put(rowSum >= 1 ? String(Math.round(rowSum)) : "<1", x0 + labW + tpNb * colW, totW, true, COL.ink2);
      y -= rowH;
    }
    page.drawLine({ start: { x: x0, y: y - 1 }, end: { x: x0 + w, y: y - 1 },
      thickness: 0.5, color: rgb(P, COL.baseline) });
    put("all", x0, labW, true, COL.ink2);
    for (c = 0; c < tpNb; c++) {
      var cs = 0;
      for (r = 0; r < hsNb; r++) cs += pml[r][c];
      put(cs >= 1 ? String(Math.round(cs)) : (cs > 0 ? "<1" : "\u00b7"),
          x0 + labW + c * colW, colW, true, COL.ink2);
    }
    put("1000", x0 + labW + tpNb * colW, totW, true, COL.ink2);
    y -= rowH;
    page.drawText("wave height (m) down, peak period (s) across, parts per thousand of the time; " +
      "a longer record pooled over 1 degree, so shares can differ a little from page 1",
      { x: x0, y: y - 7, size: 6, font: fonts.reg, color: rgb(P, COL.muted) });
    return y - 14;
  }

  /* Peak-period distribution: one bar per band. */
  function drawHistPdf(P, page, fonts, x0, y0, w, h, spec) {
    var v = spec.values, i, maxv = 0;
    for (i = 0; i < v.length; i++) if (v[i] > maxv) maxv = v[i];
    if (maxv <= 0) maxv = 1;
    /* Round the top up to something readable, then label it: bars without a
       scale show shape but no magnitude. */
    /* halve cleanly so the mid gridline is not a rounded oddity like 13% */
    var caps = [2, 4, 10, 20, 30, 40, 50, 60, 80, 100], nice = 100, ci;
    for (ci = 0; ci < caps.length; ci++) { if (maxv * 1.06 <= caps[ci]) { nice = caps[ci]; break; } }
    var ml2 = 22, iw2 = w - ml2, ih2 = h - 12, g2;
    for (g2 = 0; g2 <= 2; g2++) {
      var gv2 = nice * g2 / 2, gy = y0 + (gv2 / nice) * ih2;
      page.drawLine({ start: { x: x0 + ml2, y: gy }, end: { x: x0 + w, y: gy },
        thickness: 0.5, color: rgb(P, g2 === 0 ? COL.baseline : COL.grid) });
      var gl = String(Math.round(gv2)) + "%";
      page.drawText(gl, { x: x0 + ml2 - 3 - fonts.reg.widthOfTextAtSize(gl, 6), y: gy - 2,
        size: 6, font: fonts.reg, color: rgb(P, COL.muted) });
    }
    maxv = nice;
    x0 = x0 + ml2;
    w = iw2;
    h = ih2 + 12;
    var bw = w / v.length;
    for (i = 0; i < v.length; i++) {
      var bh = (v[i] / maxv) * (h - 12);
      if (bh > 0) {
        page.drawRectangle({ x: x0 + i * bw + bw * 0.15, y: y0, width: bw * 0.7, height: bh,
          color: rgb(P, COL.series) });
      }
      if (i % 2 === 0) {
        /* on the band's left EDGE: "2" under the start of the 2-3 s bar,
           not its middle, which read as the bar's own value */
        var lb = String(spec.t0 + i * spec.step);
        page.drawText(lb, { x: x0 + i * bw - fonts.reg.widthOfTextAtSize(lb, 6) / 2,
          y: y0 - 8, size: 6, font: fonts.reg, color: rgb(P, COL.muted) });
      }
    }
    page.drawText("peak period (s)", { x: x0 + w / 2 - 18, y: y0 - 17, size: 6,
      font: fonts.reg, color: rgb(P, COL.muted) });
  }

  function generate(state) {
    return ensurePdfLib(state.cfg.pdfLibSrc).then(function (P) {
      return P.PDFDocument.create().then(function (doc) {
        return Promise.all([
          doc.embedFont(P.StandardFonts.Helvetica),
          doc.embedFont(P.StandardFonts.HelveticaBold),
          loadLogo(doc, state.cfg.logoSrc)
        ]).then(function (fs) {
          var fonts = { reg: fs[0], bold: fs[1] };
          var logo = fs[2];
          var page = doc.addPage([PAGE_W, PAGE_H]);
          var y;

          /* watermark under everything in demo mode */
          if (state.isDemo) {
            page.drawText("DEMONSTRATION DATA", {
              x: 70, y: 200, size: 44, font: fonts.bold,
              color: rgb(P, COL.wm), rotate: P.degrees(40)
            });
          }

          /* header */
          if (logo) {
            var lgH = 22;
            page.drawImage(logo, {
              x: M, y: PAGE_H - M - 26,
              width: logo.width * (lgH / logo.height), height: lgH
            });
          } else {
            page.drawText(state.cfg.companyName.toUpperCase(), { x: M, y: PAGE_H - M - 12, size: 15, font: fonts.bold, color: rgb(P, COL.navy) });
          }
          var t1 = "Sea State Exceedance Summary";
          page.drawText(t1, { x: PAGE_W - M - fonts.bold.widthOfTextAtSize(t1, 11), y: PAGE_H - M - 8, size: 11, font: fonts.bold, color: rgb(P, COL.ink) });
          var dt = new Date();
          var t2 = "Generated " + dt.toISOString().slice(0, 10);
          page.drawText(t2, { x: PAGE_W - M - fonts.reg.widthOfTextAtSize(t2, 8.5), y: PAGE_H - M - 21, size: 8.5, font: fonts.reg, color: rgb(P, COL.muted) });
          page.drawLine({ start: { x: M, y: PAGE_H - M - 30 }, end: { x: PAGE_W - M, y: PAGE_H - M - 30 }, thickness: 0.8, color: rgb(P, COL.navy) });

          /* location block, left column */
          y = PAGE_H - M - 48;
          function field(label, value) {
            page.drawText(label.toUpperCase(), { x: M, y: y, size: 7, font: fonts.bold, color: rgb(P, COL.muted) });
            y -= 12;
            y = drawWrapped(page, fonts.reg, value, M, y, 10, 280, 12, rgb(P, COL.ink)) - 5;
          }
          field("Selected location", state.latLonLabel);
          field("Nearest data point", state.cellLabel);
          if (state.meanHs !== null && state.meanHs !== undefined) {
            field("Mean significant wave height", state.meanHs.toFixed(1) + " m");
          }
          if (state.depthLabel) field("Water depth at data point", state.depthLabel);
          if (state.nearestLabel) field("Nearest mapped asset", state.nearestLabel);
          if (state.prevailingLabel) field("Prevailing conditions", state.prevailingLabel);
          field("Months", monthListLabel(state));
          field("Data basis", state.basisLabel);

          /* map snapshot, right */
          var mapY = PAGE_H - M - 48;
          var mapW = 210, mapH = 130, mapX = PAGE_W - M - mapW;
          var embedMap = state.mapPng
            ? doc.embedPng(state.mapPng.split(",")[1]).catch(function () { return null; })
            : Promise.resolve(null);

          return embedMap.then(function (img) {
            if (img) {
              page.drawImage(img, { x: mapX, y: mapY - mapH, width: mapW, height: mapH });
              page.drawRectangle({ x: mapX, y: mapY - mapH, width: mapW, height: mapH,
                borderColor: rgb(P, COL.baseline), borderWidth: 0.8 });
            }
            y = Math.min(y, mapY - mapH) - 16;

            /* headline */
            var big = state.headlineBig, sub = state.headlineSub;
            page.drawText(big, { x: M, y: y - 20, size: 27, font: fonts.bold, color: rgb(P, COL.ink) });
            var bigW = fonts.bold.widthOfTextAtSize(big, 27);
            drawWrapped(page, fonts.reg, sub, M + bigW + 12, y - 8, 10, PAGE_W - 2 * M - bigW - 12, 12, rgb(P, COL.ink2));
            y -= 40;

            /* charts */
            var chartH = 165;
            page.drawText("Chance of exceeding a given wave height", { x: M, y: y - 10, size: 8.5, font: fonts.bold, color: rgb(P, COL.ink2) });
            page.drawText("Time above " + state.limit + " m, by month", { x: 360, y: y - 10, size: 8.5, font: fonts.bold, color: rgb(P, COL.ink2) });
            drawCurvePdf(P, page, fonts, M, y - 16 - chartH, 300, chartH,
              { thresholds: state.thresholds, p: state.combined.p, limit: state.limit });
            drawBarsPdf(P, page, fonts, 360, y - 16 - chartH, PAGE_W - M - 360, chartH,
              { values: state.monthlyAtLimit, selected: state.selectedFlags, monthNames: state.monthNames });
            y = y - 16 - chartH - 16;

            /* table, left + notes, right */
            var tx = M, tw = 300;
            var col2 = tx + 150, col3 = tx + 230;
            page.drawText("Hs threshold", { x: tx, y: y - 8, size: 8, font: fonts.bold, color: rgb(P, COL.ink2) });
            page.drawText("% of time above", { x: col2 - fonts.bold.widthOfTextAtSize("% of time above", 8), y: y - 8, size: 8, font: fonts.bold, color: rgb(P, COL.ink2) });
            page.drawText("approx days/month", { x: col3 + 70 - fonts.bold.widthOfTextAtSize("approx days/month", 8), y: y - 8, size: 8, font: fonts.bold, color: rgb(P, COL.ink2) });
            page.drawLine({ start: { x: tx, y: y - 12 }, end: { x: tx + tw, y: y - 12 }, thickness: 0.6, color: rgb(P, COL.baseline) });
            var ry = y - 22, i, pv, txt1, txt2, txt3;
            for (i = 0; i < state.thresholds.length; i++) {
              pv = state.combined.p[i];
              txt1 = window.TMData.fmtH(state.thresholds[i]) + " m";
              txt2 = pv === null ? "no data" : window.TMData.fmtPct(pv).replace("<", "under ");
              txt3 = window.TMData.fmtDays(pv);
              page.drawText(txt1, { x: tx, y: ry, size: 8, font: fonts.reg, color: rgb(P, COL.ink) });
              page.drawText(txt2, { x: col2 - fonts.reg.widthOfTextAtSize(txt2, 8), y: ry, size: 8, font: fonts.reg, color: rgb(P, COL.ink) });
              page.drawText(txt3, { x: col3 + 70 - fonts.reg.widthOfTextAtSize(txt3, 8), y: ry, size: 8, font: fonts.reg, color: rgb(P, COL.ink) });
              ry -= 11.2;
            }

            /* notes column */
            var nx = 360, nw = PAGE_W - M - nx;
            page.drawText("READ THIS FIRST", { x: nx, y: y - 8, size: 7, font: fonts.bold, color: rgb(P, COL.muted) });
            var noteY = y - 20;
            noteY = drawWrapped(page, fonts.reg,
              "Long term climatological statistics, not a forecast. Likely to underestimate " +
              "extremes, especially close to coastlines, in sheltered or shallow water and in " +
              "tropical cyclone conditions. Free to use, not warranted by Thrust Maritime: use it " +
              "at your own risk." +
              (state.assetsShown || state.depthLabel
                ? " Depth bands and asset positions are indicative, never for navigation."
                : ""),
              nx, noteY, 7.5, nw, 9.5, rgb(P, COL.ink2)) - 6;
            var ctaTop = noteY + 7.5;
            noteY = drawWrapped(page, fonts.bold,
              "Specialist lifting solutions for subsea operations: " + state.cfg.website.replace(/^https?:\/\//, ""),
              nx, noteY, 7.5, nw, 9.5, rgb(P, COL.navy)) - 4;
            addLink(P, doc, page, nx, noteY + 11.5, nw, ctaTop - (noteY + 11.5),
              tmUtm(state.cfg.website, "pdf_summary", "pdf"));
            if (state.cfg.linkedin) {
              page.drawText("Follow us on LinkedIn",
                { x: nx, y: noteY, size: 7.5, font: fonts.bold, color: rgb(P, COL.navy) });
              addLink(P, doc, page, nx, noteY - 2, fonts.bold.widthOfTextAtSize("Follow us on LinkedIn", 7.5), 10,
                state.cfg.linkedin);
              noteY -= 13;
            }
            if (state.shareUrl) {
              /* the URL is one unbroken token, so wrap it by measured width */
              page.drawText("Interactive version of this page:",
                { x: nx, y: noteY, size: 6.8, font: fonts.reg, color: rgb(P, COL.muted) });
              noteY -= 8.8;
              var rest = String(state.shareUrl);
              while (rest.length) {
                var take = rest.length;
                while (take > 1 && fonts.reg.widthOfTextAtSize(rest.slice(0, take), 6.8) > nw) take--;
                if (take < rest.length) {
                  var brk = Math.max(rest.lastIndexOf("&", take - 1), rest.lastIndexOf(",", take - 1));
                  if (brk > take * 0.5) take = brk + 1;
                }
                page.drawText(rest.slice(0, take),
                  { x: nx, y: noteY, size: 6.8, font: fonts.reg, color: rgb(P, COL.muted) });
                noteY -= 8.8;
                rest = rest.slice(take);
              }
              noteY -= 4;
            }

            /* holistic site snapshot: extremes, wind, weather windows,
               current and tide. Optional lines, clipped above the footer. */
            var snap = [];
            if (state.extremesLabel) snap.push(state.extremesLabel);
            if (state.windLabel) snap.push(state.windLabel);
            if (state.tpModeLabel) snap.push(state.tpModeLabel);
            if (state.windowsLabel) snap.push(state.windowsLabel);
            if (state.daylightLabel) snap.push(state.daylightLabel);
            if (state.diurnalLabel) snap.push("Daily cycle " + state.diurnalLabel.charAt(0).toLowerCase() + state.diurnalLabel.slice(1));
            if (state.cycLabel) snap.push(state.cycLabel);
            if (state.ensoLabel) snap.push("El Nino vs La Nina: " + state.ensoLabel);
            if (state.curTables && state.curTables.head) snap.push(state.curTables.head);
            if (state.curProfile && state.curProfile.rows.length) {
              var cr0 = state.curProfile.rows[0];
              snap.push("Combined current at the " + cr0[0].toLowerCase() + ": " + cr0[4] + " " + window.TMData.spdLabel() + " (tidal, wind-driven and background added).");
            }
            /* an item is drawn only when it ends clear of the footer rule,
               and the heading only when at least one item follows it: the
               heading printed alone, or an item ran through the footer
               (launch review, 23 Oct 26). Every line is on page 2 to 4 too. */
            var snapFloor = 86;
            if (snap.length && noteY - 17 - wrapText(fonts.reg, snap[0], 7.5, nw).length * 9.5 >= snapFloor) {
              noteY -= 6;
              page.drawText("SITE SNAPSHOT", { x: nx, y: noteY, size: 7, font: fonts.bold, color: rgb(P, COL.muted) });
              noteY -= 11;
              var si;
              for (si = 0; si < snap.length; si++) {
                if (noteY - wrapText(fonts.reg, snap[si], 7.5, nw).length * 9.5 < snapFloor) continue;
                noteY = drawWrapped(page, fonts.reg, snap[si], nx, noteY, 7.5, nw, 9.5, rgb(P, COL.ink2)) - 4;
              }
            }

            /* footer */
            var fy = 78;
            page.drawLine({ start: { x: M, y: fy }, end: { x: PAGE_W - M, y: fy }, thickness: 0.5, color: rgb(P, COL.baseline) });
            var disc = state.disclaimer + " " + state.meta.attribution;
            var endY = drawWrapped(page, fonts.reg, disc, M, fy - 11, 6.6, PAGE_W - 2 * M, 8.2, rgb(P, COL.muted));
            var coLine = state.cfg.companyName + " | " + state.cfg.website.replace(/^https?:\/\//, "");
            page.drawText(coLine, { x: M, y: endY - 4, size: 7.5, font: fonts.bold, color: rgb(P, COL.navy) });
            addLink(P, doc, page, M, endY - 6, fonts.bold.widthOfTextAtSize(coLine, 7.5), 10,
              tmUtm(state.cfg.website, "pdf_footer", "pdf"));
            /* page 1's disclaimer runs four lines and the page number sat on
               top of it: it goes on the company line instead */
            var p1NumY = endY - 4;

            /* ---------- page 2: month by month ---------- */
            var hdrSub = state.latLonLabel + "  " + monthListLabel(state);
            var p2 = addPage(doc, P, fonts, logo, "Month by month", hdrSub);
            var y2 = PAGE_H - M - 44;

            y2 = sectionHead(P, p2, fonts, M, y2, "Time above " + state.limit + " m, by month");
            drawBarsPdf(P, p2, fonts, M, y2 - 150, PAGE_W - 2 * M, 150,
              { values: state.monthlyAtLimit, selected: state.selectedFlags, monthNames: state.monthNames });
            y2 = y2 - 150 - 26;

            /* The matrix is the part a one page summary could never carry:
               every month against every threshold, which is what someone
               planning a campaign window actually reads. */
            y2 = sectionHead(P, p2, fonts, M, y2, "Percentage of time above each wave height, by month");
            /* every threshold page 1 shows (it stopped at 4.5 m, so a 5 or
               6 m limit had no column here) */
            var thr = state.thresholds, nT = Math.min(thr.length, 11);
            var limTi = thr.indexOf(state.limit);
            var cw = (PAGE_W - 2 * M - 46) / nT;
            var hx = M + 46, ti, mi;
            for (ti = 0; ti < nT; ti++) {
              var th = window.TMData.fmtH(thr[ti]);
              p2.drawText(th, { x: hx + ti * cw + cw / 2 - fonts.bold.widthOfTextAtSize(th, 7) / 2,
                y: y2, size: 7, font: fonts.bold, color: rgb(P, ti === limTi ? COL.navy : COL.ink2) });
            }
            /* The unit goes in the empty left cell of the header row, on the
               same baseline as the threshold numbers it belongs to. It was
               at y2 + 12, which is one point off the section heading's own
               baseline, so the two printed on top of each other. */
            p2.drawText("Hs (m)", { x: M, y: y2, size: 6.5,
              font: fonts.bold, color: rgb(P, COL.muted) });
            y2 -= 5;
            p2.drawLine({ start: { x: M, y: y2 }, end: { x: PAGE_W - M, y: y2 }, thickness: 0.6, color: rgb(P, COL.baseline) });
            y2 -= 11;
            for (mi = 0; mi < 12; mi++) {
              var on = state.selectedFlags[mi];
              var mcol = on ? COL.ink : COL.muted;
              p2.drawText(state.monthNames[mi], { x: M, y: y2, size: 7.5,
                font: on ? fonts.bold : fonts.reg, color: rgb(P, mcol) });
              for (ti = 0; ti < nT; ti++) {
                var pv2 = (state.monthN[mi] > 0 && state.monthExc[mi]) ? state.monthExc[mi][ti] : null;
                var cell = pv2 === null || pv2 === undefined
                  ? "-" : window.TMData.fmtPct(pv2).replace("<", "under ");
                p2.drawText(cell, { x: hx + ti * cw + cw / 2 - fonts.reg.widthOfTextAtSize(cell, 7) / 2,
                  y: y2, size: 7, font: fonts.reg, color: rgb(P, mcol) });
              }
              y2 -= 11.5;
            }
            y2 -= 6;
            drawWrapped(p2, fonts.reg,
              "Months in bold are the ones selected for the headline figure on page 1. " +
              "All twelve months are shown so you can check a different working window from the same table.",
              M, y2, 7, PAGE_W - 2 * M, 9, rgb(P, COL.muted));
            y2 -= 24;

            if (state.windows) {
              y2 = sectionHead(P, p2, fonts, M, y2, "Weather windows by month: separate " +
                state.windows.dur + " h periods with Hs below " + state.windows.thr + " m");
              drawBarsPdf(P, p2, fonts, M, y2 - 130, PAGE_W - 2 * M, 130,
                { values: state.windows.values, selected: state.selectedFlags,
                  monthNames: state.monthNames, unit: "", max: state.windows.max, labels: true });
              y2 = y2 - 130 - 14;
              if (state.windowsLabel) {
                drawWrapped(p2, fonts.reg, state.windowsLabel, M, y2, 7.5, PAGE_W - 2 * M, 9.5, rgb(P, COL.ink2));
              }
            }

            /* ---------- page 3: wind and sea state ---------- */
            var p3 = addPage(doc, P, fonts, logo, "Wind and sea state", hdrSub);
            var y3 = PAGE_H - M - 44;
            var colW = (PAGE_W - 2 * M - 20) / 2;

            if (state.rose || state.vrose) {
              y3 = sectionHead(P, p3, fonts, M, y3, "Direction");
              var roseR = 62, roseY = y3 - roseR - 24;
              var both = !!(state.rose && state.vrose);
              function placeRose(cx, title, data) {
                var tw2 = fonts.bold.widthOfTextAtSize(title, 8);
                p3.drawText(title, { x: cx - tw2 / 2, y: y3 - 2, size: 8,
                  font: fonts.bold, color: rgb(P, COL.ink2) });
                drawRosePdf(P, p3, fonts, cx, roseY, roseR, data);
              }
              if (both) {
                placeRose(M + colW / 2, "Where waves come from", state.rose);
                placeRose(M + colW + 20 + colW / 2, "Where wind comes from", state.vrose);
              } else if (state.rose) {
                placeRose(PAGE_W / 2, "Where waves come from", state.rose);
              } else {
                placeRose(PAGE_W / 2, "Where wind comes from", state.vrose);
              }
              y3 = roseY - roseR - 26;
              drawWrapped(p3, fonts.reg,
                "Petals point to where the waves or wind come from. The outer ring is the " +
                "most common sector, and the figure beside it is its share of the time.",
                M, y3, 7, PAGE_W - 2 * M, 9, rgb(P, COL.muted));
              y3 -= 22;
            }

            if (state.tpAgg) {
              y3 = sectionHead(P, p3, fonts, M, y3, state.tpTitle || "Peak period, share of time in each band");
              drawHistPdf(P, p3, fonts, M, y3 - 118, PAGE_W - 2 * M, 118,
                { values: state.tpAgg.pct, t0: state.tpAgg.t0, step: state.tpAgg.step });
              y3 = y3 - 118 - 24;
              if (state.tpModeLabel) {
                y3 = drawWrapped(p3, fonts.reg, state.tpModeLabel, M, y3, 7.5, PAGE_W - 2 * M, 9.5, rgb(P, COL.ink2)) - 4;
              }
              y3 = drawWrapped(p3, fonts.reg,
                "Multiple humps usually mean multiple seas, for example local wind waves " +
                "and longer swell.",
                M, y3, 7, PAGE_W - 2 * M, 9, rgb(P, COL.muted)) - 16;
            }

            if (state.scatter && y3 > 300) {
              y3 = sectionHead(P, p3, fonts, M, y3, "Wave height against peak period" +
                (state.scatter.period ? "  (" + state.scatter.sourceLabel + ", " + state.scatter.period + ")" : ""));
              y3 = drawScatterPdf(P, p3, fonts, M, y3, PAGE_W - 2 * M, state.scatter);
            }

            /* ---------- page 4: cyclones, tide, notes ---------- */
            var p4 = addPage(doc, P, fonts, logo, "Exposure and notes", hdrSub);
            var y4 = PAGE_H - M - 44;

            /* the site facts moved here from page 3 when the scatter took
               that space; page 4 had the headroom */
            var facts = [];
            if (state.windLabel) facts.push(["Wind", state.windLabel]);
            if (state.extremesLabel) facts.push(["Extreme sea states", state.extremesLabel]);
            if (state.prevailingLabel) facts.push(["Prevailing conditions", state.prevailingLabel]);
            if (state.daylightLabel) facts.push(["Daylight", state.daylightLabel]);
            if (facts.length) {
              y4 = sectionHead(P, p4, fonts, M, y4, "In numbers");
              var fi;
              for (fi = 0; fi < facts.length && y4 > 200; fi++) {
                p4.drawText(facts[fi][0].toUpperCase(), { x: M, y: y4, size: 6.5,
                  font: fonts.bold, color: rgb(P, COL.muted) });
                y4 = drawWrapped(p4, fonts.reg, facts[fi][1], M, y4 - 10, 8, PAGE_W - 2 * M, 10, rgb(P, COL.ink)) - 8;
              }
              y4 -= 8;
            }

            if (state.cyc) {
              y4 = sectionHead(P, p4, fonts, M, y4, (state.cycCap || "Tropical cyclone") + " exposure within " +
                state.cyc.radius + " nm, storm-days per month");
              drawBarsPdf(P, p4, fonts, M, y4 - 130, PAGE_W - 2 * M, 130,
                { values: state.cyc.days, selected: state.selectedFlags,
                  monthNames: state.monthNames, unit: "" });
              y4 = y4 - 130 - 16;
              if (state.cycLabel) {
                y4 = drawWrapped(p4, fonts.reg, state.cycLabel, M, y4, 7.5, PAGE_W - 2 * M, 9.5, rgb(P, COL.ink2)) - 16;
              }
            }

            if (state.xe) {
              if (y4 < 260) { p4 = addPage(doc, P, fonts, logo, "Extreme waves", hdrSub); y4 = PAGE_H - M - 44; }
              var xr = state.xe.rv;
              y4 = sectionHead(P, p4, fonts, M, y4, "Extreme waves (return periods)");
              var xrows = [];
              if (xr.hs1 !== null) xrows.push(["1 year", xr.hs1, null]);
              [10, 50, 100].forEach(function (T) { xrows.push([T + " years", xr["hs" + T], xr["se" + T]]); });
              xrows.forEach(function (rw) {
                var rg = rw[2] === null ? "" : "   90% range " + Math.max(0, rw[1] - 1.645 * rw[2]).toFixed(1) +
                  " to " + (rw[1] + 1.645 * rw[2]).toFixed(1) + " m";
                p4.drawText(rw[0], { x: M, y: y4, size: 8, font: fonts.reg, color: rgb(P, COL.ink2) });
                p4.drawText("Hs " + rw[1].toFixed(1) + " m" + rg, { x: M + 70, y: y4, size: 8, font: fonts.bold, color: rgb(P, COL.ink) });
                y4 -= 12;
              });
              y4 -= 4;
              state.xe.lines.forEach(function (t) {
                y4 = drawWrapped(p4, fonts.reg, t, M, y4, 8, PAGE_W - 2 * M, 10, rgb(P, COL.ink)) - 2;
              });
              y4 = drawWrapped(p4, fonts.reg, state.xe.notes.join(" "), M, y4 - 4, 7, PAGE_W - 2 * M, 9, rgb(P, COL.muted)) - 16;
            }

            if (state.swell) {
              if (y4 < 140) { p4 = addPage(doc, P, fonts, logo, "Swell and wind sea", hdrSub); y4 = PAGE_H - M - 44; }
              y4 = sectionHead(P, p4, fonts, M, y4, "Swell and wind sea");
              y4 = drawWrapped(p4, fonts.reg, state.swell.txt, M, y4, 8, PAGE_W - 2 * M, 10, rgb(P, COL.ink)) - 16;
            }

            if (state.diurnal && state.diurnalLabel) {
              y4 = sectionHead(P, p4, fonts, M, y4, "Across the day");
              y4 = drawWrapped(p4, fonts.reg, state.diurnalLabel, M, y4, 8, PAGE_W - 2 * M, 10, rgb(P, COL.ink)) - 16;
            }

            if (state.curTables || (state.curProfile && state.curProfile.rows.length)) {
              y4 = sectionHead(P, p4, fonts, M, y4, "Current and tide");
              var ct = state.curTables, ti4;
              if (ct && ct.head) {
                y4 = drawWrapped(p4, fonts.bold, ct.head, M, y4, 8.5, PAGE_W - 2 * M, 11, rgb(P, COL.ink)) - 8;
              }
              /* a table that would run into the footer starts a new page */
              var curRoom = function (need) {
                if (y4 - need < 96) {
                  p4 = addPage(doc, P, fonts, logo, "Current and tide", hdrSub);
                  y4 = PAGE_H - M - 44;
                }
              };
              if (ct) {
                for (ti4 = 0; ti4 <= ct.tables.length; ti4++) {
                  if (ti4 === ct.factsAfter && ct.facts.length) {
                    curRoom(ct.facts.length * 20);
                    y4 = drawCurFacts(P, p4, fonts, y4, ct.facts);
                  }
                  if (ti4 < ct.tables.length) {
                    curRoom(30 + ct.tables[ti4].rows.length * 13);
                    y4 = drawCurTable(P, p4, fonts, y4, ct.tables[ti4]);
                  }
                }
              }
              if (state.curProfile && state.curProfile.rows.length) {
                var pr = state.curProfile;
                curRoom(60 + pr.rows.length * 13);
                y4 = drawCurTable(P, p4, fonts, y4, { caption: pr.head, cols: pr.cols, rows: pr.rows });
                y4 = drawWrapped(p4, fonts.reg, pr.note, M, y4 + 2, 6.8, PAGE_W - 2 * M, 8.6, rgb(P, COL.muted)) - 6;
              }
              y4 -= 10;
            }

            /* the closing sections need about 330 pt (two headed paragraphs,
               the sources block and the call-to-action box at the foot); when
               the exposure content has used the page, they get a page of their
               own instead of running into the footer */
            if (y4 < 330) {
              p4 = addPage(doc, P, fonts, logo, "Notes", hdrSub);
              y4 = PAGE_H - M - 44;
            }

            if (state.ensoLabel) {
              y4 = sectionHead(P, p4, fonts, M, y4, "El Nino and La Nina");
              y4 = drawWrapped(p4, fonts.reg, state.ensoLabel, M, y4, 8, PAGE_W - 2 * M, 10, rgb(P, COL.ink)) - 16;
            }

            y4 = sectionHead(P, p4, fonts, M, y4, "How to read this report");
            y4 = drawWrapped(p4, fonts.reg,
              "This report is based on long term climatological statistics and is not a forecast. " +
              "It is likely to underestimate extremes, especially close to coastlines, in sheltered or " +
              "shallow water and in tropical cyclone conditions. The data is free for everyone to use, " +
              "but it is not warranted by Thrust Maritime: use it at your own risk.",
              M, y4, 8, PAGE_W - 2 * M, 10.5, rgb(P, COL.ink2)) - 18;

            y4 = sectionHead(P, p4, fonts, M, y4, "Sources");
            y4 = drawWrapped(p4, fonts.reg, state.allSources || state.meta.attribution, M, y4, 7, PAGE_W - 2 * M, 9, rgb(P, COL.muted)) - 16;

            /* closing call to action, mirroring page 1 */
            var ctaB = state.cfg.linkedin ? 78 : 92;
            p4.drawRectangle({ x: M, y: ctaB, width: PAGE_W - 2 * M, height: 146 - ctaB, color: rgb(P, COL.navy) });
            addLink(P, doc, p4, M, state.cfg.linkedin ? 94 : 92, PAGE_W - 2 * M, state.cfg.linkedin ? 52 : 54,
              tmUtm(state.cfg.website, "pdf_cta", "pdf"));
            p4.drawText("Planning a subsea lift?", { x: M + 14, y: 124, size: 12,
              font: fonts.bold, color: P.rgb(1, 1, 1) });
            drawWrapped(p4, fonts.reg,
              "Weather windows decide when a lift can go. Thrust Maritime provides specialist " +
              "lifting solutions for subsea operations. " + state.cfg.website.replace(/^https?:\/\//, ""),
              M + 14, 110, 8.5, PAGE_W - 2 * M - 28, 11, P.rgb(0.87, 0.91, 0.95));
            if (state.cfg.linkedin) {
              var liTxt = "Follow us on LinkedIn: linkedin.com/company/thrust-maritime-pty-ltd-";
              p4.drawText(liTxt, { x: M + 14, y: 85, size: 8, font: fonts.bold, color: P.rgb(0.62, 0.77, 0.96) });
              addLink(P, doc, p4, M + 14, 82, fonts.bold.widthOfTextAtSize(liTxt, 8), 11, state.cfg.linkedin);
            }

            /* ---------- page numbers, once the total is known ---------- */
            var pages = doc.getPages(), pi2;
            for (pi2 = 0; pi2 < pages.length; pi2++) {
              var lbl2 = "Page " + (pi2 + 1) + " of " + pages.length;
              pages[pi2].drawText(lbl2, {
                x: PAGE_W - M - fonts.reg.widthOfTextAtSize(lbl2, 7),
                y: pi2 === 0 ? p1NumY : 60, size: 7, font: fonts.reg, color: rgb(P, COL.muted)
              });
            }

            return doc.save();
          });
        });
      });
    });
  }

  function deliver(bytes, filename, mode) {
    if (mode === "inline") {
      var b64 = "";
      var chunk = 0x8000, i, sub;
      for (i = 0; i < bytes.length; i += chunk) {
        sub = bytes.subarray(i, i + chunk);
        b64 += String.fromCharCode.apply(null, sub);
      }
      var uri = "data:application/pdf;base64," + btoa(b64);
      var ov = document.createElement("div");
      ov.style.cssText = "position:fixed;inset:0;z-index:100;background:rgba(10,15,20,0.65);display:flex;flex-direction:column;padding:24px;";
      var bar = document.createElement("div");
      bar.style.cssText = "display:flex;justify-content:flex-end;margin-bottom:8px;";
      var btn = document.createElement("button");
      btn.textContent = "Close preview";
      btn.style.cssText = "background:#fcfcfb;border:none;border-radius:7px;padding:8px 14px;font-size:14px;cursor:pointer;";
      btn.onclick = function () { document.body.removeChild(ov); };
      bar.appendChild(btn);
      var fr = document.createElement("iframe");
      fr.src = uri;
      fr.style.cssText = "flex:1;border:none;border-radius:8px;background:#fff;";
      ov.appendChild(bar);
      ov.appendChild(fr);
      document.body.appendChild(ov);
      return;
    }
    var blob = new Blob([bytes], { type: "application/pdf" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(function () {
      URL.revokeObjectURL(a.href);
      document.body.removeChild(a);
    }, 1500);
  }

  window.TMReport = { generate: generate, deliver: deliver };
})();
