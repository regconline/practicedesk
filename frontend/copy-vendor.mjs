// Copy pinned browser libraries into static/vendor (served from our own origin; no CDNs).
import { copyFileSync, mkdirSync } from "node:fs";
const out = "../src/static/vendor";
mkdirSync(out, { recursive: true });
copyFileSync("node_modules/htmx.org/dist/htmx.min.js", `${out}/htmx.min.js`);
copyFileSync("node_modules/@alpinejs/csp/dist/cdn.min.js", `${out}/alpine-csp.min.js`);
