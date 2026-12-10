/**
 * Minimal slippy-map renderer: OpenStreetMap raster tiles, route polyline,
 * geofence circles and a device pin. No third-party map library.
 */
const TILE = 256;

function project(lat, lon, zoom) {
  const scale = TILE * 2 ** zoom;
  const x = ((lon + 180) / 360) * scale;
  const sin = Math.min(Math.max(Math.sin((lat * Math.PI) / 180), -0.9999), 0.9999);
  const y = (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * scale;
  return { x, y };
}

function metersPerPixel(lat, zoom) {
  return (156543.03392 * Math.cos((lat * Math.PI) / 180)) / 2 ** zoom;
}

export class TileMap {
  constructor(host, options = {}) {
    this.host = host;
    this.tileUrl = options.tileUrl || "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
    this.zoom = 15;
    this.center = { lat: options.lat || 52.2297, lon: options.lon || 21.0122 };
    this.points = [];
    this.fences = [];
    this.tiles = new Map();
    this.loaded = 0;
    this.failed = 0;
    this.hasFitted = false;

    host.innerHTML = `
      <div class="map__tiles"></div>
      <svg class="map__overlay" aria-hidden="true"></svg>
      <div class="map__marker-layer"></div>
      <div class="map__controls">
        <button type="button" data-map="in" aria-label="Zoom in">+</button>
        <button type="button" data-map="out" aria-label="Zoom out">−</button>
        <button type="button" data-map="fit" aria-label="Centre on device">◎</button>
      </div>
      <div class="map__attrib">${options.attribution || "© OpenStreetMap contributors"}</div>
    `;
    this.tileLayer = host.querySelector(".map__tiles");
    this.svg = host.querySelector(".map__overlay");
    this.markerLayer = host.querySelector(".map__marker-layer");

    host.querySelector('[data-map="in"]').addEventListener("click", () => this.zoomBy(1));
    host.querySelector('[data-map="out"]').addEventListener("click", () => this.zoomBy(-1));
    host.querySelector('[data-map="fit"]').addEventListener("click", () => {
      this.hasFitted = false;
      this.fit(this.points, this.fences);
      this.render();
    });

    this.observer = new ResizeObserver(() => this.render());
    this.observer.observe(host);
  }

  setData({ points = [], segments = [], fences = [] } = {}) {
    this.points = points;
    this.segments = segments;
    this.fences = fences;
    this.render();
  }

  zoomBy(delta) {
    this.zoom = Math.max(3, Math.min(18, this.zoom + delta));
    this.render();
  }

  panTo(lat, lon, zoom = 16) {
    this.center = { lat, lon };
    this.zoom = zoom;
    this.render();
  }

  fit(points = [], fences = []) {
    const coords = [
      ...points.map((p) => [p.lat, p.lon]),
      ...fences.map((f) => [f.center_lat, f.center_lon]),
    ].filter(([lat, lon]) => Number.isFinite(lat) && Number.isFinite(lon));
    if (!coords.length) return;

    const width = this.host.clientWidth || 360;
    const height = this.host.clientHeight || 330;
    let chosen = 12;
    for (let zoom = 17; zoom >= 8; zoom -= 1) {
      const projected = coords.map(([lat, lon]) => project(lat, lon, zoom));
      const minX = Math.min(...projected.map((p) => p.x));
      const maxX = Math.max(...projected.map((p) => p.x));
      const minY = Math.min(...projected.map((p) => p.y));
      const maxY = Math.max(...projected.map((p) => p.y));
      if (maxX - minX <= width - 90 && maxY - minY <= height - 150) {
        chosen = zoom;
        break;
      }
    }
    const lats = coords.map(([lat]) => lat);
    const lons = coords.map(([, lon]) => lon);
    this.zoom = coords.length === 1 ? 16 : chosen;
    this.center = {
      lat: (Math.min(...lats) + Math.max(...lats)) / 2,
      lon: (Math.min(...lons) + Math.max(...lons)) / 2,
    };
    this.hasFitted = true;
  }

  updateNotice() {
    if (this.loaded || !this.failed) return;
    if (this.host.querySelector(".map__notice")) return;
    const notice = document.createElement("div");
    notice.className = "map__notice";
    notice.textContent = "Map tiles unavailable — showing recorded positions";
    this.host.appendChild(notice);
  }

  render() {
    const width = this.host.clientWidth;
    const height = this.host.clientHeight;
    if (!width || !height) return;

    const centerPx = project(this.center.lat, this.center.lon, this.zoom);
    const originX = centerPx.x - width / 2;
    const originY = centerPx.y - height / 2;

    // --- raster tiles
    const scale = 2 ** this.zoom;
    const x0 = Math.floor(originX / TILE);
    const x1 = Math.floor((originX + width) / TILE);
    const y0 = Math.max(0, Math.floor(originY / TILE));
    const y1 = Math.min(scale - 1, Math.floor((originY + height) / TILE));
    const needed = new Set();

    for (let x = x0; x <= x1; x += 1) {
      for (let y = y0; y <= y1; y += 1) {
        const key = `${this.zoom}/${x}/${y}`;
        needed.add(key);
        let img = this.tiles.get(key);
        if (!img) {
          img = document.createElement("img");
          img.className = "map-tile";
          img.alt = "";
          img.decoding = "async";
          const wrapped = ((x % scale) + scale) % scale;
          img.src = this.tileUrl
            .replace("{z}", this.zoom)
            .replace("{x}", wrapped)
            .replace("{y}", y);
          img.addEventListener("load", () => {
            img.classList.add("is-loaded");
            this.loaded += 1;
          });
          img.addEventListener("error", () => {
            this.failed += 1;
            this.updateNotice();
          });
          this.tileLayer.appendChild(img);
          this.tiles.set(key, img);
        }
        img.style.transform = `translate(${Math.round(x * TILE - originX)}px, ${Math.round(
          y * TILE - originY
        )}px)`;
      }
    }
    for (const [key, img] of this.tiles) {
      if (!needed.has(key)) {
        img.remove();
        this.tiles.delete(key);
      }
    }

    const px = (lat, lon) => {
      const point = project(lat, lon, this.zoom);
      return [point.x - originX, point.y - originY];
    };

    // --- geofences and route
    const radiusScale = metersPerPixel(this.center.lat, this.zoom);
    const parts = [];
    for (const fence of this.fences) {
      const [cx, cy] = px(fence.center_lat, fence.center_lon);
      const r = Math.max(6, fence.radius_m / radiusScale);
      parts.push(
        `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r.toFixed(
          1
        )}" fill="rgba(22,48,143,0.07)" stroke="rgba(22,48,143,0.5)" stroke-width="1.5" stroke-dasharray="5 4" />`
      );
      parts.push(
        `<text x="${cx.toFixed(1)}" y="${(cy - r - 6).toFixed(
          1
        )}" text-anchor="middle" font-size="10" font-weight="600" fill="#16308f">${escapeXml(
          fence.name
        )}</text>`
      );
    }

    const segments = this.segments && this.segments.length
      ? this.segments
      : this.points.length
        ? [{ points: this.points }]
        : [];
    for (const segment of segments) {
      if (!segment.points || segment.points.length < 2) continue;
      const d = segment.points
        .map((point, index) => {
          const [x, y] = px(point.lat, point.lon);
          return `${index === 0 ? "M" : "L"}${x.toFixed(1)} ${y.toFixed(1)}`;
        })
        .join(" ");
      parts.push(`<path d="${d}" fill="none" stroke="rgba(255,255,255,0.92)" stroke-width="7" stroke-linecap="round" stroke-linejoin="round" />`);
      parts.push(`<path d="${d}" fill="none" stroke="#16308f" stroke-width="3.4" stroke-linecap="round" stroke-linejoin="round" />`);
    }

    this.svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    this.svg.innerHTML = parts.join("");

    // --- device pin at the newest point
    const latest = this.points[this.points.length - 1];
    this.markerLayer.innerHTML = "";
    if (latest) {
      const [x, y] = px(latest.lat, latest.lon);
      if (latest.accuracy_m) {
        const r = Math.max(10, latest.accuracy_m / radiusScale);
        const accuracy = document.createElement("div");
        accuracy.style.cssText = `position:absolute;left:${x}px;top:${y}px;width:${r * 2}px;height:${
          r * 2
        }px;margin:${-r}px 0 0 ${-r}px;border-radius:50%;background:rgba(22,48,143,0.12);`;
        this.markerLayer.appendChild(accuracy);
      }
      const pin = document.createElement("div");
      pin.className = "map__pin";
      pin.style.transform = `translate(${x}px, ${y}px)`;
      this.markerLayer.appendChild(pin);
    }
  }

  destroy() {
    this.observer?.disconnect();
    this.tiles.clear();
    this.host.innerHTML = "";
  }
}

function escapeXml(value) {
  return String(value ?? "").replace(/[<>&"]/g, (char) => {
    return { "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;" }[char];
  });
}
