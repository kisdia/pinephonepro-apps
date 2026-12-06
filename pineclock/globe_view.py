"""Offline 3D globe.gl WebKitGTK 6.0 widget with real-time Day/Night shader for PineClock."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("WebKit", "6.0")

from gi.repository import Gdk, Gio, GLib, Gtk, WebKit

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
_SCHEME_REGISTERED = False


def _build_globe_html() -> str:
    return r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>PineClock Globe</title>
<style>
  html, body {
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    overflow: hidden;
    background: radial-gradient(circle at 50% 35%, #16233d 0%, #0a1020 65%, #050811 100%);
    font-family: system-ui, -apple-system, sans-serif;
    user-select: none;
    touch-action: none;
  }
  #globeViz {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
  }
  #fallbackCanvas {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    display: none;
  }
  .city-anchor {
    position: relative;
    width: 0;
    height: 0;
    overflow: visible;
    pointer-events: none;
  }
  .city-stem {
    position: absolute;
    left: 0;
    top: 0;
    width: 1px;
    background: rgba(148, 163, 184, 0.55);
    pointer-events: none;
    z-index: 1;
    display: none;
  }
  .city-pill {
    position: absolute;
    left: 0;
    top: 0;
    width: max-content;
    z-index: 2;
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 2px 6px;
    border-radius: 999px;
    background: rgba(11, 16, 28, 0.84);
    border: 1px solid rgba(148, 163, 184, 0.35);
    color: #f1f5f9;
    font-size: 10px;
    font-weight: 700;
    line-height: 1.15;
    white-space: nowrap;
    box-shadow: 0 2px 6px rgba(0, 0, 0, 0.5);
    pointer-events: auto;
    cursor: pointer;
  }
  .city-pill.home {
    border-color: rgba(250, 204, 21, 0.85);
    background: rgba(24, 32, 54, 0.92);
  }
  .city-pill.focused {
    border-color: #38bdf8;
    background: rgba(15, 38, 70, 0.95);
  }
  .city-time {
    color: #7dd3fc;
    font-variant-numeric: tabular-nums;
  }
  .hud-badge {
    position: absolute;
    left: 8px;
    bottom: 8px;
    padding: 3px 8px;
    border-radius: 999px;
    background: rgba(10, 15, 28, 0.72);
    border: 1px solid rgba(148, 163, 184, 0.25);
    color: #94a3b8;
    font-size: 10px;
    pointer-events: none;
  }
</style>
</head>
<body>
<div id="globeViz"></div>
<canvas id="fallbackCanvas"></canvas>
<div id="hudBadge" class="hud-badge">Loading 3D Earth…</div>
<script src="pineclock://app/globe.gl.min.js"></script>
<script>
(function() {
  const container = document.getElementById('globeViz');
  const fallbackCanvas = document.getElementById('fallbackCanvas');
  const badge = document.getElementById('hudBadge');

  let world = null;
  let nightImg = null;
  let nightImgLoaded = false;
  let nightTex = null;
  let nightReady = false;
  let globeReady = false;
  let shaderRef = null;
  let cityAnchors = [];
  let layoutRafId = 0;
  let burstFrames = 0;
  let layoutScheduled = false;
  let state = {
    cities: [],
    sunLat: 0,
    sunLng: 0,
    focusId: null,
    paused: false
  };

  function parseAnchorCoords(entry) {
    const tr = entry.anchor.style.transform || '';
    const m = tr.match(/translate\(\s*([^,\s)]+)px\s*,\s*([^,\s)]+)px\s*\)/);
    if (m) {
      const ax = parseFloat(m[1]);
      const ay = parseFloat(m[2]);
      if (Number.isFinite(ax) && Number.isFinite(ay)) {
        return { x: ax, y: ay };
      }
    }
    if (world && typeof world.getScreenCoords === 'function') {
      const sc = world.getScreenCoords(entry.lat, entry.lng, entry.altitude);
      if (sc && Number.isFinite(sc.x) && Number.isFinite(sc.y)) {
        return { x: sc.x, y: sc.y };
      }
    }
    return null;
  }

  function boxesOverlap(a, b, padX, padY) {
    return (
      a.left < b.left + b.w + padX &&
      a.left + a.w + padX > b.left &&
      a.top < b.top + b.h + padY &&
      a.top + a.h + padY > b.top
    );
  }

  function layoutCityLabels() {
    layoutScheduled = false;
    if (!cityAnchors.length) return;
    const viewW = container.clientWidth || 340;
    const viewH = container.clientHeight || 260;
    const padX = 4;
    const padY = 4;
    const marginX = 4;
    const minTop = 4;
    const items = [];

    for (let i = 0; i < cityAnchors.length; i++) {
      const entry = cityAnchors[i];
      if (!entry.anchor || !entry.anchor.isConnected) continue;
      if (entry.anchor.style.display === 'none' || entry.anchor.style.opacity === '0') continue;
      const pos = parseAnchorCoords(entry);
      if (!pos) continue;
      if (!entry.w || !entry.h) {
        const ow = entry.pill.offsetWidth;
        const oh = entry.pill.offsetHeight;
        if (ow > 0 && oh > 0) {
          entry.w = ow;
          entry.h = oh;
        }
      }
      const w = entry.w || 84;
      const h = entry.h || 18;
      const maxLeft = Math.max(marginX, viewW - w - marginX);
      const left = Math.min(maxLeft, Math.max(marginX, pos.x - w * 0.5));
      const naturalTop = Math.max(minTop, pos.y - h - 7);
      items.push({
        entry: entry,
        ax: pos.x,
        ay: pos.y,
        w: w,
        h: h,
        left: left,
        top: naturalTop,
        naturalTop: naturalTop
      });
    }

    if (!items.length) return;

    items.sort((a, b) => (
      (a.naturalTop - b.naturalTop) ||
      (a.ay - b.ay) ||
      (a.ax - b.ax) ||
      String(a.entry.id).localeCompare(String(b.entry.id))
    ));

    // Pass 1: top-to-bottom vertical stacking guarantees zero overlaps
    const placed = [];
    for (let i = 0; i < items.length; i++) {
      const cur = items[i];
      let moved = true;
      while (moved) {
        moved = false;
        for (let j = 0; j < placed.length; j++) {
          const prev = placed[j];
          if (boxesOverlap(cur, prev, padX, padY)) {
            const nextTop = prev.top + prev.h + padY;
            if (nextTop > cur.top) {
              cur.top = nextTop;
              moved = true;
            }
          }
        }
      }
      placed.push(cur);
    }

    // Pass 2: safety nudge upward if lowest pill exceeds container bottom
    const maxBottom = Math.max(40, viewH - 28);
    let maxUsedBottom = 0;
    for (let i = 0; i < placed.length; i++) {
      const b = placed[i].top + placed[i].h;
      if (b > maxUsedBottom) maxUsedBottom = b;
    }
    let finalItems = placed;
    if (maxUsedBottom > maxBottom) {
      const cand = placed.map(it => Object.assign({}, it));
      for (let i = cand.length - 1; i >= 0; i--) {
        const cur = cand[i];
        if (cur.top + cur.h > maxBottom) {
          cur.top = maxBottom - cur.h;
        }
        let pushed = true;
        while (pushed) {
          pushed = false;
          for (let j = i + 1; j < cand.length; j++) {
            const below = cand[j];
            if (boxesOverlap(cur, below, padX, padY)) {
              const upTop = below.top - cur.h - padY;
              if (upTop < cur.top) {
                cur.top = upTop;
                pushed = true;
              }
            }
          }
        }
      }
      let candValid = true;
      for (let i = 0; i < cand.length && candValid; i++) {
        if (cand[i].top < minTop) {
          candValid = false;
          break;
        }
        for (let j = i + 1; j < cand.length; j++) {
          if (boxesOverlap(cand[i], cand[j], padX - 0.5, padY - 0.5)) {
            candValid = false;
            break;
          }
        }
      }
      if (candValid) finalItems = cand;
    }

    for (let i = 0; i < finalItems.length; i++) {
      const it = finalItems[i];
      const e = it.entry;
      const relX = Math.round(it.left - it.ax);
      const relY = Math.round(it.top - it.ay);
      const tf = `translate3d(${relX}px, ${relY}px, 0)`;
      if (e.lastTransform !== tf) {
        e.pill.style.transform = tf;
        e.lastTransform = tf;
      }

      const pillTop = it.top;
      const pillBot = it.top + it.h;
      let stemTop = 0;
      let stemH = 0;
      if (pillBot <= it.ay && (it.ay - pillBot) >= 8) {
        stemTop = relY + it.h;
        stemH = Math.round(it.ay - pillBot);
      } else if (pillTop > it.ay && (pillTop - it.ay) >= 4) {
        stemTop = 1;
        stemH = Math.round(pillTop - it.ay - 1);
      }
      if (stemH > 0) {
        e.stem.style.display = 'block';
        e.stem.style.transform = `translate3d(0, ${stemTop}px, 0)`;
        e.stem.style.height = `${stemH}px`;
      } else if (e.stem.style.display !== 'none') {
        e.stem.style.display = 'none';
      }
    }
  }

  function scheduleLabelLayout() {
    if (layoutScheduled) return;
    layoutScheduled = true;
    requestAnimationFrame(layoutCityLabels);
  }

  function burstLayout(frames) {
    burstFrames = Math.max(burstFrames, frames || 6);
    ensureLayoutLoop();
  }

  function ensureLayoutLoop() {
    if (layoutRafId) return;
    function step() {
      layoutCityLabels();
      if (burstFrames > 0) burstFrames -= 1;
      if (!state.paused || burstFrames > 0) {
        layoutRafId = requestAnimationFrame(step);
      } else {
        layoutRafId = 0;
      }
    }
    layoutRafId = requestAnimationFrame(step);
  }

  function preloadNightImage() {
    if (nightImg) return;
    nightImg = new Image();
    nightImg.crossOrigin = 'anonymous';
    nightImg.onload = function() {
      nightImgLoaded = true;
      attachNightTexture();
    };
    nightImg.src = 'pineclock://app/earth-night.jpg';
  }

  function attachNightTexture() {
    if (!world || !nightImgLoaded || !nightImg || nightTex) return;
    const mat = typeof world.globeMaterial === 'function' ? world.globeMaterial() : null;
    if (!mat || !mat.map) return;
    const TexCtor = mat.map.constructor;
    nightTex = new TexCtor(nightImg);
    nightTex.colorSpace = '';
    nightTex.flipY = mat.map.flipY;
    nightTex.generateMipmaps = true;
    nightTex.needsUpdate = true;
    nightReady = true;
    if (shaderRef && shaderRef.uniforms) {
      shaderRef.uniforms.uNightTex.value = nightTex;
      shaderRef.uniforms.uHasNight.value = 1.0;
    }
  }

  function vecForGeo(lat, lng) {
    if (world && typeof world.getCoords === 'function') {
      const c = world.getCoords(lat, lng, 0);
      if (c) return { x: c.x, y: c.y, z: c.z };
    }
    const phi = (90 - lat) * Math.PI / 180;
    const theta = (90 - lng) * Math.PI / 180;
    return {
      x: -Math.sin(phi) * Math.cos(theta),
      y: Math.cos(phi),
      z: Math.sin(phi) * Math.sin(theta)
    };
  }

  function updateSunUniform() {
    const v = vecForGeo(state.sunLat, state.sunLng);
    const len = Math.hypot(v.x, v.y, v.z) || 1;
    const sx = v.x / len, sy = v.y / len, sz = v.z / len;
    if (shaderRef && shaderRef.uniforms && shaderRef.uniforms.uSunDir) {
      shaderRef.uniforms.uSunDir.value.set(sx, sy, sz);
    }
  }

  function installDayNightShader() {
    if (!world || typeof world.globeMaterial !== 'function') return;
    const mat = world.globeMaterial();
    if (!mat || mat._pineDayNightApplied) return;
    mat._pineDayNightApplied = true;

    attachNightTexture();

    mat.customProgramCacheKey = function() { return 'pineclock-day-night-v3'; };
    mat.onBeforeCompile = function(shader) {
      const v = vecForGeo(state.sunLat, state.sunLng);
      const len = Math.hypot(v.x, v.y, v.z) || 1;
      shader.uniforms.uSunDir = { value: { x: v.x / len, y: v.y / len, z: v.z / len, set(a,b,c){this.x=a;this.y=b;this.z=c;} } };

      shader.vertexShader = shader.vertexShader
        .replace(
          '#include <common>',
          '#include <common>\nvarying vec3 vPineWorldNormal;\nvarying vec2 vPineUv;'
        )
        .replace(
          '#include <beginnormal_vertex>',
          '#include <beginnormal_vertex>\nvPineWorldNormal = normalize(mat3(modelMatrix) * normal);\nvPineUv = uv;'
        );

      shader.fragmentShader = shader.fragmentShader
        .replace(
          '#include <common>',
          '#include <common>\nuniform sampler2D uNightTex;\nuniform float uHasNight;\nuniform vec3 uSunDir;\nvarying vec3 vPineWorldNormal;\nvarying vec2 vPineUv;'
        )
        .replace(
          '#include <dithering_fragment>',
          `
          float pineNdotL = dot(normalize(vPineWorldNormal), normalize(uSunDir));
          float pineDayMix = smoothstep(-0.10, 0.12, pineNdotL);
          float pineTwilight = smoothstep(-0.15, -0.02, pineNdotL) * (1.0 - smoothstep(-0.02, 0.09, pineNdotL));
          #ifdef USE_MAP
          vec3 pineDayLin = texture2D(map, vPineUv).rgb;
          #else
          vec3 pineDayLin = gl_FragColor.rgb;
          #endif
          vec3 pineDaySrgb = pow(max(pineDayLin, vec3(0.0)), vec3(1.0 / 2.2));
          vec3 pineDayCol = pineDaySrgb * (0.58 + 0.50 * max(pineNdotL, 0.0));
          vec3 rawNight = (uHasNight > 0.5) ? texture2D(uNightTex, vPineUv).rgb : (pineDaySrgb * vec3(0.06, 0.09, 0.16));
          float warmCity = max(0.0, rawNight.r - rawNight.b * 0.65);
          float cityMask = smoothstep(0.025, 0.18, warmCity);
          vec3 cityBoost = vec3(1.35, 0.92, 0.42) * pow(warmCity, 0.68) * 1.95 * cityMask;
          vec3 pineNightCol = rawNight * vec3(0.92, 0.96, 1.02) + cityBoost;
          vec3 pineBlended = mix(pineNightCol, pineDayCol, pineDayMix);
          pineBlended += vec3(0.85, 0.32, 0.08) * pineTwilight * 0.35;
          gl_FragColor.rgb = clamp(pineBlended, 0.0, 1.0);
          #include <dithering_fragment>
          `
        );

      shader.uniforms.uNightTex = { value: nightTex || mat.map };
      shader.uniforms.uHasNight = { value: nightReady ? 1.0 : 0.0 };
      shaderRef = shader;
    };
    mat.needsUpdate = true;
  }

  function renderSingleFrame() {
    try {
      if (world && typeof world.renderer === 'function' && typeof world.scene === 'function' && typeof world.camera === 'function') {
        world.renderer().render(world.scene(), world.camera());
      }
    } catch (_e) {}
  }

  function applyCitiesToGlobe() {
    if (!world) {
      drawFallback2D();
      return;
    }
    const pts = state.cities.map(c => ({
      id: c.id,
      name: c.name,
      time: c.time,
      phase: c.phase,
      lat: c.lat,
      lng: c.lng,
      is_home: !!c.is_home,
      color: c.id === state.focusId ? '#38bdf8' : (c.is_home ? '#facc15' : '#60a5fa'),
      size: c.id === state.focusId ? 0.52 : (c.is_home ? 0.45 : 0.34),
      altitude: c.id === state.focusId ? 0.04 : 0.025
    }));
    world.pointsData(pts);
    cityAnchors = [];
    world.htmlElementsData(pts);

    const ringTargets = pts.filter(p => p.id === state.focusId || p.is_home);
    world.ringsData(ringTargets.slice(0, 2));
    updateSunUniform();
    burstLayout(8);
    badge.textContent = '3D Day/Night Globe · Drag to rotate';
  }

  function drawFallback2D() {
    fallbackCanvas.style.display = 'block';
    const w = fallbackCanvas.width = container.clientWidth || 340;
    const h = fallbackCanvas.height = container.clientHeight || 260;
    const ctx = fallbackCanvas.getContext('2d');
    if (!ctx) return;
    ctx.clearRect(0, 0, w, h);
    const cx = w / 2, cy = h / 2, r = Math.min(w, h) * 0.40;
    const grad = ctx.createRadialGradient(cx - r * 0.3, cy - r * 0.3, r * 0.1, cx, cy, r);
    grad.addColorStop(0, '#1e40af');
    grad.addColorStop(1, '#0b1529');
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.fillStyle = grad;
    ctx.fill();
    ctx.strokeStyle = 'rgba(56,189,248,0.45)';
    ctx.lineWidth = 2;
    ctx.stroke();
    badge.textContent = '2D Globe Fallback';
  }

  function initGlobe() {
    preloadNightImage();
    if (typeof Globe !== 'function') {
      drawFallback2D();
      return;
    }
    try {
      const w = container.clientWidth || 340;
      const h = container.clientHeight || 260;
      world = Globe({ animateIn: false })(container)
        .width(w)
        .height(h)
        .backgroundColor('rgba(0,0,0,0)')
        .backgroundImageUrl('pineclock://app/night-sky.png')
        .globeImageUrl('pineclock://app/earth-day.jpg')
        .showAtmosphere(true)
        .atmosphereColor('#38bdf8')
        .atmosphereAltitude(0.15)
        .pointLat('lat')
        .pointLng('lng')
        .pointColor('color')
        .pointRadius('size')
        .pointAltitude('altitude')
        .ringLat('lat')
        .ringLng('lng')
        .ringColor(() => t => `rgba(56, 189, 248, ${1 - t})`)
        .ringMaxRadius(4.2)
        .ringPropagationSpeed(1.6)
        .ringRepeatPeriod(1800)
        .htmlLat('lat')
        .htmlLng('lng')
        .htmlAltitude(0.03)
        .htmlTransitionDuration(0)
        .htmlElement(d => {
          const anchor = document.createElement('div');
          anchor.className = 'city-anchor';

          const stem = document.createElement('div');
          stem.className = 'city-stem';

          const pill = document.createElement('div');
          pill.className = 'city-pill' + (d.is_home ? ' home' : '') + (d.id === state.focusId ? ' focused' : '');
          const icon = d.phase === 'day' ? '☀' : (d.phase === 'twilight' ? '◐' : '☾');
          pill.innerHTML = `<span>${icon}</span><span>${escapeHtml(d.name)}</span><span class="city-time">${escapeHtml(d.time)}</span>`;
          pill.onclick = function(ev) {
            ev.stopPropagation();
            window.pineClockFocusCity(d.lat, d.lng, d.id);
          };

          anchor.appendChild(stem);
          anchor.appendChild(pill);
          cityAnchors.push({
            anchor: anchor,
            stem: stem,
            pill: pill,
            id: d.id,
            lat: d.lat,
            lng: d.lng,
            altitude: d.altitude || 0.03,
            w: 0,
            h: 0,
            lastTransform: ''
          });
          return anchor;
        })
        .onGlobeReady(function() {
          globeReady = true;
          installDayNightShader();
          applyCitiesToGlobe();
          const home = state.cities.find(c => c.is_home) || state.cities[0];
          if (home) {
            world.pointOfView({ lat: home.lat, lng: home.lng, altitude: 2.05 }, 0);
          }
          burstLayout(10);
          renderSingleFrame();
          if (state.paused) {
            requestAnimationFrame(() => window.pineClockSetPaused(true));
          }
        });

      const controls = typeof world.controls === 'function' ? world.controls() : null;
      if (controls) {
        controls.enablePan = false;
        controls.enableDamping = true;
        controls.dampingFactor = 0.08;
        controls.autoRotate = true;
        controls.autoRotateSpeed = 0.28;
        controls.minDistance = 140;
        controls.maxDistance = 450;
        controls.addEventListener('change', scheduleLabelLayout);
      }

      window.addEventListener('resize', function() {
        if (world && container.clientWidth > 0 && container.clientHeight > 0) {
          world.width(container.clientWidth).height(container.clientHeight);
          burstLayout(4);
        }
      });
    } catch (e) {
      console.error('Globe init error:', e);
      drawFallback2D();
    }
  }

  function escapeHtml(s) {
    return String(s || '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  }

  window.pineClockSetData = function(cities, sunLat, sunLng) {
    state.cities = Array.isArray(cities) ? cities : [];
    state.sunLat = Number(sunLat) || 0;
    state.sunLng = Number(sunLng) || 0;
    applyCitiesToGlobe();
  };

  window.pineClockFocusCity = function(lat, lng, cityId) {
    if (cityId) state.focusId = cityId;
    if (world && typeof world.pointOfView === 'function') {
      world.pointOfView({ lat: Number(lat) || 0, lng: Number(lng) || 0, altitude: 1.95 }, state.paused ? 0 : 650);
    }
    applyCitiesToGlobe();
    if (state.paused) renderSingleFrame();
    burstLayout(45);
  };

  window.pineClockResetView = function() {
    state.focusId = null;
    const home = state.cities.find(c => c.is_home) || state.cities[0] || { lat: 20, lng: 0 };
    if (world && typeof world.pointOfView === 'function') {
      world.pointOfView({ lat: Number(home.lat) || 20, lng: Number(home.lng) || 0, altitude: 2.05 }, 650);
    }
    const controls = (world && typeof world.controls === 'function') ? world.controls() : null;
    if (controls && !state.paused) controls.autoRotate = true;
    applyCitiesToGlobe();
    burstLayout(45);
  };

  window.__pineGlobeDebug = function() {
    return {
      globeReady: globeReady,
      hasNight: nightReady,
      shaderCompiled: !!shaderRef,
      sunLat: state.sunLat,
      sunLng: state.sunLng,
      sunDir: shaderRef && shaderRef.uniforms && shaderRef.uniforms.uSunDir ? shaderRef.uniforms.uSunDir.value : null
    };
  };

  window.__pineGlobeLabelStats = function() {
    layoutCityLabels();
    const labels = [];
    for (let i = 0; i < cityAnchors.length; i++) {
      const entry = cityAnchors[i];
      if (!entry.anchor || !entry.anchor.isConnected) continue;
      if (entry.anchor.style.display === 'none' || entry.anchor.style.opacity === '0') continue;
      const r = entry.pill.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) continue;
      labels.push({
        id: entry.id,
        left: r.left,
        top: r.top,
        right: r.right,
        bottom: r.bottom
      });
    }
    let overlapCount = 0;
    for (let i = 0; i < labels.length; i++) {
      const a = labels[i];
      for (let j = i + 1; j < labels.length; j++) {
        const b = labels[j];
        if (
          a.left < b.right - 0.5 &&
          a.right > b.left + 0.5 &&
          a.top < b.bottom - 0.5 &&
          a.bottom > b.top + 0.5
        ) {
          overlapCount++;
        }
      }
    }
    return {
      visibleCount: labels.length,
      overlapCount: overlapCount,
      labels: labels
    };
  };

  window.pineClockSetPaused = function(paused) {
    state.paused = !!paused;
    if (!world || !globeReady) return;
    const controls = typeof world.controls === 'function' ? world.controls() : null;
    if (paused) {
      if (!shaderRef) renderSingleFrame();
      if (controls) controls.autoRotate = false;
      if (typeof world.pauseAnimation === 'function') world.pauseAnimation();
      burstLayout(4);
    } else {
      if (typeof world.resumeAnimation === 'function') world.resumeAnimation();
      if (controls) controls.autoRotate = true;
      ensureLayoutLoop();
    }
  };

  initGlobe();
})();
</script>
</body>
</html>
"""


def _ensure_scheme_registered() -> None:
    global _SCHEME_REGISTERED
    if _SCHEME_REGISTERED:
        return
    ctx = WebKit.WebContext.get_default()
    if ctx is None:
        return

    def handle_uri(req: WebKit.URISchemeRequest) -> None:
        uri = req.get_uri() or ""
        path_part = uri.split("pineclock://app/", 1)[-1].split("?", 1)[0].strip("/")
        if path_part == "" or path_part == "globe.html":
            data = _build_globe_html().encode("utf-8")
            mime = "text/html"
        elif path_part in ("globe.gl.min.js", "earth-day.jpg", "earth-night.jpg", "night-sky.png"):
            fpath = ASSETS_DIR / path_part
            if not fpath.is_file():
                req.finish_error(GLib.Error.new_literal(Gio.io_error_quark(), f"Missing asset {path_part}", 1))
                return
            data = fpath.read_bytes()
            if path_part.endswith(".js"):
                mime = "application/javascript"
            elif path_part.endswith(".png"):
                mime = "image/png"
            else:
                mime = "image/jpeg"
        else:
            req.finish_error(GLib.Error.new_literal(Gio.io_error_quark(), f"Not found: {path_part}", 1))
            return
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
        try:
            gi.require_version("Soup", "3.0")
            from gi.repository import Soup

            resp = WebKit.URISchemeResponse.new(stream, len(data))
            resp.set_status(200, "OK")
            resp.set_content_type(mime)
            hdrs = Soup.MessageHeaders.new(Soup.MessageHeadersType.RESPONSE)
            hdrs.append("Access-Control-Allow-Origin", "*")
            resp.set_http_headers(hdrs)
            req.finish_with_response(resp)
        except Exception:
            req.finish(stream, len(data), mime)

    ctx.register_uri_scheme("pineclock", handle_uri)
    sec = ctx.get_security_manager()
    if sec is not None:
        sec.register_uri_scheme_as_secure("pineclock")
        sec.register_uri_scheme_as_cors_enabled("pineclock")
    _SCHEME_REGISTERED = True


class GlobeWidget(Gtk.Box):
    """GTK4 wrapper around a WebKitGTK 6.0 WebGL globe.gl day/night World Clock."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("globe-frame")
        self.set_size_request(-1, 265)
        self.set_vexpand(False)

        _ensure_scheme_registered()
        settings = WebKit.Settings()
        settings.set_enable_javascript(True)
        settings.set_enable_webgl(True)
        settings.set_enable_2d_canvas_acceleration(True)
        settings.set_hardware_acceleration_policy(WebKit.HardwareAccelerationPolicy.ALWAYS)

        self.webview = WebKit.WebView(settings=settings)
        self.webview.set_vexpand(True)
        self.webview.set_hexpand(True)
        rgba = Gdk.RGBA()
        rgba.parse("#0a1020")
        self.webview.set_background_color(rgba)

        self._loaded = False
        self._pending_payload: Optional[Dict[str, Any]] = None
        self._paused = False

        self.webview.connect("load-changed", self._on_load_changed)
        self.append(self.webview)
        self.webview.load_uri("pineclock://app/globe.html")

    def _on_load_changed(self, _view: WebKit.WebView, event: WebKit.LoadEvent) -> None:
        if event == WebKit.LoadEvent.FINISHED:
            self._loaded = True
            if self._pending_payload is not None:
                p = self._pending_payload
                self._pending_payload = None
                self.update_world(p["cities"], p["sun_lat"], p["sun_lng"])
            if self._paused:
                self.set_paused(True)

    def _eval_js(self, script: str) -> None:
        if not self._loaded:
            return
        self.webview.evaluate_javascript(script, -1, None, None, None, None, None)

    def update_world(self, cities: List[Dict[str, Any]], sun_lat: float, sun_lng: float) -> None:
        payload = {"cities": cities, "sun_lat": sun_lat, "sun_lng": sun_lng}
        if not self._loaded:
            self._pending_payload = payload
            return
        js = f"window.pineClockSetData && window.pineClockSetData({json.dumps(cities)}, {sun_lat:.4f}, {sun_lng:.4f});"
        self._eval_js(js)

    def focus_city(self, lat: float, lng: float, city_id: str = "") -> None:
        if not self._loaded:
            return
        js = f"window.pineClockFocusCity && window.pineClockFocusCity({lat:.4f}, {lng:.4f}, {json.dumps(city_id)});"
        self._eval_js(js)

    def reset_view(self) -> None:
        if not self._loaded:
            return
        self._eval_js("window.pineClockResetView && window.pineClockResetView();")

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        if self._loaded:
            self._eval_js(f"window.pineClockSetPaused && window.pineClockSetPaused({'true' if paused else 'false'});")

    def shutdown(self) -> None:
        try:
            self.webview.terminate_web_process()
        except Exception:
            pass
