"""Offline/live 3D globe.gl WebKitGTK 6.0 Weather Globe with Day/Night + Weather Overlay + Aurora."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("WebKit", "6.0")

from gi.repository import Gdk, Gio, GLib, Gtk, WebKit

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_SEARCH_DIRS = (
    Path(__file__).resolve().parent / "assets",
    REPO_ROOT / "pineclock" / "assets",
)
_SCHEME_REGISTERED = False


def _find_asset(name: str) -> Optional[Path]:
    for d in ASSETS_SEARCH_DIRS:
        cand = d / name
        if cand.is_file():
            return cand
    return None


def _build_weather_globe_html() -> str:
    return r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>PineWeather Globe</title>
<style>
  html, body {
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    overflow: hidden;
    background: #040711;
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
    background: rgba(10, 15, 28, 0.85);
    border: 1px solid rgba(148, 163, 184, 0.36);
    color: #f8fafc;
    font-size: 10px;
    font-weight: 700;
    line-height: 1.15;
    white-space: nowrap;
    box-shadow: 0 2px 6px rgba(0, 0, 0, 0.55);
    pointer-events: auto;
    cursor: pointer;
  }
  .city-pill.selected {
    border-color: rgba(56, 189, 248, 0.95);
    background: rgba(14, 42, 74, 0.94);
  }
  .city-temp {
    color: #fde047;
    font-variant-numeric: tabular-nums;
  }
  .hud-legend {
    position: absolute;
    left: 8px;
    right: 8px;
    bottom: 6px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 4px 9px;
    border-radius: 999px;
    background: rgba(8, 13, 24, 0.78);
    border: 1px solid rgba(148, 163, 184, 0.24);
    color: #cbd5e1;
    font-size: 10px;
    font-weight: 600;
    pointer-events: none;
  }
  .legend-bar {
    flex: 1;
    max-width: 115px;
    height: 6px;
    border-radius: 999px;
    background: linear-gradient(90deg, #6366f1, #06b6d4, #22c55e, #eab308, #ef4444);
  }
</style>
</head>
<body>
<div id="globeViz"></div>
<canvas id="fallbackCanvas"></canvas>
<div id="hudLegend" class="hud-legend">
  <span id="legendLabel">Temp Layer</span>
  <div id="legendBar" class="legend-bar"></div>
  <span id="legendRange">-25° .. +38°C</span>
</div>
<script src="pineweather://app/globe.gl.min.js"></script>
<script>
(function() {
  const container = document.getElementById('globeViz');
  const fallbackCanvas = document.getElementById('fallbackCanvas');
  const legendLabel = document.getElementById('legendLabel');
  const legendBar = document.getElementById('legendBar');
  const legendRange = document.getElementById('legendRange');

  const weatherCanvas = document.createElement('canvas');
  weatherCanvas.width = 180;
  weatherCanvas.height = 90;
  const wCtx = weatherCanvas.getContext('2d');
  const wImgData = wCtx.createImageData(180, 90);

  let world = null;
  let nightImg = null;
  let nightImgLoaded = false;
  let nightTex = null;
  let nightReady = false;
  let weatherTex = null;
  let weatherReady = false;
  let globeReady = false;
  let shaderRef = null;
  let cityAnchors = [];
  let layoutRafId = 0;
  let burstFrames = 0;
  let layoutScheduled = false;

  let state = {
    layer: 'temp',
    hourIdx: 0,
    sunLat: 0,
    sunLng: 0,
    kp: 2.0,
    tempUnit: 'C',
    focusLat: 51.5,
    focusLng: -0.1,
    grid: null,
    cities: [],
    alerts: [],
    paused: false
  };

  function postMessageToGtk(payload) {
    try {
      if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.pineweather) {
        window.webkit.messageHandlers.pineweather.postMessage(JSON.stringify(payload));
      }
    } catch (_e) {}
  }

  function preloadNightImage() {
    if (nightImg) return;
    nightImg = new Image();
    nightImg.crossOrigin = 'anonymous';
    nightImg.onload = function() {
      nightImgLoaded = true;
      attachTextures();
    };
    nightImg.src = 'pineweather://app/earth-night.jpg';
  }

  function attachTextures() {
    if (!world) return;
    const mat = typeof world.globeMaterial === 'function' ? world.globeMaterial() : null;
    if (!mat || !mat.map) return;
    const TexCtor = mat.map.constructor;

    if (nightImgLoaded && nightImg && !nightTex) {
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

    if (!weatherTex) {
      weatherTex = new TexCtor(weatherCanvas);
      weatherTex.colorSpace = '';
      weatherTex.flipY = mat.map.flipY;
      weatherTex.generateMipmaps = false;
      weatherTex.minFilter = mat.map.magFilter;
      weatherTex.magFilter = mat.map.magFilter;
      weatherTex.wrapS = mat.map.wrapS;
      weatherTex.needsUpdate = true;
      weatherReady = true;
      if (shaderRef && shaderRef.uniforms) {
        shaderRef.uniforms.uWeatherTex.value = weatherTex;
        shaderRef.uniforms.uHasWeather.value = 1.0;
      }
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

  function updateShaderUniforms() {
    if (!shaderRef || !shaderRef.uniforms) return;
    const u = shaderRef.uniforms;
    const v = vecForGeo(state.sunLat, state.sunLng);
    const len = Math.hypot(v.x, v.y, v.z) || 1;
    if (u.uSunDir) u.uSunDir.value.set(v.x / len, v.y / len, v.z / len);
    const kindMap = { temp: 0.0, clouds: 1.0, rain: 2.0, wind: 3.0, space: 4.0 };
    if (u.uLayerKind) u.uLayerKind.value = kindMap[state.layer] || 0.0;
  }

  function installWeatherShader() {
    if (!world || typeof world.globeMaterial !== 'function') return;
    const mat = world.globeMaterial();
    if (!mat || mat._pineWeatherApplied) return;
    mat._pineWeatherApplied = true;

    attachTextures();

    mat.customProgramCacheKey = function() { return 'pineweather-day-night-v1'; };
    mat.onBeforeCompile = function(shader) {
      const v = vecForGeo(state.sunLat, state.sunLng);
      const len = Math.hypot(v.x, v.y, v.z) || 1;
      shader.uniforms.uSunDir = { value: { x: v.x / len, y: v.y / len, z: v.z / len, set(a,b,c){this.x=a;this.y=b;this.z=c;} } };
      shader.uniforms.uNightTex = { value: nightTex || mat.map };
      shader.uniforms.uHasNight = { value: nightReady ? 1.0 : 0.0 };
      shader.uniforms.uWeatherTex = { value: weatherTex || mat.map };
      shader.uniforms.uHasWeather = { value: weatherReady ? 1.0 : 0.0 };
      const kindMap = { temp: 0.0, clouds: 1.0, rain: 2.0, wind: 3.0, space: 4.0 };
      shader.uniforms.uLayerKind = { value: kindMap[state.layer] || 0.0 };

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
          '#include <common>\nuniform sampler2D uNightTex;\nuniform float uHasNight;\nuniform sampler2D uWeatherTex;\nuniform float uHasWeather;\nuniform float uLayerKind;\nuniform vec3 uSunDir;\nvarying vec3 vPineWorldNormal;\nvarying vec2 vPineUv;'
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
          vec3 pineDayCol = pineDaySrgb * (0.58 + 0.48 * max(pineNdotL, 0.0));
          vec3 rawNight = (uHasNight > 0.5) ? texture2D(uNightTex, vPineUv).rgb : (pineDaySrgb * vec3(0.06, 0.09, 0.16));
          float warmCity = max(0.0, rawNight.r - rawNight.b * 0.65);
          float cityMask = smoothstep(0.025, 0.18, warmCity);
          vec3 cityBoost = vec3(1.35, 0.92, 0.42) * pow(warmCity, 0.68) * 1.95 * cityMask;
          vec3 pineNightCol = rawNight * vec3(0.92, 0.96, 1.02) + cityBoost;
          vec3 pineBlended = mix(pineNightCol, pineDayCol, pineDayMix);
          pineBlended += vec3(0.85, 0.32, 0.08) * pineTwilight * 0.32;

          vec4 wSample = (uHasWeather > 0.5) ? texture2D(uWeatherTex, vPineUv) : vec4(0.0);
          vec3 wRgb = wSample.rgb;
          float wAlpha = wSample.a;
          if (uLayerKind > 0.5 && uLayerKind < 1.5) {
            // Clouds appear silvery bright by day and moonlit blue-slate by night
            float cloudLit = mix(0.28, 1.0, pineDayMix);
            wRgb *= cloudLit;
            pineBlended = mix(pineBlended, wRgb, clamp(wAlpha, 0.0, 0.85));
          } else if (uLayerKind > 3.5) {
            // Space Aurora overlay: luminous emission on night/twilight side
            pineBlended = clamp(pineBlended + wRgb * wAlpha * mix(1.05, 0.25, pineDayMix), 0.0, 1.0);
          } else {
            pineBlended = mix(pineBlended, wRgb, clamp(wAlpha, 0.0, 0.82));
          }
          gl_FragColor.rgb = clamp(pineBlended, 0.0, 1.0);
          #include <dithering_fragment>
          `
        );
      shaderRef = shader;
      updateShaderUniforms();
    };
    mat.needsUpdate = true;
  }

  function colorStopTemp(tC) {
    // -28 -> violet/indigo, -8 -> blue, 2 -> cyan, 14 -> green, 24 -> amber, 36 -> red
    const stops = [
      [-28, 129, 80, 240, 150],
      [-10, 37, 99, 235, 142],
      [2, 6, 182, 212, 130],
      [14, 34, 197, 94, 118],
      [24, 245, 158, 11, 132],
      [36, 239, 68, 68, 155]
    ];
    if (tC <= stops[0][0]) return stops[0].slice(1);
    const last = stops[stops.length - 1];
    if (tC >= last[0]) return last.slice(1);
    for (let i = 0; i < stops.length - 1; i++) {
      const a = stops[i], b = stops[i + 1];
      if (tC >= a[0] && tC <= b[0]) {
        const u = (tC - a[0]) / (b[0] - a[0]);
        return [
          a[1] + (b[1] - a[1]) * u,
          a[2] + (b[2] - a[2]) * u,
          a[3] + (b[3] - a[3]) * u,
          a[4] + (b[4] - a[4]) * u
        ];
      }
    }
    return [34, 197, 94, 120];
  }

  function colorStopRain(mm) {
    if (mm < 0.12) return [0, 0, 0, 0];
    const stops = [
      [0.12, 56, 189, 248, 70],
      [1.2, 34, 211, 238, 140],
      [3.5, 34, 197, 94, 175],
      [7.5, 250, 204, 21, 200],
      [14.0, 244, 63, 94, 225]
    ];
    const last = stops[stops.length - 1];
    if (mm >= last[0]) return last.slice(1);
    for (let i = 0; i < stops.length - 1; i++) {
      const a = stops[i], b = stops[i + 1];
      if (mm >= a[0] && mm <= b[0]) {
        const u = (mm - a[0]) / (b[0] - a[0]);
        return [
          a[1] + (b[1] - a[1]) * u,
          a[2] + (b[2] - a[2]) * u,
          a[3] + (b[3] - a[3]) * u,
          a[4] + (b[4] - a[4]) * u
        ];
      }
    }
    return [56, 189, 248, 90];
  }

  function sampleGridField(arr, lats, lngs, lat, lng) {
    const nLat = lats.length, nLng = lngs.length;
    if (!arr || arr.length < nLat * nLng) return 0;

    let i0 = 0, i1 = 0, ty = 0;
    if (lat <= lats[0]) {
      i0 = i1 = 0;
    } else if (lat >= lats[nLat - 1]) {
      i0 = i1 = nLat - 1;
    } else {
      for (let i = 0; i < nLat - 1; i++) {
        if (lat >= lats[i] && lat <= lats[i + 1]) {
          i0 = i;
          i1 = i + 1;
          ty = (lat - lats[i]) / (lats[i + 1] - lats[i]);
          break;
        }
      }
    }

    // Wrap longitude across [-165 .. +165] dateline seam smoothly
    let j0 = nLng - 1, j1 = 0, tx = 0;
    if (lng < lngs[0]) {
      const span = (lngs[0] + 360) - lngs[nLng - 1];
      tx = ((lng + 360) - lngs[nLng - 1]) / span;
    } else if (lng >= lngs[nLng - 1]) {
      const span = (lngs[0] + 360) - lngs[nLng - 1];
      tx = (lng - lngs[nLng - 1]) / span;
    } else {
      for (let j = 0; j < nLng - 1; j++) {
        if (lng >= lngs[j] && lng <= lngs[j + 1]) {
          j0 = j;
          j1 = j + 1;
          tx = (lng - lngs[j]) / (lngs[j + 1] - lngs[j]);
          break;
        }
      }
    }

    const v00 = arr[i0 * nLng + j0] || 0;
    const v01 = arr[i0 * nLng + j1] || 0;
    const v10 = arr[i1 * nLng + j0] || 0;
    const v11 = arr[i1 * nLng + j1] || 0;
    const top = v00 + (v01 - v00) * tx;
    const bot = v10 + (v11 - v10) * tx;
    return top + (bot - top) * ty;
  }

  function auroraIntensity(lat, lng, kp) {
    // Geomagnetic poles (~80.7N -72.7W, ~80.7S 107.3E)
    const dNorth = angularDistDeg(lat, lng, 80.7, -72.7);
    const dSouth = angularDistDeg(lat, lng, -80.7, 107.3);
    const d = Math.min(dNorth, dSouth);
    const ringRadius = Math.min(34, 19 + kp * 2.3);
    const halfWidth = 4.2 + kp * 0.45;
    const diff = (d - ringRadius) / halfWidth;
    const oval = Math.exp(-0.5 * diff * diff);
    const wave = 0.78 + 0.22 * Math.sin((lng + kp * 20) * Math.PI / 30);
    return oval * wave * Math.min(1.0, 0.45 + kp * 0.10);
  }

  function angularDistDeg(lat1, lng1, lat2, lng2) {
    const p1 = lat1 * Math.PI / 180, p2 = lat2 * Math.PI / 180;
    const dl = (lng2 - lng1) * Math.PI / 180;
    const c = Math.sin(p1) * Math.sin(p2) + Math.cos(p1) * Math.cos(p2) * Math.cos(dl);
    return Math.acos(Math.max(-1, Math.min(1, c))) * 180 / Math.PI;
  }

  function updateLegend() {
    if (state.layer === 'temp') {
      legendLabel.textContent = 'Surface Temp';
      legendBar.style.background = 'linear-gradient(90deg, #8150f0, #2563eb, #06b6d4, #22c55e, #f59e0b, #ef4444)';
      legendRange.textContent = state.tempUnit === 'F' ? '-18°..97°F' : '-28°..36°C';
    } else if (state.layer === 'clouds') {
      legendLabel.textContent = 'Cloud Cover';
      legendBar.style.background = 'linear-gradient(90deg, rgba(148,163,184,0.15), #cbd5e1, #ffffff)';
      legendRange.textContent = '0% .. 100%';
    } else if (state.layer === 'rain') {
      legendLabel.textContent = 'Rain Intensity';
      legendBar.style.background = 'linear-gradient(90deg, #38bdf8, #22c55e, #facc15, #f43f5e)';
      legendRange.textContent = '0.1 .. 15+ mm/h';
    } else if (state.layer === 'wind') {
      legendLabel.textContent = '10m Wind Flow';
      legendBar.style.background = 'linear-gradient(90deg, #0ea5e9, #2dd4bf, #facc15, #ef4444)';
      legendRange.textContent = '5 .. 80+ km/h';
    } else {
      legendLabel.textContent = 'Aurora & Space';
      legendBar.style.background = 'linear-gradient(90deg, #0f172a, #10b981, #38bdf8, #c084fc)';
      legendRange.textContent = `Kp ${Number(state.kp || 0).toFixed(1)}`;
    }
  }

  function renderWeatherTexture() {
    attachTextures();
    const g = state.grid;
    const h = Math.max(0, Math.min((g && g.temp ? g.temp.length - 1 : 0), state.hourIdx || 0));
    const arrTemp = (g && g.temp && g.temp[h]) ? g.temp[h] : null;
    const arrCloud = (g && g.cloud && g.cloud[h]) ? g.cloud[h] : null;
    const arrRain = (g && g.rain && g.rain[h]) ? g.rain[h] : null;
    const arrWind = (g && g.wind_spd && g.wind_spd[h]) ? g.wind_spd[h] : null;
    const data = wImgData.data;
    const W = 180, H = 90;

    for (let y = 0; y < H; y++) {
      const lat = 90 - ((y + 0.5) / H) * 180;
      for (let x = 0; x < W; x++) {
        const lng = -180 + ((x + 0.5) / W) * 360;
        const off = (y * W + x) * 4;
        let r = 0, gCol = 0, b = 0, a = 0;

        if (state.layer === 'space') {
          const au = auroraIntensity(lat, lng, state.kp || 2.0);
          if (au > 0.04) {
            const stormRatio = Math.min(1, Math.max(0, ((state.kp || 2.0) - 3.0) / 4.0));
            r = 24 + stormRatio * 175;
            gCol = 235 - stormRatio * 90;
            b = 140 + stormRatio * 105;
            a = Math.min(235, au * 235);
          }
        } else if (g && g.lats && g.lngs) {
          if (state.layer === 'temp' && arrTemp) {
            const c = colorStopTemp(sampleGridField(arrTemp, g.lats, g.lngs, lat, lng));
            r = c[0]; gCol = c[1]; b = c[2]; a = c[3];
          } else if (state.layer === 'clouds' && arrCloud) {
            const cld = sampleGridField(arrCloud, g.lats, g.lngs, lat, lng);
            if (cld > 12) {
              const frac = Math.min(1, (cld - 12) / 88);
              r = 228; gCol = 236; b = 248;
              a = Math.pow(frac, 1.15) * 208;
            }
          } else if (state.layer === 'rain' && arrRain) {
            const rn = sampleGridField(arrRain, g.lats, g.lngs, lat, lng);
            const c = colorStopRain(rn);
            r = c[0]; gCol = c[1]; b = c[2]; a = c[3];
          } else if (state.layer === 'wind' && arrWind) {
            const ws = sampleGridField(arrWind, g.lats, g.lngs, lat, lng);
            const frac = Math.min(1, Math.max(0, (ws - 10) / 65));
            if (frac > 0.02) {
              r = 14 + frac * 225;
              gCol = 185 - frac * 70;
              b = 230 - frac * 170;
              a = frac * 145;
            }
          }
        }
        data[off] = r;
        data[off + 1] = gCol;
        data[off + 2] = b;
        data[off + 3] = a;
      }
    }
    wCtx.putImageData(wImgData, 0, 0);
    if (weatherTex) weatherTex.needsUpdate = true;
    updateLegend();
    updateShaderUniforms();
    if (state.paused) renderSingleFrame();
  }

  function updateWindAndStormOverlays() {
    if (!world) return;
    const g = state.grid;
    const h = Math.max(0, Math.min((g && g.temp ? g.temp.length - 1 : 0), state.hourIdx || 0));

    // Wind streamlines as oriented arcs only on Wind layer
    if (state.layer === 'wind' && g && g.lats && g.lngs && g.wind_spd && g.wind_dir) {
      const wsp = g.wind_spd[h] || [];
      const wdr = g.wind_dir[h] || [];
      const arcs = [];
      const nLng = g.lngs.length;
      for (let idx = 0; idx < g.lats.length * nLng; idx++) {
        const spd = wsp[idx] || 0;
        if (spd < 10) continue;
        const lat1 = g.lats[Math.floor(idx / nLng)];
        const lng1 = g.lngs[idx % nLng];
        const flowRad = (((wdr[idx] || 0) + 180) % 360) * Math.PI / 180;
        const stepDeg = Math.min(10.0, 2.5 + spd * 0.11);
        const lat2 = Math.max(-85, Math.min(85, lat1 + stepDeg * Math.cos(flowRad)));
        const cosLat = Math.max(0.25, Math.cos(lat1 * Math.PI / 180));
        const lng2 = lng1 + (stepDeg * Math.sin(flowRad)) / cosLat;
        const col = spd >= 50 ? 'rgba(248, 113, 113, 0.85)' : (spd >= 30 ? 'rgba(250, 204, 21, 0.80)' : 'rgba(56, 189, 248, 0.72)');
        arcs.push({ startLat: lat1, startLng: lng1, endLat: lat2, endLng: lng2, color: col });
      }
      world.arcsData(arcs);
    } else {
      world.arcsData([]);
    }

    // Storm alert pulsing rings + selected location ring
    const rings = [];
    (state.alerts || []).slice(0, 6).forEach(al => {
      const isCol = al.severity === 'extreme' ? [244, 63, 94] : (al.severity === 'severe' ? [251, 146, 60] : [250, 204, 21]);
      rings.push({ lat: al.lat, lng: al.lng, maxR: al.severity === 'extreme' ? 6.0 : 4.2, rgb: isCol });
    });
    if (rings.length < 7) {
      rings.push({ lat: state.focusLat, lng: state.focusLng, maxR: 3.0, rgb: [56, 189, 248] });
    }
    world.ringsData(rings);
  }

  function parseAnchorCoords(entry) {
    const tr = entry.anchor.style.transform || '';
    const m = tr.match(/translate\(\s*([^,\s)]+)px\s*,\s*([^,\s)]+)px\s*\)/);
    if (m) {
      const ax = parseFloat(m[1]);
      const ay = parseFloat(m[2]);
      if (Number.isFinite(ax) && Number.isFinite(ay)) return { x: ax, y: ay };
    }
    if (world && typeof world.getScreenCoords === 'function') {
      const sc = world.getScreenCoords(entry.lat, entry.lng, entry.altitude);
      if (sc && Number.isFinite(sc.x) && Number.isFinite(sc.y)) return { x: sc.x, y: sc.y };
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
    const viewH = container.clientHeight || 248;
    const padX = 4, padY = 4, marginX = 4, minTop = 4;
    const items = [];

    for (let i = 0; i < cityAnchors.length; i++) {
      const entry = cityAnchors[i];
      if (!entry.anchor || !entry.anchor.isConnected) continue;
      if (entry.anchor.style.display === 'none' || entry.anchor.style.opacity === '0') continue;
      const pos = parseAnchorCoords(entry);
      if (!pos) continue;
      if (!entry.w || !entry.h) {
        const ow = entry.pill.offsetWidth, oh = entry.pill.offsetHeight;
        if (ow > 0 && oh > 0) { entry.w = ow; entry.h = oh; }
      }
      const w = entry.w || 76, h = entry.h || 18;
      const maxLeft = Math.max(marginX, viewW - w - marginX);
      const left = Math.min(maxLeft, Math.max(marginX, pos.x - w * 0.5));
      const naturalTop = Math.max(minTop, pos.y - h - 7);
      items.push({ entry, ax: pos.x, ay: pos.y, w, h, left, top: naturalTop, naturalTop });
    }
    if (!items.length) return;

    items.sort((a, b) => (
      (a.naturalTop - b.naturalTop) || (a.ay - b.ay) || (a.ax - b.ax) || String(a.entry.id).localeCompare(String(b.entry.id))
    ));

    const placed = [];
    for (let i = 0; i < items.length; i++) {
      const cur = items[i];
      let moved = true;
      while (moved) {
        moved = false;
        for (let j = 0; j < placed.length; j++) {
          const prev = placed[j];
          if (boxesOverlap(cur, prev, padX, padY)) {
            const nt = prev.top + prev.h + padY;
            if (nt > cur.top) { cur.top = nt; moved = true; }
          }
        }
      }
      placed.push(cur);
    }

    const maxBottom = Math.max(40, viewH - 34);
    let maxUsed = 0;
    for (let i = 0; i < placed.length; i++) maxUsed = Math.max(maxUsed, placed[i].top + placed[i].h);
    let finalItems = placed;
    if (maxUsed > maxBottom) {
      const cand = placed.map(it => Object.assign({}, it));
      for (let i = cand.length - 1; i >= 0; i--) {
        const cur = cand[i];
        if (cur.top + cur.h > maxBottom) cur.top = maxBottom - cur.h;
        let pushed = true;
        while (pushed) {
          pushed = false;
          for (let j = i + 1; j < cand.length; j++) {
            const below = cand[j];
            if (boxesOverlap(cur, below, padX, padY)) {
              const ut = below.top - cur.h - padY;
              if (ut < cur.top) { cur.top = ut; pushed = true; }
            }
          }
        }
      }
      let valid = true;
      for (let i = 0; i < cand.length && valid; i++) {
        if (cand[i].top < minTop) { valid = false; break; }
        for (let j = i + 1; j < cand.length; j++) {
          if (boxesOverlap(cand[i], cand[j], padX - 0.5, padY - 0.5)) { valid = false; break; }
        }
      }
      if (valid) finalItems = cand;
    }

    for (let i = 0; i < finalItems.length; i++) {
      const it = finalItems[i], e = it.entry;
      const relX = Math.round(it.left - it.ax);
      const relY = Math.round(it.top - it.ay);
      const tf = `translate3d(${relX}px, ${relY}px, 0)`;
      if (e.lastTransform !== tf) { e.pill.style.transform = tf; e.lastTransform = tf; }
      const pillTop = it.top, pillBot = it.top + it.h;
      let stemTop = 0, stemH = 0;
      if (pillBot <= it.ay && (it.ay - pillBot) >= 8) {
        stemTop = relY + it.h; stemH = Math.round(it.ay - pillBot);
      } else if (pillTop > it.ay && (pillTop - it.ay) >= 4) {
        stemTop = 1; stemH = Math.round(pillTop - it.ay - 1);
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

  function renderSingleFrame() {
    try {
      if (world && typeof world.renderer === 'function' && typeof world.scene === 'function' && typeof world.camera === 'function') {
        world.renderer().render(world.scene(), world.camera());
      }
    } catch (_e) {}
  }

  function applyCitiesAndAlerts() {
    if (!world) return;
    const pts = (state.cities || []).map(c => ({
      id: c.id,
      name: c.name,
      tempText: c.tempText,
      icon: c.icon || '',
      lat: c.lat,
      lng: c.lng,
      selected: !!c.selected,
      color: c.selected ? '#38bdf8' : '#facc15',
      size: c.selected ? 0.50 : 0.32,
      altitude: c.selected ? 0.035 : 0.02
    }));
    world.pointsData(pts);
    cityAnchors = [];
    world.htmlElementsData(pts);
    updateWindAndStormOverlays();
    burstLayout(8);
  }

  function drawFallback2D() {
    fallbackCanvas.style.display = 'block';
    const w = fallbackCanvas.width = container.clientWidth || 340;
    const h = fallbackCanvas.height = container.clientHeight || 248;
    const ctx = fallbackCanvas.getContext('2d');
    if (!ctx) return;
    ctx.clearRect(0, 0, w, h);
    const cx = w / 2, cy = h / 2, r = Math.min(w, h) * 0.40;
    const grad = ctx.createRadialGradient(cx - r * 0.3, cy - r * 0.3, r * 0.1, cx, cy, r);
    grad.addColorStop(0, '#1d4ed8');
    grad.addColorStop(1, '#091124');
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.fillStyle = grad;
    ctx.fill();
  }

  function initGlobe() {
    preloadNightImage();
    if (typeof Globe !== 'function') {
      drawFallback2D();
      return;
    }
    try {
      const w = container.clientWidth || 340;
      const h = container.clientHeight || 248;
      world = Globe({ animateIn: false })(container)
        .width(w)
        .height(h)
        .backgroundColor('rgba(0,0,0,0)')
        .backgroundImageUrl('pineweather://app/night-sky.png')
        .globeImageUrl('pineweather://app/earth-day.jpg')
        .showAtmosphere(true)
        .atmosphereColor('#38bdf8')
        .atmosphereAltitude(0.15)
        .pointLat('lat')
        .pointLng('lng')
        .pointColor('color')
        .pointRadius('size')
        .pointAltitude('altitude')
        .arcStartLat('startLat')
        .arcStartLng('startLng')
        .arcEndLat('endLat')
        .arcEndLng('endLng')
        .arcColor('color')
        .arcAltitude(0.015)
        .arcStroke(0.45)
        .arcDashLength(0.45)
        .arcDashGap(0.35)
        .arcDashAnimateTime(1800)
        .ringLat('lat')
        .ringLng('lng')
        .ringColor(r => t => `rgba(${r.rgb[0]}, ${r.rgb[1]}, ${r.rgb[2]}, ${1 - t})`)
        .ringMaxRadius('maxR')
        .ringPropagationSpeed(2.0)
        .ringRepeatPeriod(1500)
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
          pill.className = 'city-pill' + (d.selected ? ' selected' : '');
          pill.innerHTML = `<span>${escapeHtml(d.icon)}</span><span>${escapeHtml(d.name)}</span><span class="city-temp">${escapeHtml(d.tempText)}</span>`;
          pill.onclick = function(ev) {
            ev.stopPropagation();
            postMessageToGtk({ type: 'pick', lat: d.lat, lng: d.lng, name: d.name });
          };
          anchor.appendChild(stem);
          anchor.appendChild(pill);
          cityAnchors.push({ anchor, stem, pill, id: d.id, lat: d.lat, lng: d.lng, altitude: 0.03, w: 0, h: 0, lastTransform: '' });
          return anchor;
        })
        .onGlobeClick(function(coords) {
          if (coords && Number.isFinite(coords.lat) && Number.isFinite(coords.lng)) {
            postMessageToGtk({ type: 'pick', lat: coords.lat, lng: coords.lng, name: '' });
          }
        })
        .onGlobeReady(function() {
          globeReady = true;
          installWeatherShader();
          renderWeatherTexture();
          applyCitiesAndAlerts();
          world.pointOfView({ lat: state.focusLat, lng: state.focusLng, altitude: 2.0 }, 0);
          burstLayout(10);
          renderSingleFrame();
          if (state.paused) {
            requestAnimationFrame(() => window.pineWeatherSetPaused(true));
          }
        });

      const controls = typeof world.controls === 'function' ? world.controls() : null;
      if (controls) {
        controls.enablePan = false;
        controls.enableDamping = true;
        controls.dampingFactor = 0.08;
        controls.autoRotate = false;
        controls.minDistance = 135;
        controls.maxDistance = 460;
        controls.addEventListener('change', scheduleLabelLayout);
      }

      window.addEventListener('resize', function() {
        if (world && container.clientWidth > 0 && container.clientHeight > 0) {
          world.width(container.clientWidth).height(container.clientHeight);
          burstLayout(4);
        }
      });
    } catch (e) {
      console.error('PineWeather globe init error:', e);
      drawFallback2D();
    }
  }

  function escapeHtml(s) {
    return String(s || '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  }

  window.pineWeatherSetGrid = function(gridPayload) {
    state.grid = gridPayload || null;
    if (globeReady) renderWeatherTexture();
  };

  window.pineWeatherSetFrame = function(frame) {
    if (!frame) return;
    state.layer = frame.layer || state.layer;
    state.hourIdx = Number(frame.hourIdx) || 0;
    state.sunLat = Number(frame.sunLat) || 0;
    state.sunLng = Number(frame.sunLng) || 0;
    state.kp = Number(frame.kp) || 2.0;
    state.tempUnit = frame.tempUnit || 'C';
    if (Array.isArray(frame.cities)) state.cities = frame.cities;
    if (Array.isArray(frame.alerts)) state.alerts = frame.alerts;
    if (globeReady) {
      renderWeatherTexture();
      applyCitiesAndAlerts();
    } else {
      updateLegend();
    }
  };

  window.pineWeatherFocus = function(lat, lng, altitude) {
    state.focusLat = Number(lat) || 0;
    state.focusLng = Number(lng) || 0;
    if (world && typeof world.pointOfView === 'function') {
      world.pointOfView({ lat: state.focusLat, lng: state.focusLng, altitude: Number(altitude) || 2.0 }, state.paused ? 0 : 650);
    }
    if (state.paused) renderSingleFrame();
    burstLayout(45);
  };

  window.pineWeatherSetPaused = function(paused) {
    state.paused = !!paused;
    if (!world || !globeReady) return;
    if (paused) {
      if (!shaderRef) renderSingleFrame();
      if (typeof world.pauseAnimation === 'function') world.pauseAnimation();
      burstLayout(4);
    } else {
      if (typeof world.resumeAnimation === 'function') world.resumeAnimation();
      ensureLayoutLoop();
    }
  };

  window.__pineWeatherDebug = function() {
    return {
      globeReady: globeReady,
      hasNight: nightReady,
      hasWeather: weatherReady,
      shaderCompiled: !!shaderRef,
      layer: state.layer,
      hourIdx: state.hourIdx,
      kp: state.kp
    };
  };

  window.__pineWeatherLabelStats = function() {
    layoutCityLabels();
    const labels = [];
    for (let i = 0; i < cityAnchors.length; i++) {
      const entry = cityAnchors[i];
      if (!entry.anchor || !entry.anchor.isConnected) continue;
      if (entry.anchor.style.display === 'none' || entry.anchor.style.opacity === '0') continue;
      const r = entry.pill.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) continue;
      labels.push({ id: entry.id, left: r.left, top: r.top, right: r.right, bottom: r.bottom });
    }
    let overlapCount = 0;
    for (let i = 0; i < labels.length; i++) {
      const a = labels[i];
      for (let j = i + 1; j < labels.length; j++) {
        const b = labels[j];
        if (a.left < b.right - 0.5 && a.right > b.left + 0.5 && a.top < b.bottom - 0.5 && a.bottom > b.top + 0.5) {
          overlapCount++;
        }
      }
    }
    return { visibleCount: labels.length, overlapCount: overlapCount, labels: labels };
  };

  updateLegend();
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
        path_part = uri.split("pineweather://app/", 1)[-1].split("?", 1)[0].strip("/")
        if path_part in ("", "globe.html"):
            data = _build_weather_globe_html().encode("utf-8")
            mime = "text/html"
        elif path_part in ("globe.gl.min.js", "earth-day.jpg", "earth-night.jpg", "night-sky.png"):
            fpath = _find_asset(path_part)
            if fpath is None:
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

    ctx.register_uri_scheme("pineweather", handle_uri)
    sec = ctx.get_security_manager()
    if sec is not None:
        sec.register_uri_scheme_as_secure("pineweather")
        sec.register_uri_scheme_as_cors_enabled("pineweather")
    _SCHEME_REGISTERED = True


class WeatherGlobeWidget(Gtk.Box):
    """GTK4 wrapper around a WebKitGTK 6.0 WebGL globe.gl interactive Weather Globe."""

    def __init__(self, on_location_picked: Optional[Callable[[float, float, str], None]] = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("globe-frame")
        self.set_size_request(-1, 248)
        self.set_vexpand(False)

        self._on_location_picked = on_location_picked
        _ensure_scheme_registered()

        ucm = WebKit.UserContentManager()
        try:
            ucm.register_script_message_handler("pineweather", None)
        except TypeError:
            ucm.register_script_message_handler("pineweather")
        ucm.connect("script-message-received::pineweather", self._on_script_message)

        settings = WebKit.Settings()
        settings.set_enable_javascript(True)
        settings.set_enable_webgl(True)
        settings.set_enable_2d_canvas_acceleration(True)
        settings.set_hardware_acceleration_policy(WebKit.HardwareAccelerationPolicy.ALWAYS)

        self.webview = WebKit.WebView(settings=settings, user_content_manager=ucm)
        self.webview.set_vexpand(True)
        self.webview.set_hexpand(True)
        rgba = Gdk.RGBA()
        rgba.parse("#040711")
        self.webview.set_background_color(rgba)

        self._loaded = False
        self._pending_grid: Optional[Dict[str, Any]] = None
        self._pending_frame: Optional[Dict[str, Any]] = None
        self._pending_focus: Optional[tuple[float, float, float]] = None
        self._paused = False

        self.webview.connect("load-changed", self._on_load_changed)
        self.append(self.webview)
        self.webview.load_uri("pineweather://app/globe.html")

    def _on_script_message(self, _ucm: WebKit.UserContentManager, js_res: Any) -> None:
        try:
            raw = js_res.to_string()
            msg = json.loads(raw)
            if isinstance(msg, dict) and msg.get("type") == "pick" and self._on_location_picked:
                lat = float(msg.get("lat", 0.0))
                lng = float(msg.get("lng", 0.0))
                name = str(msg.get("name", ""))
                self._on_location_picked(lat, lng, name)
        except Exception:
            pass

    def _on_load_changed(self, _view: WebKit.WebView, event: WebKit.LoadEvent) -> None:
        if event == WebKit.LoadEvent.FINISHED:
            self._loaded = True
            if self._pending_grid is not None:
                g = self._pending_grid
                self._pending_grid = None
                self.set_grid(g)
            if self._pending_frame is not None:
                f = self._pending_frame
                self._pending_frame = None
                self.set_frame(f)
            if self._pending_focus is not None:
                la, lo, alt = self._pending_focus
                self._pending_focus = None
                self.focus_point(la, lo, alt)
            if self._paused:
                self.set_paused(True)

    def _eval_js(self, script: str) -> None:
        if not self._loaded:
            return
        self.webview.evaluate_javascript(script, -1, None, None, None, None, None)

    def set_grid(self, grid_dict: Dict[str, Any]) -> None:
        if not self._loaded:
            self._pending_grid = grid_dict
            return
        self._eval_js(f"window.pineWeatherSetGrid && window.pineWeatherSetGrid({json.dumps(grid_dict)});")

    def set_frame(self, frame_dict: Dict[str, Any]) -> None:
        if not self._loaded:
            self._pending_frame = frame_dict
            return
        self._eval_js(f"window.pineWeatherSetFrame && window.pineWeatherSetFrame({json.dumps(frame_dict)});")

    def focus_point(self, lat: float, lng: float, altitude: float = 2.0) -> None:
        if not self._loaded:
            self._pending_focus = (lat, lng, altitude)
            return
        self._eval_js(f"window.pineWeatherFocus && window.pineWeatherFocus({lat:.4f}, {lng:.4f}, {altitude:.2f});")

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        if self._loaded:
            self._eval_js(f"window.pineWeatherSetPaused && window.pineWeatherSetPaused({'true' if paused else 'false'});")

    def shutdown(self) -> None:
        try:
            self.webview.terminate_web_process()
        except Exception:
            pass
